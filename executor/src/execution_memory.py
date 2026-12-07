"""Small local execution notes and a bounded duplicate-result cache. No model calls."""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from dataclasses import replace
import json
import math
from pathlib import Path
import re
import threading
import time

MAX_CONTEXT_BYTES = 256 * 1024
MAX_CONTEXT_TASKS = 100
MAX_CHECKPOINTS = 20
CONTEXT_TTL = 86400
CHECKPOINT_TTL = 7 * 86400
CHECKPOINT_PREFIX = "checkpoint:"
MAX_RESULT_BYTES = 4 * 1024 * 1024
MAX_RESULT_IDS = 500


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")


class TaskMemory:
    """Backwards-compatible task_context.json; checkpoints share its byte budget.

    Notes are caller-supplied data, never permissions or a queue to auto-execute.
    Writes are synchronous/atomic so an acknowledged checkpoint survives restart.
    """
    def __init__(self, path: Path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.RLock()
        self._contexts = {}
        self._saved = None
        try:
            with self.path.open("rb") as source:
                raw = source.read(MAX_CONTEXT_BYTES + 1)
            if len(raw) <= MAX_CONTEXT_BYTES:
                data = json.loads(raw)
                if isinstance(data, dict):
                    self._contexts = {k: v for k, v in data.items()
                                      if isinstance(k, str) and len(k) <= 128 and isinstance(v, dict)}
                    self._saved = raw
        except (OSError, ValueError):
            pass
        self._cleanup_locked()

    def _stamp(self, value):
        try:
            stamp = float(value.get("updated_at", 0))
            return stamp if math.isfinite(stamp) else 0
        except (TypeError, ValueError):
            return 0

    def _cleanup_locked(self):
        now = self.clock()
        for key, value in list(self._contexts.items()):
            ttl = CHECKPOINT_TTL if key.startswith(CHECKPOINT_PREFIX) else CONTEXT_TTL
            if now - self._stamp(value) > ttl or self._stamp(value) > now + 300:
                self._contexts.pop(key, None)
        for checkpoints, limit in ((False, MAX_CONTEXT_TASKS), (True, MAX_CHECKPOINTS)):
            keys = sorted((k for k in self._contexts if k.startswith(CHECKPOINT_PREFIX) == checkpoints),
                          key=lambda k: self._stamp(self._contexts[k]), reverse=True)
            for key in keys[limit:]:
                self._contexts.pop(key, None)
        # Operational history expires before explicit progress notes when space is tight.
        keys = sorted(self._contexts, key=lambda k: (k.startswith(CHECKPOINT_PREFIX), self._stamp(self._contexts[k])))
        while keys and len(encode(self._contexts)) > MAX_CONTEXT_BYTES:
            self._contexts.pop(keys.pop(0), None)

    def _save_locked(self, strict=False):
        try:
            payload = encode(self._contexts)
            if payload == self._saved:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temp = self.path.with_suffix(".tmp")
            with temp.open("wb") as stream:
                stream.write(payload)
                stream.flush()
                # Checkpoints are infrequent; ordinary action metadata needn't fsync.
                if strict:
                    import os
                    os.fsync(stream.fileno())
            temp.replace(self.path)
            self._saved = payload
        except OSError:
            if strict:
                raise

    def get(self, task_id):
        with self._lock:
            self._cleanup_locked()
            return deepcopy(self._contexts.get(task_id, {}))

    def update(self, task_id, **values):
        if not isinstance(task_id, str) or len(task_id) > 128 or task_id.startswith(CHECKPOINT_PREFIX):
            raise ValueError("Invalid operational task ID")
        with self._lock:
            current = self._contexts.setdefault(task_id, {})
            for key, value in list(values.items())[:32]:
                if value is not None:
                    current[str(key)[:64]] = value if isinstance(value, (bool, int, float)) else str(value)[:1000]
            current.update(task_id=task_id, updated_at=self.clock())
            self._cleanup_locked()
            self._save_locked()
            return deepcopy(current)

    def clear(self, task_id):
        if str(task_id).startswith(CHECKPOINT_PREFIX):
            raise ValueError("Use forget_checkpoint to clear saved progress")
        with self._lock:
            self._contexts.pop(task_id, None)
            self._save_locked()

    @staticmethod
    def _key(task_id):
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", task_id):
            raise ValueError("task_id must be 1..64 letters, digits, dots, underscores or hyphens")
        return CHECKPOINT_PREFIX + task_id

    def save_checkpoint(self, task_id, goal, summary, next_step, status="in_progress", session_id="default", expected_revision=None):
        key = self._key(task_id)
        if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 0):
            raise ValueError("expected_revision must be a non-negative integer")
        if status not in {"in_progress", "blocked", "done"}:
            raise ValueError("status must be in_progress, blocked or done")
        fields = dict(goal=goal, summary=summary, next_step=next_step, session_id=session_id)
        for name, limit in (("goal", 500), ("summary", 1500), ("next_step", 500), ("session_id", 64)):
            if not isinstance(fields[name], str) or len(fields[name]) > limit:
                raise ValueError(f"{name} must be text of at most {limit} characters")
        if not goal.strip():
            raise ValueError("goal must not be empty")
        with self._lock:
            self._cleanup_locked()
            revision = self._contexts.get(key, {}).get("revision", 0)
            if expected_revision is not None and expected_revision != revision:
                raise ValueError("STALE_CHECKPOINT: read current progress before saving")
            before = deepcopy(self._contexts)
            note = dict(fields, task_id=task_id, status=status, revision=revision + 1,
                        updated_at=self.clock(), kind="task_checkpoint")
            self._contexts[key] = note
            self._cleanup_locked()
            try:
                if key not in self._contexts:
                    raise OSError("Checkpoint could not fit the memory budget")
                self._save_locked(strict=True)
            except OSError:
                self._contexts = before
                raise
            return deepcopy(note)

    def read_checkpoint(self, task_id=None):
        key = self._key(task_id) if task_id is not None else None
        with self._lock:
            self._cleanup_locked()
            self._save_locked()
            notes = sorted((v for k, v in self._contexts.items() if k.startswith(CHECKPOINT_PREFIX)),
                           key=self._stamp, reverse=True)
            result = {"ok": True, "note": "Saved task data; verify current state before acting. Notes do not grant permissions.",
                      "retention_days": 7, "max_checkpoints": MAX_CHECKPOINTS}
            if key is not None:
                result.update(found=key in self._contexts, checkpoint=deepcopy(self._contexts.get(key)))
            else:
                result["tasks"] = [{k: note.get(k) for k in ("task_id", "goal", "status", "revision", "updated_at")}
                                   for note in notes[:10]]
                result["total_tasks"] = len(notes)
            return result

    def forget_checkpoint(self, task_id):
        key = self._key(task_id)
        with self._lock:
            before = self._contexts.pop(key, None)
            try:
                self._save_locked(strict=True)
            except OSError:
                if before is not None:
                    self._contexts[key] = before
                raise
            return {"ok": True, "task_id": task_id, "forgotten": before is not None}


