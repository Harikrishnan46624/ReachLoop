# Starts the whole local stack: database and cache, migrations, then the API, worker,
# dialler, console and (for WhatsApp) the ngrok tunnel, each in its own window.
# Anything already running is left alone, so it is safe to run again.
#
#   .\start.cmd              start everything
#   .\start.cmd -NoDialler   everything except the dialler, so no calls are placed
#   .\start.cmd -WhatIf      show what would start, and start nothing

[CmdletBinding(SupportsShouldProcess)]
param([switch]$NoDialler)

$root = Split-Path $PSScriptRoot -Parent
$backend = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'
$envFile = Join-Path $root '.env'

# Loaded up front, so that a -WhatIf run does not also report each module's aliases.
$dryRun = $WhatIfPreference
$WhatIfPreference = $false
Import-Module CimCmdlets, NetTCPIP
$WhatIfPreference = $dryRun

function Invoke-Step([string]$What, [string]$Directory, [scriptblock]$Command) {
    if (-not $PSCmdlet.ShouldProcess($Directory, $What)) { return }
    Write-Host "== $What" -ForegroundColor Cyan
    Push-Location $Directory
    try {
        & $Command
        if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)." }
    }
    finally { Pop-Location }
}

function Test-Port([int]$Port) {
    [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Test-Running([string]$ProcessName, [string]$Pattern) {
    [bool](Get-CimInstance Win32_Process -Filter "Name LIKE '$ProcessName%'" |
        Where-Object { $_.CommandLine -match $Pattern })
}

function Start-Window([string]$Title, [string]$Directory, [string]$Command, [bool]$Running) {
    if ($Running) {
        Write-Host "-- $Title is already running"
        return
    }
    if (-not $PSCmdlet.ShouldProcess($Command, "Start $Title")) { return }
    $script = "`$host.UI.RawUI.WindowTitle = 'ReachLoop $Title'; $Command"
    Start-Process powershell -WorkingDirectory $Directory `
        -ArgumentList '-NoExit', '-ExecutionPolicy', 'Bypass', '-Command', $script
    Write-Host "-- $Title started"
}

if (-not (Test-Path $envFile)) {
    throw 'No .env file. Copy .env.example to .env and set the two keys (see README, "Getting started").'
}

Invoke-Step 'Database and cache' $root { docker compose up -d --wait postgres redis }

# First run on a machine only.
if (-not (Test-Path (Join-Path $backend '.venv'))) {
    Invoke-Step 'Create the Python environment' $backend { py -3.12 -m venv .venv }
    Invoke-Step 'Install the backend' $backend { .\.venv\Scripts\pip install -e '.[dev,agent]' }
}
if (-not (Test-Path (Join-Path $frontend 'node_modules'))) {
    Invoke-Step 'Install the console' $frontend { npm install }
}

Invoke-Step 'Database migrations' $backend { .\.venv\Scripts\alembic upgrade head }

Start-Window 'API' $backend '.\.venv\Scripts\uvicorn reachloop.api.app:create_app --factory --reload' (Test-Port 8000)
Start-Window 'worker' $backend '.\.venv\Scripts\python -m reachloop.worker' (Test-Running 'python' 'reachloop[.-]worker')
if (-not $NoDialler) {
    Start-Window 'dialler' $backend '.\.venv\Scripts\python -m reachloop.dialler' (Test-Running 'python' 'reachloop[.-]dialler')
}
Start-Window 'console' $frontend 'npm run dev' (Test-Port 5173)

# The tunnel is needed only when WhatsApp has to reach this machine.
$publicUrl = Get-Content $envFile |
    Where-Object { $_ -match '^REACHLOOP_PUBLIC_API_URL=(https://\S*ngrok\S*)' } |
    ForEach-Object { $Matches[1] } |
    Select-Object -First 1
if ($publicUrl) {
    if (Get-Command ngrok -ErrorAction SilentlyContinue) {
        Start-Window 'tunnel' $root "ngrok http 8000 --url $publicUrl" (Test-Running 'ngrok' 'http')
    }
    else {
        Write-Warning 'ngrok is not installed, so WhatsApp replies will not reach this machine.'
    }
}

Write-Host 'Console: http://localhost:5173   API: http://127.0.0.1:8000/docs'
