from platform_support import data_dir, component_candidates, find_browser, settings, VERSION, IS_WINDOWS
import threading
import asyncio
import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import atexit

from pathlib import Path

import requests
import websockets

import bridge_client as bridge

from device_identity import (
    create_device_identity
)

from device_credentials import (
    create_or_load_device_secret
)

from executor_broker import (
    execute_brokered_action,
    is_internal_action,
)

from media_transport import (
    attach_screenshot_payload,
)

from resource_manager import (
    ResourceManager,
)

from controlled_browser_lifecycle import (
    ControlledBrowserLifecycle,
)

import psutil


# ============================================================
# PATHS
# ============================================================

SOURCE_DIR = Path(
    __file__
).resolve().parent


if getattr(
    sys,
    "frozen",
    False
):
    APP_DIR = Path(
        sys.executable
    ).resolve().parent

else:
    APP_DIR = SOURCE_DIR


DATA_DIR = data_dir()

LOG_DIR = (
    DATA_DIR
    / "logs"
)

RUNTIME_DIR = (
    DATA_DIR
    / "runtime"
)

EDGE_PROFILE_DIR = (
    DATA_DIR
    / "edge-profile-cdp"
)


LOG_DIR.mkdir(
    parents=True,
    exist_ok=True
)

RUNTIME_DIR.mkdir(
    parents=True,
    exist_ok=True
)

EDGE_PROFILE_DIR.mkdir(
    parents=True,
    exist_ok=True
)


STATE_FILE = (
    RUNTIME_DIR
    / "device_host_state.json"
)


# ============================================================
# ENDPOINTS
# ============================================================

LOCAL_AGENT = (
    bridge.LOCAL_AGENT
)


EDGE_CDP_URL = (
    "http://127.0.0.1:9222/json/version"
)


REGISTER_URL = (
    "https://example.com/"
    "ai-bridge/register-device"
)


CREATE_NO_WINDOW = (
    0x08000000
    if os.name == "nt"
    else 0
)


INSTANCE_LOCK_HOST = (
    "127.0.0.1"
)

INSTANCE_LOCK_PORT = (
    8764
)


_instance_lock_socket = None


# ============================================================
# RESOURCE MANAGER
# ============================================================

def _env_int(
    name,
    default,
    minimum
):

    try:

        value = int(
            os.getenv(
                name,
                str(default)
            )
        )

    except Exception:

        value = default


    return max(
        minimum,
        value
    )


RESOURCE_MANAGER = ResourceManager(

    agent_idle_seconds=_env_int(
        "LAPTOP_EXECUTOR_AGENT_IDLE_SECONDS",
        900,
        30,
    ),

    browser_idle_seconds=_env_int(
        "LAPTOP_EXECUTOR_BROWSER_IDLE_SECONDS",
        600,
        60,
    ),

    # Phase 1:
    # Edge is tracked but not automatically closed yet.
    browser_auto_sleep_enabled=False,
)



# ============================================================
# FINAL HARDENING V1.1 - CONTROLLED BROWSER OWNERSHIP
# FINAL_HARDENING_V1_1_HOST
# ============================================================

CONTROLLED_BROWSER = ControlledBrowserLifecycle(
    profile_dir=EDGE_PROFILE_DIR,
    port=9222,
    idle_seconds=_env_int(
        "LAPTOP_EXECUTOR_BROWSER_IDLE_SECONDS",
        600,
        60,
    ),
    auto_sleep_enabled=False,
)


def resource_task_started():
    RESOURCE_MANAGER.task_started()
    CONTROLLED_BROWSER.task_started()


def resource_task_finished():
    try:
        CONTROLLED_BROWSER.task_finished()
    finally:
        RESOURCE_MANAGER.task_finished()


# ============================================================
# BROWSER WAKE POLICY
# ============================================================

BROWSER_WAKE_ACTIONS = {

    "browser_start",
    "browser_open",
    "browser_new_tab",
    "music_search", "music_play",
}


# ============================================================
# DEVICE IDENTITY
# ============================================================

IDENTITY = (
    create_device_identity()
)


DEVICE_ID = (
    IDENTITY[
        "device_id"
    ]
)


DEVICE_NAME = (
    IDENTITY[
        "device_name"
    ]
)


