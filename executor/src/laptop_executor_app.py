"""Compatibility entry point for the ChatGPT connection panel."""
from executor_panel import main,start_device_host
# Host is the sole owner of Agent and browser lifecycle.
def start_agent():
    return start_device_host()
# ============================================================
# EDGE
def start_browser():
    return start_device_host()
# Browser sessions are started and reused by the Host on demand.
# ============================================================
# GUI
if __name__=='__main__': main()
