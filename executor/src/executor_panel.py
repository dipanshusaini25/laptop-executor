"""Small connection panel. ChatGPT supplies the tasks through the MCP bridge."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox
import webbrowser
import psutil
from platform_support import VERSION, IS_MAC, CREATE_NO_WINDOW, component_candidates, runtime_dir, settings, save_settings, open_native
from secret_store import bridge_token, set_secret

STATE_FILE=runtime_dir()/"device_host_state.json"
_GUI_SOCKET=None

def _read_state():
    try:
        state=json.loads(STATE_FILE.read_text())
        return state if isinstance(state,dict) else {}
    except (OSError,ValueError):return {}

def _host_alive(state):
    try:
        p=psutil.Process(int(state.get("pid",0)))
        allowed={str(x.resolve()).lower() for x in component_candidates("LaptopExecutorHost")}
        matched=str(Path(p.exe()).resolve()).lower() in allowed
        if not matched and not getattr(sys,'frozen',False):
            source=str(Path(__file__).with_name('device_host.py').resolve())
            matched=source in (p.cmdline() or [])
        return matched and p.is_running()
    except (psutil.Error,ValueError,OSError):return False

def start_device_host():
    if _host_alive(_read_state()):return True
    binary=next((p for p in component_candidates("LaptopExecutorHost") if p.exists()),None)
    env=os.environ.copy()
    token=bridge_token()
    if not token:raise RuntimeError("Add the executor bridge connection token first.")
    env["AI_BRIDGE_TOKEN"]=token
    if binary:
        argv=[str(binary)];cwd=binary.parent
    elif not getattr(sys,"frozen",False):
        argv=[sys.executable,str(Path(__file__).with_name("device_host.py"))];cwd=Path(__file__).parent
    else:raise RuntimeError("LaptopExecutorHost is missing from this installation.")
    subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL,creationflags=CREATE_NO_WINDOW)
    return True

class LaptopExecutorApp:
    def __init__(self,root):
        self.root=root
        root.title("Laptop Executor")
        root.geometry("540x390")
        root.minsize(500,350)
        self.status=tk.StringVar(value="Connecting…")
        self.detail=tk.StringVar(value="Your commands come from ChatGPT.")
        self.device=tk.StringVar(value="")
        self.keep=tk.BooleanVar(value=settings()["keep_ready"])
        self.busy=False
        frame=ttk.Frame(root,padding=24);frame.pack(fill="both",expand=True)
        ttk.Label(frame,text="Laptop Executor",font=("Arial",21,"bold")).pack(anchor="w")
        ttk.Label(frame,text="Connected tools for ChatGPT").pack(anchor="w",pady=(4,20))
        ttk.Label(frame,textvariable=self.status,font=("Arial",14,"bold")).pack(anchor="w")
        ttk.Label(frame,textvariable=self.detail,wraplength=470).pack(anchor="w",pady=(8,4))
        ttk.Label(frame,textvariable=self.device,wraplength=470).pack(anchor="w",pady=(0,14))
        ttk.Checkbutton(frame,text="Keep apps and sessions ready",variable=self.keep,command=self.save_mode).pack(anchor="w")
        ttk.Label(frame,text="Reuse music tabs, local shells and SSH sessions.").pack(anchor="w",pady=(5,18))
        buttons=ttk.Frame(frame);buttons.pack(fill="x")
        ttk.Button(buttons,text="Reconnect",command=self.connect).pack(side="left")
        ttk.Button(buttons,text="Open ChatGPT",command=lambda:webbrowser.open("https://chatgpt.com")).pack(side="left",padx=8)
        ttk.Button(buttons,text="Connection settings",command=self.connection_settings).pack(side="left")
        if IS_MAC:
            ttk.Button(frame,text="macOS permissions",command=lambda:open_native("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")).pack(anchor="w",pady=12)
        ttk.Label(frame,text=f"Version {VERSION} · Closing this panel keeps the executor connected.",wraplength=460).pack(anchor="w",side="bottom",pady=(15,0))
        self.root.after(100,self.connect)
        self.root.after(1000,self.tick)

    def save_mode(self):
        save_settings({"keep_ready":self.keep.get()})
        self.tick(schedule=False)

    def connect(self):
        if self.busy:return
        self.busy=True
        self.status.set("Connecting…")
        def worker():
            try:start_device_host();error=None
            except Exception as exc:error=str(exc)
            def done():
                self.busy=False
                if error:self.status.set("Connection needed");self.detail.set(error)
            self.root.after(0,done)
        threading.Thread(target=worker,daemon=True).start()

    def tick(self,schedule=True):
        state=_read_state()
        if _host_alive(state):
            self.status.set("Ready for ChatGPT" if state.get("status")=="CONNECTED" else "Reconnecting…")
            self.detail.set("Useful tabs and terminal sessions stay ready." if self.keep.get() else "Power saving enabled. Idle terminal sessions can sleep.")
            self.device.set(state.get("device_name","")+" · "+state.get("device_id",""))
        elif not self.busy:self.status.set("Offline")
        if schedule:self.root.after(3000,self.tick)

    def connection_settings(self):
        window=tk.Toplevel(self.root);window.title("Executor connection");window.geometry("480x205")
        frame=ttk.Frame(window,padding=20);frame.pack(fill="both",expand=True)
        ttk.Label(frame,text="Bridge connection token",font=("Arial",12,"bold")).pack(anchor="w")
        ttk.Label(frame,text="Use your own server's bridge token. It is stored securely.",wraplength=420).pack(anchor="w",pady=6)
        value=tk.StringVar()
        ttk.Entry(frame,textvariable=value,show="•",width=50).pack(fill="x",pady=8)
        def save():
            token=value.get().strip()
            if not token:return
            try:set_secret("bridge-token",token)
            except Exception as exc:messagebox.showerror("Connection",str(exc));return
            os.environ["AI_BRIDGE_TOKEN"]=token;value.set("");window.destroy();self.connect()
        ttk.Button(frame,text="Save connection",command=save).pack(anchor="e")

def main():
    global _GUI_SOCKET
    if '--stop' in sys.argv:
        stop_installation()
        return
    _GUI_SOCKET=socket.socket()
    try:_GUI_SOCKET.bind(("127.0.0.1",8763));_GUI_SOCKET.listen(1)
    except OSError:_GUI_SOCKET.close();return
    root=tk.Tk();LaptopExecutorApp(root);root.mainloop()

def stop_installation():
    """Installer hook: target only executables in this installation directory."""
    import urllib.request
    try:
        request=urllib.request.Request('http://127.0.0.1:8765/lifecycle/prepare-sleep',data=b'{}',headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(request,timeout=5) as response:
            if not json.load(response).get('ok'):return
    except OSError:pass
    base=Path(sys.executable).resolve().parent
    allowed={str(base/name).lower() for name in ('LaptopExecutor.exe','LaptopExecutorHost.exe','LaptopExecutorAgent.exe')}
    own={os.getpid(),os.getppid()}
    victims=[]
    for p in psutil.process_iter(['exe','pid']):
        if p.pid not in own and str(p.info.get('exe') or '').lower() in allowed:victims.append(p)
    for p in victims:
        try:p.terminate()
        except psutil.NoSuchProcess:pass
    psutil.wait_procs(victims,timeout=5)

if __name__=="__main__":main()
