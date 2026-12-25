param(
  [string]$Version = "0.1.0"
)

$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$OutRoot = Join-Path $RootDir "dist\windows"
$BuildVenv = Join-Path $OutRoot ".build-venv"
$PyiWork = Join-Path $OutRoot ".pyi-work"
$OutDir = Join-Path $OutRoot "ContactsCraft"

Write-Host "==> Building frontend (app\dist)..."
Push-Location (Join-Path $RootDir "app")
try {
  npm ci --no-audit --no-fund
  npm run build
} finally {
  Pop-Location
}

Write-Host "==> Preparing Python build environment..."
$PyiExe = Join-Path $BuildVenv "Scripts\pyinstaller.exe"
if (-not (Test-Path $PyiExe)) {
  python -m venv $BuildVenv
  $PipExe = Join-Path $BuildVenv "Scripts\pip.exe"
  & $PipExe install --quiet --upgrade pip
  & $PipExe install --quiet -r (Join-Path $RootDir "bridge\requirements.txt") pyinstaller pywebview
}

Write-Host "==> Freezing ContactsCraft.exe with PyInstaller..."
if (Test-Path $OutDir) { Remove-Item -Recurse -Force $OutDir }
if (Test-Path $PyiWork) { Remove-Item -Recurse -Force $PyiWork }
New-Item -ItemType Directory -Force -Path $OutRoot | Out-Null

$ExtraArgs = @()
$EnvFile = Join-Path $RootDir ".env"
if ($env:CONTACTSCRAFT_BUNDLE_ENV -eq "1" -and (Test-Path $EnvFile) -and ((Get-Item $EnvFile).Length -gt 0)) {
  $ExtraArgs += "--add-data"
  $ExtraArgs += "$EnvFile;."
}
$WinTrayPng = Join-Path $RootDir "assets\app-icon\hicolor\64x64\apps\contactscraft.png"
if (Test-Path $WinTrayPng) {
  $ExtraArgs += "--add-data"
  $ExtraArgs += "$WinTrayPng;assets"
}
$WinIcon = Join-Path $RootDir "assets\app-icon\contactscraft.ico"
if (Test-Path $WinIcon) {
  $ExtraArgs += "--icon"
  $ExtraArgs += $WinIcon
}

$env:PYTHONPATH = $RootDir
& $PyiExe `
  --noconfirm `
  --clean `
  --windowed `
  --onedir `
  --name "ContactsCraft" `
  --distpath $OutRoot `
  --workpath $PyiWork `
  --specpath $PyiWork `
  --paths $RootDir `
  --add-data "$(Join-Path $RootDir 'app\dist');app" `
  @ExtraArgs `
  --hidden-import "bridge.server" `
  --hidden-import "bridge.tray" `
  --hidden-import "pystray" `
  --hidden-import "bridge.sync_engine" `
  --hidden-import "bridge.providers.macos_contacts" `
  --hidden-import "bridge.providers.google" `
  --hidden-import "bridge.providers.m365" `
  --hidden-import "bridge.providers.icloud" `
  --hidden-import "uvicorn.logging" `
  --hidden-import "uvicorn.loops.auto" `
  --hidden-import "uvicorn.protocols.http.auto" `
  --hidden-import "uvicorn.lifespan.on" `
  (Join-Path $RootDir "bridge\desktop.py")

Copy-Item -Force (Join-Path $RootDir "LICENSE-MIT") $OutDir
Copy-Item -Force (Join-Path $RootDir "LICENSE-APACHE") $OutDir
Copy-Item -Force (Join-Path $RootDir "NOTICE") $OutDir
Set-Content -Path (Join-Path $OutDir "VERSION.txt") -Value $Version -Encoding UTF8

$ZipPath = Join-Path $OutRoot "ContactsCraft-$Version-windows.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Compress-Archive -Path $OutDir -DestinationPath $ZipPath

Write-Host "==> Packaged $OutDir and $ZipPath"
