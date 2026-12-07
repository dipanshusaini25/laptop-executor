from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import bridge_client as bridge

from action_broker import (
    ActionExecutionError,
    ActionBroker,
    ActionRequest,
    RetryPolicy,
    RiskLevel,
)


BROKER = ActionBroker(
    max_concurrent_actions=1
)


from platform_support import runtime_dir
RUNTIME_DIR = runtime_dir()

REFERENCE_CONTEXT_FILE = (
    RUNTIME_DIR
    / "operational_references.json"
)


MAX_REFERENCE_TASKS = 100

REFERENCE_TTL_SECONDS = (
    2 * 60 * 60
)

MAX_REFERENCES = 40
MAX_REFERENCE_TEXT = 160
MAX_REFERENCE_URL = 800


REFERENCE_ELEMENT_KEYS = {
    "last_elements",
    "element_count",
    "element_reference_rule",
    "elements_source_url",
    "elements_source_title",
    "elements_source_tab_index",
    "elements_captured_at",
    "references_valid",
    "last_resolved_position",
    "last_resolved_reference",
}


REFERENCE_INVALIDATING_ACTIONS = {
    "music_search", "music_play",
    "browser_start",
    "browser_open",
    "browser_back",
    "browser_forward",
    "browser_reload",
    "browser_click_text",
    "browser_click_selector",
    "browser_fill",
    "browser_type",
    "browser_press",
    "browser_scroll",
    "browser_new_tab",
    "browser_switch_tab",
    "browser_close_tab",
    "browser_close",

    "browser_click_smart",
    "browser_hover",
    "browser_check",
    "browser_select",
    "browser_switch_tab_match",
    "browser_download_click",
    "browser_dialog_click",

}


class OperationalReferenceStore:

    def __init__(self):

        self._lock = threading.RLock()

        self._data: dict[
            str,
            dict[str, Any]
        ] = {}

        self._load()


    def _load(self):

        with self._lock:

            if not REFERENCE_CONTEXT_FILE.exists():

                self._data = {}

                return


            try:

                loaded = json.loads(
                    REFERENCE_CONTEXT_FILE.read_text(
                        encoding="utf-8"
                    )
                )

                if isinstance(
                    loaded,
                    dict
                ):
                    self._data = loaded

                else:
                    self._data = {}


            except Exception:

                self._data = {}


            self._cleanup_locked()


    def _save_locked(self):

        try:

            temp_file = (
                REFERENCE_CONTEXT_FILE
                .with_suffix(".tmp")
            )

            temp_file.write_text(

                json.dumps(
                    self._data,
                    indent=2,
                    ensure_ascii=False
                ),

                encoding="utf-8"
            )

            temp_file.replace(
                REFERENCE_CONTEXT_FILE
            )

        except Exception:

            pass


    def _cleanup_locked(self):

        now = time.time()

        expired = []


        for task_id, data in self._data.items():

            try:

                updated_at = float(
                    data.get(
                        "updated_at",
                        0
                    )
                )

            except Exception:

                updated_at = 0


            if (
                now - updated_at
                > REFERENCE_TTL_SECONDS
            ):

                expired.append(
                    task_id
                )


        for task_id in expired:

            self._data.pop(
                task_id,
                None
            )


        if (
            len(self._data)
            > MAX_REFERENCE_TASKS
        ):

            ordered = sorted(

                self._data.items(),

                key=lambda item:
                    float(
                        item[1].get(
                            "updated_at",
                            0
                        )
                    ),

                reverse=True
            )

            self._data = dict(
                ordered[
                    :MAX_REFERENCE_TASKS
                ]
            )


    def get(
        self,
        task_id: str
    ) -> dict[str, Any]:

        with self._lock:

            self._cleanup_locked()

            return dict(
                self._data.get(
                    task_id,
                    {}
                )
            )


    def update(
        self,
        task_id: str,
        **values: Any
    ) -> dict[str, Any]:

        with self._lock:

            current = (
                self._data.setdefault(
                    task_id,
                    {}
                )
            )


            for key, value in values.items():

                if value is not None:

                    current[key] = value


            if (
                current.get(
                    "references_valid"
                )
                is True
            ):

                current.pop(
                    "references_invalidated_by",
                    None
                )

                current.pop(
                    "references_invalidated_at",
                    None
                )


            current[
                "task_id"
            ] = task_id

            current[
                "updated_at"
            ] = time.time()


            self._cleanup_locked()

            self._save_locked()

            return dict(
                current
            )


    def invalidate_elements(
        self,
        task_id: str,
        *,
        reason: str,
    ) -> dict[str, Any]:

        with self._lock:

            current = (
                self._data.setdefault(
                    task_id,
                    {}
                )
            )


            for key in REFERENCE_ELEMENT_KEYS:

                current.pop(
                    key,
                    None
                )


            current[
                "task_id"
            ] = task_id

            current[
                "references_valid"
            ] = False

            current[
                "references_invalidated_by"
            ] = (
                _small_text(
                    reason,
                    120
                )
                or
                "unknown"
            )

            current[
                "references_invalidated_at"
            ] = time.time()

            current[
                "updated_at"
            ] = time.time()


            self._cleanup_locked()

            self._save_locked()

            return dict(
                current
            )


