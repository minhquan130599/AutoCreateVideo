# Ports and public host shared by start-all.ps1 and deploy.ps1.
# Uncommon ports so they do not collide with 3000 / 8000 / 8080 / 8787 ... used by other apps.
$AppPort = 47790          # AutoCreateVideo dashboard (the only one made public)
$VideoScriptPort = 47730  # VideoScript (local only)
$DolaPort = 47700         # Dola render gateway

$TunnelName = "langque"
$PublicHost = "video.farmer.io.vn"

# cloudflared is not always on PATH (e.g. a cmd window opened before it was installed).
$Cloudflared = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
if (-not $Cloudflared) {
    $Cloudflared = @(
        "${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe",
        "$env:ProgramFiles\cloudflared\cloudflared.exe",
        "$env:LOCALAPPDATA\Microsoft\WinGet\Links\cloudflared.exe"
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1
}
