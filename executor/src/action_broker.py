from __future__ import annotations

import json
import os
import threading
import time
import traceback
import uuid

from dataclasses import (
    asdict,
    dataclass,
    field,
)

from enum import Enum

from pathlib import Path

from typing import (
    Any,
    Callable,
)


class ActionExecutionError(RuntimeError):
    """A known adapter failure whose bounded result may be returned to the caller."""
    def __init__(self, message, payload=None):
        super().__init__(message)
        self.payload = payload


# ============================================================
# PERMANENT RUNTIME PATHS
# ============================================================

def get_runtime_dir():
    from platform_support import runtime_dir
    return runtime_dir()


RUNTIME_DIR = (
    get_runtime_dir()
)


BROKER_STATE_FILE = (
    RUNTIME_DIR
    / "action_broker_state.json"
)


TASK_CONTEXT_FILE = (
    RUNTIME_DIR
    / "task_context.json"
)


# ============================================================
# FINAL HARDENING V1.1 - PRIVACY-PRESERVING AUDIT
# FINAL_HARDENING_V1_1_BROKER
# ============================================================

ACTION_AUDIT_FILE = (
    RUNTIME_DIR
    / "action_audit.jsonl"
)

ACTION_AUDIT_MAX_BYTES = (
    2
    * 1024
    * 1024
)

_ACTION_AUDIT_LOCK = (
    threading.RLock()
)


# ============================================================
# CONTEXT LIMITS
# ============================================================

# Keep task context intentionally small.
MAX_CONTEXT_TASKS = 100

# Old inactive task context can be discarded.
TASK_CONTEXT_TTL_SECONDS = (
    24
    * 60
    * 60
)

# Prevent one target/context string from becoming huge.
MAX_CONTEXT_STRING = 1000


# ============================================================
# STATES
# ============================================================

class BrokerState(
    str,
    Enum
):

    READY = "READY"
    BUSY = "BUSY"
    WAITING = "WAITING"
    DEGRADED = "DEGRADED"
    BLOCKED = "BLOCKED"
    RECOVERING = "RECOVERING"
    STOPPED = "STOPPED"


class ActionState(
    str,
    Enum
):

    CREATED = "CREATED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    BLOCKED = "BLOCKED"
    UNKNOWN = "UNKNOWN"


class RiskLevel(
    str,
    Enum
):

    SAFE = "SAFE"
    MODIFY = "MODIFY"
    SENSITIVE = "SENSITIVE"


# ============================================================
# DATA MODELS
# ============================================================

@dataclass
class RetryPolicy:

    max_attempts: int = 1

    retry_delay_seconds: float = 0.5

    retry_on_exception: bool = True


@dataclass
class ActionRequest:

    action: str

    params: dict[
        str,
        Any
    ] = field(
        default_factory=dict
    )

    task_id: str | None = None

    action_id: str | None = None

    target: str | None = None

    explicit_intent: bool = True

    risk_level: RiskLevel = (
        RiskLevel.SAFE
    )

    timeout_seconds: float = 30.0

    created_at: float = field(
        default_factory=time.time
    )


    def normalize(
        self
    ) -> "ActionRequest":

        if not self.task_id:

            self.task_id = str(
                uuid.uuid4()
            )


        if not self.action_id:

            self.action_id = str(
                uuid.uuid4()
            )


        if (
            self.timeout_seconds
            <= 0
        ):

            self.timeout_seconds = 30.0


        return self


@dataclass
class ActionResult:

    ok: bool

    action_id: str

    task_id: str

    action: str

    state: ActionState

    started_at: float

    finished_at: float

    attempts: int = 1

    target: str | None = None

    risk_level: str = (
        RiskLevel.SAFE.value
    )

    data: Any = None

    error: str | None = None

    evidence: dict[
        str,
        Any
    ] = field(
        default_factory=dict
    )

    resources_created: list[
        dict[
            str,
            Any
        ]
    ] = field(
        default_factory=list
    )

    resources_to_keep: list[
        dict[
            str,
            Any
        ]
    ] = field(
        default_factory=list
    )


    def to_dict(
        self
    ) -> dict[
        str,
        Any
    ]:

        data = asdict(
            self
        )

        data[
            "state"
        ] = self.state.value

        return data