REFERENCES = (
    OperationalReferenceStore()
)


# ============================================================
# ACTION GROUPS
# ============================================================

INTERNAL_ACTIONS = {
    "broker_context",
    "broker_resolve_reference",
}


SAFE_ACTIONS = {
    "task_resume",
    "session_status",

    "read_file",
    "list_files",

    "file_info",
    "search_files",
    "list_trash",
    "recent_downloads",

    "clipboard_read",

    "mouse_position",
    "take_screenshot",
    "get_processes",

    "browser_current",
    "browser_text",
    "browser_elements",
    "browser_tabs",
    "browser_screenshot",

    "desktop_info",
    "window_list",
    "window_active",

    "browser_metadata",
    "browser_find",
    "browser_wait",
    "browser_element_state",
    "browser_evaluate_safe",

    "system_info",
    "disk_info",
    "battery_info",
    "process_list",
    "process_info",
    "document_info",
    "pdf_extract",
    "docx_extract",
    "xlsx_preview",
    "image_info",

}


MODIFY_ACTIONS = {
    "task_checkpoint", "task_forget",
    "close_session", "music_search", "music_play",

    "write_file",

    "create_directory",
    "copy_path",
    "move_path",
    "rename_path",
    "trash_path",
    "restore_trash",

    "clipboard_write",
    "clipboard_clear",

    "open_url",
    "open_app",

    "click",
    "mouse_move",
    "type_text",
    "hotkey",

    "browser_start",
    "browser_open",

    "browser_back",
    "browser_forward",
    "browser_reload",

    "browser_click_text",
    "browser_click_selector",

    "browser_fill",
    "browser_type",
    "browser_press",
    "browser_scroll",

    "browser_new_tab",
    "browser_switch_tab",
    "browser_close_tab",
    "browser_close",

    "window_focus",
    "window_minimize",
    "window_maximize",
    "window_restore",
    "window_move_resize",
    "window_close",
    "mouse_double_click",
    "mouse_scroll",
    "key_press",

    "browser_click_smart",
    "browser_hover",
    "browser_check",
    "browser_select",
    "browser_switch_tab_match",
    "browser_download_click",
    "browser_dialog_click",

    "process_launch",
    "image_transform",

}


SENSITIVE_ACTIONS = {
    "run_command",

    "process_terminate",

}


ALL_ACTIONS = (
    INTERNAL_ACTIONS
    | SAFE_ACTIONS
    | MODIFY_ACTIONS
    | SENSITIVE_ACTIONS
)


# ============================================================
# SMALL VALUE HELPERS
# ============================================================

def _small_text(
    value: Any,
    limit: int = MAX_REFERENCE_TEXT
) -> str | None:

    if value is None:

        return None


    text = str(
        value
    ).strip()


    if not text:

        return None


    return text[
        :limit
    ]


