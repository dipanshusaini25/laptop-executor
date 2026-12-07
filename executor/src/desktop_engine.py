from platform_support import IS_WINDOWS,IS_MAC
if IS_WINDOWS:
    from desktop_windows import router
elif IS_MAC:
    from desktop_macos import router
else:
    from fastapi import APIRouter
    router=APIRouter(prefix='/desktop')
