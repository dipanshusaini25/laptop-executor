"""Platform paths, native launching and ownership checks shared by all components."""
from __future__ import annotations
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

VERSION = "2.0.0"
IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0


def data_dir() -> Path:
    # Explicit override is useful for isolated tests; never changes HOME.
    override = os.environ.get("LAPTOP_EXECUTOR_DATA_DIR")
    if override:
        path = Path(override).expanduser()
    elif IS_WINDOWS:
        path = Path(os.environ.get("LOCALAPPDATA", str(Path.home()/"AppData"/"Local"))) / "LaptopExecutor"
    elif IS_MAC:
        path = Path.home()/"Library"/"Application Support"/"LaptopExecutor"
    else:
        path = Path(os.environ.get("XDG_DATA_HOME", str(Path.home()/".local"/"share"))) / "LaptopExecutor"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def runtime_dir() -> Path:
    path = data_dir()/"runtime"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def settings() -> dict:
    defaults = {"keep_ready": True, "session_idle_minutes": 60}
    try:
        saved = json.loads((data_dir()/"settings.json").read_text())
        defaults.update({k: saved[k] for k in defaults if k in saved})
    except (OSError, ValueError, TypeError):
        pass
    return defaults


def save_settings(values: dict) -> None:
    current = settings()
    current.update({k: values[k] for k in current if k in values})
    current["keep_ready"] = bool(current["keep_ready"])
    current["session_idle_minutes"] = max(5, min(240, int(current["session_idle_minutes"])))
    path = data_dir()/"settings.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(current, indent=2))
    temp.replace(path)


def executable_name(name: str) -> str:
    return name + (".exe" if IS_WINDOWS else "")


def component_candidates(name: str) -> list[Path]:
    here = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    filename = executable_name(name)
    candidates = [here/filename, here/"dist"/filename]
    if IS_MAC:
        candidates += [here.parent/"Resources"/"bin"/filename,
                       Path.home()/"Applications"/"Laptop Executor.app"/"Contents"/"Resources"/"bin"/filename]
    elif IS_WINDOWS:
        candidates += [Path(os.environ.get("LOCALAPPDATA", ""))/"Programs"/"LaptopExecutor"/filename,
                       Path(r"C:\ai-executor\dist")/filename]
    return list(dict.fromkeys(candidates))


def browser_candidates() -> list[Path]:
    if IS_WINDOWS:
        return [Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
                Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")]
    if IS_MAC:
        return [base/app/"Contents"/"MacOS"/binary
                for base in (Path("/Applications"), Path.home()/"Applications")
                for app,binary in (("Microsoft Edge.app","Microsoft Edge"),("Google Chrome.app","Google Chrome"))]
    return [Path(p) for name in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser") if (p := shutil.which(name))]


def find_browser() -> Path | None:
    return next((p for p in browser_candidates() if p.is_file()), None)


def open_native(path: str) -> None:
    if IS_WINDOWS:
        os.startfile(path)
    elif IS_MAC:
        subprocess.Popen(["/usr/bin/open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def clipboard_read_native() -> str:
    if not IS_MAC:
        raise RuntimeError("Native clipboard is supported on Windows and macOS")
    result = subprocess.run(["/usr/bin/pbpaste", "-Prefer", "txt"], capture_output=True, timeout=3, check=True)
    return result.stdout.decode("utf-8", errors="replace")


def clipboard_write_native(text: str) -> None:
    if not IS_MAC:
        raise RuntimeError("Native clipboard is supported on Windows and macOS")
    subprocess.run(["/usr/bin/pbcopy"], input=text.encode("utf-8"), timeout=3, check=True)


def platform_name() -> str:
    return "windows" if IS_WINDOWS else "macos" if IS_MAC else platform.system().lower()