# ============================================================
# DEVICE CREDENTIAL
# ============================================================

RAW_DEVICE_SECRET = (
    create_or_load_device_secret()
)


DEVICE_SECRET = (
    base64
    .urlsafe_b64encode(
        RAW_DEVICE_SECRET
    )
    .decode(
        "ascii"
    )
)


DEVICE_SECRET_SHA256 = (
    hashlib.sha256(
        DEVICE_SECRET.encode(
            "utf-8"
        )
    )
    .hexdigest()
)


# ============================================================
# STATE
# ============================================================

def write_host_state(
    status,
    **extra
):

    data = {

        "version": VERSION,
        "keep_ready": settings()["keep_ready"],
        "status":
            status,

        "pid":
            os.getpid(),

        "device_id":
            DEVICE_ID,

        "device_name":
            DEVICE_NAME,

        "updated_at":
            time.time(),

        "broker_enabled":
            True,

        "wake_policy":
            "optimized",

        "image_transport":
            "base64-v1",

        "resource_manager_enabled":
            True,

        "agent_idle_seconds":
            RESOURCE_MANAGER.agent_idle_seconds,

        "browser_auto_sleep_enabled":
            CONTROLLED_BROWSER.auto_sleep_enabled,

        "browser_idle_seconds":
            CONTROLLED_BROWSER.idle_seconds,

        "browser_ownership":
            CONTROLLED_BROWSER.snapshot(),

        **extra,
    }


    try:

        STATE_FILE.write_text(
            json.dumps(
                data,
                indent=2
            ),
            encoding="utf-8"
        )

    except Exception:
        pass


# ============================================================
# SINGLE INSTANCE
# ============================================================

def acquire_single_instance_lock():

    global _instance_lock_socket


    s = socket.socket(
        socket.AF_INET,
        socket.SOCK_STREAM
    )


    try:

        if (
            os.name == "nt"
            and hasattr(
                socket,
                "SO_EXCLUSIVEADDRUSE"
            )
        ):

            s.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_EXCLUSIVEADDRUSE,
                1
            )


        s.bind(
            (
                INSTANCE_LOCK_HOST,
                INSTANCE_LOCK_PORT
            )
        )


        s.listen(
            1
        )


        _instance_lock_socket = (
            s
        )


        def release_lock():

            try:

                if _instance_lock_socket:

                    _instance_lock_socket.close()

            except Exception:
                pass


        atexit.register(
            release_lock
        )


        return True


    except OSError:

        try:
            s.close()

        except Exception:
            pass


        return False


# ============================================================
# DEVICE REGISTRATION
# ============================================================

def register_device():

    try:

        response = requests.post(

            REGISTER_URL,

            headers={

                "Authorization":
                    f"Bearer {bridge.TOKEN}"
            },

            json={

                "device_id":
                    DEVICE_ID,

                "device_name":
                    DEVICE_NAME,

                "credential_sha256":
                    DEVICE_SECRET_SHA256,
            },

            timeout=15
        )


        if not response.ok:

            return {

                "ok":
                    False,

                "status_code":
                    response.status_code,

                "error":
                    response.text[:1000]
            }


        return {

            "ok":
                True,

            "data":
                response.json()
        }


    except Exception as e:

        return {

            "ok":
                False,

            "error":
                str(e)
        }


# ============================================================
# HEALTH
# ============================================================

def agent_ready():

    try:

        response = requests.get(
            LOCAL_AGENT + "/",
            timeout=1.0
        )

        return response.ok


    except Exception:

        return False


def edge_ready():

    try:

        response = requests.get(
            EDGE_CDP_URL,
            timeout=1.0
        )

        if not response.ok:
            return False

        # A service on 9222 is accepted only when its Edge
        # process identity and controlled profile are verified.
        return (
            CONTROLLED_BROWSER
            .reconcile_existing()
        )

    except Exception:

        return False


# ============================================================
# FIND PACKAGED AGENT
# ============================================================

def find_packaged_agent():
    return next((p for p in component_candidates('LaptopExecutorAgent') if p.is_file()),None)


# ============================================================
# PACKAGED AGENT RECONCILIATION
# ============================================================

