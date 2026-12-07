from __future__ import annotations

import ctypes
import time

from ctypes import wintypes
from typing import Optional

import pyautogui

# Optimize desktop input dispatch (eliminate 100ms artificial delay per action)
pyautogui.PAUSE = 0.01

from fastapi import APIRouter
from pydantic import BaseModel, Field


router = APIRouter(
    prefix="/desktop",
    tags=["desktop"],
)


user32 = ctypes.WinDLL(
    "user32",
    use_last_error=True,
)

kernel32 = ctypes.WinDLL(
    "kernel32",
    use_last_error=True,
)


SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9

WM_CLOSE = 0x0010


# ============================================================
# WIN32 SIGNATURES
# ============================================================

WNDENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HWND,
    wintypes.LPARAM,
)


user32.EnumWindows.argtypes = [
    WNDENUMPROC,
    wintypes.LPARAM,
]
user32.EnumWindows.restype = wintypes.BOOL

user32.IsWindow.argtypes = [
    wintypes.HWND,
]
user32.IsWindow.restype = wintypes.BOOL

user32.IsWindowVisible.argtypes = [
    wintypes.HWND,
]
user32.IsWindowVisible.restype = wintypes.BOOL

user32.GetWindowTextLengthW.argtypes = [
    wintypes.HWND,
]
user32.GetWindowTextLengthW.restype = ctypes.c_int

user32.GetWindowTextW.argtypes = [
    wintypes.HWND,
    wintypes.LPWSTR,
    ctypes.c_int,
]
user32.GetWindowTextW.restype = ctypes.c_int

user32.GetClassNameW.argtypes = [
    wintypes.HWND,
    wintypes.LPWSTR,
    ctypes.c_int,
]
user32.GetClassNameW.restype = ctypes.c_int

user32.GetWindowRect.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(
        wintypes.RECT
    ),
]
user32.GetWindowRect.restype = wintypes.BOOL

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND

user32.SetForegroundWindow.argtypes = [
    wintypes.HWND,
]
user32.SetForegroundWindow.restype = wintypes.BOOL

user32.BringWindowToTop.argtypes = [
    wintypes.HWND,
]
user32.BringWindowToTop.restype = wintypes.BOOL

user32.ShowWindow.argtypes = [
    wintypes.HWND,
    ctypes.c_int,
]
user32.ShowWindow.restype = wintypes.BOOL

user32.IsIconic.argtypes = [
    wintypes.HWND,
]
user32.IsIconic.restype = wintypes.BOOL

user32.IsZoomed.argtypes = [
    wintypes.HWND,
]
user32.IsZoomed.restype = wintypes.BOOL

user32.MoveWindow.argtypes = [
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.BOOL,
]
user32.MoveWindow.restype = wintypes.BOOL

user32.PostMessageW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.PostMessageW.restype = wintypes.BOOL

user32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(
        wintypes.DWORD
    ),
]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD

user32.AttachThreadInput.argtypes = [
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.BOOL,
]
user32.AttachThreadInput.restype = wintypes.BOOL

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


# ============================================================
# REQUESTS
# ============================================================

class WindowListRequest(BaseModel):

    query: Optional[str] = None

    max_results: int = Field(
        default=100,
        ge=1,
        le=200,
    )


class WindowTargetRequest(BaseModel):

    hwnd: Optional[int] = None

    title: Optional[str] = None

    exact_title: bool = False


class WindowMoveResizeRequest(
    WindowTargetRequest
):

    x: int
    y: int

    width: int = Field(
        ge=100,
        le=10000,
    )

    height: int = Field(
        ge=80,
        le=10000,
    )


class DoubleClickRequest(BaseModel):

    x: int
    y: int

    button: str = "left"

    interval: float = Field(
        default=0.12,
        ge=0,
        le=1,
    )


class MouseScrollRequest(BaseModel):

    clicks: int = Field(
        ge=-100,
        le=100,
    )

    x: Optional[int] = None
    y: Optional[int] = None


class KeyPressRequest(BaseModel):

    key: str = Field(
        min_length=1,
        max_length=50,
    )

    presses: int = Field(
        default=1,
        ge=1,
        le=20,
    )

    interval: float = Field(
        default=0.05,
        ge=0,
        le=1,
    )


# ============================================================
# HELPERS
# ============================================================

