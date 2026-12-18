<#
.SYNOPSIS
  Authenticode-sign every .exe/.dll/.msi under -Path (recursively) with SHA-256 + RFC3161 timestamp.
  Used by CI when WINDOWS_CERT_PFX_BASE64 is set. Third-party driver files are skipped.
.EXAMPLE
  .\sign-windows.ps1 -Path .\dist -Pfx C:\temp\cert.pfx -Password (Read-Host)
#>
param(
  [Parameter(Mandatory)] [string] $Path,
  [Parameter(Mandatory)] [string] $Pfx,
  [Parameter(Mandatory)] [string] $Password,
  [string] $TimestampUrl = "http://timestamp.digicert.com"
)
$ErrorActionPreference = "Stop"
$signtool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" |
  Sort-Object FullName -Descending | Select-Object -First 1
if (-not $signtool) { throw "signtool.exe not found (install the Windows 10/11 SDK)" }
$files = Get-ChildItem $Path -Recurse -File -Include *.exe, *.dll, *.msi |
  Where-Object { $_.FullName -notmatch 'usbmmidd_v2|PrinterDriver' }
foreach ($f in $files) {
  $sig = Get-AuthenticodeSignature -LiteralPath $f.FullName
  if ($sig.Status -eq 'Valid') { Write-Host "already signed: $($f.Name)"; continue }
  & $signtool.FullName sign /fd sha256 /td sha256 /tr $TimestampUrl /f $Pfx /p $Password /d "Panda Remote" /du "https://remote.pandatechs.com" $f.FullName
  if ($LASTEXITCODE -ne 0) { throw "signing failed: $($f.FullName)" }
}
foreach ($f in $files) {
  $sig = Get-AuthenticodeSignature -LiteralPath $f.FullName
  if ($sig.Status -ne 'Valid') { throw "signature not valid: $($f.FullName) ($($sig.Status))" }
}
Write-Host "signed $($files.Count) file(s)"
