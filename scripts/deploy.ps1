# One-command deploy of AutoCreateVideo to https://video.farmer.io.vn through the existing
# Cloudflare Tunnel (free plan). Safe to run again: every step is idempotent.
#   1. add  video.farmer.io.vn -> http://127.0.0.1:<AppPort>  to ~/.cloudflared/config.yml
#   2. create/overwrite the DNS CNAME for video.farmer.io.vn pointing at the tunnel
#   3. restart every service + the tunnel (start-all.ps1)
#   4. check the public URL answers
# Only the dashboard is public; VideoScript and Dola stay on 127.0.0.1.
param([switch]$NoDola)

# Continue: cloudflared logs to stderr, which PowerShell 5.1 would turn into a terminating error.
$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot "ports.ps1")

$CfDir = Join-Path $env:USERPROFILE ".cloudflared"
$CfConfig = Join-Path $CfDir "config.yml"
$Service = "http://127.0.0.1:$AppPort"

if (-not $Cloudflared) {
    throw "cloudflared not found. Install: winget install --id Cloudflare.cloudflared"
}
if (-not (Test-Path (Join-Path $CfDir "cert.pem"))) {
    throw "Not logged in to Cloudflare. Run once: cloudflared tunnel login"
}
if (-not (Test-Path $CfConfig)) { throw "Missing $CfConfig (tunnel $TunnelName)" }

# ---------------------------------------------------------------- 1. ingress rule
Write-Host "[1/4] Tunnel ingress: $PublicHost -> $Service" -ForegroundColor Cyan
$lines = [System.Collections.Generic.List[string]](Get-Content $CfConfig -Encoding UTF8)
$hostIdx = -1
for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match "^\s*-\s*hostname:\s*$([regex]::Escape($PublicHost))\s*$") { $hostIdx = $i; break }
}
$changed = $false
if ($hostIdx -ge 0) {
    $svcLine = "    service: $Service"
    if ($lines[$hostIdx + 1].Trim() -ne $svcLine.Trim()) {
        $lines[$hostIdx + 1] = $svcLine
        $changed = $true
    }
} else {
    $catchAll = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match "^\s*-\s*service:\s*http_status:404") { $catchAll = $i; break }
    }
    if ($catchAll -lt 0) { throw "No catch-all '- service: http_status:404' rule in $CfConfig" }
    $lines.Insert($catchAll, "    service: $Service")
    $lines.Insert($catchAll, "  - hostname: $PublicHost")
    $changed = $true
}
if ($changed) {
    Copy-Item $CfConfig "$CfConfig.bak-$(Get-Date -Format yyyyMMdd-HHmmss)"
    [System.IO.File]::WriteAllLines($CfConfig, $lines, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "  config.yml updated (backup kept next to it)"
} else {
    Write-Host "  already there"
}
& $Cloudflared tunnel ingress validate
if ($LASTEXITCODE -ne 0) { throw "config.yml is invalid" }

# ---------------------------------------------------------------- 2. DNS
Write-Host "[2/4] DNS: $PublicHost -> tunnel $TunnelName" -ForegroundColor Cyan
& $Cloudflared tunnel route dns --overwrite-dns $TunnelName $PublicHost
if ($LASTEXITCODE -ne 0) { throw "Could not create the DNS record" }

# ---------------------------------------------------------------- 3. services
Write-Host "[3/4] Restarting services" -ForegroundColor Cyan
& (Join-Path $PSScriptRoot "start-all.ps1") -NoDola:$NoDola

# ---------------------------------------------------------------- 4. check
Write-Host "[4/4] Checking https://$PublicHost" -ForegroundColor Cyan
$ok = $false
for ($i = 0; $i -lt 12 -and -not $ok; $i++) {
    try {
        $r = Invoke-WebRequest "https://$PublicHost/login" -UseBasicParsing -TimeoutSec 10
        $ok = $r.StatusCode -eq 200
    } catch { Start-Sleep -Seconds 5 }
}
if ($ok) {
    Write-Host "Deployed: https://$PublicHost" -ForegroundColor Green
} else {
    Write-Host "Public URL not answering yet (new DNS can take a minute). Try https://$PublicHost later." -ForegroundColor Yellow
}
