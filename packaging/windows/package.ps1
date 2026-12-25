param(
  [string]$Version = "0.1.0"
)

$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$OutDir = Join-Path $RootDir "dist\windows\ContactsCraft"
$AppOut = Join-Path $OutDir "app"
$BridgeOut = Join-Path $OutDir "bridge"

Write-Host "==> Building frontend (app\dist)..."
Push-Location (Join-Path $RootDir "app")
try {
  npm ci --no-audit --no-fund
  npm run build
} finally {
  Pop-Location
}

Write-Host "==> Staging ContactsCraft $Version in $OutDir..."
if (Test-Path $OutDir) {
  Remove-Item -Recurse -Force $OutDir
}
New-Item -ItemType Directory -Force -Path $AppOut, $BridgeOut | Out-Null

Copy-Item -Recurse -Force (Join-Path $RootDir "app\dist\*") $AppOut

$ExcludedDirs = @(".state", ".venv", "__pycache__", "tests")
Get-ChildItem -Path (Join-Path $RootDir "bridge") -Force | ForEach-Object {
  if ($ExcludedDirs -contains $_.Name) { return }
  $dest = Join-Path $BridgeOut $_.Name
  if ($_.PSIsContainer) {
    Copy-Item -Recurse -Force $_.FullName $dest
  } elseif ($_.Extension -ne ".pyc") {
    Copy-Item -Force $_.FullName $dest
  }
}

Copy-Item -Force (Join-Path $RootDir "LICENSE-MIT") $OutDir
Copy-Item -Force (Join-Path $RootDir "LICENSE-APACHE") $OutDir
Copy-Item -Force (Join-Path $RootDir "NOTICE") $OutDir

$Launcher = @'
@echo off
setlocal
set "ROOT_DIR=%~dp0"
set "STATE_HOME=%LOCALAPPDATA%\ContactsCraft"
set "VENV_DIR=%STATE_HOME%\venv"
if not exist "%STATE_HOME%" mkdir "%STATE_HOME%"

if not exist "%VENV_DIR%\Scripts\uvicorn.exe" (
  python -m venv "%VENV_DIR%"
  "%VENV_DIR%\Scripts\pip.exe" install --quiet --upgrade pip
  "%VENV_DIR%\Scripts\pip.exe" install --quiet -r "%ROOT_DIR%bridge\requirements.txt"
)

set "PYTHONPATH=%ROOT_DIR%;%PYTHONPATH%"
set "CONTACTSCRAFT_FRONTEND_DIR=%ROOT_DIR%app"
start "" /b "%VENV_DIR%\Scripts\uvicorn.exe" bridge.server:app --host 127.0.0.1 --port 8765
timeout /t 2 /nobreak >nul
start "" "http://127.0.0.1:8765"
'@

Set-Content -Path (Join-Path $OutDir "ContactsCraft.cmd") -Value $Launcher -Encoding ASCII
Set-Content -Path (Join-Path $OutDir "VERSION.txt") -Value $Version -Encoding UTF8

Write-Host "==> Packaged $OutDir"
