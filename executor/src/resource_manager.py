import psutil
from platform_support import settings
import ctypes
import os
import subprocess
import threading
import time


CREATE_NO_WINDOW = (
    0x08000000
    if os.name == "nt"
    else 0
)


DEFAULT_AGENT_IDLE_SECONDS = 180
DEFAULT_BROWSER_IDLE_SECONDS = 600


# ============================================================
# PROCESS HELPERS
# ============================================================

def process_exists(pid):

    if not pid:
        return False

    try:
        pid = int(pid)
    except Exception:
        return False

    if pid <= 0:
        return False


    if os.name == "nt":

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        handle = (
            ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION,
                False,
                pid,
            )
        )

        if not handle:
            return False

        ctypes.windll.kernel32.CloseHandle(
            handle
        )

        return True


    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def kill_process_tree(pid, created=None):
    if not pid:return True
    try:
        root=psutil.Process(int(pid))
        if created is None or root.create_time()!=created:return False
        exe=root.exe()
        import requests
        response=requests.post('http://127.0.0.1:8765/lifecycle/prepare-sleep',timeout=5)
        if not response.ok or not response.json().get('ok'):return False
        victims=[root]
        if os.path.basename(exe).lower() in {'laptopexecutoragent.exe','laptopexecutoragent'}:
            victims += [p for p in root.children(recursive=True) if p.exe()==exe]
        for p in reversed(victims):p.terminate()
        _,alive=psutil.wait_procs(victims,timeout=4)
        return not alive
    except psutil.NoSuchProcess:return True
    except (psutil.Error,Exception):return False


# ============================================================
# RESOURCE MANAGER
# ============================================================

