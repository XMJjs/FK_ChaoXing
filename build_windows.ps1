$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

python -m PyInstaller --clean --noconfirm ChaoxingSolo.spec
if ($LASTEXITCODE) { exit $LASTEXITCODE }

Write-Host "Single-user executable: $root\dist\ChaoxingSolo.exe"
