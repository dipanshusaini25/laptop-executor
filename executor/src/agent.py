from platform_support import IS_WINDOWS, IS_MAC, open_native, clipboard_read_native, clipboard_write_native, runtime_dir, platform_name
from terminal_sessions import POOL
from browser_sessions import TABS, music_search as find_music, music_play as play_music
import psutil,hashlib,tempfile,shutil,json
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from pathlib import Path
from typing import Optional, Literal
import asyncio
import base64
from command_engine import run_terminal, read_text_page, VERSION

import ctypes
from ctypes import wintypes
import subprocess
import webbrowser
import os
import time
import pyautogui

from playwright.async_api import async_playwright

from file_engine import (
    router as file_engine_router,
)


from desktop_engine import (
    router as desktop_engine_router,
)


from system_media_engine import (
    router as system_media_engine_router,
)


app = FastAPI(title="Local AI Executor")

app.include_router(
    system_media_engine_router
)

app.include_router(
    desktop_engine_router
)

app.include_router(
    file_engine_router
)


# ============================================================
# BASIC REQUEST MODELS
# ============================================================

class CommandRequest(BaseModel):
    command: str = Field(min_length=1)
    shell: Literal["cmd", "powershell", "ssh", "bash", "auto"] = "auto"
    cwd: Optional[str] = None
    timeout_seconds: int = Field(default=60, ge=1, le=120)
    max_output_chars: int = Field(default=6000, ge=256, le=10000)
    ssh_host: str = "market-ai-vps"
    session_id: str = "default"
    reuse_session: bool = True


class PathRequest(BaseModel):
    path: str


class ReadPathRequest(PathRequest):
    offset: int = Field(default=0, ge=0)
    max_chars: int = Field(default=8000, ge=256, le=10000)
    encoding: str = "utf-8"


class WriteRequest(BaseModel):
    path: str
    content: str
    expected_sha256: Optional[str] = None


class URLRequest(BaseModel):
    url: str


class AppRequest(BaseModel):
    path: str


class ClipboardWriteRequest(BaseModel):
    text: str


# ============================================================
# HEALTH
# ============================================================

@app.get("/")
def home():
    return {"ok": True, "agent": "local-ai-executor", "status": "running", "version": VERSION}


# ============================================================
# TERMINAL
# ============================================================

@app.post('/run')
def run_command(req: CommandRequest):
    params=req.model_dump()
    shell=params['shell']
    if shell=='auto': shell='powershell' if IS_WINDOWS else 'bash'
    params['shell']=shell
    reuse=params.pop('reuse_session')
    if reuse and shell in {'powershell','ssh','bash'}:
        return POOL.execute(**params)
    params.pop('session_id')
    return run_terminal(**params)


# ============================================================
# FILESYSTEM
# ============================================================

@app.post("/read-file")
def read_file(req: ReadPathRequest):
    try:
        return read_text_page(**req.model_dump())
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="File not found")
    except (ValueError, LookupError, IsADirectoryError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post('/write-file')
def write_file(req: WriteRequest):
    path=Path(req.path).expanduser()
    temp=None
    try:
        if path.is_symlink(): return {'ok':False,'error':'Resolve the symlink and write its explicit target path'}
        previous=hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        if req.expected_sha256 and previous!=req.expected_sha256:
            return {'ok':False,'error':'FILE_CHANGED: read the latest version before editing','sha256':previous}
        path.parent.mkdir(parents=True,exist_ok=True)
        fd,temp=tempfile.mkstemp(prefix='.'+path.name+'.',suffix='.tmp',dir=path.parent)
        payload=req.content.encode('utf-8')
        with os.fdopen(fd,'wb') as stream:
            stream.write(payload);stream.flush();os.fsync(stream.fileno())
        if path.exists(): shutil.copymode(path,temp)
        os.replace(temp,path);temp=None
        return {'ok':True,'path':str(path),'bytes':len(payload),'previous_sha256':previous,'sha256':hashlib.sha256(payload).hexdigest()}
    except Exception as exc:return {'ok':False,'error':str(exc)}
    finally:
        if temp:Path(temp).unlink(missing_ok=True)


@app.post("/list-files")
def list_files(req: PathRequest):
    try:
        path = Path(req.path)

        if not path.exists():
            raise HTTPException(
                status_code=404,
                detail="Path not found"
            )

        if not path.is_dir():
            raise HTTPException(
                status_code=400,
                detail="Path is not a directory"
            )

        items = []

        for item in path.iterdir():
            items.append({
                "name": item.name,
                "path": str(item),
                "type": (
                    "directory"
                    if item.is_dir()
                    else "file"
                )
            })

        return {
            "ok": True,
            "path": str(path),
            "items": items[:1000]
        }

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


# ============================================================
# WINDOWS CLIPBOARD
# ============================================================

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

MAX_CLIPBOARD_READ_CHARS = 50000
MAX_CLIPBOARD_WRITE_CHARS = 500000


if IS_WINDOWS:
    user32 = ctypes.WinDLL(
        "user32",
        use_last_error=True
    )

    kernel32 = ctypes.WinDLL(
        "kernel32",
        use_last_error=True
    )


    user32.OpenClipboard.argtypes = [
        wintypes.HWND
    ]
    user32.OpenClipboard.restype = (
        wintypes.BOOL
    )

    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = (
        wintypes.BOOL
    )

    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = (
        wintypes.BOOL
    )

    user32.IsClipboardFormatAvailable.argtypes = [
        wintypes.UINT
    ]
    user32.IsClipboardFormatAvailable.restype = (
        wintypes.BOOL
    )

    user32.GetClipboardData.argtypes = [
        wintypes.UINT
    ]
    user32.GetClipboardData.restype = (
        wintypes.HANDLE
    )

    user32.SetClipboardData.argtypes = [
        wintypes.UINT,
        wintypes.HANDLE
    ]
    user32.SetClipboardData.restype = (
        wintypes.HANDLE
    )


    kernel32.GlobalAlloc.argtypes = [
        wintypes.UINT,
        ctypes.c_size_t
    ]
    kernel32.GlobalAlloc.restype = (
        wintypes.HGLOBAL
    )

    kernel32.GlobalLock.argtypes = [
        wintypes.HGLOBAL
    ]
    kernel32.GlobalLock.restype = (
        wintypes.LPVOID
    )

    kernel32.GlobalUnlock.argtypes = [
        wintypes.HGLOBAL
    ]
    kernel32.GlobalUnlock.restype = (
        wintypes.BOOL
    )

    kernel32.GlobalFree.argtypes = [
        wintypes.HGLOBAL
    ]
    kernel32.GlobalFree.restype = (
        wintypes.HGLOBAL
    )



def _windows_error(
    prefix: str
) -> RuntimeError:

    error_code = (
        ctypes.get_last_error()
    )

    if error_code:

        message = (
            ctypes.FormatError(
                error_code
            ).strip()
        )

        return RuntimeError(
            f"{prefix}: "
            f"{message} "
            f"(Windows error "
            f"{error_code})"
        )

    return RuntimeError(
        prefix
    )


def _open_clipboard(
    attempts: int = 10,
    delay_seconds: float = 0.05
):

    for _ in range(
        attempts
    ):

        if user32.OpenClipboard(
            None
        ):

            return

        time.sleep(
            delay_seconds
        )


    raise _windows_error(
        "Could not open Windows clipboard"
    )


@app.get("/clipboard/read")
def clipboard_read():

    if not IS_WINDOWS:
        try:
            text=clipboard_read_native();return {'ok':True,'has_text':bool(text),'text':text[:MAX_CLIPBOARD_READ_CHARS],'length':len(text),'truncated':len(text)>MAX_CLIPBOARD_READ_CHARS}
        except Exception as exc:return {'ok':False,'error':str(exc)}
    opened = False
    memory_locked = False
    memory_handle = None

    try:

        _open_clipboard()

        opened = True


        if not (
            user32
            .IsClipboardFormatAvailable(
                CF_UNICODETEXT
            )
        ):

            return {
                "ok": True,
                "has_text": False,
                "text": "",
                "length": 0,
                "truncated": False
            }


        memory_handle = (
            user32.GetClipboardData(
                CF_UNICODETEXT
            )
        )


        if not memory_handle:

            raise _windows_error(
                "Could not read clipboard data"
            )


        pointer = kernel32.GlobalLock(
            memory_handle
        )


        if not pointer:

            raise _windows_error(
                "Could not lock clipboard memory"
            )


        memory_locked = True


        text = ctypes.wstring_at(
            pointer
        )


        full_length = len(
            text
        )

        truncated = (
            full_length
            > MAX_CLIPBOARD_READ_CHARS
        )


        if truncated:

            returned_text = text[
                :MAX_CLIPBOARD_READ_CHARS
            ]

        else:

            returned_text = text


        return {
            "ok": True,
            "has_text": True,
            "text": returned_text,
            "length": full_length,
            "truncated": truncated
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e)
        }


    finally:

        if (
            memory_locked
            and
            memory_handle
        ):

            try:
                kernel32.GlobalUnlock(
                    memory_handle
                )
            except Exception:
                pass


        if opened:

            try:
                user32.CloseClipboard()
            except Exception:
                pass


