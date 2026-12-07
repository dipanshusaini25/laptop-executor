import json,threading,urllib.request,urllib.error
from pathlib import Path
cfg=json.loads((Path.home()/'.video-watch'/'relay-stage'/'relay-config.json').read_text())
base='http://127.0.0.1:18792'
def post(path,body,token=None):
    headers={'Content-Type':'application/json','Accept':'application/json'}
    if token: headers['Authorization']='Bearer '+token
    with urllib.request.urlopen(urllib.request.Request(base+path,data=json.dumps(body).encode(),headers=headers),timeout=25) as r:
        return json.load(r)
def rpc(name,args):
    return post('/mcp/'+cfg['public_token'],{'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}})['result']
# A short-lived simulated device using the reserved second-device credential.
# No commands are sent to another physical laptop.
dev='laptop-2'; key=cfg['devices'][dev]
post('/agent/'+dev+'/hello',{'tools':[{'name':'video_status','inputSchema':{'type':'object','properties':{}}}]},key)
def dummy():
    j=post('/agent/'+dev+'/poll',{},key)['job']
    assert j['name']=='video_status'
    post('/agent/'+dev+'/result',{'job':j['job'],'result':{'content':[{'type':'text','text':'SIMULATED_SECOND_DEVICE_ONLY'}]}},key)
t=threading.Thread(target=dummy,daemon=True);t.start()
assert rpc('video_status',{}).get('isError')
assert rpc('video_status',{'device_id':dev})['content'][0]['text']=='SIMULATED_SECOND_DEVICE_ONLY'
t.join(5);assert not t.is_alive()
assert not rpc('video_status',{'device_id':'laptop-1'}).get('isError')
try: post('/agent/'+dev+'/hello',{'tools':[]},'invalid-key')
except urllib.error.HTTPError as e: assert e.code==401
else: raise RuntimeError('Invalid credential accepted')
print('SIMULATED_TWO_DEVICE_ROUTING_OK; AMBIGUITY_REJECTED; AUTH_REJECTED')