def _small_url(
    value: Any
) -> str | None:

    return _small_text(
        value,
        MAX_REFERENCE_URL
    )


# ============================================================
# INTERNAL ACTION IDENTIFICATION
# ============================================================

def is_internal_action(
    action: str
) -> bool:

    return (
        action
        in INTERNAL_ACTIONS
    )


# ============================================================
# INTERNAL RESULT
# ============================================================

def _internal_result(
    *,
    ok: bool,
    action: str,
    action_id: str,
    task_id: str,
    started_at: float,
    data: Any = None,
    error: str | None = None,
    code: str | None = None,
    attempts: int = 1,
) -> dict[str, Any]:

    finished_at = (
        time.time()
    )


    result = {

        "ok":
            ok,

        "action_id":
            action_id,

        "task_id":
            task_id,

        "action":
            action,

        "state":
            (
                "SUCCEEDED"
                if ok
                else "BLOCKED"
            ),

        "started_at":
            started_at,

        "finished_at":
            finished_at,

        "attempts":
            attempts,

        "target":
            f"task:{task_id}",

        "risk_level":
            RiskLevel.SAFE.value,

        "data":
            data,

        "error":
            error,

        "evidence": {

            "duration_ms":
                round(
                    (
                        finished_at
                        - started_at
                    )
                    * 1000
                ),

            "execution":
                "broker_internal",

            "agent_required":
                False,

            "browser_required":
                False,
        },

        "resources_created":
            [],

        "resources_to_keep":
            [],
    }


    if code:

        result[
            "code"
        ] = code


    return result


# ============================================================
# REFERENCE RESOLUTION
# ============================================================

def _resolve_reference(
    task_id: str,
    params: dict[str, Any],
) -> tuple[
    bool,
    dict[str, Any] | None,
    str | None,
    str | None,
]:

    position = params.get(
        "position"
    )


    if (
        isinstance(
            position,
            bool
        )
        or
        not isinstance(
            position,
            int
        )
    ):

        return (
            False,
            None,
            "INVALID_POSITION",
            (
                "Reference position must be "
                "a positive integer."
            ),
        )


    if position < 1:

        return (
            False,
            None,
            "INVALID_POSITION",
            (
                "Human reference positions "
                "start at 1."
            ),
        )


    reference_context = (
        REFERENCES.get(
            task_id
        )
    )


    if (
        reference_context.get(
            "references_valid"
        )
        is False
    ):

        invalidated_by = (

            _small_text(
                reference_context.get(
                    "references_invalidated_by"
                ),
                120
            )

            or

            "browser context change"
        )


        return (
            False,
            None,
            "STALE_REFERENCES",
            (
                "Stored browser element references "
                f"were invalidated by {invalidated_by}. "
                "Run browser_elements again before "
                "using a numbered reference."
            ),
        )


    elements = (
        reference_context.get(
            "last_elements"
        )
    )


    if (
        not isinstance(
            elements,
            list
        )
        or
        not elements
    ):

        return (
            False,
            None,
            "NO_REFERENCES",
            (
                "No current element references "
                "exist for this task. "
                "Run browser_elements first."
            ),
        )


    if (
        reference_context.get(
            "references_valid"
        )
        is not True
    ):

        REFERENCES.invalidate_elements(
            task_id,
            reason=(
                "unversioned_reference_context"
            )
        )


        return (
            False,
            None,
            "STALE_REFERENCES",
            (
                "Stored browser element references "
                "do not have current page provenance. "
                "Run browser_elements again before "
                "using a numbered reference."
            ),
        )


    source_url = _small_url(

        reference_context.get(
            "elements_source_url"
        )
    )


    current_url = _small_url(

        reference_context.get(
            "last_url"
        )
    )


    if (
        source_url
        and
        current_url
        and
        source_url != current_url
    ):

        REFERENCES.invalidate_elements(
            task_id,
            reason="page_url_changed"
        )


        return (
            False,
            None,
            "STALE_REFERENCES",
            (
                "Stored browser element references "
                "belong to a different page. "
                "Run browser_elements again before "
                "using a numbered reference."
            ),
        )


    selected = None


    for element in elements:

        if not isinstance(
            element,
            dict
        ):

            continue


        if (
            element.get(
                "position"
            )
            == position
        ):

            selected = dict(
                element
            )

            break


    if selected is None:

        return (
            False,
            None,
            "REFERENCE_NOT_FOUND",
            (
                f"Reference position {position} "
                f"does not exist. "
                f"Available positions: "
                f"1-{len(elements)}."
            ),
        )


    recommended_action = None


    href = _small_url(
        selected.get(
            "href"
        )
    )


    text = _small_text(
        selected.get(
            "text"
        )
    )


    if href:

        recommended_action = {

            "action":
                "browser_open",

            "params": {

                "url":
                    href
            },
        }


    elif text:

        recommended_action = {

            "action":
                "browser_click_text",

            "params": {

                "text":
                    text
            },
        }


    resolved = {

        "position":
            position,

        "reference":
            selected,

        "recommended_action":
            recommended_action,

        "rule":
            (
                "position is human 1-based; "
                "reference.index is the agent's "
                "returned index."
            ),
    }


    REFERENCES.update(

        task_id,

        last_resolved_position=(
            position
        ),

        last_resolved_reference=(
            selected
        ),
    )


    return (
        True,
        resolved,
        None,
        None,
    )