@app.post("/clipboard/write")
def clipboard_write(
    req: ClipboardWriteRequest
):

    if not IS_WINDOWS:
        try:
            clipboard_write_native(req.text);return {'ok':True,'written':True,'length':len(req.text)}
        except Exception as exc:return {'ok':False,'error':str(exc)}
    if (
        len(req.text)
        > MAX_CLIPBOARD_WRITE_CHARS
    ):

        return {
            "ok": False,
            "error": (
                "Clipboard text exceeds "
                f"{MAX_CLIPBOARD_WRITE_CHARS} "
                "characters."
            )
        }


    opened = False
    memory_handle = None
    ownership_transferred = False


    try:

        encoded = (
            req.text + "\0"
        ).encode(
            "utf-16-le"
        )


        memory_handle = (
            kernel32.GlobalAlloc(
                GMEM_MOVEABLE,
                len(encoded)
            )
        )


        if not memory_handle:

            raise _windows_error(
                "Could not allocate clipboard memory"
            )


        pointer = kernel32.GlobalLock(
            memory_handle
        )


        if not pointer:

            raise _windows_error(
                "Could not lock clipboard memory"
            )


        try:

            ctypes.memmove(
                pointer,
                encoded,
                len(encoded)
            )

        finally:

            kernel32.GlobalUnlock(
                memory_handle
            )


        _open_clipboard()

        opened = True


        if not user32.EmptyClipboard():

            raise _windows_error(
                "Could not clear clipboard "
                "before writing"
            )


        result = user32.SetClipboardData(
            CF_UNICODETEXT,
            memory_handle
        )


        if not result:

            raise _windows_error(
                "Could not set clipboard data"
            )


        # Windows owns this memory now.
        ownership_transferred = True


        return {
            "ok": True,
            "written": True,
            "length": len(
                req.text
            )
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e)
        }


    finally:

        if opened:

            try:
                user32.CloseClipboard()
            except Exception:
                pass


        if (
            memory_handle
            and
            not ownership_transferred
        ):

            try:
                kernel32.GlobalFree(
                    memory_handle
                )
            except Exception:
                pass


@app.post("/clipboard/clear")
def clipboard_clear():

    if not IS_WINDOWS:
        try:
            clipboard_write_native('');return {'ok':True,'cleared':True}
        except Exception as exc:return {'ok':False,'error':str(exc)}
    opened = False

    try:

        _open_clipboard()

        opened = True


        if not user32.EmptyClipboard():

            raise _windows_error(
                "Could not clear Windows clipboard"
            )


        return {
            "ok": True,
            "cleared": True
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e)
        }


    finally:

        if opened:

            try:
                user32.CloseClipboard()
            except Exception:
                pass


# ============================================================
# OPEN APPS / URL
# ============================================================

