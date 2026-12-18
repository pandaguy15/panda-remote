<#
.SYNOPSIS
  Build PandaRemoteService.msi (Phase 7, unattended) from a built Service-edition dist folder.
  Run from the patched RustDesk tree (client/work/rustdesk). Needs VS 2022 / MSBuild, NuGet, Python 3.
.EXAMPLE
  ..\..\installer\build-msi.ps1 -Dist .\dist -Version 1.2.3 -Out ..\..\..\out
#>
param(
  [Parameter(Mandatory)] [string] $Dist,
  [Parameter(Mandatory)] [string] $Version,
  [Parameter(Mandatory)] [string] $Out
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$dist = (Resolve-Path $Dist).Path
if (-not (Test-Path "$dist\PandaRemote.exe")) { throw "$dist\PandaRemote.exe missing (build with PANDA_EDITION=service)" }
# MSI ProductVersion must be numeric: 1.2.3 from 1.2.3 / 1.2.3-rc1 / 0.0.0-dev.abc
$msiVersion = ($Version -split '-')[0]
New-Item -ItemType Directory -Force $Out | Out-Null

Push-Location res/msi
try {
  python preprocess.py --app-name PandaRemote -m "Panda Technologies" --conn-type incoming -c -v $msiVersion -d $dist
  if ($LASTEXITCODE -ne 0) { throw "preprocess.py failed" }
  python "$here\panda_msi.py" .
  if ($LASTEXITCODE -ne 0) { throw "panda_msi.py failed" }
  nuget restore msi.sln
  msbuild msi.sln -p:Configuration=Release -p:Platform=x64 /p:TargetVersion=Windows10
  if ($LASTEXITCODE -ne 0) { throw "msbuild failed" }
  $msi = Get-ChildItem ./Package/bin/*/Release/en-us/Package.msi | Select-Object -First 1
  Copy-Item $msi.FullName (Join-Path $Out "PandaRemoteService-$Version-windows-x64.msi")
  Copy-Item $msi.FullName (Join-Path $Out "PandaRemoteService.msi")
} finally { Pop-Location }
Get-ChildItem $Out -Filter *.msi | ForEach-Object { "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower(), $_.Name }