# ============================================================
# INTERNAL ACTION EXECUTION
# ============================================================

def execute_internal_action(
    action: str,
    params: dict[str, Any],
    *,
    action_id: str,
    task_id: str,
) -> dict[str, Any]:

    started_at = (
        time.time()
    )


    if action == "broker_context":

        return _internal_result(

            ok=True,

            action=action,

            action_id=action_id,

            task_id=task_id,

            started_at=started_at,

            data={

                "task_id":
                    task_id,

                "context":
                    BROKER.context.get(
                        task_id
                    ),

                "references":
                    REFERENCES.get(
                        task_id
                    ),

                "resources":
                    BROKER.resources.list(
                        task_id
                    ),
            },
        )


    if action == "broker_resolve_reference":

        (
            ok,
            resolved,
            code,
            error,

        ) = _resolve_reference(
            task_id,
            params
        )


        if not ok:

            return _internal_result(

                ok=False,

                action=action,

                action_id=action_id,

                task_id=task_id,

                started_at=started_at,

                error=error,

                code=code,

                attempts=0,
            )


        return _internal_result(

            ok=True,

            action=action,

            action_id=action_id,

            task_id=task_id,

            started_at=started_at,

            data=resolved,
        )


    return _internal_result(

        ok=False,

        action=action,

        action_id=action_id,

        task_id=task_id,

        started_at=started_at,

        error=(
            f"Unsupported internal action: "
            f"{action}"
        ),

        code=(
            "UNSUPPORTED_INTERNAL_ACTION"
        ),

        attempts=0,
    )


# ============================================================
# BRIDGE RESULT VALIDATION
# ============================================================

class LocalExecutorActionError(ActionExecutionError):
    pass


def _validate_bridge_result(action: str, result: Any) -> Any:
    if not isinstance(result, dict):
        return result
    data = result.get("data")
    failed = result.get("ok") is False or isinstance(data, dict) and data.get("ok") is False
    if failed:
        detail = data if isinstance(data, dict) else result
        message = detail.get("error") or detail.get("detail") or f"{action} failed"
        raise LocalExecutorActionError(str(message), payload=result)
    return result


# ============================================================
# HANDLER FACTORY
# ============================================================

def _make_handler(
    action: str
):

    def handler(
        params: dict[str, Any]
    ):

        if action == "task_checkpoint":
            note = BROKER.context.save_checkpoint(**params)
            return {"ok": True, "checkpoint": note}
        if action == "task_resume":
            return BROKER.context.read_checkpoint(params.get("task_id"))
        if action == "task_forget":
            return BROKER.context.forget_checkpoint(params["task_id"])

        result = bridge.execute_action(
            action,
            params
        )

        return _validate_bridge_result(
            action,
            result
        )


    return handler


