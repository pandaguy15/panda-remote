<#
.SYNOPSIS
  Build PandaRemoteService.msi (Phase 7, unattended) from a built Service-edition dist folder.
  Run from the patched RustDesk tree (client/work/rustdesk). Needs VS 2022 / MSBuild, NuGet, Python 3.
.DESCRIPTION
  Each build runs in a fresh copy of upstream's res/msi (res/msi-build-*), so several MSIs
  can be built from one tree (CI builds the release MSI plus two smoke-test versions).
  Upgrades: UpgradeCode is fixed (derived from PandaRemote.exe) and MajorUpgrade removes the
  old version first; the service's ID, device token, password and policy live outside the
  install folder and survive. Uninstall (not upgrade) purges them (panda_msi.py).
.EXAMPLE
  ..\..\installer\build-msi.ps1 -Dist .\dist -Version 1.2.3 -Out ..\..\..\out
  ..\..\installer\build-msi.ps1 -Dist .\dist -Version 0.0.1 -Out C:\smoke -FileName smoke-0.0.1.msi -NoStableCopy
#>
param(
  [Parameter(Mandatory)] [string] $Dist,
  [Parameter(Mandatory)] [string] $Version,
  [Parameter(Mandatory)] [string] $Out,
  [string] $FileName = "",
  [switch] $NoStableCopy
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$dist = (Resolve-Path $Dist).Path
if (-not (Test-Path "$dist\PandaRemote.exe")) { throw "$dist\PandaRemote.exe missing (build with PANDA_EDITION=service)" }
# MSI ProductVersion must be numeric: 1.2.3 from 1.2.3 / v1.2.3 / 1.2.3-rc1 / 0.0.0-dev.abc
$msiVersion = ($Version.TrimStart('v') -split '-')[0]
if ($msiVersion -notmatch '^\d+\.\d+\.\d+$') { throw "version '$Version' is not X.Y.Z[-suffix]" }
if (-not $FileName) { $FileName = "PandaRemoteService-$Version-windows-x64.msi" }
New-Item -ItemType Directory -Force $Out | Out-Null

$work = "res/msi-build-$msiVersion-$PID"
if (Test-Path $work) { Remove-Item -Recurse -Force $work }
Copy-Item -Recurse res/msi $work
Push-Location $work
try {
  python preprocess.py --app-name PandaRemote -m "Panda Technologies" --conn-type incoming -c -v $msiVersion -d $dist
  if ($LASTEXITCODE -ne 0) { throw "preprocess.py failed" }
  python "$here\panda_msi.py" .
  if ($LASTEXITCODE -ne 0) { throw "panda_msi.py failed" }
  nuget restore msi.sln
  msbuild msi.sln -p:Configuration=Release -p:Platform=x64 /p:TargetVersion=Windows10
  if ($LASTEXITCODE -ne 0) { throw "msbuild failed" }
  $msi = Get-ChildItem ./Package/bin/*/Release/en-us/Package.msi | Select-Object -First 1
  Copy-Item $msi.FullName (Join-Path $Out $FileName)
  if (-not $NoStableCopy) { Copy-Item $msi.FullName (Join-Path $Out "PandaRemoteService.msi") }
} finally {
  Pop-Location
  Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
Get-ChildItem $Out -Filter *.msi | ForEach-Object { "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower(), $_.Name }
