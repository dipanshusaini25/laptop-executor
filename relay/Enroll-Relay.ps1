param([Parameter(Mandatory=$true)][string]$EnrollmentFile)
$ErrorActionPreference='Stop'
$root=Join-Path $env:USERPROFILE '.video-watch'
if(!(Test-Path (Join-Path $root 'venv\Scripts\python.exe'))){throw 'Install the compact watcher first'}
if(Test-Path (Join-Path $root 'device-relay.json')){throw 'Device already enrolled; refusing to overwrite'}
$cfg=Get-Content -LiteralPath $EnrollmentFile -Raw | ConvertFrom-Json
if($cfg.relay -notmatch '^https://[a-zA-Z0-9.-]+$' -or $cfg.device_id -notmatch '^[a-zA-Z0-9_-]{1,64}$' -or $cfg.device_key.Length -lt 32){throw 'Invalid private enrollment file'}
if(Get-NetTCPConnection -LocalPort 8791 -State Listen -ErrorAction SilentlyContinue){throw 'Stop existing watcher before enrolling'}
Copy-Item -LiteralPath $EnrollmentFile -Destination (Join-Path $root 'device-relay.json')
Copy-Item (Join-Path $root 'app\video_watch_service.ps1') (Join-Path $root 'app\video_watch_service.single-device.bak.ps1') -ErrorAction Stop
Copy-Item (Join-Path $root 'app\video_watch_service.relay.ps1') (Join-Path $root 'app\video_watch_service.ps1') -Force
$startup=[Environment]::GetFolderPath('Startup')
Copy-Item (Join-Path $root 'app\Video Watch.vbs') (Join-Path $startup 'Video Watch.vbs') -Force
Start-Process wscript.exe -ArgumentList ('"'+(Join-Path $root 'app\Video Watch.vbs')+'"')
Write-Host 'Enrolled. The same existing public MCP URL serves both devices. Keep the private enrollment file secure.'
