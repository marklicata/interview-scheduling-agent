# One-time local setup: virtual environment, agent + harness dependencies, .env, and a setup check.
#   .\scripts\setup.ps1            (run.ps1 calls this automatically the first time)
# Re-run any time; it is safe to repeat.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root '.venv'
$venvPy = Join-Path $venv 'Scripts\python.exe'

function Find-Python {
    # The default model provider (GitHub Copilot) needs Python 3.11+.
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $candidates += , @('py', '-3.13'); $candidates += , @('py', '-3.12'); $candidates += , @('py', '-3.11')
    }
    $candidates += , @('python'); $candidates += , @('python3')
    foreach ($c in $candidates) {
        $exe = $c[0]; $pre = @($c | Select-Object -Skip 1)
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        try {
            & $exe @pre -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>$null
            if ($LASTEXITCODE -eq 0) { return , $c }
        } catch { }
    }
    return $null
}

if (-not (Test-Path $venvPy)) {
    $py = Find-Python
    if (-not $py) { throw 'Python 3.11 or later is required. Install it from https://www.python.org/downloads/ and re-run.' }
    Write-Host "Creating virtual environment in .venv ..."
    $exe = $py[0]; $pre = @($py | Select-Object -Skip 1)
    & $exe @pre -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment.' }
}

Write-Host 'Installing the agent and harness dependencies ...'
& $venvPy -m pip install --quiet --upgrade pip
& $venvPy -m pip install --quiet -e "$root\agent[copilot,dev]" -r "$root\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw 'pip install failed (see above).' }

$envFile = Join-Path $root '.env'
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $root '.env.example') $envFile
    Write-Host 'Created .env from .env.example (model provider: GitHub Copilot). Edit it to use another provider.'
}

Write-Host ''
Push-Location $root
try { & (Join-Path $venv 'Scripts\scheduling-agent.exe') doctor } finally { Pop-Location }
Write-Host ''
Write-Host 'Next:  .\run.ps1                 chat with the agent in a demo world'
Write-Host '       .\run.ps1 --random-case   watch it handle a random test case'