# ============================================================
# REGISTER ACTIONS
# ============================================================

def _register_actions():

    safe_retry = RetryPolicy(

        max_attempts=2,

        retry_delay_seconds=0.35,

        retry_on_exception=True,
    )


    modify_retry = RetryPolicy(

        max_attempts=1,

        retry_delay_seconds=0.0,

        retry_on_exception=False,
    )


    sensitive_retry = RetryPolicy(

        max_attempts=1,

        retry_delay_seconds=0.0,

        retry_on_exception=False,
    )


    for action in sorted(
        INTERNAL_ACTIONS
    ):

        BROKER.register(

            action,

            lambda params: {
                "internal":
                    True
            },

            risk_level=(
                RiskLevel.SAFE
            ),

            timeout_seconds=3,

            retry_policy=RetryPolicy(
                max_attempts=1
            ),

            requires_explicit_intent=False,
        )


    for action in sorted(
        SAFE_ACTIONS
    ):

        BROKER.register(

            action,

            _make_handler(
                action
            ),

            risk_level=(
                RiskLevel.SAFE
            ),

            timeout_seconds=150,

            retry_policy=(
                safe_retry
            ),

            requires_explicit_intent=False,
        )


    for action in sorted(
        MODIFY_ACTIONS
    ):

        BROKER.register(

            action,

            _make_handler(
                action
            ),

            risk_level=(
                RiskLevel.MODIFY
            ),

            timeout_seconds=150,

            retry_policy=(
                modify_retry
            ),

            requires_explicit_intent=False,
        )


    for action in sorted(
        SENSITIVE_ACTIONS
    ):

        BROKER.register(

            action,

            _make_handler(
                action
            ),

            risk_level=(
                RiskLevel.SENSITIVE
            ),

            timeout_seconds=150,

            retry_policy=(
                sensitive_retry
            ),

            requires_explicit_intent=True,
        )


_register_actions()


# ============================================================
# TARGET INFERENCE
# ============================================================

def infer_target(
    action: str,
    params: dict[str, Any]
) -> str | None:

    # Clipboard contents should never become
    # persistent broker target/context data.
    if action in {
        "clipboard_read",
        "clipboard_write",
        "clipboard_clear",
    }:

        return "clipboard"


    # Typed text may contain private data.
    # Preserve the UI target instead of the text itself.
    if action == "type_text":

        return "current_focus"


    if action == "browser_type":

        return "browser_current_focus"


    for key in (
        "path",
        "executable",
        "source",
        "destination",
        "root",
        "trash_id",
        "url",
        "selector",
        "query",
        "text",
        "command",
    ):

        value = params.get(
            key
        )


        if isinstance(
            value,
            str
        ):

            value = value.strip()


            if value:

                return value[
                    :500
                ]


    if (
        "x" in params
        and
        "y" in params
    ):

        return (
            f"screen:"
            f"{params.get('x')},"
            f"{params.get('y')}"
        )


    if "index" in params:

        return (
            f"index:"
            f"{params.get('index')}"
        )


    return None


# ============================================================
# AGENT DATA EXTRACTION
# ============================================================

def _extract_agent_data(
    broker_result: dict[str, Any]
) -> dict[str, Any] | None:

    outer = broker_result.get(
        "data"
    )


    if not isinstance(
        outer,
        dict
    ):

        return None


    inner = outer.get(
        "data"
    )


    if isinstance(
        inner,
        dict
    ):

        return inner


    return outer


# ============================================================
# ELEMENT NORMALIZATION
# ============================================================

