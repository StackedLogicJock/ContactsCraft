param(
  [string]$BundleDir = ""
)

$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
if (-not $BundleDir) {
  $BundleDir = Join-Path $RootDir "dist\windows\ContactsCraft"
}

$Required = @(
  (Join-Path $BundleDir "ContactsCraft.cmd"),
  (Join-Path $BundleDir "app\index.html"),
  (Join-Path $BundleDir "bridge\server.py"),
  (Join-Path $BundleDir "LICENSE-MIT"),
  (Join-Path $BundleDir "LICENSE-APACHE"),
  (Join-Path $BundleDir "NOTICE")
)

foreach ($item in $Required) {
  if (-not (Test-Path $item)) {
    throw "Missing required Windows bundle file: $item"
  }
}

Write-Host "==> Verified $BundleDir"
