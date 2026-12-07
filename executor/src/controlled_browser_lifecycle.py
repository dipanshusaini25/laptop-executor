from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import psutil


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _norm_path(value: str | Path) -> str:
    return os.path.normcase(
        os.path.abspath(
            os.path.normpath(str(value))
        )
    )


class ControlledBrowserLifecycle:
    """
    Owns only the Laptop Executor Edge instance.

    Ownership requires:
      - msedge.exe
      - expected remote-debugging port
      - expected user-data-dir
      - matching process creation time

    Never kills Edge by image name.
    """

    def __init__(
        self,
        *,
        profile_dir: str | Path,
        port: int = 9222,
        idle_seconds: int = 600,
        auto_sleep_enabled: bool = True,
    ):
        self.profile_dir = _norm_path(profile_dir)
        self.port = int(port)
        self.idle_seconds = max(1, int(idle_seconds))
        self.auto_sleep_enabled = bool(auto_sleep_enabled)

        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = False
        self._thread: threading.Thread | None = None

        self._pid: int | None = None
        self._create_time: float | None = None
        self._last_activity = time.monotonic()
        self._active_tasks = 0
        self._ownership_verified = False
        self._ambiguous = False

    @staticmethod
    def _extract_profile(cmdline: list[str]) -> str | None:
        for index, arg in enumerate(cmdline):
            if arg.startswith("--user-data-dir="):
                return arg.split("=", 1)[1].strip().strip('"')
            if arg == "--user-data-dir" and index + 1 < len(cmdline):
                return cmdline[index + 1].strip().strip('"')
        return None

    def _matches(self, proc: psutil.Process) -> tuple[bool, float | None]:
        try:
            if (proc.name() or "").lower() not in {"msedge.exe","chrome.exe","microsoft edge","google chrome","chromium"}:
                return False, None

            cmdline = proc.cmdline() or []
            port_flag = f"--remote-debugging-port={self.port}"

            if port_flag not in cmdline:
                return False, None

            profile = self._extract_profile(cmdline)

            if not profile:
                return False, None

            if _norm_path(profile) != self.profile_dir:
                return False, None

            return True, float(proc.create_time())

        except (
            psutil.NoSuchProcess,
            psutil.AccessDenied,
            psutil.ZombieProcess,
            OSError,
        ):
            return False, None

    def _validate_owned(
        self,
        pid: int,
        create_time: float,
    ) -> bool:
        try:
            proc = psutil.Process(int(pid))
            matches, current_create = self._matches(proc)

            if not matches or current_create is None:
                return False

            return abs(current_create - float(create_time)) < 0.01

        except (
            psutil.NoSuchProcess,
            psutil.AccessDenied,
            psutil.ZombieProcess,
            OSError,
        ):
            return False

    def _scan_candidates(self) -> list[tuple[int, int, float]]:
        found: list[tuple[int, int, float]] = []

        for proc in psutil.process_iter(["pid", "ppid"]):
            try:
                matches, created = self._matches(proc)

                if matches and created is not None:
                    found.append(
                        (
                            int(proc.pid),
                            int(proc.ppid()),
                            float(created),
                        )
                    )
            except Exception:
                continue

        if not found:
            return []

        candidate_pids = {item[0] for item in found}

        roots = [
            item
            for item in found
            if item[1] not in candidate_pids
        ]

        return roots or found

    def register(self, pid: int) -> bool:
        try:
            proc = psutil.Process(int(pid))
            matches, created = self._matches(proc)

            if not matches or created is None:
                return False

        except Exception:
            return False

        with self._lock:
            self._pid = int(pid)
            self._create_time = float(created)
            self._ownership_verified = True
            self._ambiguous = False
            self._last_activity = time.monotonic()
            self._wake.set()

        return True

    def reconcile_existing(self) -> bool:
        with self._lock:
            pid = self._pid
            created = self._create_time

        if (
            pid is not None
            and created is not None
            and self._validate_owned(pid, created)
        ):
            with self._lock:
                self._ownership_verified = True
                self._ambiguous = False

            return True

        candidates = self._scan_candidates()

        with self._lock:
            if len(candidates) != 1:
                self._pid = None
                self._create_time = None
                self._ownership_verified = False
                self._ambiguous = len(candidates) > 1
                self._wake.set()
                return False

            pid, _ppid, created = candidates[0]
            self._pid = pid
            self._create_time = created
            self._ownership_verified = True
            self._ambiguous = False
            self._last_activity = time.monotonic()
            self._wake.set()

        return True

    def touch(self) -> None:
        with self._lock:
            if self._pid is not None:
                self._last_activity = time.monotonic()

            self._wake.set()

    def task_started(self) -> None:
        with self._lock:
            self._active_tasks += 1
            self._last_activity = time.monotonic()
            self._wake.set()

    def task_finished(self) -> None:
        with self._lock:
            self._active_tasks = max(0, self._active_tasks - 1)
            self._last_activity = time.monotonic()
            self._wake.set()

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return

            self._stop = False
            self._thread = threading.Thread(
                target=self._worker,
                name="LaptopExecutorControlledBrowserLifecycle",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop = True
            self._wake.set()
            thread = self._thread

        if thread and thread.is_alive():
            thread.join(timeout=2.0)

    def snapshot(self) -> dict:
        with self._lock:
            verified = (
                self._pid is not None
                and self._create_time is not None
                and self._ownership_verified
            )

            return {
                "owner": "controlled_browser_lifecycle",
                "pid": self._pid,
                "ownership_verified": bool(verified),
                "ambiguous": bool(self._ambiguous),
                "auto_sleep_enabled": self.auto_sleep_enabled,
                "idle_seconds": self.idle_seconds,
                "active_tasks": self._active_tasks,
            }

    def _worker(self) -> None:
        while True:
            # Clear before calculating the next deadline so a concurrent
            # state change cannot be lost.
            self._wake.clear()

            with self._lock:
                if self._stop:
                    return

                if (
                    not self.auto_sleep_enabled
                    or self._pid is None
                    or self._active_tasks > 0
                ):
                    delay = None

                else:
                    deadline = self._last_activity + self.idle_seconds
                    delay = max(0.0, deadline - time.monotonic())

            if delay is None:
                self._wake.wait()
                continue

            if delay > 0 and self._wake.wait(delay):
                continue

            self._sleep_if_due()

    def _sleep_if_due(self) -> None:
        with self._lock:
            if (
                self._stop
                or not self.auto_sleep_enabled
                or self._pid is None
                or self._create_time is None
                or self._active_tasks > 0
                or (
                    time.monotonic() - self._last_activity
                    < self.idle_seconds
                )
            ):
                return

            pid = self._pid
            created = self._create_time

        # Revalidate PID + create time + Edge name + profile + CDP port
        # immediately before termination. This protects against PID reuse.
        if not self._validate_owned(pid, created):
            with self._lock:
                if self._pid == pid:
                    self._pid = None
                    self._create_time = None
                    self._ownership_verified = False

            return

        self._kill_exact_tree(pid)

        with self._lock:
            if self._pid == pid:
                self._pid = None
                self._create_time = None
                self._ownership_verified = False
                self._last_activity = time.monotonic()

    @staticmethod
    def _kill_exact_tree(pid: int) -> None:
        if os.name != "nt":
            try:
                root=psutil.Process(pid)
                victims=root.children(recursive=True)+[root]
                for child in victims:child.terminate()
                psutil.wait_procs(victims,timeout=5)
            except psutil.Error:pass
            return

        try:
            subprocess.run(
                [
                    "taskkill",
                    "/PID",
                    str(int(pid)),
                    "/T",
                    "/F",
                ],
                creationflags=CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        except Exception:
            pass
