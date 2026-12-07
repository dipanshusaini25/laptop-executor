import base64
import ctypes
import hashlib
import json
import os
import shutil
from ctypes import wintypes
from pathlib import Path


# ============================================================
# PERMANENT APP DATA
# ============================================================

def get_config_dir():
    local_app_data = os.getenv("LOCALAPPDATA")

    if local_app_data:
        base = Path(local_app_data) / "LaptopExecutor"
    else:
        base = (
            Path.home()
            / "AppData"
            / "Local"
            / "LaptopExecutor"
        )

    config_dir = base / "config"
    config_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    return config_dir


CONFIG_DIR = get_config_dir()

CREDENTIAL_FILE = (
    CONFIG_DIR
    / "device_credential.json"
)


# ============================================================
# LEGACY MIGRATION
# ============================================================

LEGACY_CREDENTIAL_FILE = Path(
    r"C:\ai-executor\config\device_credential.json"
)


def migrate_legacy_credential():
    if CREDENTIAL_FILE.exists():
        return

    if LEGACY_CREDENTIAL_FILE.exists():
        try:
            shutil.copy2(
                LEGACY_CREDENTIAL_FILE,
                CREDENTIAL_FILE
            )
        except Exception:
            pass


# ============================================================
# WINDOWS DPAPI
# ============================================================

CRYPTPROTECT_UI_FORBIDDEN = 0x1


class DATA_BLOB(ctypes.Structure):
    _fields_ = [
        (
            "cbData",
            wintypes.DWORD
        ),
        (
            "pbData",
            ctypes.POINTER(
                ctypes.c_byte
            )
        ),
    ]


crypt32 = ctypes.windll.crypt32
kernel32 = ctypes.windll.kernel32


def _blob_from_bytes(data: bytes):
    buffer = ctypes.create_string_buffer(
        data
    )

    blob = DATA_BLOB(
        len(data),
        ctypes.cast(
            buffer,
            ctypes.POINTER(
                ctypes.c_byte
            )
        ),
    )

    return blob, buffer


def _bytes_from_blob(
    blob: DATA_BLOB
) -> bytes:

    try:
        return ctypes.string_at(
            blob.pbData,
            blob.cbData
        )

    finally:
        if blob.pbData:
            kernel32.LocalFree(
                blob.pbData
            )


# ============================================================
# PROTECT
# ============================================================

def protect_with_dpapi(
    data: bytes
) -> bytes:

    in_blob, _buffer = (
        _blob_from_bytes(data)
    )

    out_blob = DATA_BLOB()

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "Laptop Executor Device Credential",
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )

    if not ok:
        raise ctypes.WinError()

    return _bytes_from_blob(
        out_blob
    )


# ============================================================
# UNPROTECT
# ============================================================

def unprotect_with_dpapi(
    data: bytes
) -> bytes:

    in_blob, _buffer = (
        _blob_from_bytes(data)
    )

    out_blob = DATA_BLOB()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )

    if not ok:
        raise ctypes.WinError()

    return _bytes_from_blob(
        out_blob
    )


# ============================================================
# DEVICE SECRET
# ============================================================

def create_or_load_device_secret() -> bytes:

    migrate_legacy_credential()

    if CREDENTIAL_FILE.exists():

        saved = json.loads(
            CREDENTIAL_FILE.read_text(
                encoding="utf-8"
            )
        )

        protected = base64.b64decode(
            saved[
                "protected_secret"
            ]
        )

        return unprotect_with_dpapi(
            protected
        )


    secret = os.urandom(
        32
    )

    protected = (
        protect_with_dpapi(
            secret
        )
    )

    data = {
        "version": 1,

        "storage":
            "windows-dpapi-current-user",

        "protected_secret":
            base64.b64encode(
                protected
            ).decode(
                "ascii"
            ),
    }

    CREDENTIAL_FILE.write_text(
        json.dumps(
            data,
            indent=2
        ),
        encoding="utf-8"
    )

    return secret


# ============================================================
# HASH
# ============================================================

def credential_hash(
    secret: bytes
) -> str:

    return hashlib.sha256(
        secret
    ).hexdigest()


# ============================================================
# FINGERPRINT
# ============================================================

def credential_fingerprint(
    secret: bytes
) -> str:

    digest = credential_hash(
        secret
    ).upper()

    return "-".join(
        digest[i:i + 4]
        for i in range(
            0,
            16,
            4
        )
    )


# ============================================================
# TEST
# ============================================================

if __name__ == "__main__":

    secret = (
        create_or_load_device_secret()
    )

    print(
        json.dumps(
            {
                "ok": True,

                "credential_file":
                    str(
                        CREDENTIAL_FILE
                    ),

                "storage":
                    "Windows DPAPI "
                    "(current user)",

                "sha256":
                    credential_hash(
                        secret
                    ),

                "fingerprint":
                    credential_fingerprint(
                        secret
                    ),

                "secret_exposed":
                    False,
            },
            indent=2
        )
    )