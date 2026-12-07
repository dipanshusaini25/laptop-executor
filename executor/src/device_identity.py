from platform_support import data_dir, platform_name, IS_WINDOWS
import json
import os
import platform
import shutil
import uuid
from pathlib import Path


# ============================================================
# PERMANENT APP DATA
# ============================================================

def get_config_dir():
    config=data_dir()/'config';config.mkdir(parents=True,exist_ok=True);return config


CONFIG_DIR = get_config_dir()
IDENTITY_FILE = CONFIG_DIR / "device_identity.json"


# ============================================================
# LEGACY MIGRATION
# ============================================================

LEGACY_CONFIG_DIR = Path(r"C:\ai-executor\config")
LEGACY_IDENTITY_FILE = LEGACY_CONFIG_DIR / "device_identity.json"


def migrate_legacy_identity():
    if IDENTITY_FILE.exists():
        return

    if IS_WINDOWS and LEGACY_IDENTITY_FILE.exists():
        try:
            shutil.copy2(
                LEGACY_IDENTITY_FILE,
                IDENTITY_FILE
            )
        except Exception:
            pass


# ============================================================
# IDENTITY
# ============================================================

def create_device_identity():
    migrate_legacy_identity()

    if IDENTITY_FILE.exists():
        return json.loads(
            IDENTITY_FILE.read_text(
                encoding="utf-8"
            )
        )

    hostname = platform.node().strip() or "Laptop"

    random_part = (
        uuid.uuid4()
        .hex[:8]
        .upper()
    )

    identity = {
        "device_id": f"{hostname}-{random_part}",
        "device_name": hostname,
        "platform": platform_name(),
        "version": 1,
    }

    IDENTITY_FILE.write_text(
        json.dumps(
            identity,
            indent=2
        ),
        encoding="utf-8"
    )

    return identity


if __name__ == "__main__":
    identity = create_device_identity()

    print(
        json.dumps(
            {
                **identity,
                "config_dir": str(CONFIG_DIR)
            },
            indent=2
        )
    )