class ResourceManager:

    """
    Lightweight Host-internal lifecycle manager.

    Important:
      - one worker thread only
      - no high-frequency polling
      - sleeps until a resource deadline or state change
      - only kills exact registered process trees
      - does not scan all Windows processes
      - browser auto-sleep is disabled until browser ownership
        and download/tab safety are implemented
    """

    def __init__(
        self,
        *,
        agent_idle_seconds=DEFAULT_AGENT_IDLE_SECONDS,
        browser_idle_seconds=DEFAULT_BROWSER_IDLE_SECONDS,
        browser_auto_sleep_enabled=False,
    ):

        self.agent_idle_seconds = max(
            30,
            int(agent_idle_seconds),
        )

        self.browser_idle_seconds = max(
            60,
            int(browser_idle_seconds),
        )

        self.browser_auto_sleep_enabled = bool(
            browser_auto_sleep_enabled
        )


        self._lock = threading.RLock()


        self._agent_root_pid = None
        self._agent_create_time = None
        self._browser_root_pid = None


        now = time.monotonic()

        self._agent_last_used = now
        self._browser_last_used = now


        self._task_active_count = 0


        # One lightweight deadline scheduler.
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()

        self._worker = None


    # ========================================================
    # WORKER
    # ========================================================

    def start(self):

        with self._lock:

            if (
                self._worker is not None
                and self._worker.is_alive()
            ):
                return


            self._stop_event.clear()


            self._worker = threading.Thread(
                target=self._worker_loop,
                name="LaptopExecutorResourceManager",
                daemon=True,
            )


            self._worker.start()


    def stop(self):

        self._stop_event.set()
        self._wake_event.set()


        worker = self._worker


        if (
            worker is not None
            and worker.is_alive()
            and worker is not threading.current_thread()
        ):

            worker.join(
                timeout=2.0
            )


    def _signal(self):

        self._wake_event.set()


    # ========================================================
    # TASK ACTIVITY
    # ========================================================

    def task_started(self):

        with self._lock:

            self._task_active_count += 1


        self._signal()


    def task_finished(self):

        with self._lock:

            self._task_active_count = max(
                0,
                self._task_active_count - 1,
            )


        self._signal()


    # ========================================================
    # AGENT
    # ========================================================

    def register_agent(self, pid):

        with self._lock:

            self._agent_root_pid = int(pid)
            self._agent_create_time = psutil.Process(int(pid)).create_time()

            self._agent_last_used = (
                time.monotonic()
            )


        self._signal()


    def touch_agent(self):

        with self._lock:

            self._agent_last_used = (
                time.monotonic()
            )


        self._signal()


    # ========================================================
    # BROWSER
    # ========================================================

    def register_browser(self, pid):

        with self._lock:

            self._browser_root_pid = int(pid)

            self._browser_last_used = (
                time.monotonic()
            )


        self._signal()


    def touch_browser(self):

        with self._lock:

            self._browser_last_used = (
                time.monotonic()
            )


        self._signal()


    # ========================================================
    # STATUS
    # ========================================================

    def snapshot(self):

        with self._lock:

            now = time.monotonic()


            return {
                "worker_running": (
                    self._worker is not None
                    and self._worker.is_alive()
                ),

                "task_active_count":
                    self._task_active_count,

                "agent_root_pid":
                    self._agent_root_pid,

                "agent_running":
                    process_exists(
                        self._agent_root_pid
                    ),

                "agent_idle_seconds":
                    round(
                        now
                        - self._agent_last_used,
                        1,
                    ),

                "browser_root_pid":
                    self._browser_root_pid,

                "browser_running":
                    process_exists(
                        self._browser_root_pid
                    ),

                "browser_idle_seconds":
                    round(
                        now
                        - self._browser_last_used,
                        1,
                    ),

                "browser_auto_sleep_enabled":
                    self.browser_auto_sleep_enabled,
            }


    # ========================================================
    # DEADLINE
    # ========================================================

    def _next_deadline_seconds_locked(self):

        if self._task_active_count > 0:

            # Wait indefinitely until task_finished
            # signals a state change.
            return None


        now = time.monotonic()

        waits = []


        # ----------------------------------------------------
        # AGENT DEADLINE
        # ----------------------------------------------------

        if self._agent_root_pid:

            if process_exists(
                self._agent_root_pid
            ):

                remaining = (
                    self.agent_idle_seconds
                    - (
                        now
                        - self._agent_last_used
                    )
                )


                waits.append(
                    max(
                        0.0,
                        remaining,
                    )
                )


            else:

                self._agent_root_pid = None


        # ----------------------------------------------------
        # BROWSER DEADLINE
        # ----------------------------------------------------

        if (
            self.browser_auto_sleep_enabled
            and
            self._browser_root_pid
        ):

            if process_exists(
                self._browser_root_pid
            ):

                remaining = (
                    self.browser_idle_seconds
                    - (
                        now
                        - self._browser_last_used
                    )
                )


                waits.append(
                    max(
                        0.0,
                        remaining,
                    )
                )


            else:

                self._browser_root_pid = None


        if not waits:

            # Nothing needs a timer.
            # Sleep until another resource is registered/touched.
            return None


        return min(waits)


    # ========================================================
    # CLEANUP
    # ========================================================

    def cleanup_idle(self):
        if settings()["keep_ready"]:
            self.touch_agent()
            return {"agent_slept":False,"browser_slept":False,"reason":"keep_ready"}


        with self._lock:

            if self._task_active_count > 0:

                return {
                    "agent_slept": False,
                    "browser_slept": False,
                    "reason": "task_active",
                }


            now = time.monotonic()


            agent_pid = (
                self._agent_root_pid
            )

            browser_pid = (
                self._browser_root_pid
            )


            agent_idle = (
                now
                - self._agent_last_used
            )

            browser_idle = (
                now
                - self._browser_last_used
            )


        agent_slept = False
        browser_slept = False


        # ----------------------------------------------------
        # AGENT
        # ----------------------------------------------------

        if (
            agent_pid
            and
            agent_idle >= self.agent_idle_seconds
        ):

            if kill_process_tree(
                agent_pid, self._agent_create_time
            ):

                agent_slept = True


                with self._lock:

                    if (
                        self._agent_root_pid
                        == agent_pid
                    ):

                        self._agent_root_pid = None


            else:

                # Avoid a hot retry loop if Windows temporarily
                # refuses termination.
                with self._lock:

                    self._agent_last_used = (
                        time.monotonic()
                    )


        # ----------------------------------------------------
        # CONTROLLED EDGE
        #
        # Intentionally OFF in Phase 1.
        # ----------------------------------------------------

        if (
            self.browser_auto_sleep_enabled
            and
            browser_pid
            and
            browser_idle >= self.browser_idle_seconds
        ):

            if kill_process_tree(
                browser_pid
            ):

                browser_slept = True


                with self._lock:

                    if (
                        self._browser_root_pid
                        == browser_pid
                    ):

                        self._browser_root_pid = None


            else:

                with self._lock:

                    self._browser_last_used = (
                        time.monotonic()
                    )


        return {
            "agent_slept":
                agent_slept,

            "browser_slept":
                browser_slept,

            "agent_idle_seconds":
                round(agent_idle, 1),

            "browser_idle_seconds":
                round(browser_idle, 1),
        }


    # ========================================================
    # EVENT / DEADLINE WORKER
    # ========================================================

    def _worker_loop(self):

        while not self._stop_event.is_set():

            # Clear first, then calculate from current state.
            # This avoids losing a state-change signal between
            # deadline calculation and Event.clear().
            self._wake_event.clear()


            with self._lock:

                timeout = (
                    self._next_deadline_seconds_locked()
                )


            signaled = self._wake_event.wait(
                timeout=timeout
            )


            if self._stop_event.is_set():
                break


            if signaled:
                # Resource state changed.
                # Recalculate the deadline.
                continue


            # Deadline expired.
            self.cleanup_idle()