@dataclass
class HandlerSpec:

    handler: Callable[
        [
            dict[
                str,
                Any
            ]
        ],
        Any
    ]

    risk_level: RiskLevel = (
        RiskLevel.SAFE
    )

    timeout_seconds: float = 30.0

    retry_policy: RetryPolicy = field(
        default_factory=RetryPolicy
    )

    requires_explicit_intent: bool = False


# ============================================================
# OUTPUT SHAPING
# ============================================================

MAX_TEXT_CHARS = 12_000

MAX_LIST_ITEMS = 100

MAX_DICT_ITEMS = 100


def shape_output(
    value: Any
) -> Any:

    if value is None:

        return None


    if isinstance(
        value,
        str
    ):

        if (
            len(value)
            <= MAX_TEXT_CHARS
        ):

            return value


        head = value[
            :8000
        ]

        tail = value[
            -3000:
        ]


        return (

            head

            + "\n\n"
            + "...[output trimmed by Laptop Executor]..."
            + "\n\n"

            + tail
        )


    if isinstance(
        value,
        list
    ):

        shaped = [

            shape_output(
                item
            )

            for item
            in value[
                :MAX_LIST_ITEMS
            ]
        ]


        if (
            len(value)
            > MAX_LIST_ITEMS
        ):

            shaped.append(

                {
                    "_trimmed_items":
                        len(value)
                        - MAX_LIST_ITEMS
                }
            )


        return shaped


    if isinstance(
        value,
        dict
    ):

        items = list(
            value.items()
        )


        shaped = {

            str(key):
                shape_output(
                    val
                )

            for key, val
            in items[
                :MAX_DICT_ITEMS
            ]
        }


        if (
            len(items)
            > MAX_DICT_ITEMS
        ):

            shaped[
                "_trimmed_keys"
            ] = (

                len(items)
                - MAX_DICT_ITEMS
            )


        return shaped


    return value


# ============================================================
# CONTEXT VALUE SANITIZATION
# ============================================================

def sanitize_context_value(
    value: Any
) -> Any:

    if isinstance(
        value,
        str
    ):

        if (
            len(value)
            > MAX_CONTEXT_STRING
        ):

            return (
                value[
                    :MAX_CONTEXT_STRING
                ]
                + "..."
            )


        return value


    if isinstance(
        value,
        (
            int,
            float,
            bool
        )
    ):

        return value


    if value is None:

        return None


    # Context is metadata only.
    # Avoid storing arbitrary huge objects.
    return str(
        value
    )[
        :MAX_CONTEXT_STRING
    ]


# ============================================================
# PERSISTENT TASK CONTEXT
# ============================================================

from execution_memory import TaskMemory, CompletedResults


class TaskContextStore(TaskMemory):
    def __init__(self):
        super().__init__(TASK_CONTEXT_FILE)


# ============================================================
# RESOURCE REGISTRY
# ============================================================

class ResourceRegistry:

    """
    In-memory resource ownership.

    Later we will add resource cleanup handlers
    for browser tabs, temporary files and workers.
    """

    def __init__(
        self
    ):

        self._lock = (
            threading.RLock()
        )


        self._resources: dict[
            str,
            list[
                dict[
                    str,
                    Any
                ]
            ]
        ] = {}


    def add(
        self,
        task_id: str,
        resource_type: str,
        resource_id: str,
        temporary: bool = True,
        metadata: dict[
            str,
            Any
        ] | None = None,
    ) -> dict[
        str,
        Any
    ]:

        item = {

            "type":
                resource_type,

            "id":
                resource_id,

            "temporary":
                temporary,

            "metadata":
                metadata
                or {},

            "created_at":
                time.time(),
        }


        with self._lock:

            self._resources.setdefault(
                task_id,
                []
            ).append(
                item
            )


        return dict(
            item
        )


    def list(
        self,
        task_id: str
    ) -> list[
        dict[
            str,
            Any
        ]
    ]:

        with self._lock:

            return [

                dict(
                    item
                )

                for item
                in self._resources.get(
                    task_id,
                    []
                )
            ]


    def mark_keep(
        self,
        task_id: str,
        resource_type: str,
        resource_id: str,
    ):

        with self._lock:

            for item in (
                self._resources.get(
                    task_id,
                    []
                )
            ):

                if (
                    item[
                        "type"
                    ]
                    == resource_type
                    and
                    item[
                        "id"
                    ]
                    == resource_id
                ):

                    item[
                        "temporary"
                    ] = False