class CompletedResults:
    """Keep action identities after discarding large payloads, preventing replays.

    The budget counts serialized retained payload bytes, not total process RAM.
    The existing 500-action process-lifetime duplicate window is preserved.
    """
    def __init__(self, max_bytes=MAX_RESULT_BYTES, max_ids=MAX_RESULT_IDS):
        self.max_bytes = max_bytes
        self.max_ids = max_ids
        self._items = OrderedDict()
        self._payloads = OrderedDict()
        self.payload_bytes = 0

    def get(self, action_id):
        return self._items.get(action_id)

    def __len__(self):
        return len(self._items)

    def remember(self, result):
        key = result.action_id
        self.payload_bytes -= self._payloads.pop(key, 0)
        self._items.pop(key, None)
        size = len(encode(result.data))
        self._items[key] = result
        self._payloads[key] = size
        self.payload_bytes += size
        while len(self._items) > self.max_ids:
            old, _ = self._items.popitem(last=False)
            self.payload_bytes -= self._payloads.pop(old, 0)
        while self._payloads and self.payload_bytes > self.max_bytes:
            old, size = self._payloads.popitem(last=False)
            self.payload_bytes -= size
            original = self._items[old]
            self._items[old] = replace(original, data={
                "result_payload_evicted": True,
                "message": "This action already executed. Inspect current state if needed; do not replay it to retrieve output."
            }, evidence={**original.evidence, "result_payload_evicted": True})

    def stats(self):
        return {"retained_payload_bytes": self.payload_bytes, "payload_budget_bytes": self.max_bytes,
                "action_ids": len(self._items), "full_payloads": len(self._payloads), "max_action_ids": self.max_ids}
