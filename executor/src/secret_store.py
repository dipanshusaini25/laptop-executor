"""Use existing Windows DPAPI or the macOS login Keychain; no plaintext fallback."""
import base64
import os
from pathlib import Path
import subprocess
from platform_support import data_dir, IS_WINDOWS, IS_MAC


def get_secret(name):
    if IS_WINDOWS:
        from device_credentials_windows import unprotect_with_dpapi
        path=data_dir()/"config"/(name+".protected")
        if not path.exists(): return None
        return unprotect_with_dpapi(path.read_bytes()).decode("utf-8")
    if IS_MAC:
        result=subprocess.run(["/usr/bin/security","find-generic-password","-a",name,"-s","com.laptopexecutor","-w"],capture_output=True,text=True,timeout=8)
        if result.returncode==44: return None
        if result.returncode: raise RuntimeError("macOS Keychain is locked or access was denied")
        return result.stdout.rstrip("\n")
    raise RuntimeError("Secure credential storage is supported on Windows and macOS")


def set_secret(name, value):
    if IS_WINDOWS:
        from device_credentials_windows import protect_with_dpapi
        path=data_dir()/"config"/(name+".protected")
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(protect_with_dpapi(value.encode("utf-8")))
    elif IS_MAC:
        result=subprocess.run(["/usr/bin/security","add-generic-password","-U","-a",name,"-s","com.laptopexecutor","-w",value],capture_output=True,timeout=15)
        if result.returncode: raise RuntimeError("Could not save the credential in macOS Keychain")
    else:
        raise RuntimeError("Secure credential storage is supported on Windows and macOS")


def bridge_token():
    return os.environ.get("AI_BRIDGE_TOKEN") or get_secret("bridge-token")
