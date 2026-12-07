import base64,hashlib,os
from platform_support import IS_WINDOWS,IS_MAC
if IS_WINDOWS:
    from device_credentials_windows import *
else:
    def create_or_load_device_secret():
        if not IS_MAC: raise RuntimeError('Device credentials require Windows or macOS')
        from secret_store import get_secret,set_secret
        value=get_secret('device-secret')
        if value: return base64.b64decode(value,validate=True)
        secret=os.urandom(32)
        set_secret('device-secret',base64.b64encode(secret).decode('ascii'))
        return secret
    def credential_hash(secret): return hashlib.sha256(secret).hexdigest()
    def credential_fingerprint(secret):
        digest=credential_hash(secret).upper()
        return '-'.join(digest[i:i+4] for i in range(0,16,4))
