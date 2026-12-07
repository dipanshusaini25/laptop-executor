from __future__ import annotations

import base64
import hashlib
import io
import mimetypes

from pathlib import Path
from typing import Any

from PIL import Image


DEFAULT_MAX_BINARY_BYTES = 5 * 1024 * 1024


def _media_type_for_path(path: Path) -> str:
    media_type, _ = mimetypes.guess_type(str(path))
    if media_type in {"image/png", "image/jpeg", "image/webp"}:
        return media_type
    return "application/octet-stream"


def _encode_payload(
    data: bytes,
    *,
    media_type: str,
    source_path: Path,
    original_bytes: int,
    width: int | None,
    height: int | None,
    original_width: int | None,
    original_height: int | None,
    compressed: bool,
) -> dict[str, Any]:
    return {
        "ok": True,
        "kind": "image",
        "encoding": "base64",
        "media_type": media_type,
        "data_base64": base64.b64encode(data).decode("ascii"),
        "bytes": len(data),
        "original_bytes": original_bytes,
        "width": width,
        "height": height,
        "original_width": original_width,
        "original_height": original_height,
        "compressed": compressed,
        "sha256": hashlib.sha256(data).hexdigest(),
        "source_path": str(source_path),
    }


def _as_rgb(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image

    if image.mode in {"RGBA", "LA"}:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background

    return image.convert("RGB")


def _jpeg_bytes(image: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    image.save(
        buffer,
        format="JPEG",
        quality=quality,
        optimize=True,
    )
    return buffer.getvalue()


def build_image_payload(
    path: str | Path,
    *,
    max_binary_bytes: int = DEFAULT_MAX_BINARY_BYTES,
) -> dict[str, Any]:
    """
    Read a screenshot from disk and build a transport-safe image payload.

    Behavior:
      - Keeps the original PNG/JPEG/WEBP bytes when they are small enough.
      - If too large, converts/resizes to JPEG until safely below the limit.
      - Returns base64 outside the broker's normal output-shaping path.
      - Never raises to the caller; failures are returned as {ok: False, ...}.
    """

    try:
        source_path = Path(path).expanduser().resolve()

        if not source_path.exists():
            return {
                "ok": False,
                "code": "SCREENSHOT_NOT_FOUND",
                "error": f"Screenshot file does not exist: {source_path}",
            }

        if not source_path.is_file():
            return {
                "ok": False,
                "code": "SCREENSHOT_NOT_FILE",
                "error": f"Screenshot path is not a file: {source_path}",
            }

        original_data = source_path.read_bytes()
        original_bytes = len(original_data)
        original_media_type = _media_type_for_path(source_path)

        original_width = None
        original_height = None

        try:
            with Image.open(source_path) as probe:
                original_width, original_height = probe.size
        except Exception:
            pass

        # Fast transport threshold: keep raw only if already compact (under 500KB)
        FAST_RAW_BYTES_THRESHOLD = 500 * 1024

        if (
            original_bytes <= FAST_RAW_BYTES_THRESHOLD
            and original_media_type in {"image/png", "image/jpeg", "image/webp"}
        ):
            return _encode_payload(
                original_data,
                media_type=original_media_type,
                source_path=source_path,
                original_bytes=original_bytes,
                width=original_width,
                height=original_height,
                original_width=original_width,
                original_height=original_height,
                compressed=False,
            )

        with Image.open(source_path) as opened:
            image = _as_rgb(opened)
            original_width, original_height = image.size

            # Downscale ultra high-res screens (e.g. 4K/retina) to max 1600px dimension for fast network transport
            if max(image.width, image.height) > 1600:
                scale = 1600.0 / max(image.width, image.height)
                new_w = max(640, int(image.width * scale))
                new_h = max(360, int(image.height * scale))
                image = image.resize((new_w, new_h), Image.Resampling.LANCZOS)

            for quality in (82, 75, 65, 55):
                data = _jpeg_bytes(image, quality)

                if len(data) <= max_binary_bytes:
                    return _encode_payload(
                        data,
                        media_type="image/jpeg",
                        source_path=source_path,
                        original_bytes=original_bytes,
                        width=image.width,
                        height=image.height,
                        original_width=original_width,
                        original_height=original_height,
                        compressed=True,
                    )

            working = image

            for _ in range(8):
                new_width = max(640, int(working.width * 0.85))
                new_height = max(360, int(working.height * 0.85))

                if (
                    new_width == working.width
                    and new_height == working.height
                ):
                    break

                working = working.resize(
                    (new_width, new_height),
                    Image.Resampling.LANCZOS,
                )

                for quality in (75, 65, 55):
                    data = _jpeg_bytes(working, quality)

                    if len(data) <= max_binary_bytes:
                        return _encode_payload(
                            data,
                            media_type="image/jpeg",
                            source_path=source_path,
                            original_bytes=original_bytes,
                            width=working.width,
                            height=working.height,
                            original_width=original_width,
                            original_height=original_height,
                            compressed=True,
                        )

            return {
                "ok": False,
                "code": "SCREENSHOT_TOO_LARGE",
                "error": (
                    "Screenshot could not be reduced below "
                    f"{max_binary_bytes} bytes safely."
                ),
                "original_bytes": original_bytes,
                "original_width": original_width,
                "original_height": original_height,
            }

    except Exception as exc:
        return {
            "ok": False,
            "code": "SCREENSHOT_TRANSPORT_ERROR",
            "error": f"{type(exc).__name__}: {exc}",
        }


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) != 2:
        print(
            json.dumps(
                {
                    "ok": False,
                    "usage": "python screenshot_payload.py <image_path>",
                },
                indent=2,
            )
        )
        raise SystemExit(2)

    result = build_image_payload(sys.argv[1])

    if result.get("ok"):
        result = dict(result)
        result["data_base64"] = (
            f"<{len(result['data_base64'])} base64 chars>"
        )

    print(json.dumps(result, indent=2))