@app.post("/open-url")
def open_url(req: URLRequest):
    try:
        webbrowser.open(req.url)

        return {
            "ok": True,
            "opened": req.url
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


@app.post("/open-app")
def open_app(req: AppRequest):
    try:
        open_native(req.path)

        return {
            "ok": True,
            "opened": req.path
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


# ============================================================
# PROCESSES
# ============================================================

@app.get('/processes')
def processes():
    items=[]
    for p in psutil.process_iter(['pid','name']):
        if len(items)>=200:break
        items.append({'pid':p.info['pid'],'name':p.info['name']})
    return {'ok':True,'processes':items,'limit':200}


# ============================================================
# SCREENSHOT
# ============================================================

@app.get("/screenshot")
def screenshot():
    try:
        folder = Path("screenshots")
        folder.mkdir(exist_ok=True)

        path = folder / "latest.png"

        image = pyautogui.screenshot()
        image.save(path)

        return {
            "ok": True,
            "path": str(path.resolve())
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


# ============================================================
# MOUSE + KEYBOARD
# ============================================================

class MoveRequest(BaseModel):
    x: int
    y: int
    duration: float = 0.2


class ClickRequest(BaseModel):
    x: int
    y: int
    button: str = "left"


class TypeRequest(BaseModel):
    text: str
    interval: float = 0.03


class HotkeyRequest(BaseModel):
    keys: list[str]


@app.post("/mouse-move")
def mouse_move(req: MoveRequest):
    pyautogui.moveTo(
        req.x,
        req.y,
        duration=req.duration
    )

    return {
        "ok": True,
        "x": req.x,
        "y": req.y
    }


@app.post("/click")
def click(req: ClickRequest):
    pyautogui.click(
        x=req.x,
        y=req.y,
        button=req.button
    )

    return {
        "ok": True,
        "clicked": {
            "x": req.x,
            "y": req.y,
            "button": req.button
        }
    }


@app.post("/type")
def type_text(req: TypeRequest):
    pyautogui.write(
        req.text,
        interval=req.interval
    )

    return {
        "ok": True,
        "typed": len(req.text)
    }


@app.post("/hotkey")
def hotkey(req: HotkeyRequest):
    pyautogui.hotkey(*req.keys)

    return {
        "ok": True,
        "keys": req.keys
    }


@app.get("/mouse-position")
def mouse_position():
    position = pyautogui.position()

    return {
        "ok": True,
        "x": position.x,
        "y": position.y
    }


# ============================================================
# MICROSOFT EDGE / PLAYWRIGHT CDP
# ============================================================

EDGE_PROFILE_DIR = r"C:\ai-executor\edge-profile-cdp"
EDGE_CDP_URL = "http://127.0.0.1:9222"

browser_playwright = None
browser_instance = None
browser_context = None
browser_page = None


# ============================================================
# BROWSER REQUEST MODELS
# ============================================================

class BrowserURLRequest(BaseModel):
    url: str
    purpose: Optional[str] = None
    tab_id: Optional[str] = None
    force_new: bool = False


class BrowserTextRequest(BaseModel):
    text: str


class BrowserFillRequest(BaseModel):
    selector: str
    text: str


class BrowserClickRequest(BaseModel):
    text: str


class BrowserSelectorRequest(BaseModel):
    selector: str


class BrowserScrollRequest(BaseModel):
    amount: int = 700


class BrowserTabRequest(BaseModel):
    index: Optional[int] = None
    tab_id: Optional[str] = None


# ============================================================
# CONNECT TO EXISTING EDGE
# ============================================================

async def connect_to_edge():
    global browser_playwright
    global browser_instance
    global browser_context
    global browser_page

    try:
        if browser_playwright is None:
            browser_playwright = await async_playwright().start()

        browser_instance = (
            await browser_playwright.chromium.connect_over_cdp(
                EDGE_CDP_URL
            )
        )

        contexts = browser_instance.contexts

        if not contexts:
            raise RuntimeError(
                "No Edge browser context found."
            )

        browser_context = contexts[0]

        pages = browser_context.pages

        real_pages = [
            page
            for page in pages
            if not page.is_closed()
            and page.url != "about:blank"
        ]

        if real_pages:
            browser_page = real_pages[-1]

        elif pages:
            browser_page = pages[-1]

        else:
            browser_page = await browser_context.new_page()

        await browser_page.bring_to_front()

        return browser_page

    except Exception as e:
        browser_instance = None
        browser_context = None
        browser_page = None

        raise RuntimeError(
            "Could not connect to Microsoft Edge on port 9222. "
            "Start Edge with --remote-debugging-port=9222. "
            f"Original error: {e}"
        )


async def ensure_browser():
    global browser_instance
    global browser_context
    global browser_page

    if browser_context is None:
        return await connect_to_edge()

    try:
        pages = browser_context.pages

        if (
            browser_page is not None
            and not browser_page.is_closed()
        ):
            return browser_page

        real_pages = [
            page
            for page in pages
            if not page.is_closed()
            and page.url != "about:blank"
        ]

        if real_pages:
            browser_page = real_pages[-1]
            await browser_page.bring_to_front()
            return browser_page

        available_pages = [
            page
            for page in pages
            if not page.is_closed()
        ]

        if available_pages:
            browser_page = available_pages[-1]
            await browser_page.bring_to_front()
            return browser_page

        browser_page = await browser_context.new_page()

        return browser_page

    except Exception:
        browser_instance = None
        browser_context = None
        browser_page = None

        return await connect_to_edge()


# ============================================================
# BROWSER START
# ============================================================

@app.post("/browser/start")
async def browser_start():
    try:
        page = await ensure_browser()

        return {
            "ok": True,
            "browser": "Microsoft Edge",
            "mode": "CDP",
            "url": page.url,
            "title": await page.title(),
            "profile": EDGE_PROFILE_DIR
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# OPEN WEBSITE
# ============================================================

@app.post('/browser/open')
async def browser_open(req: BrowserURLRequest):
    global browser_page
    try:
        await ensure_browser()
        url=req.url.strip()
        if not url.startswith(('http://','https://')):url='https://'+url
        page,info=await TABS.select(browser_context,url,purpose=req.purpose,tab_id=req.tab_id,force_new=req.force_new)
        browser_page=page
        if page.url!=url:await page.goto(url,wait_until='domcontentloaded',timeout=25000)
        await page.bring_to_front()
        return {'ok':True,**info,'url':page.url,'title':await page.title()}
    except Exception as exc:return {'ok':False,'error':str(exc)}


# ============================================================
# CURRENT PAGE
# ============================================================

@app.get("/browser/current")
async def browser_current():
    try:
        page = await ensure_browser()

        return {
            "ok": True,
            "url": page.url,
            "title": await page.title()
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# READ PAGE TEXT
# ============================================================

@app.get("/browser/text")
async def browser_text(selector: str = "body", max_chars: int = 8000, offset: int = 0):
    try:
        page = await ensure_browser()
        limit = max(256, min(10000, max_chars))
        offset = max(0, offset)
        text = await page.locator(selector).first.inner_text(timeout=8000)
        return {"ok": True, "url": page.url, "title": await page.title(),
                "text": text[offset:offset + limit], "offset": offset,
                "next_offset": min(len(text), offset + limit), "total_chars": len(text),
                "has_more": offset + limit < len(text)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ============================================================
# READ PAGE ELEMENTS
# ============================================================

@app.get("/browser/elements")
async def browser_elements(limit: int = 40, offset: int = 0, viewport_only: bool = True):
    try:
        page = await ensure_browser()
        script = r"""({limit, offset, viewportOnly}) => {
            const all = document.querySelectorAll('a[href],button,input:not([type="hidden"]),textarea,select,[role="button"],[role="link"],[contenteditable="true"]');
            const visible = [];
            for (const el of all) {
                const rect = el.getBoundingClientRect(), style = getComputedStyle(el);
                if (!rect.width || !rect.height || style.visibility !== 'visible' || style.display === 'none' || style.opacity === '0') continue;
                if (el.closest('[hidden],[inert],[aria-hidden="true"]')) continue;
                if (viewportOnly && (rect.bottom <= 0 || rect.right <= 0 || rect.top >= innerHeight || rect.left >= innerWidth)) continue;
                // Read UI labels, never form values (including password inputs).
                const text = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').trim().replace(/\s+/g, ' ').slice(0, 160);
                const item = {index: visible.length, tag: el.tagName};
                if (text) item.text = text;
                for (const [field, attr] of [['ariaLabel','aria-label'],['role','role'],['type','type'],['id','id'],['name','name'],['placeholder','placeholder']]) {
                    const value = el.getAttribute(attr);
                    if (value) item[field] = value.slice(0, 160);
                }
                if (el.href) {
                    if (el.href.length <= 300) item.href = el.href;
                    else item.href_omitted = true; // Do not invent a shortened navigable URL.
                }
                if (el.id) item.selector = '#' + CSS.escape(el.id);
                if (el.disabled) item.disabled = true;
                visible.push(item);
            }
            const selected = [];
            let chars = 0;
            for (const item of visible.slice(offset, offset + limit)) {
                const size = JSON.stringify(item).length;
                if (chars + size > 10000) break;
                chars += size;
                selected.push(item);
            }
            return {elements: selected, total_visible: visible.length,
                    next_offset: offset + selected.length,
                    has_more: offset + selected.length < visible.length};
        }"""
        result = await page.evaluate(script, {"limit": max(1, min(80, limit)), "offset": max(0, offset), "viewportOnly": viewport_only})
        return {"ok": True, "url": page.url, "title": await page.title(),
                "viewport_only": viewport_only, **result}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ============================================================
# CLICK BY TEXT
# ============================================================

@app.post("/browser/click-text")
async def browser_click_text(
    req: BrowserClickRequest
):
    try:
        page = await ensure_browser()

        try:
            locator = page.get_by_text(
                req.text,
                exact=True
            ).first

            await locator.click(
                timeout=10000
            )

        except Exception:
            locator = page.get_by_text(
                req.text,
                exact=False
            ).first

            await locator.click(
                timeout=10000
            )

        await page.wait_for_timeout(
            500
        )

        return {
            "ok": True,
            "clicked": req.text,
            "url": page.url
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# CLICK SELECTOR
# ============================================================

@app.post("/browser/click-selector")
async def browser_click_selector(
    req: BrowserSelectorRequest
):
    try:
        page = await ensure_browser()

        await page.locator(
            req.selector
        ).first.click(
            timeout=10000
        )

        await page.wait_for_timeout(
            500
        )

        return {
            "ok": True,
            "selector": req.selector,
            "url": page.url
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# FILL INPUT
# ============================================================

@app.post("/browser/fill")
async def browser_fill(
    req: BrowserFillRequest
):
    try:
        page = await ensure_browser()

        locator = page.locator(
            req.selector
        ).first

        await locator.fill(
            req.text,
            timeout=10000
        )

        return {
            "ok": True,
            "selector": req.selector,
            "text_length": len(
                req.text
            )
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# TYPE INTO CURRENT FOCUS
# ============================================================

@app.post("/browser/type")
async def browser_type(
    req: BrowserTextRequest
):
    try:
        page = await ensure_browser()

        await page.keyboard.type(
            req.text,
            delay=25
        )

        return {
            "ok": True,
            "typed": len(
                req.text
            )
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# PRESS KEY
# ============================================================

@app.post("/browser/press")
async def browser_press(
    req: BrowserTextRequest
):
    try:
        page = await ensure_browser()

        await page.keyboard.press(
            req.text
        )

        return {
            "ok": True,
            "key": req.text
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# SCROLL
# ============================================================

@app.post("/browser/scroll")
async def browser_scroll(
    req: BrowserScrollRequest
):
    try:
        page = await ensure_browser()

        await page.mouse.wheel(
            0,
            req.amount
        )

        await page.wait_for_timeout(
            300
        )

        return {
            "ok": True,
            "amount": req.amount,
            "url": page.url
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# BACK
# ============================================================

@app.post("/browser/back")
async def browser_back():
    try:
        page = await ensure_browser()

        result = await page.go_back(
            wait_until="domcontentloaded",
            timeout=30000
        )

        return {
            "ok": True,
            "url": page.url,
            "navigated": result is not None
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# FORWARD
# ============================================================

@app.post("/browser/forward")
async def browser_forward():
    try:
        page = await ensure_browser()

        result = await page.go_forward(
            wait_until="domcontentloaded",
            timeout=30000
        )

        return {
            "ok": True,
            "url": page.url,
            "navigated": result is not None
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# RELOAD
# ============================================================

@app.post("/browser/reload")
async def browser_reload():
    try:
        page = await ensure_browser()

        await page.reload(
            wait_until="domcontentloaded",
            timeout=30000
        )

        return {
            "ok": True,
            "url": page.url,
            "title": await page.title()
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# NEW TAB
# ============================================================

@app.post('/browser/new-tab')
async def browser_new_tab(req: Optional[BrowserURLRequest]=None):
    global browser_page
    if req and req.url:return await browser_open(req)
    try:
        await ensure_browser()
        browser_page=await browser_context.new_page()
        await browser_page.bring_to_front()
        return {'ok':True,'tab_id':await TABS.tab_id(browser_page),'url':browser_page.url,'reused':False}
    except Exception as exc:return {'ok':False,'error':str(exc)}


# ============================================================
# LIST TABS
# ============================================================

@app.get('/browser/tabs')
async def browser_tabs():
    try:
        await ensure_browser()
        items=await TABS.tabs(browser_context,browser_page)
        return {'ok':True,'tabs':items,'count':len(items)}
    except Exception as exc:return {'ok':False,'error':str(exc)}


# ============================================================
# SWITCH TAB
# ============================================================

@app.post('/browser/switch-tab')
async def browser_switch_tab(req: BrowserTabRequest):
    global browser_page
    try:
        await ensure_browser()
        if req.tab_id:browser_page=await TABS.switch(browser_context,req.tab_id)
        elif req.index is not None and 0<=req.index<len(browser_context.pages):
            browser_page=browser_context.pages[req.index];await browser_page.bring_to_front()
        else:return {'ok':False,'error':'Supply a current tab_id or valid index'}
        return {'ok':True,'tab_id':await TABS.tab_id(browser_page),'url':browser_page.url,'title':await browser_page.title()}
    except Exception as exc:return {'ok':False,'error':str(exc)}


# ============================================================
# CLOSE CURRENT TAB
# ============================================================

@app.post("/browser/close-tab")
async def browser_close_tab():
    global browser_page

    try:
        page = await ensure_browser()

        await page.close()

        pages = [
            p
            for p in browser_context.pages
            if not p.is_closed()
        ]

        if pages:
            real_pages = [
                p
                for p in pages
                if p.url != "about:blank"
            ]

            if real_pages:
                browser_page = real_pages[-1]
            else:
                browser_page = pages[-1]

            await browser_page.bring_to_front()

        else:
            browser_page = (
                await browser_context.new_page()
            )

        return {
            "ok": True,
            "tabs": len(
                browser_context.pages
            ),
            "url": browser_page.url
        }

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


# ============================================================
# BROWSER SCREENSHOT
# ============================================================

@app.get("/browser/screenshot")
async def browser_screenshot():
    session = None
    try:
        page = await ensure_browser()
        session = await asyncio.wait_for(page.context.new_cdp_session(page), timeout=3)
        # Capture the currently rendered viewport without waiting for fonts/network idle.
        shot = await asyncio.wait_for(session.send("Page.captureScreenshot", {
            "format": "jpeg", "quality": 75, "captureBeyondViewport": False}), timeout=8)
        folder = Path("screenshots")
        folder.mkdir(exist_ok=True)
        path = folder / "browser_latest.jpg"
        path.write_bytes(base64.b64decode(shot["data"], validate=True))
        return {"ok": True, "path": str(path.resolve()), "url": page.url,
                "title": await asyncio.wait_for(page.title(), timeout=2)}
    except Exception as exc:
        return {"ok": False, "error": str(exc) or "Browser screenshot timed out"}
    finally:
        if session is not None:
            try:
                await asyncio.wait_for(session.detach(), timeout=1)
            except Exception:
                pass



# ============================================================
# ADVANCED BROWSER ENGINE
# ============================================================

import asyncio as _browser_adv_asyncio
import os as _browser_adv_os
import time as _browser_adv_time


class BrowserFindRequest(BaseModel):
    query: str
    max_results: int = 20


class BrowserWaitAdvancedRequest(BaseModel):
    selector: Optional[str] = None
    text: Optional[str] = None
    url: Optional[str] = None
    load_state: Optional[str] = None
    state: str = "visible"
    timeout_ms: int = 10000


class BrowserSelectorAdvancedRequest(BaseModel):
    selector: str
    timeout_ms: int = 10000


class BrowserCheckRequest(BaseModel):
    selector: str
    checked: bool = True
    timeout_ms: int = 10000


class BrowserSelectRequest(BaseModel):
    selector: str
    value: Optional[str] = None
    label: Optional[str] = None
    index: Optional[int] = None
    timeout_ms: int = 10000


class BrowserSafeEvaluateRequest(BaseModel):
    operation: str
    selector: Optional[str] = None
    attribute: Optional[str] = None


class BrowserTabMatchRequest(BaseModel):
    query: str


class BrowserDownloadRequest(BaseModel):
    selector: str
    timeout_ms: int = 30000


class BrowserDialogRequest(BaseModel):
    selector: str
    accept: bool = True
    prompt_text: Optional[str] = None
    timeout_ms: int = 15000


def _browser_adv_timeout(
    value,
    default=10000,
    maximum=30000,
):
    try:
        value = int(value)
    except Exception:
        value = default

    return max(
        100,
        min(
            value,
            maximum,
        )
    )


async def _browser_rank_candidates(
    page,
    query,
    max_results=20,
):
    query = (
        str(query)
        .strip()
    )

    if not query:
        return []


    max_results = max(
        1,
        min(
            int(max_results),
            40,
        )
    )


    script = r"""
    ({query, limit}) => {

        const q = query.trim().toLowerCase();

        const selectors = [
            'button',
            'a',
            'input',
            'textarea',
            'select',
            '[role="button"]',
            '[role="link"]',
            '[role="checkbox"]',
            '[role="radio"]',
            '[contenteditable="true"]'
        ];


        function visible(el) {

            const r = el.getBoundingClientRect();

            const style = getComputedStyle(el);

            return (
                r.width > 0 &&
                r.height > 0 &&
                style.visibility !== 'hidden' &&
                style.display !== 'none'
            );
        }


        function cssPath(el) {

            if (el.id) {
                return '#' + CSS.escape(el.id);
            }

            const parts = [];

            let node = el;

            while (
                node &&
                node.nodeType === 1 &&
                node !== document.documentElement
            ) {

                let part =
                    node.tagName.toLowerCase();

                const parent =
                    node.parentElement;

                if (parent) {

                    const siblings =
                        Array.from(
                            parent.children
                        )
                        .filter(
                            x =>
                                x.tagName
                                ===
                                node.tagName
                        );

                    if (siblings.length > 1) {

                        part +=
                            ':nth-of-type('
                            +
                            (
                                siblings.indexOf(
                                    node
                                )
                                + 1
                            )
                            +
                            ')';
                    }
                }

                parts.unshift(part);

                node = parent;

                if (parts.length >= 8) {
                    break;
                }
            }

            return parts.join(' > ');
        }


        function value(el) {

            return (
                el.innerText ||
                el.value ||
                el.getAttribute('aria-label') ||
                el.getAttribute('placeholder') ||
                el.getAttribute('title') ||
                ''
            )
            .trim();
        }


        function score(el) {

            const text =
                value(el)
                .toLowerCase();

            const aria =
                (
                    el.getAttribute(
                        'aria-label'
                    )
                    ||
                    ''
                )
                .trim()
                .toLowerCase();

            const placeholder =
                (
                    el.getAttribute(
                        'placeholder'
                    )
                    ||
                    ''
                )
                .trim()
                .toLowerCase();

            const title =
                (
                    el.getAttribute(
                        'title'
                    )
                    ||
                    ''
                )
                .trim()
                .toLowerCase();


            let s = 0;

            for (const v of [
                text,
                aria,
                placeholder,
                title
            ]) {

                if (!v) continue;

                if (v === q) {
                    s = Math.max(s, 100);
                }
                else if (v.startsWith(q)) {
                    s = Math.max(s, 80);
                }
                else if (v.includes(q)) {
                    s = Math.max(s, 60);
                }
                else {

                    const words =
                        q.split(/\s+/)
                        .filter(Boolean);

                    const matched =
                        words.filter(
                            w => v.includes(w)
                        ).length;

                    if (
                        words.length
                        &&
                        matched
                    ) {

                        s = Math.max(
                            s,
                            20
                            +
                            Math.round(
                                (
                                    matched
                                    /
                                    words.length
                                )
                                * 30
                            )
                        );
                    }
                }
            }

            return s;
        }


        return Array.from(
            document.querySelectorAll(
                selectors.join(',')
            )
        )
        .filter(visible)
        .map(
            el => {

                const rect =
                    el.getBoundingClientRect();

                return {
                    score:
                        score(el),

                    selector:
                        cssPath(el),

                    tag:
                        el.tagName,

                    text:
                        value(el)
                        .slice(0, 300),

                    role:
                        el.getAttribute(
                            'role'
                        ),

                    type:
                        el.getAttribute(
                            'type'
                        ),

                    ariaLabel:
                        el.getAttribute(
                            'aria-label'
                        ),

                    placeholder:
                        el.getAttribute(
                            'placeholder'
                        ),

                    href:
                        el.href || null,

                    rect: {
                        x:
                            Math.round(
                                rect.x
                            ),

                        y:
                            Math.round(
                                rect.y
                            ),

                        width:
                            Math.round(
                                rect.width
                            ),

                        height:
                            Math.round(
                                rect.height
                            )
                    }
                };
            }
        )
        .filter(
            item =>
                item.score > 0
        )
        .sort(
            (a, b) =>
                b.score
                -
                a.score
        )
        .slice(
            0,
            limit
        );
    }
    """


    return await page.evaluate(
        script,
        {
            "query":
                query,

            "limit":
                max_results,
        }
    )


# ============================================================
# PAGE METADATA
# ============================================================

@app.get("/browser/metadata")
async def browser_metadata():

    try:

        page = await ensure_browser()


        meta = await page.evaluate(
            """
            () => ({
                readyState:
                    document.readyState,

                contentType:
                    document.contentType,

                forms:
                    document.forms.length,

                links:
                    document.links.length,

                buttons:
                    document.querySelectorAll(
                        'button,[role="button"]'
                    ).length,

                inputs:
                    document.querySelectorAll(
                        'input,textarea,select'
                    ).length,

                scroll: {
                    x:
                        window.scrollX,

                    y:
                        window.scrollY,

                    width:
                        document.documentElement
                        .scrollWidth,

                    height:
                        document.documentElement
                        .scrollHeight
                },

                viewport: {
                    width:
                        window.innerWidth,

                    height:
                        window.innerHeight
                }
            })
            """
        )


        return {
            "ok": True,
            "url": page.url,
            "title":
                await page.title(),
            "metadata":
                meta,
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# SMART FIND
# ============================================================

@app.post("/browser/find")
async def browser_find(
    req: BrowserFindRequest
):

    try:

        page = await ensure_browser()

        items = await _browser_rank_candidates(
            page,
            req.query,
            req.max_results,
        )


        return {
            "ok": True,
            "url": page.url,
            "title":
                await page.title(),
            "query":
                req.query,
            "candidates":
                items,
            "count":
                len(items),
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# SMART CLICK
# ============================================================

@app.post("/browser/click-smart")
async def browser_click_smart(
    req: BrowserFindRequest
):

    try:

        page = await ensure_browser()

        items = await _browser_rank_candidates(
            page,
            req.query,
            min(
                max(
                    req.max_results,
                    2
                ),
                20
            ),
        )


        if not items:

            return {
                "ok": False,
                "code":
                    "TARGET_NOT_FOUND",
                "error":
                    "No matching visible browser element.",
            }


        top = items[0]


        if (
            len(items) > 1
            and
            items[1]["score"]
            ==
            top["score"]
            and
            top["score"] >= 60
        ):

            return {
                "ok": False,
                "code":
                    "AMBIGUOUS_TARGET",
                "error":
                    "Multiple browser elements have the same best match.",
                "candidates":
                    items[:5],
            }


        if top["score"] < 35:

            return {
                "ok": False,
                "code":
                    "LOW_CONFIDENCE_TARGET",
                "error":
                    "Best browser element match was too weak.",
                "candidates":
                    items[:5],
            }


        await page.locator(
            top["selector"]
        ).first.click(
            timeout=10000
        )


        await page.wait_for_timeout(
            350
        )


        return {
            "ok": True,
            "clicked":
                top,
            "url":
                page.url,
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# WAIT
# ============================================================

@app.post("/browser/wait")
async def browser_wait_advanced(
    req: BrowserWaitAdvancedRequest
):

    try:

        page = await ensure_browser()

        timeout = _browser_adv_timeout(
            req.timeout_ms
        )


        supplied = [
            bool(req.selector),
            bool(req.text),
            bool(req.url),
            bool(req.load_state),
        ]


        if sum(supplied) != 1:

            return {
                "ok": False,
                "error":
                    "Provide exactly one of selector, text, url, or load_state.",
            }


        if req.selector:

            allowed_states = {
                "attached",
                "detached",
                "visible",
                "hidden",
            }

            state = (
                req.state
                if req.state
                in allowed_states
                else "visible"
            )


            await page.locator(
                req.selector
            ).first.wait_for(
                state=state,
                timeout=timeout,
            )


        elif req.text:

            await page.get_by_text(
                req.text,
                exact=False,
            ).first.wait_for(
                state="visible",
                timeout=timeout,
            )


        elif req.url:

            await page.wait_for_url(
                req.url,
                timeout=timeout,
            )


        else:

            allowed_load_states = {
                "load",
                "domcontentloaded",
                "networkidle",
                "commit",
            }

            state = (
                req.load_state
                if req.load_state
                in allowed_load_states
                else "domcontentloaded"
            )


            await page.wait_for_load_state(
                state,
                timeout=timeout,
            )


        return {
            "ok": True,
            "url":
                page.url,
            "title":
                await page.title(),
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# ELEMENT STATE
# ============================================================

@app.post("/browser/element-state")
async def browser_element_state(
    req: BrowserSelectorAdvancedRequest
):

    try:

        page = await ensure_browser()

        locator = page.locator(
            req.selector
        ).first


        count = await page.locator(
            req.selector
        ).count()


        if count == 0:

            return {
                "ok": False,
                "code":
                    "ELEMENT_NOT_FOUND",
                "error":
                    "Selector matched no elements.",
            }


        value = None
        checked = None
        editable = None


        try:
            value = await locator.input_value()
        except Exception:
            pass


        try:
            checked = await locator.is_checked()
        except Exception:
            pass


        try:
            editable = await locator.is_editable()
        except Exception:
            pass


        box = await locator.bounding_box()


        return {
            "ok": True,

            "selector":
                req.selector,

            "count":
                count,

            "visible":
                await locator.is_visible(),

            "enabled":
                await locator.is_enabled(),

            "editable":
                editable,

            "checked":
                checked,

            "value":
                value,

            "text":
                (
                    await locator.inner_text(
                        timeout=_browser_adv_timeout(
                            req.timeout_ms
                        )
                    )
                )[:1000],

            "box":
                box,
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# HOVER
# ============================================================

@app.post("/browser/hover")
async def browser_hover(
    req: BrowserSelectorAdvancedRequest
):

    try:

        page = await ensure_browser()

        await page.locator(
            req.selector
        ).first.hover(
            timeout=_browser_adv_timeout(
                req.timeout_ms
            )
        )


        return {
            "ok": True,
            "selector":
                req.selector,
            "url":
                page.url,
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# CHECKBOX / RADIO
# ============================================================

@app.post("/browser/check")
async def browser_check(
    req: BrowserCheckRequest
):

    try:

        page = await ensure_browser()

        locator = page.locator(
            req.selector
        ).first

        timeout = _browser_adv_timeout(
            req.timeout_ms
        )


        if req.checked:

            await locator.check(
                timeout=timeout
            )

        else:

            await locator.uncheck(
                timeout=timeout
            )


        actual = await locator.is_checked()


        return {
            "ok":
                actual
                ==
                req.checked,

            "selector":
                req.selector,

            "checked":
                actual,
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# SELECT OPTION
# ============================================================

@app.post("/browser/select")
async def browser_select(
    req: BrowserSelectRequest
):

    try:

        page = await ensure_browser()

        supplied = [
            req.value is not None,
            req.label is not None,
            req.index is not None,
        ]


        if sum(supplied) != 1:

            return {
                "ok": False,
                "error":
                    "Provide exactly one of value, label, or index.",
            }


        locator = page.locator(
            req.selector
        ).first


        if req.value is not None:

            selected = (
                await locator.select_option(
                    value=req.value,
                    timeout=_browser_adv_timeout(
                        req.timeout_ms
                    ),
                )
            )


        elif req.label is not None:

            selected = (
                await locator.select_option(
                    label=req.label,
                    timeout=_browser_adv_timeout(
                        req.timeout_ms
                    ),
                )
            )


        else:

            selected = (
                await locator.select_option(
                    index=req.index,
                    timeout=_browser_adv_timeout(
                        req.timeout_ms
                    ),
                )
            )


        selected_text = await locator.evaluate(
            """
            el => Array.from(
                el.selectedOptions || []
            ).map(
                option => ({
                    value:
                        option.value,

                    text:
                        option.text
                })
            )
            """
        )


        return {
            "ok": True,
            "selector":
                req.selector,
            "selected_values":
                selected,
            "selected_options":
                selected_text,
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# SAFE PAGE EVALUATION
# No arbitrary JavaScript execution.
# ============================================================

@app.post("/browser/evaluate-safe")
async def browser_evaluate_safe(
    req: BrowserSafeEvaluateRequest
):

    try:

        page = await ensure_browser()

        operation = (
            req.operation
            .strip()
            .lower()
        )


        if operation == "ready_state":

            value = await page.evaluate(
                "() => document.readyState"
            )


        elif operation == "scroll_position":

            value = await page.evaluate(
                """
                () => ({
                    x:
                        window.scrollX,
                    y:
                        window.scrollY
                })
                """
            )


        elif operation == "selection_text":

            value = await page.evaluate(
                "() => String(window.getSelection() || '')"
            )


        elif operation == "query_count":

            if not req.selector:

                return {
                    "ok": False,
                    "error":
                        "selector is required for query_count.",
                }


            value = await page.locator(
                req.selector
            ).count()


        elif operation == "element_text":

            if not req.selector:

                return {
                    "ok": False,
                    "error":
                        "selector is required for element_text.",
                }


            value = (
                await page.locator(
                    req.selector
                ).first.inner_text()
            )[:10000]


        elif operation == "element_attribute":

            if (
                not req.selector
                or
                not req.attribute
            ):

                return {
                    "ok": False,
                    "error":
                        "selector and attribute are required.",
                }


            value = await page.locator(
                req.selector
            ).first.get_attribute(
                req.attribute
            )


        else:

            return {
                "ok": False,
                "code":
                    "UNSUPPORTED_SAFE_EVALUATION",
                "error":
                    "Unsupported safe evaluation operation.",
                "allowed": [
                    "ready_state",
                    "scroll_position",
                    "selection_text",
                    "query_count",
                    "element_text",
                    "element_attribute",
                ],
            }


        return {
            "ok": True,
            "operation":
                operation,
            "value":
                value,
            "url":
                page.url,
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# SWITCH TAB BY TITLE / URL
# ============================================================

@app.post("/browser/switch-tab-match")
async def browser_switch_tab_match(
    req: BrowserTabMatchRequest
):

    global browser_page


    try:

        await ensure_browser()

        query = (
            req.query
            .strip()
            .lower()
        )


        if not query:

            return {
                "ok": False,
                "error":
                    "query cannot be empty.",
            }


        matches = []


        for index, page in enumerate(
            browser_context.pages
        ):

            if page.is_closed():
                continue


            try:
                title = await page.title()
            except Exception:
                title = ""


            url = page.url


            if (
                query in title.lower()
                or
                query in url.lower()
            ):

                matches.append(
                    {
                        "index":
                            index,
                        "page":
                            page,
                        "title":
                            title,
                        "url":
                            url,
                    }
                )


        if not matches:

            return {
                "ok": False,
                "code":
                    "TAB_NOT_FOUND",
                "error":
                    "No tab matched the query.",
            }


        exact = [
            item
            for item in matches
            if (
                item["title"].lower()
                ==
                query
                or
                item["url"].lower()
                ==
                query
            )
        ]


        if len(exact) == 1:
            selected = exact[0]

        elif len(matches) == 1:
            selected = matches[0]

        else:

            return {
                "ok": False,
                "code":
                    "AMBIGUOUS_TAB",
                "error":
                    "Multiple tabs matched the query.",
                "matches": [
                    {
                        "index":
                            item["index"],
                        "title":
                            item["title"],
                        "url":
                            item["url"],
                    }
                    for item in matches[:10]
                ],
            }


        browser_page = selected[
            "page"
        ]


        await browser_page.bring_to_front()


        return {
            "ok": True,
            "index":
                selected["index"],
            "title":
                selected["title"],
            "url":
                selected["url"],
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# DOWNLOAD + COMPLETION TRACKING
# ============================================================

@app.post("/browser/download-click")
async def browser_download_click(
    req: BrowserDownloadRequest
):

    try:

        page = await ensure_browser()

        timeout = _browser_adv_timeout(
            req.timeout_ms,
            default=30000,
            maximum=60000,
        )


        async with page.expect_download(
            timeout=timeout
        ) as download_info:

            await page.locator(
                req.selector
            ).first.click(
                timeout=timeout
            )


        download = await download_info.value


        user_profile = Path(
            _browser_adv_os.getenv(
                "USERPROFILE",
                str(Path.home())
            )
        )


        folder = (
            user_profile
            /
            "Downloads"
            /
            "LaptopExecutor"
        )


        folder.mkdir(
            parents=True,
            exist_ok=True
        )


        filename = Path(
            download.suggested_filename
            or
            "download.bin"
        ).name


        destination = (
            folder
            /
            filename
        )


        if destination.exists():

            destination = (
                folder
                /
                (
                    destination.stem
                    +
                    "-"
                    +
                    str(
                        int(
                            _browser_adv_time.time()
                        )
                    )
                    +
                    destination.suffix
                )
            )


        await download.save_as(
            str(destination)
        )


        failure = await download.failure()


        if failure:

            return {
                "ok": False,
                "error":
                    failure,
            }


        return {
            "ok":
                destination.exists(),

            "completed":
                destination.exists(),

            "path":
                str(
                    destination
                    .resolve()
                ),

            "filename":
                destination.name,

            "size":
                (
                    destination.stat().st_size
                    if destination.exists()
                    else None
                ),

            "url":
                download.url,
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }


# ============================================================
# DIALOG + CLICK
# ============================================================

@app.post("/browser/dialog-click")
async def browser_dialog_click(
    req: BrowserDialogRequest
):

    try:

        page = await ensure_browser()

        timeout = _browser_adv_timeout(
            req.timeout_ms,
            default=15000,
            maximum=30000,
        )


        loop = (
            _browser_adv_asyncio
            .get_running_loop()
        )

        future = loop.create_future()


        async def on_dialog(
            dialog
        ):

            info = {
                "type":
                    dialog.type,
                "message":
                    dialog.message,
                "default_value":
                    dialog.default_value,
            }


            try:

                if req.accept:

                    if (
                        dialog.type == "prompt"
                        and
                        req.prompt_text
                        is not None
                    ):

                        await dialog.accept(
                            req.prompt_text
                        )

                    else:

                        await dialog.accept()


                else:

                    await dialog.dismiss()


            finally:

                if not future.done():

                    future.set_result(
                        info
                    )


        page.on(
            "dialog",
            on_dialog
        )


        try:

            await page.locator(
                req.selector
            ).first.click(
                timeout=timeout
            )


            info = await _browser_adv_asyncio.wait_for(
                future,
                timeout=(
                    timeout
                    /
                    1000
                )
            )


        finally:

            page.remove_listener(
                "dialog",
                on_dialog
            )


        return {
            "ok": True,
            "accepted":
                req.accept,
            "dialog":
                info,
            "url":
                page.url,
        }


    except Exception as e:

        return {
            "ok": False,
            "error": str(e),
        }



# ============================================================
# DISCONNECT PLAYWRIGHT
# EDGE STAYS OPEN
# ============================================================

@app.post("/browser/close")
async def browser_close():
    global browser_instance
    global browser_context
    global browser_playwright
    global browser_page

    try:
        # We intentionally do NOT close Edge.
        # We only disconnect our Playwright client.

        if browser_playwright is not None:
            try:
                await browser_playwright.stop()
            except Exception:
                pass

    finally:
        browser_instance = None
        browser_context = None
        browser_playwright = None
        browser_page = None

    return {
        "ok": True,
        "browser": "disconnected",
        "edge_still_running": True
    }
class SessionCloseRequest(BaseModel):
    session_id:str=Field(min_length=1,max_length=64)

@app.on_event('startup')
async def warm_terminal():
    from platform_support import settings
    if settings()['keep_ready']:
        shell='powershell' if IS_WINDOWS else 'bash'
        command='$null' if IS_WINDOWS else ':'
        await asyncio.to_thread(POOL.execute,command,shell)
class MusicSearchRequest(BaseModel):
    query:str=Field(min_length=1,max_length=300)
@app.get('/sessions')
def session_status():
    return {'ok':True,'platform':platform_name(),'version':VERSION,'sessions':POOL.status()}
@app.post('/sessions/close')
def close_session(req:SessionCloseRequest):
    if any(s.command_active and s.session_id==req.session_id for s in POOL.sessions.values()):
        return {'ok':False,'error':'Session has an active command'}
    return {'ok':True,'closed':POOL.close(req.session_id)}
@app.post('/music/search')
async def music_search(req:MusicSearchRequest):
    global browser_page
    try:
        await ensure_browser();browser_page,result=await find_music(browser_context,req.query);return result
    except Exception as exc:return {'ok':False,'error':str(exc)}
@app.post('/music/play')
async def music_play(req:URLRequest):
    global browser_page
    try:
        await ensure_browser();browser_page,result=await play_music(browser_context,req.url);return result
    except Exception as exc:return {'ok':False,'error':str(exc)}
@app.post('/lifecycle/prepare-sleep')
async def prepare_sleep():
    if any(s.command_active for s in POOL.sessions.values()):return {'ok':False,'error':'A command is active'}
    POOL.close()
    await browser_close()
    return {'ok':True}