def _normalize_element(
    element: dict[str, Any],
    position: int,
) -> dict[str, Any]:

    normalized = {

        "position":
            position,

        "index":
            element.get(
                "index"
            ),

        "tag":
            _small_text(
                element.get(
                    "tag"
                ),
                30
            ),

        "text":
            _small_text(
                element.get(
                    "text"
                )
            ),

        "aria_label":
            _small_text(
                element.get(
                    "ariaLabel"
                )
            ),

        "role":
            _small_text(
                element.get(
                    "role"
                ),
                60
            ),

        "href":
            _small_url(
                element.get(
                    "href"
                )
            ),

        "id":
            _small_text(
                element.get(
                    "id"
                ),
                120
            ),

        "name":
            _small_text(
                element.get(
                    "name"
                ),
                120
            ),

        "placeholder":
            _small_text(
                element.get(
                    "placeholder"
                )
            ),
    }


    return {

        key:
            value

        for key, value
        in normalized.items()

        if (
            value is not None

            or

            key in {
                "position",
                "index"
            }
        )
    }


# ============================================================
# CAPTURE OPERATIONAL CONTEXT
# ============================================================

def _capture_operational_context(
    action: str,
    params: dict[str, Any],
    broker_result: dict[str, Any],
    task_id: str,
):

    if not broker_result.get(
        "ok"
    ):

        return


    if action in REFERENCE_INVALIDATING_ACTIONS:

        REFERENCES.invalidate_elements(
            task_id,
            reason=action
        )


    data = _extract_agent_data(
        broker_result
    )


    if not isinstance(
        data,
        dict
    ):

        return


    updates: dict[
        str,
        Any
    ] = {}


    if action in {

        "browser_open",
        "browser_current",
        "browser_elements",
        "browser_text",
        "browser_reload",
        "browser_back",
        "browser_forward",

    }:

        url = _small_url(
            data.get(
                "url"
            )
        )


        title = _small_text(
            data.get(
                "title"
            ),
            240
        )


        if url:

            updates[
                "last_url"
            ] = url


        if title:

            updates[
                "last_page_title"
            ] = title


    if action == "browser_elements":

        elements = data.get(
            "elements"
        )


        if isinstance(
            elements,
            list
        ):

            references = []


            for human_position, element in enumerate(

                elements[
                    :MAX_REFERENCES
                ],

                start=1
            ):

                if not isinstance(
                    element,
                    dict
                ):

                    continue


                references.append(

                    _normalize_element(
                        element,
                        human_position
                    )
                )


            updates[
                "last_elements"
            ] = references


            updates[
                "element_count"
            ] = len(
                references
            )


            updates[
                "element_reference_rule"
            ] = (
                "Human positions are 1-based; "
                "agent element indexes use "
                "returned index values."
            )


            updates[
                "references_valid"
            ] = True


            updates[
                "elements_captured_at"
            ] = time.time()


            source_url = _small_url(
                data.get(
                    "url"
                )
            )


            if not source_url:

                source_url = _small_url(

                    REFERENCES.get(
                        task_id
                    ).get(
                        "last_url"
                    )
                )


            if source_url:

                updates[
                    "elements_source_url"
                ] = source_url


            source_title = _small_text(

                data.get(
                    "title"
                ),

                240
            )


            if not source_title:

                source_title = _small_text(

                    REFERENCES.get(
                        task_id
                    ).get(
                        "last_page_title"
                    ),

                    240
                )


            if source_title:

                updates[
                    "elements_source_title"
                ] = source_title


            reference_context = (
                REFERENCES.get(
                    task_id
                )
            )


            if (
                "last_tab_index"
                in reference_context
            ):

                updates[
                    "elements_source_tab_index"
                ] = reference_context.get(
                    "last_tab_index"
                )


    if action == "browser_click_text":

        selected_text = _small_text(
            params.get(
                "text"
            )
        )


        if selected_text:

            updates[
                "last_selected_text"
            ] = selected_text


    if action == "browser_click_selector":

        selector = _small_text(
            params.get(
                "selector"
            ),
            300
        )


        if selector:

            updates[
                "last_selected_selector"
            ] = selector


    if action == "browser_switch_tab":

        if "index" in params:

            updates[
                "last_tab_index"
            ] = params.get(
                "index"
            )


    if (
        action.startswith(
            "browser_"
        )
        and
        action != "browser_elements"
    ):

        previous_context = (
            REFERENCES.get(
                task_id
            )
        )


        previous_url = _small_url(

            previous_context.get(
                "last_url"
            )
        )


        returned_url = _small_url(
            data.get(
                "url"
            )
        )


        if (
            previous_context.get(
                "references_valid"
            )
            is True
            and
            previous_url
            and
            returned_url
            and
            previous_url != returned_url
        ):

            REFERENCES.invalidate_elements(

                task_id,

                reason=(
                    f"{action}:url_changed"
                )
            )


        if returned_url:

            updates[
                "last_url"
            ] = returned_url


        returned_title = _small_text(

            data.get(
                "title"
            ),

            240
        )


        if returned_title:

            updates[
                "last_page_title"
            ] = returned_title


    if updates:

        REFERENCES.update(
            task_id,
            **updates
        )