def find_existing_packaged_agent_pid():
    allowed={os.path.normcase(str(p.resolve())) for p in component_candidates('LaptopExecutorAgent') if p.exists()}
    found=[]
    for p in psutil.process_iter(['pid','ppid','exe']):
        try:
            if os.path.normcase(str(Path(p.info.get('exe') or '').resolve())) in allowed:
                found.append((p.pid,p.ppid()))
        except (psutil.Error,OSError):pass
    pids={pid for pid,_ in found};roots=[pid for pid,parent in found if parent not in pids]
    return roots[0] if len(roots)==1 else None


# ============================================================
# START AGENT
# ============================================================

def start_agent():
    global _AGENT_IDENTITY
    with _AGENT_START_LOCK:
        if agent_ready():
            pid=None
            if _AGENT_IDENTITY:
                try:
                    p=psutil.Process(_AGENT_IDENTITY[0])
                    if p.create_time()==_AGENT_IDENTITY[1]:pid=p.pid
                except psutil.Error:pass
            if not pid:pid=find_existing_packaged_agent_pid()
            if pid:
                _AGENT_IDENTITY=(pid,psutil.Process(pid).create_time())
                RESOURCE_MANAGER.register_agent(pid)
            RESOURCE_MANAGER.touch_agent()
            return True
        binary=find_packaged_agent()
        if binary: argv=[str(binary)];cwd=binary.parent
        elif not getattr(sys,'frozen',False):
            argv=[sys.executable,str(SOURCE_DIR/'laptop_executor_agent.py')];cwd=SOURCE_DIR
        else:return False
        proc=subprocess.Popen(argv,cwd=cwd,creationflags=CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        _AGENT_IDENTITY=(proc.pid,psutil.Process(proc.pid).create_time())
        RESOURCE_MANAGER.register_agent(proc.pid)
        deadline=time.monotonic()+25
        while time.monotonic()<deadline:
            if agent_ready():return True
            if proc.poll() is not None:return False
            time.sleep(0.08)
        return False


# ============================================================
# EDGE
# ============================================================

def find_edge():return find_browser()


def start_edge():

    if edge_ready():

        RESOURCE_MANAGER.touch_browser()

        CONTROLLED_BROWSER.touch()
        return True


    edge = find_edge()


    if edge is None:
        return False


    proc = subprocess.Popen(

        [
            str(
                edge
            ),

            "--remote-debugging-port=9222",

            f"--user-data-dir="
            f"{EDGE_PROFILE_DIR}",

            "--no-first-run",

            "--start-maximized",
        ],

        cwd=str(
            APP_DIR
        ),

        creationflags=(
            CREATE_NO_WINDOW
        ),

        stdout=(
            subprocess.DEVNULL
        ),

        stderr=(
            subprocess.DEVNULL
        ),
    )


    RESOURCE_MANAGER.register_browser(
        proc.pid
    )

    # Registration may fail if Edge handed execution to an
    # already-running controlled root. edge_ready() below
    # reconciles the exact profile/port root in that case.
    CONTROLLED_BROWSER.register(
        proc.pid
    )
    deadline = (
        time.time()
        + 25
    )


    while (
        time.time()
        < deadline
    ):

        if edge_ready():
            return True


        time.sleep(
            0.08
        )


    return False


# ============================================================
# OPTIMIZED WAKE POLICY
# ============================================================

def wake_for_action(
    action
):

    if action in {"task_checkpoint", "task_resume", "task_forget"}:
        # These still run through the serialized broker, but need no Agent/browser.
        return {"ok": True, "component_wake": "none", "execution": "host_task_memory"}

    # ========================================================
    # BROKER-INTERNAL
    # ========================================================

    if is_internal_action(
        action
    ):

        return {

            "ok":
                True,

            "component_wake":
                "none",

            "execution":
                "broker_internal",
        }


    is_browser_action = (
        action.startswith(("browser_", "music_"))
    )


    # ========================================================
    # NON-BROWSER
    # ========================================================

    if not is_browser_action:

        if not start_agent():

            return {

                "ok":
                    False,

                "code":
                    "AGENT_WAKE_FAILED",

                "error":
                    "Could not wake "
                    "LaptopExecutorAgent."
            }


        return {

            "ok":
                True,

            "component_wake":
                "agent",
        }


    # ========================================================
    # BROWSER ACTION ALLOWED TO WAKE
    # ========================================================

    if action in BROWSER_WAKE_ACTIONS:

        if not start_agent():

            return {

                "ok":
                    False,

                "code":
                    "AGENT_WAKE_FAILED",

                "error":
                    "Could not wake "
                    "LaptopExecutorAgent."
            }


        if not start_edge():

            return {

                "ok":
                    False,

                "code":
                    "BROWSER_WAKE_FAILED",

                "error":
                    "Could not wake "
                    "Microsoft Edge/CDP."
            }


        return {

            "ok":
                True,

            "component_wake":
                "agent+browser",
        }


    # ========================================================
    # EXISTING-BROWSER-ONLY
    # ========================================================

    if not edge_ready():

        return {

            "ok":
                False,

            "code":
                "BROWSER_SLEEPING",

            "error":
                "Controlled browser is sleeping.",

            "detail":
                (
                    "This action requires an "
                    "existing browser session. "
                    "Use browser_start, "
                    "browser_open, or "
                    "browser_new_tab when opening "
                    "the browser is intended."
                )
        }


    if not start_agent():

        return {

            "ok":
                False,

            "code":
                "AGENT_WAKE_FAILED",

            "error":
                "Could not wake "
                "LaptopExecutorAgent."
        }


    RESOURCE_MANAGER.touch_browser()


    CONTROLLED_BROWSER.touch()
    return {

        "ok":
            True,

        "component_wake":
            "agent",
    }


# ============================================================
# BROKER METADATA
# ============================================================

def compact_broker_metadata(
    broker_result
):

    return {

        "ok":
            broker_result.get(
                "ok"
            ),

        "action_id":
            broker_result.get(
                "action_id"
            ),

        "task_id":
            broker_result.get(
                "task_id"
            ),

        "state":
            broker_result.get(
                "state"
            ),

        "risk_level":
            broker_result.get(
                "risk_level"
            ),

        "attempts":
            broker_result.get(
                "attempts"
            ),

        "evidence":
            broker_result.get(
                "evidence",
                {}
            ),
    }


# ============================================================
# CONNECTION
# ============================================================

async def connect_forever():

    retry_seconds = 2


    while True:

        try:

            write_host_state(
                "REGISTERING"
            )


            registration = (

                await asyncio.to_thread(
                    register_device
                )
            )


            if not registration.get(
                "ok"
            ):

                raise RuntimeError(

                    "Device registration failed: "
                    + str(
                        registration
                    )
                )


            write_host_state(
                "CONNECTING",
                registered=True
            )


            headers = {

                "Authorization":
                    f"Bearer {bridge.TOKEN}",

                "X-Device-ID":
                    DEVICE_ID,

                "X-Device-Secret":
                    DEVICE_SECRET,
            }


            async with websockets.connect(

                bridge.BRIDGE_BASE,

                additional_headers=(
                    headers
                ),

                ping_interval=20,

                ping_timeout=20,

                max_size=(
                    20
                    * 1024
                    * 1024
                )

            ) as websocket:


                write_host_state(
                    "CONNECTED",
                    registered=True
                )


                if settings()["keep_ready"]:
                    await asyncio.to_thread(start_agent)

                retry_seconds = 2


                async for message in websocket:

                    data = {}

                    resource_task_active = False


                    try:

                        data = json.loads(
                            message
                        )


                        request_id = (
                            data.get(
                                "id"
                            )
                        )


                        action = (
                            data.get(
                                "action"
                            )
                        )


                        params = (
                            data.get(
                                "params",
                                {}
                            )
                        )


                        task_id = (
                            data.get(
                                "task_id"
                            )
                            or request_id
                        )


                        explicit_intent = (
                            data.get(
                                "explicit_intent",
                                True
                            )
                        )


                        target = (
                            data.get(
                                "target"
                            )
                        )


                        if not action:

                            raise ValueError(
                                "Missing action"
                            )


                        resource_task_started()

                        resource_task_active = True


                        # ====================================
                        # MINIMUM NECESSARY WAKE
                        # ====================================

                        wake = (

                            await asyncio.to_thread(
                                wake_for_action,
                                action
                            )
                        )


                        if not wake.get(
                            "ok"
                        ):

                            result = {

                                "ok":
                                    False,

                                "code":
                                    wake.get(
                                        "code"
                                    ),

                                "error":
                                    wake.get(
                                        "error"
                                    ),

                                "detail":
                                    wake.get(
                                        "detail"
                                    ),
                            }


                            broker_metadata = {

                                "ok":
                                    False,

                                "action_id":
                                    request_id,

                                "task_id":
                                    task_id,

                                "state":
                                    "BLOCKED",

                                "risk_level":
                                    None,

                                "attempts":
                                    0,

                                "evidence": {

                                    "wake_policy":
                                        "optimized",

                                    "component_wake":
                                        "none_or_failed",
                                },
                            }


                        else:

                            # ================================
                            # BROKER EXECUTION
                            # ================================

                            broker_result = (

                                await asyncio.to_thread(

                                    execute_brokered_action,

                                    action,

                                    params,

                                    action_id=(
                                        request_id
                                    ),

                                    task_id=(
                                        task_id
                                    ),

                                    explicit_intent=(
                                        explicit_intent
                                    ),

                                    target=(
                                        target
                                    ),
                                )
                            )


                            # ================================
                            # SCREENSHOT IMAGE TRANSPORT
                            #
                            # Runs AFTER broker shaping so the
                            # base64 image is not truncated.
                            # ================================

                            broker_result = (

                                await asyncio.to_thread(

                                    attach_screenshot_payload,

                                    action,

                                    broker_result,
                                )
                            )


                            broker_metadata = (
                                compact_broker_metadata(
                                    broker_result
                                )
                            )


                            if broker_result.get(
                                "ok"
                            ):

                                result = (
                                    broker_result.get(
                                        "data"
                                    )
                                )


                            else:

                                result = {
                                    **(broker_result.get("data") or {}),

                                    "ok":
                                        False,

                                    "error":
                                        broker_result.get(
                                            "error"
                                        ),

                                    "broker_state":
                                        broker_result.get(
                                            "state"
                                        ),
                                }


                        response = {

                            "id":
                                request_id,

                            "action":
                                action,

                            "device_id":
                                DEVICE_ID,

                            "result":
                                result,

                            "broker":
                                broker_metadata,

                            "timestamp":
                                time.time()
                        }


                        await websocket.send(

                            json.dumps(
                                response
                            )
                        )


                        if resource_task_active:

                            resource_task_finished()

                            resource_task_active = False


                    except Exception as e:


                        if resource_task_active:

                            resource_task_finished()

                            resource_task_active = False


                        error_response = {

                            "id":
                                data.get(
                                    "id"
                                ),

                            "action":
                                data.get(
                                    "action"
                                ),

                            "device_id":
                                DEVICE_ID,

                            "ok":
                                False,

                            "error":
                                str(e),

                            "timestamp":
                                time.time()
                        }


                        try:

                            await websocket.send(

                                json.dumps(
                                    error_response
                                )
                            )


                        except Exception:
                            pass


        except Exception as e:


            write_host_state(

                "DISCONNECTED",

                error=str(e)
            )


            await asyncio.sleep(
                retry_seconds
            )


            retry_seconds = min(

                retry_seconds
                * 2,

                30
            )


# ============================================================
# MAIN
# ============================================================


_AGENT_IDENTITY=None
_AGENT_START_LOCK=threading.Lock()
def _keep_ready_worker():
    while True:
        if settings()['keep_ready']:RESOURCE_MANAGER.touch_agent()
        time.sleep(5)

if __name__ == "__main__":


    if not acquire_single_instance_lock():

        sys.exit(
            0
        )


    threading.Thread(target=_keep_ready_worker,name="ExecutorKeepReady",daemon=True).start()
    RESOURCE_MANAGER.start()


    CONTROLLED_BROWSER.start()

    # Always release only the verified controlled Edge instance when
    # this Host exits. atexit is already used by device_host.py and is
    # independent of the exact formatting of the __main__ finally block.
    atexit.register(
        CONTROLLED_BROWSER.stop
    )

    CONTROLLED_BROWSER.reconcile_existing()


    write_host_state(
        "STARTING"
    )


    try:

        asyncio.run(
            connect_forever()
        )


    finally:

        RESOURCE_MANAGER.stop()


        write_host_state(
            "STOPPED"
        )
