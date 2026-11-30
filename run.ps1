# Run the scheduling agent in the terminal. Sets everything up the first time.
#   .\run.ps1                    chat in a demo world (simulated calendars)
#   .\run.ps1 --random-case      run a random test case, show its grade, keep chatting
#   .\run.ps1 doctor             check your setup
#   .\run.ps1 --help             all options
$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot '.venv\Scripts\scheduling-agent.exe'
if (-not (Test-Path $exe)) { & (Join-Path $PSScriptRoot 'scripts\setup.ps1') }
Push-Location $PSScriptRoot
try { & $exe @args; $code = $LASTEXITCODE } finally { Pop-Location }
exit $code
