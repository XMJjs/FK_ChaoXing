$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

python -m pip install --upgrade pyinstaller
python -m PyInstaller --clean --noconfirm --onefile --windowed `
  --name ChaoxingSolo `
  --add-data "resource;resource" `
  --add-data "solo_config_template.ini;." `
  --hidden-import tkinter `
  --hidden-import homework_cli `
  --hidden-import api.homework `
  --hidden-import api.ocs_matcher `
  --hidden-import api.ocs_match `
  --exclude-module flask `
  --exclude-module webapp `
  --exclude-module matplotlib `
  --exclude-module numpy `
  --exclude-module scipy `
  --exclude-module pandas `
  solo.py

Write-Host "Single-user executable: $root\dist\ChaoxingSolo.exe"
