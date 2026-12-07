#!/usr/bin/env python3
"""Single public MCP endpoint, independent authenticated polling agents."""
import base64, copy, hmac, json, os, queue, re, secrets, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parent
CFG=json.loads((ROOT/'relay-config.json').read_text(encoding='utf-8-sig'))
PUBLIC=CFG['public_token']
KEYS=CFG['devices']
LOCK=threading.RLock()
STATES={}
PENDING={}
MAX=64*1024*1024
TTL=35
TIMEOUT=900
ID_PATTERN=re.compile(r'^[A-Za-z0-9_-]{1,64}$')

def equal(a,b):
    return isinstance(a,str) and isinstance(b,str) and hmac.compare_digest(a,b)
def online(s):
    return time.monotonic()-s['seen'] < TTL or bool(s.get('busy'))
def state(device):
    return STATES.setdefault(device,{'seen':-1e9,'tools':[],'jobs':queue.Queue(maxsize=1),'busy':None})
def rpc_error(i,code,msg):
    return {'jsonrpc':'2.0','id':i,'error':{'code':code,'message':msg}}
def rpc_ok(i,result):
    return {'jsonrpc':'2.0','id':i,'result':result}
def tool_error(message):
    return {'content':[{'type':'text','text':message}],'isError':True}
def cached_tools():
    with LOCK:
        catalog={}
        for dev,s in STATES.items():
            for t in s['tools']:
                if t.get('name')!='watcher_devices':
                    catalog.setdefault(t['name'],copy.deepcopy(t))
        if not catalog:
            try:
                for t in json.loads((ROOT/'catalog.json').read_text()):
                    catalog[t['name']]=t
            except (OSError,ValueError): pass
        for t in catalog.values():
            schema=t.setdefault('inputSchema',{'type':'object','properties':{}})
            schema.setdefault('properties',{})['device_id']={'type':'string','description':'Target Job Watcher device ID. Required when multiple devices are online. Never falls back.'}
        return [{'name':'watcher_devices','description':'List enrolled Job Watcher devices and their online/busy status. Call before choosing a target.','inputSchema':{'type':'object','properties':{},'additionalProperties':False}}]+list(catalog.values())
def select_device(explicit):
    with LOCK:
        active=[d for d,s in STATES.items() if online(s)]
        if explicit is not None:
            if not isinstance(explicit,str) or explicit not in active: raise ValueError('Selected device is offline or unknown; no fallback.')
            return explicit
        if len(active)!=1: raise ValueError('Specify device_id; exactly one device must be online for implicit selection.')
        return active[0]
def dispatch(device,payload):
    with LOCK:
        s=state(device)
        if not online(s): raise ValueError('Selected device is offline.')
        if s['busy']: raise ValueError('Selected device is busy; no retry or fallback.')
        job=secrets.token_hex(16)
        event=threading.Event()
        p={'device':device,'event':event,'result':None}
        PENDING[job]=p
        s['busy']=job
        try: s['jobs'].put_nowait({'job':job,**payload})
        except queue.Full:
            s['busy']=None; PENDING.pop(job,None); raise ValueError('Device queue occupied.')
    if not event.wait(TIMEOUT):
        # Keep it busy until its original result or next agent reconnect, never retry.
        with LOCK: PENDING.pop(job,None)
        raise ValueError('Device result timed out; execution may have occurred. Inspect device before retrying.')
    with LOCK: PENDING.pop(job,None)
    return p['result']

def rewrite_files(obj):
    if isinstance(obj,dict): return {k:rewrite_files(v) for k,v in obj.items()}
    if isinstance(obj,list): return [rewrite_files(v) for v in obj]
    if isinstance(obj,str):
        return re.sub(r'jobwatch-file://([A-Za-z0-9_-]+)/([A-Za-z0-9_.-]+)',lambda m:CFG['public_base'].rstrip('/')+'/files/'+PUBLIC+'/'+m.group(1)+'/'+m.group(2),obj)
    return obj