# ============================================================
# FINAL HARDENING V1.1 - RESOURCE OWNERSHIP
# FINAL_HARDENING_V1_1_RESOURCES
# ============================================================

def _first_resource_value(
    data: dict[str, Any],
    keys: tuple[str, ...],
) -> str | None:

    for key in keys:

        value = data.get(
            key
        )


        if value is None:
            continue


        text = str(
            value
        ).strip()


        if text:
            return text[:1000]


    return None


def _record_resource_ownership(
    action: str,
    task_id: str,
    action_id: str,
    broker_meta: dict[str, Any],
    result_dict: dict[str, Any],
):

    if (
        result_dict.get(
            "ok"
        )
        is not True
    ):
        return


    data = (
        _extract_agent_data(
            result_dict
        )
        or {}
    )


    if not isinstance(
        data,
        dict
    ):
        data = {}


    resource_type = None
    resource_id = None
    temporary = False
    metadata: dict[str, Any] = {}


    if action == "browser_new_tab":

        resource_type = "browser_tab"

        # Current browser API has no stable page GUID, so ownership
        # is represented by the creating action ID. We deliberately
        # do not auto-close by a stale numeric tab index.
        resource_id = (
            "tab-action:"
            + action_id
        )

        temporary = bool(
            broker_meta.get(
                "temporary_resource",
                True
            )
        )

        metadata = {

            "url":
                _small_url(
                    data.get(
                        "url"
                    )
                ),

            "title":
                _small_text(
                    data.get(
                        "title"
                    ),
                    240
                ),

            "tab_count":
                data.get(
                    "tabs"
                ),

            "cleanup_mode":
                "session-idle",
        }


    elif action == "browser_download_click":

        resource_type = "download"

        resource_id = _first_resource_value(
            data,
            (
                "path",
                "file_path",
                "saved_path",
                "download_path",
                "filename",
            ),
        )

        temporary = bool(
            broker_meta.get(
                "temporary_resource",
                False
            )
        )


    elif action == "process_launch":

        pid = data.get(
            "pid"
        )


        if pid is not None:

            resource_type = "process"

            resource_id = (
                "pid:"
                + str(
                    pid
                )
            )

            temporary = bool(
                broker_meta.get(
                    "temporary_resource",
                    False
                )
            )

            metadata = {

                "pid":
                    pid,

                "cleanup_mode":
                    (
                        "explicit-sensitive-terminate"
                    ),
            }


    elif action == "image_transform":

        resource_type = "generated_file"

        resource_id = _first_resource_value(
            data,
            (
                "output_path",
                "output",
                "path",
                "destination",
            ),
        )

        temporary = bool(
            broker_meta.get(
                "temporary_resource",
                False
            )
        )


    if (
        not resource_type
        or
        not resource_id
    ):
        return


    existing = (
        BROKER.resources.list(
            task_id
        )
    )


    if any(
        item.get(
            "type"
        )
        == resource_type
        and
        item.get(
            "id"
        )
        == resource_id

        for item in existing
    ):
        return


    BROKER.resources.add(

        task_id,

        resource_type,

        resource_id,

        temporary=temporary,

        metadata={
            key:
                value

            for key, value
            in metadata.items()

            if value is not None
        },
    )


