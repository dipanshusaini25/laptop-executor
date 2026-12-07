"""Reusable noninteractive shells with per-command framing and bounded output.

The Agent owns at most four sessions. The existing action broker owns all calls.
Timeouts retire the session and never retry a command with an uncertain outcome.
"""
from __future__ import annotations
import atexit
import base64
import json
import os
from pathlib import Path
import queue
import re
import shlex
import shutil
import socket
import subprocess
import threading
import time
import uuid
import psutil

from platform_support import CREATE_NO_WINDOW, runtime_dir, settings
from command_engine import Capture, prune, output_root

MAX_SESSIONS = 4
MAX_QUEUE_CHUNKS = 64


class Output:
    def __init__(self, path, budget):
        self.path, self.budget = Path(path), budget
        self.head = bytearray()
        self.tail = bytearray()
        self.total = self.saved = 0
        self.error = None
        self.log = self.path.open("wb")

    def feed(self, chunk):
        self.total += len(chunk)
        room = 4*1024*1024-self.saved
        if room > 0:
            part = chunk[:room]
            self.log.write(part)
            self.saved += len(part)
        self.head.extend(chunk[:max(0, self.budget-len(self.head))])
        self.tail.extend(chunk)
        if len(self.tail) > self.budget:
            del self.tail[:-self.budget]

    def result(self):
        self.log.close()
        capture = Capture(self.path, self.budget, "utf-8")
        for key in ("head", "tail", "total", "saved", "error"):
            setattr(capture, key, getattr(self, key))
        return capture.report()


class Framer:
    def __init__(self, marker: bytes, sink: Output):
        self.marker, self.sink = marker, sink
        self.pending = bytearray()
        self.done = False
        self.code = None

    def feed(self, chunk):
        if self.done:
            if chunk.strip():
                raise RuntimeError("Unexpected output after command completion")
            return
        self.pending.extend(chunk)
        index = self.pending.find(self.marker)
        if index >= 0:
            self.sink.feed(bytes(self.pending[:index]))
            del self.pending[:index]
            end = self.pending.find(b"\n", len(self.marker))
            if end >= 0:
                self.code = int(bytes(self.pending[len(self.marker):end]).strip())
                trailing = bytes(self.pending[end+1:])
                self.pending.clear()
                self.done = True
                if trailing.strip():
                    raise RuntimeError("Unexpected output after command completion")
            return
        keep = len(self.marker)-1
        if len(self.pending) > keep:
            self.sink.feed(bytes(self.pending[:-keep]))
            del self.pending[:-keep]

    def finish(self):
        if self.pending:
            self.sink.feed(bytes(self.pending))
            self.pending.clear()


