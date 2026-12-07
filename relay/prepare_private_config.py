import json,secrets
from pathlib import Path
root=Path.home()/'.video-watch'
out=root/'relay-stage'
out.mkdir(exist_ok=True)
public=(root/'http_token.txt').read_text().strip()
lines=[x.strip() for x in (root/'ngrok_token.txt').read_text(encoding='utf-8-sig').splitlines() if x.strip()]
domain=lines[1].removeprefix('https://').removeprefix('http://').rstrip('/')
assert len(public)>=32 and len(lines[0])>=20 and '/' not in domain
relayfile=out/'relay-config.json'
if relayfile.exists(): raise RuntimeError('Existing stage config; refusing to rotate keys')
devices={'laptop-1':secrets.token_urlsafe(32),'laptop-2':secrets.token_urlsafe(32)}
cfg={'public_token':public,'public_base':'https://'+domain,'devices':devices}
def save(name,obj):
    (out/name).write_text(json.dumps(obj,indent=2),encoding='utf-8')
save('relay-config.json',cfg)
save('agent-stage.json',{'relay':'http://127.0.0.1:18792','device_id':'laptop-1','device_key':devices['laptop-1']})
save('device-relay.json',{'relay':cfg['public_base'],'device_id':'laptop-1','device_key':devices['laptop-1']})
save('laptop-2-enrollment.json',{'relay':cfg['public_base'],'device_id':'laptop-2','device_key':devices['laptop-2']})
# systemd environment file, no token printed
(out/'ngrok.env').write_text('NGROK_AUTHTOKEN='+lines[0]+'\nJOBWATCH_DOMAIN='+domain+'\n',encoding='utf-8')
print('Stage credentials created in private user data, separate keys for two devices.')