# ============================================================
# PUBLIC ENTRY POINT
# ============================================================

def execute_brokered_action(
    action: str,
    params: dict[str, Any] | None = None,
    *,
    action_id: str | None = None,
    task_id: str | None = None,
    explicit_intent: bool = True,
    target: str | None = None,
) -> dict[str, Any]:

    clean_params = dict(
        params or {}
    )


    broker_meta = clean_params.pop(
        "_broker",
        {}
    )


    if not isinstance(
        broker_meta,
        dict
    ):

        broker_meta = {}


    action_id = (

        action_id

        or

        broker_meta.get(
            "action_id"
        )

        or

        str(
            uuid.uuid4()
        )
    )


    task_id = (

        task_id

        or

        broker_meta.get(
            "task_id"
        )

        or

        action_id
    )


    if (
        "explicit_intent"
        in broker_meta
    ):

        explicit_intent = bool(
            broker_meta[
                "explicit_intent"
            ]
        )


    if is_internal_action(
        action
    ):

        return execute_internal_action(

            action,

            clean_params,

            action_id=(
                action_id
            ),

            task_id=(
                task_id
            ),
        )


    if target is None:

        target = (

            broker_meta.get(
                "target"
            )

            or

            infer_target(
                action,
                clean_params
            )
        )


    timeout = 30.0
    if action == "run_command":
        try:
            timeout = max(1, min(120, int(clean_params.get("timeout_seconds", 60)))) + 25.0
        except (TypeError, ValueError):
            timeout = 85.0
    elif action in {"browser_open", "browser_new_tab", "music_search", "music_play"}:
        timeout = 70.0

    request = ActionRequest(
        timeout_seconds=timeout,

        action=action,

        params=clean_params,

        action_id=action_id,

        task_id=task_id,

        target=target,

        explicit_intent=(
            explicit_intent
        ),
    )


    result = BROKER.execute(
        request
    )


    result_dict = (
        result.to_dict()
    )


    _capture_operational_context(

        action,

        clean_params,

        result_dict,

        task_id
    )


    _record_resource_ownership(

        action,

        task_id,

        action_id,

        broker_meta,

        result_dict
    )


    owned_resources = (
        BROKER.resources.list(
            task_id
        )
    )


    result_dict[
        "resources_created"
    ] = owned_resources


    result_dict[
        "resources_to_keep"
    ] = [

        item

        for item
        in owned_resources

        if not item.get(
            "temporary",
            True
        )
    ]


    return result_dict


# ============================================================
# SELF TEST
# ============================================================

if __name__ == "__main__":

    test_task = (
        "reference-resolver-self-test"
    )


    REFERENCES.update(

        test_task,

        last_elements=[

            {
                "position":
                    1,

                "index":
                    0,

                "tag":
                    "A",

                "text":
                    "Learn more",

                "href":
                    (
                        "https://iana.org/"
                        "domains/example"
                    ),
            },

            {
                "position":
                    2,

                "index":
                    1,

                "tag":
                    "BUTTON",

                "text":
                    "Continue",
            },
        ],

        element_count=2,

        references_valid=True,

        elements_source_url=(
            "https://example.com"
        ),

        last_url=(
            "https://example.com"
        ),
    )


    success = execute_brokered_action(

        "broker_resolve_reference",

        {
            "position":
                1
        },

        task_id=(
            test_task
        ),
    )


    invalid = execute_brokered_action(

        "broker_resolve_reference",

        {
            "position":
                99
        },

        task_id=(
            test_task
        ),
    )


    print(

        json.dumps(

            {
                "ok":
                    True,

                "broker_state":
                    BROKER.state.value,

                "registered_action_count":
                    len(
                        ALL_ACTIONS
                    ),

                "internal_actions":
                    sorted(
                        INTERNAL_ACTIONS
                    ),

                "resolve_first_test":
                    success,

                "invalid_reference_test":
                    invalid,

                "reference_file":
                    str(
                        REFERENCE_CONTEXT_FILE
                    ),
            },

            indent=2
        )
    )