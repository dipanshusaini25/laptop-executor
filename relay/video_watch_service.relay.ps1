# Local-only Job Watcher supervisor: HTTP server + outbound relay agent, no local public tunnel.
$ErrorActionPreference='Stop'
$root=Join-Path $env:USERPROFILE '.video-watch'
$py=Join-Path $root 'venv\Scripts\python.exe'
$server=Join-Path $root 'app\server\server.py'
$agent=Join-Path $root 'app\device_agent.py'
$config=Join-Path $root 'device-relay.json'
$logs=Join-Path $root 'logs'
$status=Join-Path $root 'service_status.txt'
$stop=Join-Path $root 'service_stop'
New-Item -ItemType Directory -Force $logs | Out-Null
$mutex=New-Object System.Threading.Mutex($false,'Local\VideoWatchService')
if(!$mutex.WaitOne(0)){exit 0}
function Status($s){Set-Content $status $s -Encoding UTF8}
function Start-LocalServer {
    $env:VIDEO_WATCH_HTTP_PORT='8791'
    Start-Process $py -ArgumentList ('"'+$server+'"'),'--http','--no-prewarm' -WindowStyle Hidden -PassThru -RedirectStandardError (Join-Path $logs 'relay-local-server.err') -RedirectStandardOutput (Join-Path $logs 'relay-local-server.out')
}
function Start-DeviceAgent {
    Start-Process $py -ArgumentList ('"'+$agent+'"'),('"'+$config+'"') -WindowStyle Hidden -PassThru -RedirectStandardError (Join-Path $logs 'relay-agent.err') -RedirectStandardOutput (Join-Path $logs 'relay-agent.out')
}
$srv=$null;$worker=$null
try {
    if(!(Test-Path $config)){throw 'Device enrollment configuration missing'}
    # Do not silently attach to an unrelated process occupying this port.
    if(Get-NetTCPConnection -LocalPort 8791 -State Listen -ErrorAction SilentlyContinue){throw 'Port 8791 is already in use. Stop old watcher before starting relay mode.'}
    Remove-Item $stop -ErrorAction SilentlyContinue
    $srv=Start-LocalServer
    Start-Sleep 3
    $worker=Start-DeviceAgent
    Status "RELAY MODE - local server and device agent started $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
    while(!(Test-Path $stop)){
        Start-Sleep 4
        if($srv.HasExited){Start-Sleep 2; $srv=Start-LocalServer}
        if($worker.HasExited){Start-Sleep 2; $worker=Start-DeviceAgent}
    }
} catch {
    Status ('ERROR: '+$_.Exception.Message)
    throw
} finally {
    foreach($proc in @($worker,$srv)){
        if($proc -and !$proc.HasExited){Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue}
    }
    Remove-Item $stop -ErrorAction SilentlyContinue
    $mutex.ReleaseMutex()
}
