# Restart every part of AutoCreateVideo at once:
#   VideoScript (node), Dola render gateway (optional), AutoCreateVideo dashboard, cloudflared tunnel.
# Usage:  .\start-all.bat              restart everything
#         .\start-all.bat -NoTunnel    do not touch cloudflared
#         .\start-all.bat -NoDola      do not start the Dola gateway
#         .\start-all.bat -Stop        stop everything (except cloudflared)
# Logs:   logs\services\<name>.log / <name>.err.log
param(
    [switch]$NoTunnel,
    [switch]$NoDola,
    [switch]$Stop
)

# Continue: cloudflared logs to stderr, which PowerShell 5.1 would turn into a terminating error.
$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot "ports.ps1")

$AppRoot = Split-Path -Parent $PSScriptRoot
$ExtRoot = Split-Path -Parent $AppRoot
$VideoScriptDir = Join-Path $ExtRoot "VideoScript"
$MusePython = Join-Path $ExtRoot "MuseAI-API\.venv\Scripts\python.exe"
$DolaDir = "E:\Dola\dola-render-gateway"
$DolaPython = "C:\Users\QUAN\anaconda3\envs\py12\python.exe"
$LogDir = Join-Path $AppRoot "logs\services"
New-Item -ItemType Directory -Force $LogDir | Out-Null

function Stop-Port([int]$Port) {
    # No -State filter: on some Windows builds the State field comes back empty.
    $owners = Get-NetTCPConnection -LocalPort $Port -ErrorAction SilentlyContinue |
        Where-Object { $_.RemotePort -eq 0 } | Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($procId in $owners) {
        if ($procId -gt 4) {
            Write-Host "  stop PID $procId (port $Port)"
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
    }
}

function Stop-ByCommandLine([string]$Pattern) {
    Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine -like $Pattern } |
        ForEach-Object {
            Write-Host "  stop PID $($_.ProcessId) ($($_.Name))"
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
}

function Start-Service2([string]$Name, [string]$Exe, [string[]]$ArgList, [string]$WorkDir, [hashtable]$Env = @{}) {
    foreach ($key in $Env.Keys) { Set-Item "env:$key" $Env[$key] }
    $out = Join-Path $LogDir "$Name.log"
    $err = Join-Path $LogDir "$Name.err.log"
    Start-Process -FilePath $Exe -ArgumentList $ArgList -WorkingDirectory $WorkDir `
        -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden | Out-Null
    foreach ($key in $Env.Keys) { Remove-Item "env:$key" -ErrorAction SilentlyContinue }
}

function Wait-Port([string]$Name, [int]$Port, [int]$Seconds = 40) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $client = New-Object System.Net.Sockets.TcpClient
        $open = $false
        try { $client.Connect("127.0.0.1", $Port); $open = $true } catch { } finally { $client.Close() }
        if ($open) {
            Write-Host ("  [OK]   {0,-16} http://127.0.0.1:{1}" -f $Name, $Port) -ForegroundColor Green
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    Write-Host ("  [FAIL] {0,-16} port {1} not listening - see logs\services\{0}.err.log" -f $Name, $Port) -ForegroundColor Red
    return $false
}

# ---------------------------------------------------------------- stop
Write-Host "Stopping old processes..." -ForegroundColor Cyan
Stop-Port $AppPort
Stop-Port $VideoScriptPort
# Instances still on the old default port 8790.
Stop-ByCommandLine "*-m autovideo.server*"
if (-not $NoDola) {
    Stop-Port $DolaPort
    Stop-ByCommandLine "*uvicorn server:app*--port 8000*"   # Dola started by its own start_server.ps1
}
if ($Stop) { Write-Host "Stopped."; exit 0 }

# ---------------------------------------------------------------- point AutoCreateVideo at the new ports
# settings.json holds the machine-wide service URLs; update them in place (keeps every other value).
$settingsFix = @"
import json, pathlib
p = pathlib.Path(r'$AppRoot') / 'settings.json'
if p.exists():
    d = json.loads(p.read_text(encoding='utf-8'))
    d['videoscript_url'] = 'http://127.0.0.1:$VideoScriptPort'
    d['dola_url'] = 'http://127.0.0.1:$DolaPort'
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding='utf-8')
"@
& $MusePython -c $settingsFix

# ---------------------------------------------------------------- start
Write-Host "Starting services..." -ForegroundColor Cyan
Start-Service2 "videoscript" "node" @("server.js") $VideoScriptDir @{ PORT = "$VideoScriptPort"; HOST = "127.0.0.1" }

$dolaStarted = $false
if (-not $NoDola -and (Test-Path $DolaDir)) {
    $py = if (Test-Path $DolaPython) { $DolaPython } else { "python" }
    Start-Service2 "dola" $py @("-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "$DolaPort") $DolaDir `
        @{ DOLA_PORT = "$DolaPort"; PYTHONIOENCODING = "utf-8" }
    $dolaStarted = $true
}

Start-Service2 "autovideo" $MusePython @("-m", "autovideo.server", "--port", "$AppPort") $AppRoot @{ PYTHONIOENCODING = "utf-8" }

if (-not $NoTunnel) {
    # The tunnel also serves the other farmer.io.vn sites: they blink for a few seconds.
    Stop-ByCommandLine "*cloudflared*tunnel run $TunnelName*"
    Start-Service2 "cloudflared" $Cloudflared @("tunnel", "run", $TunnelName) $AppRoot
}

# ---------------------------------------------------------------- check
Write-Host "Checking..." -ForegroundColor Cyan
$null = Wait-Port "videoscript" $VideoScriptPort
if ($dolaStarted) { $null = Wait-Port "dola" $DolaPort 60 }
$null = Wait-Port "autovideo" $AppPort
if (-not $NoTunnel) {
    Start-Sleep -Seconds 4
    if (Get-Process cloudflared -ErrorAction SilentlyContinue) {
        Write-Host ("  [OK]   {0,-16} https://{1}" -f "cloudflared", $PublicHost) -ForegroundColor Green
    } else {
        Write-Host "  [FAIL] cloudflared      see logs\services\cloudflared.err.log" -ForegroundColor Red
    }
}