class WindowLookupError(
    RuntimeError
):

    def __init__(
        self,
        message,
        code="WINDOW_NOT_FOUND",
        matches=None,
    ):

        super().__init__(
            message
        )

        self.code = code

        self.matches = (
            matches
            or []
        )


def _title(
    hwnd
):

    length = (
        user32
        .GetWindowTextLengthW(
            hwnd
        )
    )

    if length <= 0:
        return ""


    buffer = ctypes.create_unicode_buffer(
        length + 1
    )

    user32.GetWindowTextW(
        hwnd,
        buffer,
        length + 1,
    )

    return buffer.value


def _class_name(
    hwnd
):

    buffer = ctypes.create_unicode_buffer(
        512
    )

    user32.GetClassNameW(
        hwnd,
        buffer,
        len(buffer),
    )

    return buffer.value


def _window_info(
    hwnd
):

    hwnd = int(
        hwnd
    )


    if not user32.IsWindow(
        hwnd
    ):

        raise WindowLookupError(
            "Window no longer exists."
        )


    rect = wintypes.RECT()

    if not user32.GetWindowRect(
        hwnd,
        ctypes.byref(
            rect
        ),
    ):

        raise RuntimeError(
            "Could not read window rectangle."
        )


    pid = wintypes.DWORD()

    user32.GetWindowThreadProcessId(
        hwnd,
        ctypes.byref(
            pid
        ),
    )


    active_hwnd = int(
        user32.GetForegroundWindow()
        or 0
    )


    return {
        "hwnd":
            hwnd,

        "title":
            _title(
                hwnd
            ),

        "class_name":
            _class_name(
                hwnd
            ),

        "pid":
            int(
                pid.value
            ),

        "visible":
            bool(
                user32.IsWindowVisible(
                    hwnd
                )
            ),

        "active":
            hwnd
            ==
            active_hwnd,

        "minimized":
            bool(
                user32.IsIconic(
                    hwnd
                )
            ),

        "maximized":
            bool(
                user32.IsZoomed(
                    hwnd
                )
            ),

        "rect": {
            "x":
                rect.left,

            "y":
                rect.top,

            "width":
                rect.right
                -
                rect.left,

            "height":
                rect.bottom
                -
                rect.top,

            "right":
                rect.right,

            "bottom":
                rect.bottom,
        },
    }


def _enumerate_windows(
    query=None,
    max_results=100,
):

    query_lower = (
        query.strip().lower()
        if query
        else None
    )

    items = []


    @WNDENUMPROC
    def callback(
        hwnd,
        lparam,
    ):

        try:

            if not user32.IsWindowVisible(
                hwnd
            ):

                return True


            title = _title(
                hwnd
            ).strip()


            if not title:

                return True


            if (
                query_lower
                and
                query_lower
                not in title.lower()
            ):

                return True


            items.append(
                _window_info(
                    hwnd
                )
            )


        except Exception:
            pass


        return True


    user32.EnumWindows(
        callback,
        0,
    )


    items.sort(

        key=lambda item: (
            0
            if item.get(
                "active"
            )
            else 1,

            item.get(
                "title",
                ""
            ).lower(),
        )
    )


    return items[
        :max_results
    ]


def _resolve_window(
    req
):

    if req.hwnd is not None:

        if not user32.IsWindow(
            int(
                req.hwnd
            )
        ):

            raise WindowLookupError(
                f"Window HWND {req.hwnd} "
                "does not exist."
            )


        return int(
            req.hwnd
        )


    title = (
        req.title
        or ""
    ).strip()


    if not title:

        raise WindowLookupError(
            "Provide hwnd or title.",
            code="WINDOW_TARGET_REQUIRED",
        )


    candidates = (
        _enumerate_windows(
            title,
            50,
        )
    )


    title_lower = (
        title.lower()
    )


    if req.exact_title:

        candidates = [
            item
            for item in candidates
            if item.get(
                "title",
                ""
            ).lower()
            ==
            title_lower
        ]


    if not candidates:

        raise WindowLookupError(
            f"No visible window matching "
            f"'{title}' was found."
        )


    exact_matches = [
        item
        for item in candidates
        if item.get(
            "title",
            ""
        ).lower()
        ==
        title_lower
    ]


    if len(
        exact_matches
    ) == 1:

        return int(
            exact_matches[
                0
            ][
                "hwnd"
            ]
        )


    if len(
        candidates
    ) == 1:

        return int(
            candidates[
                0
            ][
                "hwnd"
            ]
        )


    raise WindowLookupError(

        (
            f"Multiple windows match '{title}'. "
            "Use window_list and then target "
            "the exact hwnd."
        ),

        code="AMBIGUOUS_WINDOW",

        matches=candidates[
            :10
        ],
    )


