"""Bounded terminal execution. Called only through the existing sensitive broker action."""
from __future__ import annotations

import base64
import codecs
import json
import locale
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
import hashlib

import psutil

from platform_support import VERSION, runtime_dir
LOG_LIMIT = 4 * 1024 * 1024  # per stream; continue draining after the cap
PREVIEW_LIMIT = 12000
RUN_LIMIT = 20


def output_root() -> Path:
    root = runtime_dir() / "command_output"
    root.mkdir(parents=True, exist_ok=True)
    return root


def prune(root: Path) -> None:
    runs = sorted((p for p in root.iterdir() if p.is_dir() and re.fullmatch(r"[0-9a-f]{32}", p.name)),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    for i, path in enumerate(runs):
        if i >= RUN_LIMIT - 1 or time.time() - path.stat().st_mtime > 48 * 3600:
            shutil.rmtree(path, ignore_errors=True)


class Capture:
    def __init__(self, path: Path, budget: int, encoding: str):
        self.path, self.budget, self.encoding = path, budget, encoding
        self.total = self.saved = 0
        self.head = bytearray()
        self.tail = bytearray()
        self.error = None

    def drain(self, stream) -> None:
        try:
            with self.path.open("wb") as log, stream:
                while True:
                    chunk = stream.read(8192)
                    if not chunk:
                        break
                    self.total += len(chunk)
                    remaining = LOG_LIMIT - self.saved
                    if remaining > 0:
                        part = chunk[:remaining]
                        log.write(part)
                        self.saved += len(part)
                    head_room = self.budget - len(self.head)
                    if head_room > 0:
                        self.head.extend(chunk[:head_room])
                    self.tail.extend(chunk)
                    if len(self.tail) > self.budget:
                        del self.tail[:-self.budget]
        except Exception as exc:
            self.error = str(exc)

    def report(self) -> tuple[str, dict]:
        if self.total <= self.budget:
            preview = bytes(self.head)
            omitted = 0
        else:
            first = self.budget // 3
            last = self.budget - first
            omitted = self.total - self.budget
            preview = bytes(self.head[:first]) + f"\n... [{omitted} bytes omitted; see output file] ...\n".encode() + bytes(self.tail[-last:])
        metadata = {"total_bytes": self.total, "omitted_bytes": omitted,
                    "saved_bytes": self.saved, "log_truncated": self.total > self.saved,
                    "path": str(self.path), "encoding": self.encoding}
        if self.error:
            metadata["capture_error"] = self.error
        return preview.decode(self.encoding, errors="replace"), metadata


def _kill_owned(proc: subprocess.Popen, children: dict) -> bool:
    """Stop only the spawned process and verified descendants; never image-name kills."""
    try:
        root = psutil.Process(proc.pid)
        for child in root.children(recursive=True):
            children[child.pid] = child.create_time()
    except psutil.Error:
        pass
    if os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    victims = []
    for pid, created in children.items():
        try:
            child = psutil.Process(pid)
            if child.create_time() == created:
                child.kill()
                victims.append(child)
        except psutil.NoSuchProcess:
            pass
        except psutil.Error:
            return False
    try:
        proc.kill()
    except ProcessLookupError:
        pass
    except OSError:
        return False
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return False
    _, alive = psutil.wait_procs(victims, timeout=1)
    return not alive


def run_terminal(command: str, shell: str = "cmd", cwd: str | None = None,
                 timeout_seconds: int = 60, max_output_chars: int = 6000,
                 ssh_host: str = "market-ai-vps") -> dict:
    started = time.monotonic()
    if shell not in {"cmd", "powershell", "ssh", "bash"}:
        return {"ok": False, "error": "shell must be cmd, powershell, ssh, or bash"}
    if not 1 <= timeout_seconds <= 120 or not 256 <= max_output_chars <= 10000:
        return {"ok": False, "error": "timeout_seconds must be 1..120 and max_output_chars 256..10000"}
    if not command.strip():
        return {"ok": False, "error": "command must not be empty"}
    root = output_root()
    prune(root)
    run_id = uuid.uuid4().hex
    folder = root / run_id
    folder.mkdir()
    script_path = None
    encoding = "utf-8"
    stdin_data = None
    use_shell = False
    local_cwd = cwd
    try:
        if shell == "powershell":
            executable = shutil.which("pwsh.exe") or shutil.which("powershell.exe") or shutil.which("pwsh")
            if not executable:
                raise ValueError("PowerShell was not found")
            prefix = ("$ProgressPreference='SilentlyContinue'\n$ErrorActionPreference='Stop'\n"
                      "$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)\n"
                      "trap { [Console]::Error.WriteLine($_.ToString()); exit 1 }\n")
            source = prefix + command + "\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; exit 1 }\nif ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }\n"
            encoded = base64.b64encode(source.encode("utf-16-le")).decode("ascii")
            if len(encoded) > 30000:
                raise ValueError("PowerShell command exceeds Windows command-line length; split it into smaller commands")
            argv = [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        elif shell == "ssh":
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", ssh_host):
                raise ValueError("ssh_host must be a configured SSH alias or hostname")
            executable = shutil.which("ssh.exe") or shutil.which("ssh")
            if not executable:
                raise ValueError("OpenSSH client was not found")
            argv = [executable, "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                    "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
                    ssh_host, "bash", "-s", "--"]
            stdin_data = "set -o pipefail\n" + (("cd -- " + shlex.quote(cwd) + " || exit\n") if cwd else "") + command + "\n"
            stdin_data = stdin_data.encode("utf-8")
            local_cwd = None
        elif shell == "bash":
            executable = shutil.which("bash")
            if not executable: raise ValueError("Bash was not found")
            argv = [executable, "--noprofile", "--norc", "-c", "set -o pipefail\n" + command]
        else:
            argv, use_shell = command, True  # backward-compatible exact cmd shell input
            encoding = locale.getpreferredencoding(False)
        out = Capture(folder / "stdout.txt", max_output_chars * 2 // 3, encoding)
        err = Capture(folder / "stderr.txt", max_output_chars - max_output_chars * 2 // 3, encoding)
        # File-backed stdin avoids a writer deadlock for large scripts.
        with tempfile.TemporaryFile() as input_file:
            if stdin_data:
                input_file.write(stdin_data)
                input_file.seek(0)
            proc = subprocess.Popen(argv, shell=use_shell, cwd=local_cwd, stdin=input_file,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                                    start_new_session=os.name != "nt")
            readers = [threading.Thread(target=c.drain, args=(stream,), daemon=True)
                       for c, stream in ((out, proc.stdout), (err, proc.stderr))]
            for reader in readers:
                reader.start()
            deadline = time.monotonic() + timeout_seconds
            children = {}
            timed_out = False
            while proc.poll() is None:
                try:
                    for child in psutil.Process(proc.pid).children(recursive=True):
                        children[child.pid] = child.create_time()
                except psutil.Error:
                    pass
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                time.sleep(0.05)
            cleanup_confirmed = True
            if timed_out:
                cleanup_confirmed = _kill_owned(proc, children)
            for reader in readers:
                reader.join(timeout=0.5)
            capture_incomplete = any(reader.is_alive() for reader in readers)
            if capture_incomplete:
                cleanup_confirmed = _kill_owned(proc, children) and cleanup_confirmed
                for reader in readers:
                    reader.join(timeout=0.5)
            # Hold this broker handler while an owned stream remains open. The broker's
            # existing uncertain-worker guard contains further actions if cleanup stalls.
            for reader in readers:
                reader.join()
        stdout, stdout_info = out.report()
        stderr, stderr_info = err.report()
        result = {"ok": proc.returncode == 0 and not timed_out and not capture_incomplete
                         and not out.error and not err.error,
                  "exit_code": proc.returncode, "stdout": stdout, "stderr": stderr,
                  "duration_ms": round((time.monotonic() - started) * 1000),
                  "timed_out": timed_out, "run_id": run_id, "shell": shell,
                  "output": {"stdout": stdout_info, "stderr": stderr_info}}
        if timed_out:
            result["error"] = f"Command timed out after {timeout_seconds} seconds"
            result["cleanup_confirmed"] = cleanup_confirmed
            if shell == "ssh":
                result["remote_outcome_uncertain"] = True
        elif capture_incomplete:
            result["error"] = "Command left child output streams open; owned children were stopped"
            result["cleanup_confirmed"] = cleanup_confirmed
        elif out.error or err.error:
            result["error"] = "Output capture was incomplete; inspect capture_error"
        elif proc.returncode:
            result["error"] = f"Command exited with code {proc.returncode}"
        if shell == "ssh" and proc.returncode == 255:
            result["remote_outcome_uncertain"] = True
        return result
    except Exception as exc:
        return {"ok": False, "exit_code": None, "error": str(exc), "run_id": run_id,
                "duration_ms": round((time.monotonic() - started) * 1000)}
    finally:
        if script_path:
            script_path.unlink(missing_ok=True)


def read_text_page(path: str, offset: int = 0, max_chars: int = 8000, encoding: str = "utf-8") -> dict:
    """offset/next_offset are byte positions so successive pages never repeat history."""
    if offset < 0 or not 256 <= max_chars <= 10000:
        raise ValueError("offset must be nonnegative and max_chars must be 256..10000")
    codecs.lookup(encoding)
    target = Path(path)
    total = target.stat().st_size
    digest = None
    if total <= LOG_LIMIT:
        snapshot = target.read_bytes()
        total = len(snapshot)
        raw = snapshot[offset:offset+max_chars]
        digest = hashlib.sha256(snapshot).hexdigest()
    else:
        with target.open("rb") as stream:
            stream.seek(offset)
            raw = stream.read(max_chars)
    decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
    content = decoder.decode(raw, final=offset + len(raw) >= total)
    pending = decoder.getstate()[0]
    consumed = len(raw) - len(pending)
    return {"ok": True, "path": str(target), "content": content, "sha256": digest,
            "offset": offset, "next_offset": offset + consumed,
            "total_bytes": total, "has_more": offset + consumed < total, "encoding": encoding}