class ShellSession:
    def __init__(self, kind, session_id, ssh_host):
        self.kind, self.session_id, self.ssh_host = kind, session_id, ssh_host
        self.created = self.last_used = time.monotonic()
        self.generation = uuid.uuid4().hex
        self.queue = queue.Queue(MAX_QUEUE_CHUNKS)
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.control = None
        self.control_file = None
        self.proc = None
        self.cwd = None
        self.calls = 0
        self.active_children = {}
        self.existing_children = set()
        self.command_active = False
        listener = None
        try:
            if kind == "powershell":
                executable = shutil.which("pwsh.exe") or shutil.which("powershell.exe") or shutil.which("pwsh")
                if not executable:
                    raise RuntimeError("PowerShell is not installed")
                listener = socket.socket()
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                listener.settimeout(20)
                secret = uuid.uuid4().hex
                bootstrap = self._powershell_bootstrap(listener.getsockname()[1], secret)
                encoded = base64.b64encode(bootstrap.encode("utf-16-le")).decode("ascii")
                argv = [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
                stdin = subprocess.DEVNULL  # native child commands cannot consume the control protocol
            elif kind == "ssh":
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", ssh_host):
                    raise ValueError("Invalid SSH alias")
                ssh = shutil.which("ssh.exe") or shutil.which("ssh")
                if not ssh:
                    raise RuntimeError("OpenSSH client is not installed")
                argv = [ssh, "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                        "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
                        ssh_host, "bash", "--noprofile", "--norc", "-s"]
                stdin = subprocess.PIPE
            else:
                executable = shutil.which("bash")
                if not executable:
                    raise RuntimeError("Bash is not installed")
                argv = [executable, "--noprofile", "--norc"]
                stdin = subprocess.PIPE
            self.proc = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                  bufsize=0, creationflags=CREATE_NO_WINDOW, start_new_session=os.name != "nt")
            self.readers = [threading.Thread(target=self._read, args=(key, stream), daemon=True)
                for key, stream in (("stdout",self.proc.stdout),("stderr",self.proc.stderr))]
            for thread in self.readers:
                thread.start()
            if listener:
                self.control, _ = listener.accept()
                self.control.settimeout(3)
                self.control_file = self.control.makefile("rwb", buffering=0)
                hello = json.loads(self.control_file.readline(1024))
                if hello.get("hello") != secret:
                    raise RuntimeError("Shell control authentication failed")
                self.control.settimeout(None)
        except Exception:
            self.close()
            raise
        finally:
            if listener:
                listener.close()

    @staticmethod
    def _powershell_bootstrap(port, secret):
        bootstrap = r'''
$ProgressPreference='SilentlyContinue'
$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$client=[Net.Sockets.TcpClient]::new('127.0.0.1',PORT)
$stream=$client.GetStream()
$reader=[IO.StreamReader]::new($stream,[Text.UTF8Encoding]::new($false))
$writer=[IO.StreamWriter]::new($stream,[Text.UTF8Encoding]::new($false))
$writer.AutoFlush=$true
$writer.WriteLine('HELLO')
while ($null -ne ($line=$reader.ReadLine())) {
  try { $request=$line | ConvertFrom-Json } catch { break }
  $code=0
  $global:LASTEXITCODE=0
  $ErrorActionPreference='Stop'
  try {
    if ($request.cwd) { Set-Location -LiteralPath $request.cwd }
    . ([ScriptBlock]::Create($request.command)) | Out-Default
    if (-not $?) { $code=1 }
    if ($LASTEXITCODE) { $code=$LASTEXITCODE }
  } catch { [Console]::Error.WriteLine($_.ToString()); $code=1 }
  $marker="`n__LE_"+$request.id+":"+$code
  [Console]::Out.WriteLine($marker)
  [Console]::Out.Flush()
  [Console]::Error.WriteLine($marker)
  [Console]::Error.Flush()
  $writer.WriteLine((@{id=$request.id;exit_code=$code;cwd=(Get-Location).Path}|ConvertTo-Json -Compress))
}
$client.Close()
'''.replace("PORT",str(port)).replace("HELLO",json.dumps({"hello":secret}, separators=(",",":")))
        # Keep ordinary user variables such as $request and $code out of the
        # control channel's namespace while preserving the user's runspace.
        for name in ("client", "stream", "reader", "writer", "line", "request", "code", "marker"):
            bootstrap = re.sub(r"\$"+name+r"\b", lambda _: "$__le_"+name, bootstrap)
        return bootstrap

    def _read(self, key, stream):
        try:
            with stream:
                while not self.stop_event.is_set():
                    chunk = stream.read(8192)
                    if not chunk:
                        self._enqueue((key, None))
                        return
                    if not self._enqueue((key, chunk)):
                        return
        except (OSError, ValueError):
            self._enqueue((key, None))

    def _enqueue(self, item):
        while not self.stop_event.is_set():
            try:
                self.queue.put(item, timeout=0.2)
                return True
            except queue.Full:
                pass
        return False

    def alive(self):
        return self.proc is not None and self.proc.poll() is None and not self.stop_event.is_set()

    def close(self):
        self.stop_event.set()
        confirmed = True
        if self.proc is not None:
            # Keep applications started by earlier completed commands. Only stop this
            # worker and descendants belonging to its currently incomplete command.
            self._track_children()
            for pid,created in self.active_children.items():
                try:
                    child=psutil.Process(pid)
                    if child.create_time()==created: child.kill()
                except psutil.NoSuchProcess: pass
                except psutil.Error: confirmed=False
            try:
                if self.proc.poll() is None:
                    self.proc.kill()
                    self.proc.wait(timeout=2)
            except (ProcessLookupError, psutil.NoSuchProcess): pass
            except (OSError, subprocess.TimeoutExpired): confirmed=False
        for handle in (self.control_file, self.control):
            if handle:
                try: handle.close()
                except OSError: pass
        return confirmed

    def _track_children(self):
        if not self.command_active or self.proc is None:
            return
        try:
            for child in psutil.Process(self.proc.pid).children(recursive=True):
                identity=(child.pid,child.create_time())
                if identity not in self.existing_children:
                    self.active_children[identity[0]]=identity[1]
        except psutil.Error:
            pass

    def run(self, command, cwd, timeout_seconds, max_output_chars):
        with self.lock:
            started = time.monotonic()
            run_id = uuid.uuid4().hex
            root = output_root()
            prune(root)
            folder = root/run_id
            folder.mkdir()
            captures = {"stdout": Output(folder/"stdout.txt", max_output_chars*2//3),
                        "stderr": Output(folder/"stderr.txt",max_output_chars-max_output_chars*2//3)}
            marker = ("\n__LE_"+run_id+":").encode()
            framers = {k: Framer(marker,v) for k,v in captures.items()}
            timed_out = False
            error = None
            code = None
            cleanup = None
            try:
                if self.calls:
                    # Background output never becomes the next command's result.
                    if not self.queue.empty():
                        raise RuntimeError("Unclaimed background output detected; session was retired")
                self.existing_children=set()
                try:
                    self.existing_children={(p.pid,p.create_time()) for p in psutil.Process(self.proc.pid).children(recursive=True)}
                except psutil.Error:
                    pass
                self.active_children={}
                self.command_active=True
                if self.kind == "powershell":
                    request = json.dumps({"id":run_id,"command":command,"cwd":cwd},ensure_ascii=False).encode()+b"\n"
                    self.control.sendall(request)
                else:
                    body = ("cd -- "+shlex.quote(cwd)+" && ") if cwd else ""
                    body += "builtin eval -- "+shlex.quote(command)
                    # Redirect just the command's stdin; keep the parent shell's protocol input open.
                    script = "set -o pipefail\n"+body+" </dev/null\n__le_code=$?\nbuiltin printf '\\n__LE_"+run_id+":%s\\n' \"$__le_code\"\nbuiltin printf '\\n__LE_"+run_id+":%s\\n' \"$__le_code\" >&2\n"
                    pending = memoryview(script.encode("utf-8"))
                    while pending:
                        count = self.proc.stdin.write(pending)
                        if not count: raise BrokenPipeError("Shell input closed")
                        pending = pending[count:]
                    self.proc.stdin.flush()
                deadline = time.monotonic()+timeout_seconds
                while not all(f.done for f in framers.values()):
                    self._track_children()
                    if time.monotonic() >= deadline:
                        timed_out = True
                        raise TimeoutError(f"Command timed out after {timeout_seconds} seconds")
                    try:
                        key, chunk = self.queue.get(timeout=min(0.1,max(0.01,deadline-time.monotonic())))
                    except queue.Empty:
                        if not self.alive():
                            raise RuntimeError("Shell exited before reporting command completion")
                        continue
                    if chunk is None:
                        if not framers[key].done:
                            raise RuntimeError("Shell closed its output before command completion")
                    else:
                        framers[key].feed(chunk)
                code = framers["stdout"].code
                if code != framers["stderr"].code:
                    raise RuntimeError("Shell completion markers disagreed")
                if self.control:
                    self.control.settimeout(2)
                    info = json.loads(self.control_file.readline(4096))
                    if info.get("id") != run_id or info.get("exit_code") != code:
                        raise RuntimeError("Shell control result did not match this command")
                    self.cwd = info.get("cwd")
                    self.control.settimeout(None)
                elif cwd:
                    self.cwd = cwd
                if code:
                    error = f"Command exited with code {code}"
                self.calls += 1
            except Exception as exc:
                error = str(exc)
                cleanup = self.close()
                # Drain only this retired session's buffered output; do not retry its command.
                while not self.queue.empty():
                    key, chunk = self.queue.get_nowait()
                    if chunk and not framers[key].done:
                        try: framers[key].feed(chunk)
                        except (ValueError, RuntimeError): pass
            finally:
                self.command_active=False
                self.active_children={}
                self.last_used = time.monotonic()
                for f in framers.values():
                    f.finish()
            stdout,out = captures["stdout"].result()
            stderr,err = captures["stderr"].result()
            result = {"ok":error is None,"exit_code":code,"stdout":stdout,"stderr":stderr,
                "duration_ms":round((time.monotonic()-started)*1000),"timed_out":timed_out,
                "run_id":run_id,"shell":self.kind,"session_id":self.session_id,
                "session_generation":self.generation,"session_reused":self.calls>1,
                "session_alive":self.alive(),"cwd":self.cwd,"output":{"stdout":out,"stderr":err}}
            if error: result["error"] = error
            if cleanup is not None:
                result["cleanup_confirmed"] = cleanup
                result["session_reset_required"] = True
                result["outcome_uncertain"] = True
                if self.kind == "ssh": result["remote_outcome_uncertain"] = True
            return result


class SessionPool:
    def __init__(self):
        self.sessions = {}
        self.lock = threading.RLock()

    def execute(self, command, shell, cwd=None, timeout_seconds=60, max_output_chars=6000,
                ssh_host="market-ai-vps", session_id="default"):
        started=time.monotonic()
        startup_ms=0
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", session_id):
            return {"ok":False,"error":"session_id must be 1..64 letters, digits, dots, underscores or dashes"}
        if shell not in {"powershell", "ssh", "bash"}:
            return {"ok":False,"error":"Reusable sessions support powershell, ssh and bash"}
        if not 1 <= timeout_seconds <= 120 or not 256 <= max_output_chars <= 10000 or not command.strip() or len(command)>65536:
            return {"ok":False,"error":"Invalid command, time limit or report size"}
        key = (shell,ssh_host if shell=="ssh" else "",session_id)
        with self.lock:
            idle = settings()["session_idle_minutes"]*60
            for old_key, session in list(self.sessions.items()):
                if not session.command_active and (not session.alive() or not settings()['keep_ready'] and time.monotonic()-session.last_used>idle):
                    session.close()
                    del self.sessions[old_key]
            session = self.sessions.get(key)
            if session is None:
                if len(self.sessions)>=MAX_SESSIONS:
                    return {"ok":False,"error":"Four terminal sessions are already open; close an unused session explicitly"}
                try:
                    cold_start=time.monotonic()
                    session = self.sessions[key] = ShellSession(shell,session_id,ssh_host)
                    startup_ms=round((time.monotonic()-cold_start)*1000)
                except Exception as exc:
                    return {"ok":False,"error":"Shell startup failed: "+str(exc),"session_id":session_id,"command_sent":False}
        result=session.run(command,cwd,timeout_seconds,max_output_chars)
        result['execution_ms']=result['duration_ms']
        result['startup_ms']=startup_ms
        result['duration_ms']=round((time.monotonic()-started)*1000)
        return result

    def status(self):
        with self.lock:
            return [{"session_id":s.session_id,"shell":s.kind,"alive":s.alive(),
                     "pid":s.proc.pid if s.proc else None,"commands":s.calls,"cwd":s.cwd,
                     "idle_seconds":round(time.monotonic()-s.last_used)} for s in self.sessions.values()]

    def close(self, session_id=None):
        with self.lock:
            closed=[]
            for key,s in list(self.sessions.items()):
                if (session_id is None or s.session_id==session_id) and not s.command_active:
                    s.close()
                    closed.append(s.session_id)
                    del self.sessions[key]
            return closed


POOL = SessionPool()
atexit.register(POOL.close)