def _lookup_error(
    exc
):

    return {
        "ok": False,

        "code":
            exc.code,

        "error":
            str(
                exc
            ),

        "matches":
            exc.matches,
    }


def _focus_window(
    hwnd
):

    hwnd = int(
        hwnd
    )


    if user32.IsIconic(
        hwnd
    ):

        user32.ShowWindow(
            hwnd,
            SW_RESTORE,
        )


    user32.BringWindowToTop(
        hwnd
    )

    user32.SetForegroundWindow(
        hwnd
    )


    time.sleep(
        0.08
    )


    if (
        int(
            user32.GetForegroundWindow()
            or 0
        )
        ==
        hwnd
    ):

        return True


    # Windows may reject foreground activation from
    # another thread. Temporarily attach input queues
    # and retry, then always detach.
    current_tid = (
        kernel32
        .GetCurrentThreadId()
    )

    foreground = (
        user32
        .GetForegroundWindow()
    )

    foreground_tid = (
        user32
        .GetWindowThreadProcessId(
            foreground,
            None,
        )
        if foreground
        else 0
    )

    target_tid = (
        user32
        .GetWindowThreadProcessId(
            hwnd,
            None,
        )
    )


    attached_foreground = False
    attached_target = False


    try:

        if (
            foreground_tid
            and
            foreground_tid
            != current_tid
        ):

            attached_foreground = bool(
                user32.AttachThreadInput(
                    current_tid,
                    foreground_tid,
                    True,
                )
            )


        if (
            target_tid
            and
            target_tid
            != current_tid
        ):

            attached_target = bool(
                user32.AttachThreadInput(
                    current_tid,
                    target_tid,
                    True,
                )
            )


        user32.ShowWindow(
            hwnd,
            SW_RESTORE,
        )

        user32.BringWindowToTop(
            hwnd
        )

        user32.SetForegroundWindow(
            hwnd
        )


    finally:

        if attached_target:

            user32.AttachThreadInput(
                current_tid,
                target_tid,
                False,
            )


        if attached_foreground:

            user32.AttachThreadInput(
                current_tid,
                foreground_tid,
                False,
            )


    time.sleep(
        0.12
    )


    return (
        int(
            user32.GetForegroundWindow()
            or 0
        )
        ==
        hwnd
    )


# ============================================================
# READ-ONLY DESKTOP
# ============================================================

@router.get("/info")
def desktop_info():

    size = pyautogui.size()

    position = pyautogui.position()

    active = int(
        user32.GetForegroundWindow()
        or 0
    )


    active_info = None


    if active:

        try:

            active_info = (
                _window_info(
                    active
                )
            )

        except Exception:
            pass


    return {
        "ok": True,

        "screen": {
            "width":
                size.width,

            "height":
                size.height,
        },

        "mouse": {
            "x":
                position.x,

            "y":
                position.y,
        },

        "active_window":
            active_info,
    }


@router.post("/windows/list")
def window_list(
    req: WindowListRequest
):

    items = _enumerate_windows(
        req.query,
        req.max_results,
    )


    return {
        "ok": True,

        "windows":
            items,

        "count":
            len(
                items
            ),

        "query":
            req.query,
    }


@router.get("/windows/active")
def window_active():

    hwnd = int(
        user32.GetForegroundWindow()
        or 0
    )


    if not hwnd:

        return {
            "ok": True,
            "window": None,
        }


    try:

        info = _window_info(
            hwnd
        )


    except Exception:

        info = None


    return {
        "ok": True,
        "window": info,
    }


# ============================================================
# WINDOW CONTROL
# ============================================================

@router.post("/windows/focus")
def window_focus(
    req: WindowTargetRequest
):

    try:

        hwnd = _resolve_window(
            req
        )


        confirmed = (
            _focus_window(
                hwnd
            )
        )


        return {
            "ok":
                confirmed,

            "focus_confirmed":
                confirmed,

            "window":
                _window_info(
                    hwnd
                ),

            "error":
                (
                    None
                    if confirmed
                    else
                    "Windows did not grant foreground focus."
                ),
        }


    except WindowLookupError as exc:

        return _lookup_error(
            exc
        )


    except Exception as exc:

        return {
            "ok": False,
            "error": str(exc),
        }


