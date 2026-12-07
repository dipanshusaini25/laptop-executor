"""Native macOS desktop operations using normal System Events permission prompts."""
import json
import subprocess
from typing import Optional
import pyautogui
from fastapi import APIRouter
from pydantic import BaseModel, Field

router=APIRouter(prefix="/desktop",tags=["desktop"])

class WindowTargetRequest(BaseModel):
    hwnd:Optional[int]=None
    title:Optional[str]=None
    exact_title:bool=False
class WindowListRequest(BaseModel):
    query:Optional[str]=None
    max_results:int=Field(default=40,ge=1,le=200)
class WindowMoveResizeRequest(WindowTargetRequest):
    x:int
    y:int
    width:int=Field(ge=100,le=10000)
    height:int=Field(ge=80,le=10000)
class DoubleClickRequest(BaseModel):
    x:int
    y:int
    button:str="left"
    interval:float=0.12
class ScrollRequest(BaseModel):
    clicks:int=Field(ge=-100,le=100)
    x:Optional[int]=None
    y:Optional[int]=None
class KeyRequest(BaseModel):
    key:str
    presses:int=1
    interval:float=0.0

JXA=r'''
function run(argv) {
 const request=JSON.parse(argv[0]),se=Application('System Events'),windows=[];
 const processes=se.applicationProcesses.whose({backgroundOnly:false})();
 for(const process of processes) {
  let ws;try{ws=process.windows()}catch(_){continue}
  for(let index=0;index<ws.length;index++) {
   const window=ws[index];let title='';try{title=window.name()}catch(_){}
   windows.push({pid:process.unixId(),title:title,app:process.name(),index:index,frontmost:process.frontmost(),process:process,window:window});
  }
 }
 if(request.action==='list'||request.action==='active') {
  let selected=windows.filter(w=>!request.query||w.title.toLowerCase().includes(request.query.toLowerCase()));
  if(request.action==='active')selected=selected.filter(w=>w.frontmost).slice(0,1);
  return JSON.stringify({ok:true,windows:selected.slice(0,request.max_results||40).map(w=>({pid:w.pid,title:w.title,app:w.app,index:w.index,active:w.frontmost}))});
 }
 if(!request.title)throw Error('WINDOW_TITLE_REQUIRED: supply a unique visible title on macOS');
 const selected=windows.filter(w=>request.exact_title?w.title===request.title:w.title.toLowerCase().includes(request.title.toLowerCase()));
 if(selected.length!==1)throw Error(selected.length?'AMBIGUOUS_WINDOW: use an exact unique title':'WINDOW_NOT_FOUND');
 const target=selected[0];
 if(request.action==='focus'){target.process.frontmost=true;target.window.actions.byName('AXRaise').perform()}
 else if(request.action==='minimize')target.window.attributes.byName('AXMinimized').value=true;
 else if(request.action==='restore')target.window.attributes.byName('AXMinimized').value=false;
 else if(request.action==='move-resize'){target.window.position=[request.x,request.y];target.window.size=[request.width,request.height]}
 else if(request.action==='close')target.window.buttons.whose({subrole:'AXCloseButton'})()[0].click();
 else throw Error('UNSUPPORTED_WINDOW_ACTION');
 return JSON.stringify({ok:true,title:target.title,pid:target.pid,action:request.action});
}
'''

def operate(action,**params):
    try:
        result=subprocess.run(["/usr/bin/osascript","-l","JavaScript","-e",JXA,json.dumps({"action":action,**params})],capture_output=True,text=True,timeout=10)
        if result.returncode:
            return {"ok":False,"error":result.stderr.strip()[:1500],"platform":"macos",
                    "permission_hint":"Allow Laptop Executor in Privacy & Security > Accessibility and Automation when requested."}
        return json.loads(result.stdout)
    except Exception as exc:return {"ok":False,"error":str(exc)}

@router.get("/info")
def info():
    width,height=pyautogui.size()
    return {"ok":True,"platform":"macos","width":width,"height":height,"window_target":"unique visible title"}
@router.post("/windows/list")
def window_list(req:WindowListRequest):return operate("list",**req.model_dump())
@router.get("/windows/active")
def active():return operate("active")
@router.post("/windows/focus")
def focus(req:WindowTargetRequest):return operate("focus",**req.model_dump())
@router.post("/windows/minimize")
def minimize(req:WindowTargetRequest):return operate("minimize",**req.model_dump())
@router.post("/windows/restore")
def restore(req:WindowTargetRequest):return operate("restore",**req.model_dump())
@router.post("/windows/maximize")
def maximize(req:WindowTargetRequest):
    width,height=pyautogui.size()
    return operate("move-resize",**req.model_dump(),x=0,y=25,width=width,height=max(80,height-60))
@router.post("/windows/move-resize")
def move_resize(req:WindowMoveResizeRequest):return operate("move-resize",**req.model_dump())
@router.post("/windows/close")
def close(req:WindowTargetRequest):return operate("close",**req.model_dump())
@router.post("/mouse/double-click")
def double_click(req:DoubleClickRequest):
    pyautogui.doubleClick(req.x,req.y,interval=req.interval,button=req.button);return {"ok":True}
@router.post("/mouse/scroll")
def scroll(req:ScrollRequest):
    pyautogui.scroll(req.clicks,x=req.x,y=req.y);return {"ok":True}
@router.post("/keyboard/press")
def key_press(req:KeyRequest):
    pyautogui.press(req.key,presses=max(1,min(100,req.presses)),interval=max(0,min(1,req.interval)));return {"ok":True}
