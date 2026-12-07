from __future__ import annotations

from typing import Any

from screenshot_payload import build_image_payload


SCREENSHOT_ACTIONS = {
    "take_screenshot",
    "browser_screenshot",
}


def _extract_screenshot_path(
    broker_result: dict[str, Any],
) -> str | None:
    """
    Current broker success shape:

        broker_result["data"] = {
            "ok": True,
            "status_code": 200,
            "data": {
                "ok": True,
                "path": "C:\\...\\latest.png"
            }
        }

    This helper also accepts a direct {"path": ...} shape so it remains
    compatible if the local bridge wrapper changes later.
    """

    outer = broker_result.get("data")

    if not isinstance(outer, dict):
        return None

    direct_path = outer.get("path")

    if isinstance(direct_path, str) and direct_path.strip():
        return direct_path.strip()

    inner = outer.get("data")

    if not isinstance(inner, dict):
        return None

    path = inner.get("path")

    if isinstance(path, str) and path.strip():
        return path.strip()

    return None


def attach_screenshot_payload(
    action: str,
    broker_result: dict[str, Any],
) -> dict[str, Any]:
    """
    Attach actual screenshot bytes AFTER broker output shaping.

    Important:
      - Only applies to screenshot actions.
      - Does not mutate failed action results.
      - Places the image inside broker_result["data"]["image"] so the
        existing Host compatibility path forwards it automatically.
      - The base64 string therefore bypasses ActionBroker.shape_output().
    """

    if action not in SCREENSHOT_ACTIONS:
        return broker_result

    if not broker_result.get("ok"):
        return broker_result

    screenshot_path = _extract_screenshot_path(broker_result)

    if not screenshot_path:
        result = dict(broker_result)
        evidence = dict(result.get("evidence") or {})
        evidence["image_transport"] = "path_missing"
        result["evidence"] = evidence
        return result

    image_payload = build_image_payload(
        screenshot_path
    )

    result = dict(broker_result)
    data = result.get("data")

    if not isinstance(data, dict):
        evidence = dict(result.get("evidence") or {})
        evidence["image_transport"] = "result_shape_invalid"
        result["evidence"] = evidence
        return result

    data = dict(data)

    if image_payload.get("ok"):
        # Do not send the redundant absolute local source path remotely.
        image_payload = dict(image_payload)
        image_payload.pop("source_path", None)

        data["image"] = image_payload

        evidence = dict(result.get("evidence") or {})
        evidence["image_transport"] = "attached"
        evidence["image_bytes"] = image_payload.get("bytes")
        evidence["image_media_type"] = image_payload.get("media_type")

    else:
        data["image"] = {
            "ok": False,
            "code": image_payload.get("code"),
            "error": image_payload.get("error"),
        }

        evidence = dict(result.get("evidence") or {})
        evidence["image_transport"] = "failed"

    result["data"] = data
    result["evidence"] = evidence

    return result


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) != 2:
        print(
            json.dumps(
                {
                    "ok": False,
                    "usage": "python media_transport.py <screenshot_path>",
                },
                indent=2,
            )
        )
        raise SystemExit(2)

    fake_broker_result = {
        "ok": True,
        "action": "take_screenshot",
        "state": "SUCCEEDED",
        "data": {
            "ok": True,
            "status_code": 200,
            "data": {
                "ok": True,
                "path": sys.argv[1],
            },
        },
        "evidence": {
            "duration_ms": 1,
        },
    }

    result = attach_screenshot_payload(
        "take_screenshot",
        fake_broker_result,
    )

    image = (
        result.get("data", {})
        .get("image", {})
    )

    safe_output = {
        "ok": result.get("ok"),
        "image_transport": result.get("evidence", {}).get(
            "image_transport"
        ),
        "image": {
            "ok": image.get("ok"),
            "kind": image.get("kind"),
            "encoding": image.get("encoding"),
            "media_type": image.get("media_type"),
            "bytes": image.get("bytes"),
            "original_bytes": image.get("original_bytes"),
            "width": image.get("width"),
            "height": image.get("height"),
            "compressed": image.get("compressed"),
            "sha256": image.get("sha256"),
            "base64_chars": len(
                image.get("data_base64", "")
            ),
        },
    }

    print(
        json.dumps(
            safe_output,
            indent=2,
        )
    )