class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*args): pass # paths contain secrets
    def send_json(self,status,obj=None):
        data=b'' if obj is None else json.dumps(obj,separators=(',',':'),ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        if data: self.wfile.write(data)
    def read_json(self):
        n=int(self.headers.get('Content-Length','0'))
        if n<0 or n>MAX: raise ValueError('Request too large.')
        return json.loads(self.rfile.read(n))
    def worker(self,path):
        parts=path.split('/')
        if len(parts)!=4 or parts[1]!='agent' or not ID_PATTERN.fullmatch(parts[2]): return None,None
        dev,action=parts[2:]
        key=KEYS.get(dev)
        if not key or not equal(self.headers.get('Authorization',''),'Bearer '+key): return None,None
        return dev,action
    def do_GET(self):
        path=urlsplit(self.path).path
        if path=='/health': return self.send_json(200,{'status':'ok'})
        if path.startswith('/files/'):
            parts=path.split('/')
            if len(parts) not in (4,5) or not equal(parts[2],PUBLIC): return self.send_json(404)
            try:
                dev=select_device(parts[3] if len(parts)==5 else None)
                name=parts[-1]
                if not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',name): raise ValueError('Invalid file name.')
                result=dispatch(dev,{'kind':'file','name':name})
                if result.get('error'): return self.send_json(502,{'error':result['error']})
                raw=base64.b64decode(result['data'],validate=True)
                self.send_response(200); self.send_header('Content-Type',result.get('mime','application/octet-stream')); self.send_header('Content-Length',str(len(raw))); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(raw)
            except Exception: return self.send_json(503,{'error':'File unavailable on target.'})
            return
        if equal(path,'/mcp/'+PUBLIC): return self.send_json(405)
        return self.send_json(404)
    def do_DELETE(self):
        return self.send_json(405 if equal(urlsplit(self.path).path,'/mcp/'+PUBLIC) else 404)
    def do_POST(self):
        path=urlsplit(self.path).path
        try:
            if path.startswith('/agent/'):
                dev,action=self.worker(path)
                if not dev: return self.send_json(401)
                body=self.read_json()
                with LOCK:
                    s=state(dev); s['seen']=time.monotonic()
                    if action=='hello':
                        if s['busy']:
                            return self.send_json(409,{'error':'Existing in-flight job; inspect before reconnecting.'})
                        tools=body.get('tools',[])
                        if not isinstance(tools,list) or len(tools)>1000: raise ValueError('Invalid catalog')
                        s['tools']=tools
                        try:
                            tmp=ROOT/'catalog.tmp'
                            tmp.write_text(json.dumps(tools)); tmp.replace(ROOT/'catalog.json')
                        except OSError: pass
                        return self.send_json(200,{'ok':True})
                    if action=='result':
                        job=body.get('job')
                        if s['busy']!=job: return self.send_json(409,{'error':'Unknown job'})
                        p=PENDING.get(job)
                        s['busy']=None
                        if p: p['result']=body['result']; p['event'].set()
                        return self.send_json(200,{'ok':True})
                    if action!='poll': return self.send_json(404)
                    q=s['jobs']
                try: job=q.get(timeout=12)
                except queue.Empty: job=None
                with LOCK: s['seen']=time.monotonic()
                return self.send_json(200,{'job':job})
            if not equal(path,'/mcp/'+PUBLIC): return self.send_json(404)
            req=self.read_json()
            if not isinstance(req,dict): return self.send_json(400,rpc_error(None,-32600,'Invalid request'))
            method=req.get('method'); i=req.get('id'); params=req.get('params') or {}
            if 'id' not in req: return self.send_json(202)
            if method=='initialize':
                return self.send_json(200,rpc_ok(i,{'protocolVersion':params.get('protocolVersion','2025-03-26'),'capabilities':{'tools':{}},'serverInfo':{'name':'Video Watch multi-device','version':'2.0.0'}}))
            if method=='ping': return self.send_json(200,rpc_ok(i,{}))
            if method=='tools/list': return self.send_json(200,rpc_ok(i,{'tools':cached_tools()}))
            if method=='tools/call':
                name=params.get('name'); args=params.get('arguments') or {}
                if not isinstance(args,dict): return self.send_json(200,rpc_error(i,-32602,'Arguments must be an object'))
                if name=='watcher_devices':
                    with LOCK: info=[{'device_id':d,'online':online(s),'busy':bool(s['busy']),'tools':len(s['tools'])} for d,s in STATES.items()]
                    return self.send_json(200,rpc_ok(i,{'content':[{'type':'text','text':json.dumps(info)}]}))
                try:
                    dev=select_device(args.pop('device_id',None))
                    result=dispatch(dev,{'kind':'tool','name':name,'arguments':args})
                    if result.get('error'): result=tool_error(str(result['error']))
                    return self.send_json(200,rpc_ok(i,rewrite_files(result)))
                except ValueError as e: return self.send_json(200,rpc_ok(i,tool_error(str(e))))
            return self.send_json(200,rpc_error(i,-32601,'Method not supported'))
        except (ValueError,KeyError,TypeError,json.JSONDecodeError): return self.send_json(400,{'error':'Invalid request'})
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception:
            try: self.send_json(500,{'error':'Relay internal error'})
            except Exception: pass

if __name__=='__main__':
    ThreadingHTTPServer(('127.0.0.1',18791),Handler).serve_forever()
