# Makes sure the Video Watch background service is running, then shows the permanent connector URL
# and copies it to the clipboard. You only need to paste this URL into ChatGPT once.
$home_dir = Join-Path $env:USERPROFILE ".video-watch"
$status   = Join-Path $home_dir "service_status.txt"
$tokFile  = Join-Path $home_dir "ngrok_token.txt"
if (-not (Test-Path $tokFile)) {
    Write-Host "Missing $tokFile"
    Write-Host "Put your ngrok authtoken on line 1 and your free static domain on line 2, then run this again."
    Read-Host "Press Enter to close"; exit 1
}
$running = $false
try { $m = [System.Threading.Mutex]::OpenExisting("Local\VideoWatchService"); $running = $true; $m.Dispose() } catch {}
if (-not $running) {
    Write-Host "Starting the Video Watch service in the background..."
    Remove-Item $status -ErrorAction SilentlyContinue
    Start-Process wscript.exe -ArgumentList "`"$(Join-Path $PSScriptRoot 'Video Watch.vbs')`""
}
$domain = ((Get-Content $tokFile | ForEach-Object { $_.Trim() } | Where-Object { $_ })[1] -replace '^https?://', '').TrimEnd('/')
$token  = $null
for ($i = 0; $i -lt 40; $i++) {
    if (Test-Path (Join-Path $home_dir "http_token.txt")) { $token = (Get-Content (Join-Path $home_dir "http_token.txt") -Raw).Trim() }
    if ($token -and (Test-Path $status) -and ((Get-Content $status -Raw) -notmatch '^STOPPED')) { break }
    Start-Sleep -Milliseconds 500
}
if ((Test-Path $status) -and ((Get-Content $status -Raw) -match '^ERROR')) { Get-Content $status; Read-Host "Press Enter to close"; exit 1 }
$url = "https://$domain/mcp/$token"
Set-Clipboard $url
Write-Host ""
Write-Host "Video Watch is running in the background (it also starts by itself when you log in)."
Write-Host "Permanent connector URL (copied to clipboard - keep it private, it is the password):"
Write-Host "  $url"
Write-Host ""
Write-Host "This URL never changes. Paste it into ChatGPT once:"
Write-Host "  Settings -> Apps (Connectors) -> Create   URL: paste   Authentication: No authentication"
Write-Host "To stop it: double-click 'Stop Video Watch.cmd'."
Read-Host "Press Enter to close this window (Video Watch keeps running)"