# ============================================================
# ACTION BROKER
# ============================================================

class ActionBroker:

    """
    GPT remains the reasoning brain.

    Broker responsibilities:
      - bounded concurrency
      - risk checks
      - explicit-intent checks
      - duplicate-action protection
      - persistent short task context
      - resource ownership
      - bounded retries
      - timeouts
      - concise result shaping
    """

    def __init__(
        self,
        max_concurrent_actions: int = 1
    ):

        self._handlers: dict[
            str,
            HandlerSpec
        ] = {}


        self._state = (
            BrokerState.READY
        )


        self._state_lock = (
            threading.RLock()
        )


        self._execution_slots = (
            threading.BoundedSemaphore(

                max(
                    1,
                    max_concurrent_actions
                )
            )
        )


        self._results_lock = (
            threading.RLock()
        )


        self._uncertain_lock = (
            threading.RLock()
        )

        self._uncertain_workers: set[str] = set()


        self._completed_results = CompletedResults()

        self.context = (
            TaskContextStore()
        )


        self.resources = (
            ResourceRegistry()
        )


        self._write_state()


    # ========================================================
    # REGISTER
    # ========================================================

    def register(
        self,
        action: str,
        handler: Callable[
            [
                dict[
                    str,
                    Any
                ]
            ],
            Any
        ],
        *,
        risk_level: RiskLevel = RiskLevel.SAFE,
        timeout_seconds: float = 30.0,
        retry_policy: RetryPolicy | None = None,
        requires_explicit_intent: bool = False,
    ):

        action = action.strip()


        if not action:

            raise ValueError(
                "Action name cannot be empty"
            )


        self._handlers[
            action
        ] = HandlerSpec(

            handler=(
                handler
            ),

            risk_level=(
                risk_level
            ),

            timeout_seconds=(
                timeout_seconds
            ),

            retry_policy=(

                retry_policy

                if retry_policy
                is not None

                else RetryPolicy()
            ),

            requires_explicit_intent=(
                requires_explicit_intent
            ),
        )


        self._write_state()


    # ========================================================
    # STATE
    # ========================================================

    @property
    def state(
        self
    ) -> BrokerState:

        with self._state_lock:

            return (
                self._state
            )


    def _set_state(
        self,
        state: BrokerState
    ):

        with self._state_lock:

            self._state = (
                state
            )


        self._write_state()


    def _write_state(
        self
    ):

        try:

            BROKER_STATE_FILE.write_text(

                json.dumps(

                    {
                        "state":
                            self._state.value,

                        "registered_actions":
                            sorted(
                                self._handlers.keys()
                            ),

                        "persistent_context":
                            True,

                        "updated_at":
                            time.time(),
                    },

                    indent=2
                ),

                encoding="utf-8"
            )


        except Exception:
            pass


    # ========================================================
    # EXECUTE
    # ========================================================

    def execute(
        self,
        request: ActionRequest
    ) -> ActionResult:

        request.normalize()


        assert (
            request.action_id
            is not None
        )


        assert (
            request.task_id
            is not None
        )


        # ----------------------------------------------------
        # DUPLICATE PROTECTION
        # ----------------------------------------------------

        with self._results_lock:

            existing = (
                self._completed_results.get(
                    request.action_id
                )
            )


            if existing is not None:

                return existing


        spec = self._handlers.get(
            request.action
        )


        # ----------------------------------------------------
        # UNSUPPORTED
        # ----------------------------------------------------

        if spec is None:

            now = time.time()


            result = ActionResult(

                ok=False,

                action_id=(
                    request.action_id
                ),

                task_id=(
                    request.task_id
                ),

                action=(
                    request.action
                ),

                state=(
                    ActionState.BLOCKED
                ),

                started_at=now,

                finished_at=now,

                target=(
                    request.target
                ),

                risk_level=(
                    request
                    .risk_level
                    .value
                ),

                error=(
                    "Unsupported action: "
                    f"{request.action}"
                ),
            )


            self._remember_result(
                result
            )


            return result


        effective_risk = (
            spec.risk_level
        )


        # ----------------------------------------------------
        # EXPLICIT INTENT CHECK
        # ----------------------------------------------------

        if (
            spec.requires_explicit_intent
            and
            not request.explicit_intent
        ):

            now = time.time()


            result = ActionResult(

                ok=False,

                action_id=(
                    request.action_id
                ),

                task_id=(
                    request.task_id
                ),

                action=(
                    request.action
                ),

                state=(
                    ActionState.BLOCKED
                ),

                started_at=now,

                finished_at=now,

                target=(
                    request.target
                ),

                risk_level=(
                    effective_risk.value
                ),

                error=(
                    "Action requires "
                    "explicit user intent."
                ),
            )


            self._remember_result(
                result
            )


            return result


        request.timeout_seconds = min(

            request.timeout_seconds,

            spec.timeout_seconds
        )


        acquired = (
            self._execution_slots.acquire(

                timeout=(
                    request.timeout_seconds
                )
            )
        )


        if not acquired:

            now = time.time()


            result = ActionResult(

                ok=False,

                action_id=(
                    request.action_id
                ),

                task_id=(
                    request.task_id
                ),

                action=(
                    request.action
                ),

                state=(
                    ActionState.TIMED_OUT
                ),

                started_at=now,

                finished_at=now,

                target=(
                    request.target
                ),

                risk_level=(
                    effective_risk.value
                ),

                error=(
                    "Executor is busy."
                ),
            )


            self._remember_result(
                result
            )


            return result


        started_at = (
            time.time()
        )


        try:

            self._set_state(
                BrokerState.BUSY
            )


            # ------------------------------------------------
            # PERSIST TASK CONTEXT
            # ------------------------------------------------

            context_values = {

                "last_action":
                    request.action,

                "current_action_id":
                    request.action_id,
            }


            if request.target:

                context_values[
                    "last_target"
                ] = request.target


            self.context.update(

                request.task_id,

                **context_values
            )


            attempts = 0

            final_data = None

            last_error = None


            max_attempts = max(

                1,

                spec
                .retry_policy
                .max_attempts
            )


            # Consequential actions should not be
            # blindly retried.
            if (
                effective_risk
                == RiskLevel.SENSITIVE
            ):

                max_attempts = 1


            for attempt_index in range(
                max_attempts
            ):

                attempts = (
                    attempt_index
                    + 1
                )


                (
                    success,
                    data,
                    error,
                    timed_out,

                ) = (
                    self._run_handler_with_timeout(

                        spec.handler,

                        request.params,

                        request.timeout_seconds
                    )
                )


                if success:

                    final_data = data

                    last_error = None

                    break


                final_data = data
                last_error = (
                    error
                )


                if timed_out:

                    break


                if (
                    not
                    spec
                    .retry_policy
                    .retry_on_exception

                    or

                    attempts
                    >= max_attempts
                ):

                    break


                time.sleep(

                    max(

                        0.0,

                        spec
                        .retry_policy
                        .retry_delay_seconds
                    )
                )


            finished_at = (
                time.time()
            )


            # ------------------------------------------------
            # SUCCESS
            # ------------------------------------------------

            if last_error is None:

                result = ActionResult(

                    ok=True,

                    action_id=(
                        request.action_id
                    ),

                    task_id=(
                        request.task_id
                    ),

                    action=(
                        request.action
                    ),

                    state=(
                        ActionState.SUCCEEDED
                    ),

                    started_at=(
                        started_at
                    ),

                    finished_at=(
                        finished_at
                    ),

                    attempts=(
                        attempts
                    ),

                    target=(
                        request.target
                    ),

                    risk_level=(
                        effective_risk.value
                    ),

                    data=(
                        shape_output(
                            final_data
                        )
                    ),

                    evidence={

                        "duration_ms":
                            round(

                                (
                                    finished_at
                                    - started_at
                                )
                                * 1000
                            )
                    },

                    resources_created=(
                        self.resources.list(
                            request.task_id
                        )
                    ),

                    resources_to_keep=[

                        item

                        for item
                        in self.resources.list(
                            request.task_id
                        )

                        if not item.get(
                            "temporary",
                            True
                        )
                    ],
                )


                self.context.update(

                    request.task_id,

                    last_successful_action=(
                        request.action
                    ),

                    last_action_id=(
                        request.action_id
                    ),
                )


            # ------------------------------------------------
            # FAILURE
            # ------------------------------------------------

            else:

                timed_out_state = (

                    "timed out"

                    in
                    last_error.lower()
                )


                result = ActionResult(

                    ok=False,

                    action_id=(
                        request.action_id
                    ),

                    task_id=(
                        request.task_id
                    ),

                    action=(
                        request.action
                    ),

                    state=(

                        ActionState.TIMED_OUT

                        if timed_out_state

                        else ActionState.FAILED
                    ),

                    started_at=(
                        started_at
                    ),

                    finished_at=(
                        finished_at
                    ),

                    attempts=(
                        attempts
                    ),

                    target=(
                        request.target
                    ),

                    risk_level=(
                        effective_risk.value
                    ),

                    data=shape_output(final_data),

                    error=(
                        shape_output(
                            last_error
                        )
                    ),

                    evidence={

                        "duration_ms":
                            round(

                                (
                                    finished_at
                                    - started_at
                                )
                                * 1000
                            )
                    },

                    resources_created=(
                        self.resources.list(
                            request.task_id
                        )
                    ),
                )


                self.context.update(

                    request.task_id,

                    last_failed_action=(
                        request.action
                    ),

                    last_action_id=(
                        request.action_id
                    ),
                )


            self._remember_result(
                result
            )


            return result


        finally:

            self._execution_slots.release()


            self._set_state(
                BrokerState.READY
            )


    # ========================================================
    # HANDLER TIMEOUT
    # ========================================================

    def _run_handler_with_timeout(
        self,
        handler: Callable[
            [
                dict[
                    str,
                    Any
                ]
            ],
            Any
        ],
        params: dict[
            str,
            Any
        ],
        timeout_seconds: float,
    ) -> tuple[
        bool,
        Any,
        str | None,
        bool
    ]:

        # A previous handler that timed out is allowed to finish,
        # but no new executor action is started concurrently with
        # that uncertain work. This contains duplicate side effects
        # without pretending Python threads are cancellable.
        with self._uncertain_lock:

            if self._uncertain_workers:

                return (

                    False,

                    None,

                    (
                        "Previous action timed out "
                        "and may still be running; "
                        "execution is temporarily blocked "
                        "until that handler finishes."
                    ),

                    True,
                )


        result_box: dict[
            str,
            Any
        ] = {}


        done = (
            threading.Event()
        )


        worker_token = str(
            uuid.uuid4()
        )


        timeout_state = {
            "timed_out":
                False
        }


        def target():

            try:

                result_box[
                    "data"
                ] = handler(
                    params
                )


                result_box[
                    "ok"
                ] = True


            except Exception as exc:

                if isinstance(exc, ActionExecutionError):
                    result_box["data"] = exc.payload

                result_box[
                    "ok"
                ] = False


                result_box[
                    "error"
                ] = (

                    f"{type(exc).__name__}: "
                    f"{exc}"
                )


                result_box[
                    "traceback"
                ] = (
                    traceback.format_exc()
                )


            finally:

                done.set()


                with self._uncertain_lock:

                    if timeout_state[
                        "timed_out"
                    ]:

                        self._uncertain_workers.discard(
                            worker_token
                        )


        worker = (
            threading.Thread(

                target=target,

                daemon=True,

                name=(
                    "LaptopExecutorAction-"
                    + worker_token[:8]
                ),
            )
        )


        worker.start()


        completed = done.wait(
            timeout_seconds
        )


        if not completed:

            # Race-safe uncertainty registration:
            # if the worker completed immediately after wait()
            # returned False, there is nothing left to contain.
            with self._uncertain_lock:

                timeout_state[
                    "timed_out"
                ] = True


                if not done.is_set():

                    self._uncertain_workers.add(
                        worker_token
                    )


            return (

                False,

                None,

                (
                    "Action timed out "
                    f"after "
                    f"{timeout_seconds:.1f}s"
                ),

                True,
            )


        if result_box.get(
            "ok"
        ):

            return (

                True,

                result_box.get(
                    "data"
                ),

                None,

                False,
            )


        return (

            False,

            result_box.get("data"),

            result_box.get(
                "error",
                "Unknown executor error"
            ),

            False,
        )


    # ========================================================
    # RESULT CACHE
    # ========================================================

    def _append_audit(
        self,
        result: ActionResult
    ):

        # Intentionally excludes params, targets, data, clipboard
        # contents, commands and full error strings.
        entry = {

            "timestamp":
                time.time(),

            "action_id":
                result.action_id,

            "task_id":
                result.task_id,

            "action":
                result.action,

            "state":
                result.state.value,

            "ok":
                result.ok,

            "risk_level":
                result.risk_level,

            "attempts":
                result.attempts,

            "duration_ms":
                round(
                    max(
                        0.0,
                        (
                            result.finished_at
                            - result.started_at
                        )
                        * 1000
                    )
                ),

            "outcome_uncertain":
                bool(
                    result.evidence.get(
                        "outcome_uncertain",
                        False
                    )
                ),

            "error_present":
                bool(
                    result.error
                ),

            "resource_count":
                len(
                    result.resources_created
                ),
        }


        try:

            with _ACTION_AUDIT_LOCK:

                if (
                    ACTION_AUDIT_FILE.exists()
                    and
                    ACTION_AUDIT_FILE.stat().st_size
                    > ACTION_AUDIT_MAX_BYTES
                ):

                    rotated = (
                        ACTION_AUDIT_FILE
                        .with_name(
                            ACTION_AUDIT_FILE.name
                            + ".1"
                        )
                    )


                    try:
                        rotated.unlink(
                            missing_ok=True
                        )

                    except Exception:
                        pass


                    ACTION_AUDIT_FILE.replace(
                        rotated
                    )


                with ACTION_AUDIT_FILE.open(
                    "a",
                    encoding="utf-8"
                ) as handle:

                    handle.write(
                        json.dumps(
                            entry,
                            separators=(
                                ",",
                                ":"
                            ),
                        )
                        + "\n"
                    )


        except Exception:

            # Audit failure must never crash an executor action.
            pass


    def _remember_result(
        self,
        result: ActionResult
    ):

        if (
            result.state
            == ActionState.TIMED_OUT
            and
            isinstance(
                result.error,
                str
            )
            and
            result.error.startswith(
                "Action timed out "
            )
        ):

            result.evidence[
                "outcome_uncertain"
            ] = True

            result.evidence[
                "handler_may_still_be_running"
            ] = True


        with self._results_lock:
            self._completed_results.remember(result)


        self._append_audit(
            result
        )


# ============================================================
# SELF TEST
# ============================================================

if __name__ == "__main__":

    broker = ActionBroker(
        max_concurrent_actions=1
    )


    def ping_handler(
        params
    ):

        return {

            "message":
                "pong",

            "received":
                params,
        }


    broker.register(

        "broker_ping",

        ping_handler,

        risk_level=(
            RiskLevel.SAFE
        ),

        timeout_seconds=3,

        retry_policy=RetryPolicy(
            max_attempts=1
        ),
    )


    request = ActionRequest(

        action="broker_ping",

        params={
            "hello":
                "world"
        },

        task_id=(
            "persistent-context-self-test"
        ),

        target=(
            "self-test"
        ),
    )


    result = broker.execute(
        request
    )


    print(

        json.dumps(

            {
                "result":
                    result.to_dict(),

                "persisted_context":
                    broker.context.get(
                        "persistent-context-self-test"
                    ),

                "context_file":
                    str(
                        TASK_CONTEXT_FILE
                    ),
            },

            indent=2
        )
    )