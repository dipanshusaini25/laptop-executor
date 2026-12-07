"""Outbound-only device worker; preserves native MCP content and never retries a tool call."""
import base64,json,os,sys,time,urllib.request,urllib.error
from pathlib import Path
ROOT=Path.home()/'.video-watch'
CONFIG=Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/'device-relay.json'
cfg=json.loads(CONFIG.read_text(encoding='utf-8-sig'))
BASE=cfg['relay'].rstrip('/')
DEV=cfg['device_id']
KEY=cfg['device_key']
LOCAL='http://127.0.0.1:8791'
def request(url,body=None,headers=None,timeout=30):
    hdr={'Accept':'application/json, text/event-stream',**(headers or {})}
    data=None if body is None else json.dumps(body).encode()
    if data is not None: hdr['Content-Type']='application/json'
    with urllib.request.urlopen(urllib.request.Request(url,data=data,headers=hdr),timeout=timeout) as r:
        raw=r.read(64*1024*1024+1)
        if len(raw)>64*1024*1024: raise ValueError('Response exceeds 64 MiB')
        return raw,dict(r.headers.items())
def decode(raw):
    if not raw: return {}
    s=raw.decode()
    try: return json.loads(s)
    except ValueError:
        for line in s.splitlines():
            if line.startswith('data:'):
                obj=json.loads(line[5:].strip())
                if 'result' in obj or 'error' in obj: return obj
        raise
def relay(action,body,timeout=25):
    raw,_=request(f'{BASE}/agent/{DEV}/{action}',body,{'Authorization':'Bearer '+KEY},timeout)
    return decode(raw)
class Client:
    def __init__(self):
        self.secret=(ROOT/'http_token.txt').read_text().strip()
        self.url=LOCAL+'/mcp/'+self.secret
        self.headers={}; self.seq=0
        response,h=self.call('initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'jobwatch-agent','version':'2.0.0'}},raw=True)
        sid=next((v for k,v in h.items() if k.lower()=='mcp-session-id'),None)
        if sid: self.headers['Mcp-Session-Id']=sid
        self.headers['MCP-Protocol-Version']=response.get('result',{}).get('protocolVersion','2025-03-26')
        request(self.url,{'jsonrpc':'2.0','method':'notifications/initialized'},self.headers)
    def call(self,method,params=None,raw=False):
        self.seq+=1
        data,h=request(self.url,{'jsonrpc':'2.0','id':self.seq,'method':method,'params':params or {}},self.headers,timeout=900)
        obj=decode(data)
        if raw: return obj,h
        if 'error' in obj: return {'error':obj['error'].get('message','MCP error')}
        return obj.get('result',{})
    def rewrite(self,obj):
        # Replace only generated local file download URLs; preserve other content.
        if isinstance(obj,dict): return {k:self.rewrite(v) for k,v in obj.items()}
        if isinstance(obj,list): return [self.rewrite(x) for x in obj]
        if isinstance(obj,str):
            import re
            # Old audio URLs contain the local access token, never expose it to other devices.
            return re.sub(r'https?://[^\s"<>]+/files/'+re.escape(self.secret)+r'/([A-Za-z0-9_.-]+)',lambda m:'jobwatch-file://'+DEV+'/'+m.group(1),obj)
        return obj
    def run(self,job):
        if job['kind']=='tool':
            return self.rewrite(self.call('tools/call',{'name':job['name'],'arguments':job['arguments']}))
        if job['kind']=='file':
            raw,h=request(LOCAL+'/files/'+self.secret+'/'+job['name'],timeout=60)
            return {'data':base64.b64encode(raw).decode(),'mime':next((v for k,v in h.items() if k.lower()=='content-type'),'application/octet-stream')}
        return {'error':'Invalid job kind'}
def main():
    while True:
        try:
            client=Client()
            catalog=client.call('tools/list')
            if 'error' in catalog: raise RuntimeError('Catalog unavailable')
            relay('hello',{'tools':catalog['tools']})
            print('CONNECTED '+DEV+' tools='+str(len(catalog['tools'])),flush=True)
            while True:
                data=relay('poll',{},25)
                job=data.get('job')
                if not job: continue
                try: result=client.run(job)
                except Exception as exc: result={'error':'Local call failed; check device before retry: '+type(exc).__name__}
                # Retry delivery of a result only, never repeat the original command.
                for attempt in range(5):
                    try: relay('result',{'job':job['job'],'result':result},60); break
                    except urllib.error.HTTPError as e:
                        if e.code==409: break
                        time.sleep(2)
                    except Exception: time.sleep(2)
                else: raise RuntimeError('Result delivery failed; no tool retry')
        except Exception as exc:
            print('Reconnect: '+type(exc).__name__,flush=True); time.sleep(5)
if __name__=='__main__': main()
