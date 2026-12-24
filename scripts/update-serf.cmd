@echo off
rem Double-click to install the serf mod version the server runs (the latest
rem release of github.com/nantomarioni/factorio-serf). Close Factorio first.
title Update serf
set "SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:SELF); Invoke-Expression $t.Substring($t.IndexOf('#' + 'POWERSHELL'))"
echo.
pause
exit /b

#POWERSHELL
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # the progress bar makes downloads slow
try {
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  $mods = Join-Path $env:APPDATA 'Factorio\mods'
  if (-not (Test-Path $mods)) { throw "Mods folder not found: $mods" }
  if (Get-Process factorio -ErrorAction SilentlyContinue) { throw 'Factorio is running. Close it and try again.' }

  $release = Invoke-RestMethod 'https://api.github.com/repos/nantomarioni/factorio-serf/releases/latest'
  $asset = @($release.assets | Where-Object { $_.name -match '^factorio-serf_[\d.]+\.zip$' })[0]
  if (-not $asset) { throw "Release $($release.tag_name) has no mod zip." }
  $sha = $asset.digest -replace '^sha256:', ''
  $zip = Join-Path $mods $asset.name

  if ((Test-Path $zip) -and (Get-FileHash $zip -Algorithm SHA256).Hash -eq $sha) {
    Write-Host "Already up to date: $($asset.name)" -ForegroundColor Green
  } else {
    Write-Host "Downloading $($asset.name)..."
    $part = "$zip.part"
    Invoke-WebRequest $asset.browser_download_url -OutFile $part -UseBasicParsing
    if ((Get-FileHash $part -Algorithm SHA256).Hash -ne $sha) { Remove-Item $part; throw 'The download is damaged. Try again.' }
    Move-Item $part $zip -Force
    Write-Host "Installed $($asset.name)" -ForegroundColor Green
  }
  # Only one version may stay, or the game could load another one.
  Get-ChildItem $mods -Filter 'factorio-serf_*.zip' | Where-Object { $_.Name -ne $asset.name } | ForEach-Object {
    Remove-Item $_.FullName
    Write-Host "Removed old $($_.Name)"
  }
  Write-Host 'Ready. Open Factorio and join the server.'
} catch {
  Write-Host "NOT updated: $($_.Exception.Message)" -ForegroundColor Red
}
