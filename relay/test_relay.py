import json,sys,urllib.request
from pathlib import Path
root=Path.home()/'.video-watch'
cfg=json.loads((root/'relay-stage'/'relay-config.json').read_text())
base=sys.argv[1].rstrip('/') if len(sys.argv)>1 else 'http://127.0.0.1:18792'
url=base+'/mcp/'+cfg['public_token']
def call(method,params=None):
    req={'jsonrpc':'2.0','id':1,'method':method,'params':params or {}}
    with urllib.request.urlopen(urllib.request.Request(url,data=json.dumps(req).encode(),headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream','ngrok-skip-browser-warning':'1'}),timeout=30) as r:
        obj=json.load(r)
        if 'error' in obj: raise RuntimeError('RPC error')
        return obj['result']
assert call('initialize',{'protocolVersion':'2025-03-26'})['serverInfo']['version']=='2.0.0'
tools=call('tools/list')['tools']
assert len(tools)>=41 and any(t['name']=='video_status' and 'device_id' in t['inputSchema']['properties'] for t in tools)
print('MCP_INITIALIZE_AND_SCHEMA_OK',len(tools))
d=json.loads(call('tools/call',{'name':'watcher_devices','arguments':{}})['content'][0]['text'])
assert any(x['device_id']=='laptop-1' and x['online'] for x in d)
print('DEVICES',d)
r=call('tools/call',{'name':'video_status','arguments':{'device_id':'laptop-1'}})
assert not r.get('isError') and r.get('content')
print('EXPLICIT_ROUTING_OK',[(x.get('type'),len(x.get('text',''))) for x in r['content']])
r=call('tools/call',{'name':'video_status','arguments':{}})
assert not r.get('isError') and r.get('content')
print('LEGACY_IMPLICIT_ROUTING_OK')
r=call('tools/call',{'name':'video_status','arguments':{'device_id':'laptop-2'}})
assert r.get('isError')
print('OFFLINE_DEVICE_REJECTED_NO_FALLBACK')