@router.post("/windows/minimize")
def window_minimize(
    req: WindowTargetRequest
):

    try:

        hwnd = _resolve_window(
            req
        )

        user32.ShowWindow(
            hwnd,
            SW_MINIMIZE,
        )

        time.sleep(
            0.08
        )


        return {
            "ok": True,
            "window":
                _window_info(
                    hwnd
                ),
        }


    except WindowLookupError as exc:
        return _lookup_error(exc)

    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
        }


@router.post("/windows/maximize")
def window_maximize(
    req: WindowTargetRequest
):

    try:

        hwnd = _resolve_window(
            req
        )

        user32.ShowWindow(
            hwnd,
            SW_MAXIMIZE,
        )

        time.sleep(
            0.08
        )


        return {
            "ok": True,
            "window":
                _window_info(
                    hwnd
                ),
        }


    except WindowLookupError as exc:
        return _lookup_error(exc)

    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
        }


@router.post("/windows/restore")
def window_restore(
    req: WindowTargetRequest
):

    try:

        hwnd = _resolve_window(
            req
        )

        user32.ShowWindow(
            hwnd,
            SW_RESTORE,
        )

        time.sleep(
            0.08
        )


        return {
            "ok": True,
            "window":
                _window_info(
                    hwnd
                ),
        }


    except WindowLookupError as exc:
        return _lookup_error(exc)

    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
        }


@router.post("/windows/move-resize")
def window_move_resize(
    req: WindowMoveResizeRequest
):

    try:

        hwnd = _resolve_window(
            req
        )


        result = user32.MoveWindow(
            hwnd,
            req.x,
            req.y,
            req.width,
            req.height,
            True,
        )


        if not result:

            return {
                "ok": False,
                "error":
                    "Windows MoveWindow failed.",
            }


        time.sleep(
            0.08
        )


        return {
            "ok": True,
            "window":
                _window_info(
                    hwnd
                ),
        }


    except WindowLookupError as exc:
        return _lookup_error(exc)

    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
        }


@router.post("/windows/close")
def window_close(
    req: WindowTargetRequest
):

    try:

        hwnd = _resolve_window(
            req
        )


        before = _window_info(
            hwnd
        )


        sent = bool(
            user32.PostMessageW(
                hwnd,
                WM_CLOSE,
                0,
                0,
            )
        )


        time.sleep(
            0.25
        )


        still_exists = bool(
            user32.IsWindow(
                hwnd
            )
        )


        return {
            "ok":
                sent,

            "close_requested":
                sent,

            "closed":
                not still_exists,

            "prompt_or_delay_possible":
                still_exists,

            "window_before":
                before,
        }


    except WindowLookupError as exc:
        return _lookup_error(exc)

    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
        }


# ============================================================
# EXTRA INPUT CONTROL
# ============================================================

@router.post("/mouse/double-click")
def mouse_double_click(
    req: DoubleClickRequest
):

    try:

        if req.button not in {
            "left",
            "right",
            "middle",
        }:

            return {
                "ok": False,
                "error":
                    "button must be left, right, or middle.",
            }


        pyautogui.doubleClick(
            x=req.x,
            y=req.y,
            interval=req.interval,
            button=req.button,
        )


        return {
            "ok": True,
            "x": req.x,
            "y": req.y,
            "button": req.button,
        }


    except Exception as exc:

        return {
            "ok": False,
            "error": str(exc),
        }


@router.post("/mouse/scroll")
def mouse_scroll(
    req: MouseScrollRequest
):

    try:

        kwargs = {}


        if req.x is not None:
            kwargs["x"] = req.x

        if req.y is not None:
            kwargs["y"] = req.y


        pyautogui.scroll(
            req.clicks,
            **kwargs,
        )


        return {
            "ok": True,
            "clicks": req.clicks,
            "x": req.x,
            "y": req.y,
        }


    except Exception as exc:

        return {
            "ok": False,
            "error": str(exc),
        }


@router.post("/keyboard/press")
def key_press(
    req: KeyPressRequest
):

    try:

        pyautogui.press(
            req.key,
            presses=req.presses,
            interval=req.interval,
        )


        return {
            "ok": True,
            "key": req.key,
            "presses": req.presses,
        }


    except Exception as exc:

        return {
            "ok": False,
            "error": str(exc),
        }
