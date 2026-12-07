# Video Watch background service for normal ChatGPT, with a permanent ngrok address.
#   ChatGPT -> https://<your-static-domain>/mcp/<secret> -> ngrok -> 127.0.0.1:8791 (server.py --http)
# Runs hidden. Starts the server and the tunnel, and restarts either one if it stops.
# Started at login by "Video Watch.vbs" in the Startup folder. Stop it with "Stop Video Watch.cmd".
#
# Needs ~/.video-watch/ngrok_token.txt:  line 1 = ngrok authtoken, line 2 = your free static domain

$ErrorActionPreference = "Stop"
$home_dir = Join-Path $env:USERPROFILE ".video-watch"
$py       = Join-Path $home_dir "venv\Scripts\python.exe"
$server   = Join-Path $home_dir "app\server\server.py"
$ngrok    = Join-Path $home_dir "bin\ngrok.exe"
$logs     = Join-Path $home_dir "logs"
$status   = Join-Path $home_dir "service_status.txt"
$port     = 8791
New-Item -ItemType Directory -Force $logs | Out-Null

function Write-Status($text) { Set-Content -Path $status -Value $text -Encoding utf8 }
function Write-Log($text) { Add-Content -Path (Join-Path $logs "service.log") -Value ("{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $text) }

# one copy only
$mutex = New-Object System.Threading.Mutex($false, "Local\VideoWatchService")
if (-not $mutex.WaitOne(0)) { exit 0 }

$tokFile = Join-Path $home_dir "ngrok_token.txt"
if (-not (Test-Path $tokFile)) { Write-Status "ERROR: $tokFile is missing"; Write-Log "token file missing"; exit 1 }
$lines = @(Get-Content $tokFile | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if ($lines.Count -lt 2) { Write-Status "ERROR: ngrok_token.txt needs 2 lines: authtoken, then static domain"; exit 1 }
$env:NGROK_AUTHTOKEN = $lines[0]      # passed via environment, not the command line
$domain = ($lines[1] -replace '^https?://', '').TrimEnd('/')

function Stop-Ours {
    Get-CimInstance Win32_Process | Where-Object {
        ($_.Name -eq "python.exe" -and $_.CommandLine -match ([regex]::Escape($server) + ".*--http")) -or
        ($_.Name -eq "ngrok.exe" -and $_.CommandLine -match " $port( |$)") -or
        ($_.Name -eq "cloudflared.exe" -and $_.CommandLine -match "127\.0\.0\.1:$port")
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Start-Server {
    Write-Log "starting server"
    Start-Process $py -ArgumentList "`"$server`"", "--http" -WindowStyle Hidden -PassThru `
        -RedirectStandardError (Join-Path $logs "server.log") -RedirectStandardOutput (Join-Path $logs "server.out")
}
function Start-Tunnel {
    Write-Log "starting ngrok for $domain"
    Start-Process $ngrok -ArgumentList "http", "$port", "--url=https://$domain", "--log=stdout", "--log-format=logfmt" `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logs "ngrok.log") -RedirectStandardError (Join-Path $logs "ngrok.err")
}

Stop-Ours
$srv = Start-Server
Start-Sleep -Seconds 2
$tun = Start-Tunnel
Write-Status "RUNNING https://$domain  (started $(Get-Date -Format 'yyyy-MM-dd HH:mm'))"

try {
    while ($true) {
        Start-Sleep -Seconds 5
        if (Test-Path (Join-Path $home_dir "service_stop")) { break }
        if ($srv.HasExited) { Write-Log "server stopped (code $($srv.ExitCode)), restarting"; Start-Sleep 2; $srv = Start-Server }
        if ($tun.HasExited) { Write-Log "ngrok stopped (code $($tun.ExitCode)), restarting"; Start-Sleep 3; $tun = Start-Tunnel }
    }
} finally {
    Stop-Ours
    Remove-Item (Join-Path $home_dir "service_stop") -ErrorAction SilentlyContinue
    Write-Status "STOPPED $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
    Write-Log "service stopped"
    $mutex.ReleaseMutex()
}
