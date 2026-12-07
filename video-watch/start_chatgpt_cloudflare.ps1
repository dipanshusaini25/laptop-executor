# Starts Video Watch for normal ChatGPT (chatgpt.com / ChatGPT app chat):
#   local MCP server (HTTP, 127.0.0.1:8791)  <-- Cloudflare tunnel (direct, no VPS) <-- ChatGPT
# Prints the connector URL and copies it to the clipboard. Close this window to stop everything.

$ErrorActionPreference = "Stop"
$home_dir = Join-Path $env:USERPROFILE ".video-watch"
$py       = Join-Path $home_dir "venv\Scripts\python.exe"
$server   = Join-Path $home_dir "app\server\server.py"
$cf       = Join-Path $home_dir "bin\cloudflared.exe"
$logs     = Join-Path $home_dir "logs"
$port     = 8791
New-Item -ItemType Directory -Force $logs | Out-Null

function Stop-VideoWatchHttp {
    # only our own server copy and tunnel (matched by their command lines)
    Get-CimInstance Win32_Process | Where-Object {
        ($_.Name -eq "python.exe" -and $_.CommandLine -match ([regex]::Escape($server) + ".*--http")) -or
        ($_.Name -eq "cloudflared.exe" -and $_.CommandLine -match "127\.0\.0\.1:$port")
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}
Stop-VideoWatchHttp  # copies left over from an earlier run

Write-Host "Starting Video Watch server..."
$srv = Start-Process $py -ArgumentList "`"$server`"", "--http" -WindowStyle Hidden -PassThru `
    -RedirectStandardError (Join-Path $logs "server.log") -RedirectStandardOutput (Join-Path $logs "server.out")

Write-Host "Opening the Cloudflare tunnel..."
$cfLog = Join-Path $logs "tunnel.log"
Remove-Item $cfLog -ErrorAction SilentlyContinue
$tun = Start-Process $cf -ArgumentList "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:$port" `
    -WindowStyle Hidden -PassThru -RedirectStandardError $cfLog -RedirectStandardOutput (Join-Path $logs "tunnel.out")

$public = $null
for ($i = 0; $i -lt 60 -and -not $public; $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-Path $cfLog) {
        $m = Select-String -Path $cfLog -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" | Select-Object -First 1
        if ($m) { $public = $m.Matches[0].Value }
    }
}
if (-not $public) { Write-Host "Tunnel did not start. See $cfLog"; Stop-VideoWatchHttp; exit 1 }

$token = (Get-Content (Join-Path $home_dir "http_token.txt") -Raw).Trim()
$url = "$public/mcp/$token"
Set-Clipboard $url
Write-Host ""
Write-Host "READY. Connector URL (copied to clipboard - keep it private, it is the password):"
Write-Host "  $url"
Write-Host ""
Write-Host "ChatGPT -> Settings -> Apps (Connectors) -> Create / Add custom MCP server"
Write-Host "  URL: paste it   Authentication: No authentication"
Write-Host "This address changes every time you run this script; update the connector URL then."
Write-Host ""
Write-Host "Leave this window open. Press Enter here to stop."
try { [void][Console]::ReadLine() } finally { Stop-VideoWatchHttp; Write-Host "Stopped." }
