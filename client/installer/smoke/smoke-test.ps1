<#
.SYNOPSIS
  Panda Remote Service MSI smoke test (GitHub windows runner, elevated; or a spare test PC).
.DESCRIPTION
  1. silent install of the OLD msi with SITE / ENROLL_TOKEN
       service registered, automatic, running; one "Panda Remote Service" entry in
       Programs and Features; enrollment registry key; the service enrolls exactly once
       with the fake API and stores a device token + password + policy
  2. silent upgrade to the NEW msi with the same command line (as an RMM would push it)
       still one ARP entry, new version; service running; same ID, same device token,
       same stored password, same policy; no second enrollment; registry token wiped
  3. silent uninstall
       server told (unenroll); no service; no install folder, no service config
       (ServiceProfiles\LocalService\...\PandaRemote), no ProgramData\PandaRemote; no
       HKLM\SOFTWARE\PandaRemote, HKCR .pandaremote / pandaremote, ARP entry
  Exit 0 = all hard checks passed. Logs (msiexec, calls, config snapshots) go to -Logs.
  Needs fake_api.py running for the API host (see the workflow's windows-smoke job).
#>
param(
  [Parameter(Mandatory)] [string] $Old,
  [Parameter(Mandatory)] [string] $New,
  [Parameter(Mandatory)] [string] $OldVersion,
  [Parameter(Mandatory)] [string] $NewVersion,
  [Parameter(Mandatory)] [string] $AppVersion,
  [Parameter(Mandatory)] [string] $CallLog,
  [Parameter(Mandatory)] [string] $Logs,
  [string] $Site = "smoke-site",
  [string] $Token = "pe_smoke_not_a_real_token"
)
$ErrorActionPreference = "Stop"
$script:failed = 0
New-Item -ItemType Directory -Force $Logs | Out-Null
$Svc = "PandaRemote"
$CfgRoot = Join-Path $env:windir "ServiceProfiles\LocalService\AppData\Roaming\PandaRemote"
$PolicyDir = Join-Path $env:ProgramData "PandaRemote"

function Ok($m)   { Write-Host "  PASS  $m" }
function Bad($m)  { Write-Host "  FAIL  $m"; Write-Host "::error::smoke: $m"; $script:failed++ }
function Warn($m) { Write-Host "  WARN  $m"; Write-Host "::warning::smoke: $m" }
function Check($cond, $m) { if ($cond) { Ok $m } else { Bad $m } }
function Section($t) { Write-Host ""; Write-Host "== $t" }

function Msi($verb, $msi, $log, [string[]] $extra = @()) {
  $a = @($verb, "`"$msi`"", "/qn", "/norestart", "/l*v", "`"$log`"") + $extra
  $p = Start-Process msiexec.exe -ArgumentList $a -Wait -PassThru
  return $p.ExitCode
}
function Arp { @(Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*" -ErrorAction SilentlyContinue |
  Where-Object { $_.DisplayName -like "Panda Remote*" -or $_.DisplayName -like "PandaRemote*" -or $_.PSChildName -eq "PandaRemote" }) }
function Calls($path) {
  if (-not (Test-Path $CallLog)) { return @() }
  @(Get-Content $CallLog | Where-Object { $_ } | ForEach-Object { $_ | ConvertFrom-Json } | Where-Object { $_.path -like "$path*" })
}
function WaitFor([scriptblock] $cond, [int] $seconds) {
  $t = [Diagnostics.Stopwatch]::StartNew()
  while ($t.Elapsed.TotalSeconds -lt $seconds) { if (& $cond) { return $true }; Start-Sleep 2 }
  return [bool](& $cond)
}
function TomlValue($file, $key) {
  if (-not (Test-Path $file)) { return $null }
  $l = Get-Content $file | Where-Object { $_ -match "^\s*$([regex]::Escape($key))\s*=" } | Select-Object -First 1
  if ($l) { return ($l -split "=", 2)[1].Trim() } else { return $null }
}
function State {
  $c1 = Join-Path $CfgRoot "config\PandaRemote.toml"
  $c2 = Join-Path $CfgRoot "config\PandaRemote2.toml"
  [pscustomobject]@{
    Id       = TomlValue $c1 "enc_id"   # RustDesk keeps the device ID encrypted
    Password = TomlValue $c1 "password"
    Salt     = TomlValue $c1 "salt"
    Token    = TomlValue $c2 "panda-device-token"
    Policy   = if (Test-Path "$PolicyDir\policy.json") { (Get-Content -Raw "$PolicyDir\policy.json").Trim() } else { $null }
  }
}
function Snapshot($name) {
  $d = Join-Path $Logs $name; New-Item -ItemType Directory -Force $d | Out-Null
  if (Test-Path "$CfgRoot\config") {
    # redact secrets: keep key names, hash values
    Get-ChildItem "$CfgRoot\config" -Filter *.toml | ForEach-Object {
      Get-Content $_.FullName | ForEach-Object {
        if ($_ -match '^\s*(password|salt|panda-device-token|key_pair|enc_id|key_confirmed)\s*=') { ($_ -split "=", 2)[0] + "= <redacted>" } else { $_ }
      } | Set-Content (Join-Path $d $_.Name)
    }
  }
  if (Test-Path "$PolicyDir\policy.json") { Copy-Item "$PolicyDir\policy.json" $d }
  Get-ChildItem "$CfgRoot\log" -Recurse -ErrorAction SilentlyContinue | Copy-Item -Destination $d -ErrorAction SilentlyContinue
}
function ServiceRunning { $s = Get-Service $Svc -ErrorAction SilentlyContinue; return ($s -and $s.Status -eq "Running") }

# ------------------------------------------------------------------ 1. install
Section "install $OldVersion (silent, SITE + ENROLL_TOKEN)"
$rc = Msi "/i" $Old (Join-Path $Logs "1-install.log") @("SITE=$Site", "ENROLL_TOKEN=$Token")
Check ($rc -eq 0 -or $rc -eq 3010) "msiexec /i exit code $rc"
$il = Get-Content -Raw (Join-Path $Logs "1-install.log") -ErrorAction SilentlyContinue
Check ($il -and -not $il.Contains($Token)) "ENROLL_TOKEN hidden in the verbose MSI log (Hidden=yes)"
Check (WaitFor { ServiceRunning } 90) "service '$Svc' registered and running"
$s = Get-CimInstance Win32_Service -Filter "Name='$Svc'" -ErrorAction SilentlyContinue
Check ($s -and $s.StartMode -eq "Auto") "service starts at boot (StartMode=$($s.StartMode))"
Check ($s -and $s.StartName -eq "LocalSystem") "service runs as LocalSystem (login screen / UAC secure desktop)"
$arp = Arp
Check ($arp.Count -eq 1) "exactly one Programs and Features entry (found $($arp.Count))"
if ($arp.Count -ge 1) {
  Check ($arp[0].DisplayVersion -like "$OldVersion*") "ARP version $($arp[0].DisplayVersion) = $OldVersion"
  Write-Host "        ARP: $($arp[0].DisplayName) / $($arp[0].Publisher)"
}
$exe = Get-ChildItem "$env:ProgramFiles\PandaRemote*\PandaRemote.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
Check $exe "PandaRemote.exe installed ($($exe.FullName))"
$installDir = if ($exe) { $exe.DirectoryName } else { "$env:ProgramFiles\PandaRemote" }
if ($exe) {
  $fv = $exe.VersionInfo
  $num = ($AppVersion.TrimStart('v') -split '-')[0]
  Check ($fv.ProductVersion -like "$num*") "exe product version $($fv.ProductVersion) matches release $AppVersion"
  Check ($fv.CompanyName -like "*Panda*" -and $fv.ProductName -notlike "*RustDesk*") "exe properties are Panda-branded ($($fv.ProductName) / $($fv.CompanyName))"
}
Check ((Get-ItemProperty "HKLM:\SOFTWARE\PandaRemote\Enroll" -ErrorAction SilentlyContinue).Site -eq $Site) "enrollment registry key written (site $Site)"

Check (WaitFor { (Calls "/api/panda/enroll").Count -ge 1 } 240) "service enrolled with the API"
$enr = @(Calls "/api/panda/enroll")
if ($enr.Count -ge 1) {
  $b = $enr[0].body
  Check ($b.site -eq $Site -and $b.enroll_token -eq $Token) "enroll carried SITE and ENROLL_TOKEN from msiexec"
  Check ($b.version -eq $AppVersion.TrimStart('v')) "enroll reports Panda version '$($b.version)' (expected $AppVersion)"
  Check ($b.password -match '<(\d+) chars>' -and [int]$Matches[1] -ge 24) "device password generated: $($b.password)"
}
Check (WaitFor { $st = State; $st.Token -and $st.Policy } 60) "device token and policy stored locally"
Check (WaitFor { -not (Get-ItemProperty "HKLM:\SOFTWARE\PandaRemote\Enroll" -ErrorAction SilentlyContinue).Token } 60) "enrollment token removed from the registry after use"
$before = State
Snapshot "1-after-install"
Write-Host "        id=$($before.Id) policy=$($before.Policy -replace '\s+', ' ')"

# ------------------------------------------------------------------ 2. upgrade
Section "upgrade $OldVersion -> $NewVersion (same silent command line)"
$rc = Msi "/i" $New (Join-Path $Logs "2-upgrade.log") @("SITE=$Site", "ENROLL_TOKEN=$Token")
Check ($rc -eq 0 -or $rc -eq 3010) "msiexec /i (upgrade) exit code $rc"
Check (WaitFor { ServiceRunning } 90) "service running after upgrade"
$arp = Arp
Check ($arp.Count -eq 1) "still exactly one Programs and Features entry (found $($arp.Count))"
if ($arp.Count -ge 1) { Check ($arp[0].DisplayVersion -like "$NewVersion*") "ARP version now $($arp[0].DisplayVersion)" }
Start-Sleep 20   # give the restarted service time to run its enrollment check
$after = State
Check ($after.Id -and $after.Id -eq $before.Id) "same device ID ($($after.Id))"
Check ($after.Token -and $after.Token -eq $before.Token) "same device token (enrollment kept)"
Check ($after.Password -and $after.Password -eq $before.Password -and $after.Salt -eq $before.Salt) "same stored device password"
Check ($after.Policy -eq $before.Policy) "same site / policy"
Check ((Calls "/api/panda/enroll").Count -eq 1) "no second enrollment (enroll calls: $((Calls '/api/panda/enroll').Count))"
Check ((Calls "/api/panda/unenroll").Count -eq 0) "upgrade did not unenroll the device"
Check (WaitFor { -not (Get-ItemProperty "HKLM:\SOFTWARE\PandaRemote\Enroll" -ErrorAction SilentlyContinue).Token } 60) "token from the upgrade command line wiped from the registry"
Snapshot "2-after-upgrade"

# ------------------------------------------------------------------ 3. uninstall
Section "uninstall (silent)"
# A user's own Panda Remote folder (Support/Technician settings) must survive an uninstall
$userDir = Join-Path $env:APPDATA "PandaRemote"
New-Item -ItemType Directory -Force $userDir | Out-Null
Set-Content (Join-Path $userDir "smoke-keep.txt") "must survive the Service uninstall"
$rc = Msi "/x" $New (Join-Path $Logs "3-uninstall.log")
Check ($rc -eq 0 -or $rc -eq 3010) "msiexec /x exit code $rc"
Start-Sleep 5
# Diagnostics for the artifact: the unenroll trace and whatever the uninstall left behind
$diag = Join-Path $Logs "3-after-uninstall"
New-Item -ItemType Directory -Force $diag | Out-Null
Copy-Item "$env:SystemRoot\Temp\PandaRemote-uninstall.log" $diag -ErrorAction SilentlyContinue
if (Test-Path $CfgRoot) {
  Get-ChildItem $CfgRoot -Recurse -Force -ErrorAction SilentlyContinue |
    ForEach-Object { $_.FullName.Substring($CfgRoot.Length) } | Set-Content (Join-Path $diag "leftover-config-files.txt")
  Get-ChildItem "$CfgRoot\log" -Recurse -ErrorAction SilentlyContinue | Copy-Item -Destination $diag -ErrorAction SilentlyContinue
}
$u = Get-Content "$env:SystemRoot\Temp\PandaRemote-uninstall.log" -ErrorAction SilentlyContinue
Write-Host "        unenroll trace: $($u -join ' | ')"
Check ($u -match "unenroll start") "uninstall ran 'PandaRemote.exe --panda-unenroll --purge'"
Check (Test-Path (Join-Path $userDir "smoke-keep.txt")) "the installing user's own %APPDATA%\PandaRemote was not touched"
Remove-Item -Recurse -Force $userDir -ErrorAction SilentlyContinue
Check ((Calls "/api/panda/unenroll").Count -eq 1) "server told the device is gone (unenroll)"
Check (-not (Get-Service $Svc -ErrorAction SilentlyContinue)) "service removed"
Check (-not (Get-Process -Name PandaRemote -ErrorAction SilentlyContinue)) "no PandaRemote process left"
Check (-not (Test-Path $installDir)) "install folder removed ($installDir)"
Check (-not (Test-Path $CfgRoot)) "service config removed ($CfgRoot)"
Check (-not (Test-Path $PolicyDir)) "ProgramData\PandaRemote removed"
Check (-not (Test-Path "HKLM:\SOFTWARE\PandaRemote")) "HKLM\SOFTWARE\PandaRemote removed"
Check ((Arp).Count -eq 0) "Programs and Features entry removed"
New-PSDrive -Name HKCR -PSProvider Registry -Root HKEY_CLASSES_ROOT -ErrorAction SilentlyContinue | Out-Null
Check (-not (Test-Path "HKCR:\.pandaremote") -and -not (Test-Path "HKCR:\pandaremote")) "URL handler / file association keys removed"
$left = @(Get-ChildItem "HKLM:\SOFTWARE", "HKLM:\SYSTEM\CurrentControlSet\Services" -ErrorAction SilentlyContinue | Where-Object { $_.PSChildName -like "PandaRemote*" })
Check ($left.Count -eq 0) "no other PandaRemote keys under HKLM\SOFTWARE or Services ($($left.PSChildName -join ', '))"
$fw = @(Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -like "*PandaRemote*" -or $_.DisplayName -like "*Panda Remote*" })
if ($fw.Count) { Warn "firewall rules left behind: $($fw.DisplayName -join ', ')" } else { Ok "no firewall rules left behind" }
$userCfg = Join-Path $env:APPDATA "PandaRemote"
if (Test-Path $userCfg) { Warn "per-user folder exists for the runner account ($userCfg): created by a tray/UI process, not by the service" }

Write-Host ""
if ($script:failed) { Write-Host "SMOKE TEST: $($script:failed) check(s) FAILED"; exit 1 }
Write-Host "SMOKE TEST: all checks passed"
exit 0
