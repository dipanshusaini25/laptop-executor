import asyncio
import json
import os
import time

import requests

# Broker serialization also covers uncertain workers; one connection pool is reused.
_LOCAL_HTTP = requests.Session()
_LOCAL_HTTP.trust_env = False

def local_session():
    return _LOCAL_HTTP
import websockets


# ============================================================
# CONFIG
# ============================================================

LOCAL_AGENT = "http://127.0.0.1:8765"

BRIDGE_BASE = (
    "wss://example.com/"
    "ai-bridge/ws/agent"
)

from secret_store import bridge_token
TOKEN = bridge_token()

if not TOKEN:
    raise RuntimeError(
        "AI_BRIDGE_TOKEN environment variable is not set."
    )


# ============================================================
# LOCAL HTTP HELPERS
# ============================================================

def post_local(path, payload=None):
    try:
        r = local_session().post(
            LOCAL_AGENT + path,
            json=payload if payload is not None else {},
            timeout=160 if path == "/run" else 90
        )

        try:
            data = r.json()
        except Exception:
            data = {
                "raw": r.text
            }

        return {
            "ok": r.ok,
            "status_code": r.status_code,
            "data": data
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


def get_local(path, params=None):
    try:
        r = local_session().get(
            LOCAL_AGENT + path,
            params=params,
            timeout=130
        )

        try:
            data = r.json()
        except Exception:
            data = {
                "raw": r.text
            }

        return {
            "ok": r.ok,
            "status_code": r.status_code,
            "data": data
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# SAFE LOGGING
# ============================================================

REDACT_KEYS = {
    "text",
    "content",
    "password",
    "token",
    "secret",
    "authorization",
    "api_key",
    "apikey",
    "command",
    "goal",
    "summary",
    "next_step",
}


def _safe_log_value(
    key,
    value
):

    if (
        str(key).lower()
        in REDACT_KEYS
    ):

        if isinstance(
            value,
            str
        ):

            return (
                f"<redacted:"
                f"{len(value)} chars>"
            )

        return "<redacted>"


    if isinstance(
        value,
        dict
    ):

        return {
            nested_key:
                _safe_log_value(
                    nested_key,
                    nested_value
                )

            for nested_key, nested_value
            in value.items()
        }


    if isinstance(
        value,
        list
    ):

        return [
            _safe_log_value(
                key,
                item
            )
            for item in value
        ]


    return value


def safe_params_for_log(
    params
):

    if not isinstance(
        params,
        dict
    ):

        return (
            "<invalid params>"
        )


    return {
        key:
            _safe_log_value(
                key,
                value
            )

        for key, value
        in params.items()
    }


# ============================================================
# ACTION ROUTER
# ============================================================

def execute_action(
    action,
    params
):

    # ========================================================
    # TERMINAL
    # ========================================================

    if action=='session_status':return get_local('/sessions')
    if action=='close_session':return post_local('/sessions/close',{'session_id':params['session_id']})
    if action=='music_search':return post_local('/music/search',{'query':params['query']})
    if action=='music_play':return post_local('/music/play',{'url':params['url']})
    if action in {'browser_open','browser_new_tab'}:
        path='/browser/open' if action=='browser_open' else '/browser/new-tab'
        return post_local(path,{k:params[k] for k in ('url','purpose','tab_id','force_new') if k in params})
    if action=='browser_switch_tab':return post_local('/browser/switch-tab',{k:params[k] for k in ('index','tab_id') if k in params})
    if action=='write_file':return post_local('/write-file',{k:params[k] for k in ('path','content','expected_sha256') if k in params})
    if action == "run_command":
        keys = ("command", "shell", "cwd", "timeout_seconds", "max_output_chars", "ssh_host", "session_id", "reuse_session")
        return post_local("/run", {key: params[key] for key in keys if key in params})

    if action == "read_file":
        keys = ("path", "offset", "max_chars", "encoding")
        return post_local("/read-file", {key: params[key] for key in keys if key in params})

    if action == "write_file":
        return post_local(
            "/write-file",
            {
                "path":
                    params["path"],

                "content":
                    params["content"]
            }
        )


    if action == "list_files":
        return post_local(
            "/list-files",
            {
                "path":
                    params["path"]
            }
        )


    # ========================================================
    # FILE ENGINE
    # ========================================================

    if action == "file_info":
        return post_local(
            "/files/info",
            {
                "path":
                    params["path"]
            }
        )


    if action == "search_files":
        return post_local(
            "/files/search",
            {
                "root":
                    params["root"],

                "query":
                    params["query"],

                "kind":
                    params.get(
                        "kind",
                        "any"
                    ),

                "extensions":
                    params.get(
                        "extensions",
                        []
                    ),

                "max_depth":
                    params.get(
                        "max_depth",
                        4
                    ),

                "max_results":
                    params.get(
                        "max_results",
                        100
                    ),

                "include_hidden":
                    params.get(
                        "include_hidden",
                        False
                    ),

                "include_heavy":
                    params.get(
                        "include_heavy",
                        False
                    ),
            }
        )


    if action == "create_directory":
        return post_local(
            "/files/mkdir",
            {
                "path":
                    params["path"]
            }
        )


    if action == "copy_path":
        return post_local(
            "/files/copy",
            {
                "source":
                    params["source"],

                "destination":
                    params[
                        "destination"
                    ]
            }
        )


    if action == "move_path":
        return post_local(
            "/files/move",
            {
                "source":
                    params["source"],

                "destination":
                    params[
                        "destination"
                    ]
            }
        )


    if action == "rename_path":
        return post_local(
            "/files/rename",
            {
                "path":
                    params["path"],

                "new_name":
                    params[
                        "new_name"
                    ]
            }
        )


    if action == "trash_path":
        return post_local(
            "/files/trash",
            {
                "path":
                    params["path"]
            }
        )


    if action == "list_trash":
        return post_local(
            "/files/trash/list",
            {
                "limit":
                    params.get(
                        "limit",
                        30
                    ),

                "include_restored":
                    params.get(
                        "include_restored",
                        False
                    ),
            }
        )


    if action == "restore_trash":
        payload = {
            "trash_id":
                params[
                    "trash_id"
                ]
        }

        if params.get(
            "destination"
        ):

            payload[
                "destination"
            ] = params[
                "destination"
            ]


        return post_local(
            "/files/trash/restore",
            payload
        )


    if action == "recent_downloads":
        return post_local(
            "/files/downloads/recent",
            {
                "limit":
                    params.get(
                        "limit",
                        30
                    )
            }
        )


    # ========================================================
    # CLIPBOARD
    # ========================================================

    if action == "clipboard_read":
        return get_local(
            "/clipboard/read"
        )


    if action == "clipboard_write":
        return post_local(
            "/clipboard/write",
            {
                "text":
                    params["text"]
            }
        )


    if action == "clipboard_clear":
        return post_local(
            "/clipboard/clear"
        )


    # ========================================================
    # APPS / URL
    # ========================================================

    if action == "open_url":
        return post_local(
            "/open-url",
            {
                "url":
                    params["url"]
            }
        )


    if action == "open_app":
        return post_local(
            "/open-app",
            {
                "path":
                    params["path"]
            }
        )


    # ========================================================
    # MOUSE
    # ========================================================

    if action == "click":
        return post_local(
            "/click",
            {
                "x":
                    params["x"],

                "y":
                    params["y"],

                "button":
                    params.get(
                        "button",
                        "left"
                    )
            }
        )


    if action == "mouse_move":
        return post_local(
            "/mouse-move",
            {
                "x":
                    params["x"],

                "y":
                    params["y"],

                "duration":
                    params.get(
                        "duration",
                        0.2
                    )
            }
        )


    if action == "mouse_position":
        return get_local(
            "/mouse-position"
        )


    # ========================================================
    # KEYBOARD
    # ========================================================

    if action == "type_text":
        return post_local(
            "/type",
            {
                "text":
                    params["text"],

                "interval":
                    params.get(
                        "interval",
                        0.03
                    )
            }
        )


    if action == "hotkey":
        return post_local(
            "/hotkey",
            {
                "keys":
                    params["keys"]
            }
        )


    # ========================================================
    # WINDOW / DESKTOP ENGINE
    # ========================================================

    if action == "desktop_info":
        return get_local(
            "/desktop/info"
        )


    if action == "window_list":
        return post_local(
            "/desktop/windows/list",
            {
                "query":
                    params.get(
                        "query"
                    ),

                "max_results":
                    params.get(
                        "max_results",
                        100
                    ),
            }
        )


    if action == "window_active":
        return get_local(
            "/desktop/windows/active"
        )


    if action == "window_focus":
        return post_local(
            "/desktop/windows/focus",
            {
                "hwnd":
                    params.get(
                        "hwnd"
                    ),

                "title":
                    params.get(
                        "title"
                    ),

                "exact_title":
                    params.get(
                        "exact_title",
                        False
                    ),
            }
        )


    if action == "window_minimize":
        return post_local(
            "/desktop/windows/minimize",
            {
                "hwnd":
                    params.get(
                        "hwnd"
                    ),

                "title":
                    params.get(
                        "title"
                    ),

                "exact_title":
                    params.get(
                        "exact_title",
                        False
                    ),
            }
        )


    if action == "window_maximize":
        return post_local(
            "/desktop/windows/maximize",
            {
                "hwnd":
                    params.get(
                        "hwnd"
                    ),

                "title":
                    params.get(
                        "title"
                    ),

                "exact_title":
                    params.get(
                        "exact_title",
                        False
                    ),
            }
        )


    if action == "window_restore":
        return post_local(
            "/desktop/windows/restore",
            {
                "hwnd":
                    params.get(
                        "hwnd"
                    ),

                "title":
                    params.get(
                        "title"
                    ),

                "exact_title":
                    params.get(
                        "exact_title",
                        False
                    ),
            }
        )


    if action == "window_move_resize":
        return post_local(
            "/desktop/windows/move-resize",
            {
                "hwnd":
                    params.get(
                        "hwnd"
                    ),

                "title":
                    params.get(
                        "title"
                    ),

                "exact_title":
                    params.get(
                        "exact_title",
                        False
                    ),

                "x":
                    params["x"],

                "y":
                    params["y"],

                "width":
                    params["width"],

                "height":
                    params["height"],
            }
        )


    if action == "window_close":
        return post_local(
            "/desktop/windows/close",
            {
                "hwnd":
                    params.get(
                        "hwnd"
                    ),

                "title":
                    params.get(
                        "title"
                    ),

                "exact_title":
                    params.get(
                        "exact_title",
                        False
                    ),
            }
        )


    if action == "mouse_double_click":
        return post_local(
            "/desktop/mouse/double-click",
            {
                "x":
                    params["x"],

                "y":
                    params["y"],

                "button":
                    params.get(
                        "button",
                        "left"
                    ),

                "interval":
                    params.get(
                        "interval",
                        0.12
                    ),
            }
        )


    if action == "mouse_scroll":
        return post_local(
            "/desktop/mouse/scroll",
            {
                "clicks":
                    params["clicks"],

                "x":
                    params.get(
                        "x"
                    ),

                "y":
                    params.get(
                        "y"
                    ),
            }
        )


    if action == "key_press":
        return post_local(
            "/desktop/keyboard/press",
            {
                "key":
                    params["key"],

                "presses":
                    params.get(
                        "presses",
                        1
                    ),

                "interval":
                    params.get(
                        "interval",
                        0.05
                    ),
            }
        )


    # ========================================================
    # DESKTOP
    # ========================================================

    if action == "take_screenshot":
        return get_local(
            "/screenshot"
        )


    if action == "get_processes":
        return get_local(
            "/processes"
        )


    # ========================================================
    # BROWSER — START / STATUS
    # ========================================================

    if action == "browser_start":
        return post_local(
            "/browser/start"
        )


    if action == "browser_current":
        return get_local(
            "/browser/current"
        )


    # ========================================================
    # BROWSER — NAVIGATION
    # ========================================================

    if action == "browser_open":
        return post_local(
            "/browser/open",
            {
                "url":
                    params["url"]
            }
        )


    if action == "browser_back":
        return post_local(
            "/browser/back"
        )


    if action == "browser_forward":
        return post_local(
            "/browser/forward"
        )


    if action == "browser_reload":
        return post_local(
            "/browser/reload"
        )


    # ========================================================
    # BROWSER — READ PAGE
    # ========================================================

    if action == "browser_text":
        return get_local(
            "/browser/text",
            {k: params[k] for k in ("selector", "max_chars", "offset") if k in params}
        )


    if action == "browser_elements":
        return get_local(
            "/browser/elements",
            {k: params[k] for k in ("limit", "offset", "viewport_only") if k in params}
        )


    # ========================================================
    # BROWSER — CLICK
    # ========================================================

    if action == "browser_click_text":
        return post_local(
            "/browser/click-text",
            {
                "text":
                    params["text"]
            }
        )


    if action == "browser_click_selector":
        return post_local(
            "/browser/click-selector",
            {
                "selector":
                    params["selector"]
            }
        )


    # ========================================================
    # BROWSER — INPUT
    # ========================================================

    if action == "browser_fill":
        return post_local(
            "/browser/fill",
            {
                "selector":
                    params["selector"],

                "text":
                    params["text"]
            }
        )


    if action == "browser_type":
        return post_local(
            "/browser/type",
            {
                "text":
                    params["text"]
            }
        )


    if action == "browser_press":
        return post_local(
            "/browser/press",
            {
                "text":
                    params["text"]
            }
        )


    # ========================================================
    # BROWSER — SCROLL
    # ========================================================

    if action == "browser_scroll":
        return post_local(
            "/browser/scroll",
            {
                "amount":
                    params.get(
                        "amount",
                        700
                    )
            }
        )


    # ========================================================
    # BROWSER — TABS
    # ========================================================

    if action == "browser_new_tab":

        url = params.get(
            "url"
        )


        if url:

            return post_local(
                "/browser/new-tab",
                {
                    "url":
                        url
                }
            )


        return post_local(
            "/browser/new-tab"
        )


    if action == "browser_tabs":
        return get_local(
            "/browser/tabs"
        )


    if action == "browser_switch_tab":
        return post_local(
            "/browser/switch-tab",
            {
                "index":
                    params["index"]
            }
        )


    if action == "browser_close_tab":
        return post_local(
            "/browser/close-tab"
        )


    # ========================================================
    # BROWSER — SCREENSHOT
    # ========================================================

    if action == "browser_screenshot":
        return get_local(
            "/browser/screenshot"
        )


    # ========================================================
    # BROWSER — DISCONNECT
    # ========================================================


    # ========================================================
    # ADVANCED BROWSER
    # ========================================================

    if action == "browser_metadata":
        return get_local(
            "/browser/metadata"
        )


    if action == "browser_find":
        return post_local(
            "/browser/find",
            {
                "query":
                    params["query"],

                "max_results":
                    params.get(
                        "max_results",
                        20
                    ),
            }
        )


    if action == "browser_click_smart":
        return post_local(
            "/browser/click-smart",
            {
                "query":
                    params["query"],

                "max_results":
                    params.get(
                        "max_results",
                        20
                    ),
            }
        )


    if action == "browser_wait":
        return post_local(
            "/browser/wait",
            {
                "selector":
                    params.get(
                        "selector"
                    ),

                "text":
                    params.get(
                        "text"
                    ),

                "url":
                    params.get(
                        "url"
                    ),

                "load_state":
                    params.get(
                        "load_state"
                    ),

                "state":
                    params.get(
                        "state",
                        "visible"
                    ),

                "timeout_ms":
                    params.get(
                        "timeout_ms",
                        10000
                    ),
            }
        )


    if action == "browser_element_state":
        return post_local(
            "/browser/element-state",
            {
                "selector":
                    params["selector"],

                "timeout_ms":
                    params.get(
                        "timeout_ms",
                        10000
                    ),
            }
        )


    if action == "browser_hover":
        return post_local(
            "/browser/hover",
            {
                "selector":
                    params["selector"],

                "timeout_ms":
                    params.get(
                        "timeout_ms",
                        10000
                    ),
            }
        )


    if action == "browser_check":
        return post_local(
            "/browser/check",
            {
                "selector":
                    params["selector"],

                "checked":
                    params.get(
                        "checked",
                        True
                    ),

                "timeout_ms":
                    params.get(
                        "timeout_ms",
                        10000
                    ),
            }
        )


    if action == "browser_select":
        return post_local(
            "/browser/select",
            {
                "selector":
                    params["selector"],

                "value":
                    params.get(
                        "value"
                    ),

                "label":
                    params.get(
                        "label"
                    ),

                "index":
                    params.get(
                        "index"
                    ),

                "timeout_ms":
                    params.get(
                        "timeout_ms",
                        10000
                    ),
            }
        )


    if action == "browser_evaluate_safe":
        return post_local(
            "/browser/evaluate-safe",
            {
                "operation":
                    params["operation"],

                "selector":
                    params.get(
                        "selector"
                    ),

                "attribute":
                    params.get(
                        "attribute"
                    ),
            }
        )


    if action == "browser_switch_tab_match":
        return post_local(
            "/browser/switch-tab-match",
            {
                "query":
                    params["query"]
            }
        )


    if action == "browser_download_click":
        return post_local(
            "/browser/download-click",
            {
                "selector":
                    params["selector"],

                "timeout_ms":
                    params.get(
                        "timeout_ms",
                        30000
                    ),
            }
        )


    if action == "browser_dialog_click":
        return post_local(
            "/browser/dialog-click",
            {
                "selector":
                    params["selector"],

                "accept":
                    params.get(
                        "accept",
                        True
                    ),

                "prompt_text":
                    params.get(
                        "prompt_text"
                    ),

                "timeout_ms":
                    params.get(
                        "timeout_ms",
                        15000
                    ),
            }
        )


    if action == "browser_close":
        return post_local(
            "/browser/close"
        )


    # ========================================================
    # SYSTEM / DOCUMENT / MEDIA ENGINE
    # ========================================================

    if action == "system_info":
        return get_local(
            "/system-media/system/info"
        )


    if action == "disk_info":
        return get_local(
            "/system-media/system/disks"
        )


    if action == "battery_info":
        return get_local(
            "/system-media/system/battery"
        )


    if action == "process_list":
        return post_local(
            "/system-media/processes/list",
            {
                "query":
                    params.get(
                        "query"
                    ),

                "max_results":
                    params.get(
                        "max_results",
                        100
                    ),
            }
        )


    if action == "process_info":
        return post_local(
            "/system-media/processes/info",
            {
                "pid":
                    params["pid"]
            }
        )


    if action == "process_launch":
        return post_local(
            "/system-media/processes/launch",
            {
                "executable":
                    params["executable"],

                "args":
                    params.get(
                        "args",
                        []
                    ),

                "cwd":
                    params.get(
                        "cwd"
                    ),
            }
        )


    if action == "process_terminate":
        return post_local(
            "/system-media/processes/terminate",
            {
                "pid":
                    params["pid"],

                "expected_name":
                    params.get(
                        "expected_name"
                    ),

                "force":
                    params.get(
                        "force",
                        False
                    ),
            }
        )


    if action == "document_info":
        return post_local(
            "/system-media/documents/info",
            {
                "path":
                    params["path"]
            }
        )


    if action == "pdf_extract":
        return post_local(
            "/system-media/documents/pdf/extract",
            {
                "path":
                    params["path"],

                "start_page":
                    params.get(
                        "start_page",
                        1
                    ),

                "max_pages":
                    params.get(
                        "max_pages",
                        10
                    ),

                "max_chars":
                    params.get(
                        "max_chars",
                        30000
                    ),
            }
        )


    if action == "docx_extract":
        return post_local(
            "/system-media/documents/docx/extract",
            {
                "path":
                    params["path"],

                "max_chars":
                    params.get(
                        "max_chars",
                        30000
                    ),
            }
        )


    if action == "xlsx_preview":
        return post_local(
            "/system-media/documents/xlsx/preview",
            {
                "path":
                    params["path"],

                "sheet":
                    params.get(
                        "sheet"
                    ),

                "max_rows":
                    params.get(
                        "max_rows",
                        50
                    ),

                "max_cols":
                    params.get(
                        "max_cols",
                        20
                    ),
            }
        )


    if action == "image_info":
        return post_local(
            "/system-media/images/info",
            {
                "path":
                    params["path"]
            }
        )


    if action == "image_transform":
        return post_local(
            "/system-media/images/transform",
            {
                "source":
                    params["source"],

                "destination":
                    params[
                        "destination"
                    ],

                "width":
                    params.get(
                        "width"
                    ),

                "height":
                    params.get(
                        "height"
                    ),

                "keep_aspect":
                    params.get(
                        "keep_aspect",
                        True
                    ),

                "format":
                    params.get(
                        "format"
                    ),

                "quality":
                    params.get(
                        "quality",
                        90
                    ),
            }
        )


    # ========================================================
    # UNKNOWN ACTION
    # ========================================================

    return {
        "ok": False,
        "error":
            f"Unknown action: {action}"
    }


# ============================================================
# WEBSOCKET BRIDGE
# ============================================================

async def connect_forever():

    url = (
        f"{BRIDGE_BASE}"
        f"?token={TOKEN}"
    )


    while True:

        try:

            print("")

            print(
                "Connecting to AI Bridge..."
            )


            async with websockets.connect(
                url,
                ping_interval=20,
                ping_timeout=20,
                max_size=20 * 1024 * 1024
            ) as websocket:

                print(
                    "CONNECTED TO AI BRIDGE"
                )

                print(
                    "Waiting for commands..."
                )


                async for message in websocket:

                    data = {}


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


                        print("")

                        print(
                            "================================"
                        )


                        print(
                            "ACTION:",
                            action
                        )


                        print(
                            "PARAMS:",
                            safe_params_for_log(
                                params
                            )
                        )


                        print(
                            "================================"
                        )


                        result = (
                            await asyncio.to_thread(
                                execute_action,
                                action,
                                params
                            )
                        )


                        response = {

                            "id":
                                request_id,

                            "action":
                                action,

                            "result":
                                result,

                            "timestamp":
                                time.time()
                        }


                        await websocket.send(
                            json.dumps(
                                response
                            )
                        )


                        print(
                            "RESULT SENT"
                        )


                    except Exception as e:

                        error_response = {

                            "id":
                                data.get(
                                    "id"
                                ),

                            "action":
                                data.get(
                                    "action"
                                ),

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


                        print(
                            "ACTION ERROR:",
                            e
                        )


        except Exception as e:

            print("")


            print(
                "Bridge disconnected:",
                e
            )


            print(
                "Retrying in 5 seconds..."
            )


            await asyncio.sleep(
                5
            )


# ============================================================
# START
# ============================================================

if __name__ == "__main__":

    asyncio.run(
        connect_forever()
    )
