#!/usr/bin/env python3
"""Turn upstream RustDesk's WiX project (res/msi) into the Panda Remote Service MSI.

Run AFTER upstream's preprocess.py (which already renames the product to the app
name "PandaRemote", sets the manufacturer and generates the file components):

    python3 res/msi/preprocess.py --app-name PandaRemote -m "Panda Technologies" \
        --conn-type incoming -c -v 1.2.3 -d <dist>
    python3 client/installer/panda_msi.py res/msi

Adds:
  * properties SITE / ENROLL_TOKEN (required on first install, hidden in logs),
    written to HKLM\\SOFTWARE\\PandaRemote\\Enroll for the service's first start;
  * best-effort `PandaRemote.exe --panda-unenroll --purge` on uninstall (NOT on
    upgrade): tells the server the device is gone, stops the service and deletes its
    local state (ServiceProfiles\\LocalService\\...\\PandaRemote, ProgramData\\PandaRemote),
    so an uninstall leaves nothing behind. Upgrades (MajorUpgrade) keep that state:
    same ID, device token, password, site and policy;
  * product display strings "Panda Remote Service" and a Panda license page
    (upstream's EULA names RustDesk's publisher; ours keeps the AGPL notice).
Idempotent: safe to run twice.
"""
import pathlib
import re
import sys

PANDA_WXS = r'''<Wix xmlns="http://wixtoolset.org/schemas/v4/wxs">
	<!-- Panda Remote Service: enrollment + unenroll (client/installer/panda_msi.py). -->
	<Fragment>
		<?include ../Includes.wxi?>

		<Property Id="SITE" Secure="yes" />
		<Property Id="ENROLL_TOKEN" Secure="yes" Hidden="yes" />
		<Property Id="MsiHiddenProperties" Value="ENROLL_TOKEN" />

		<Launch Condition="Installed OR WIX_UPGRADE_DETECTED OR (SITE AND ENROLL_TOKEN)"
			Message="Panda Remote Service needs SITE and ENROLL_TOKEN. Example: msiexec /i PandaRemoteService.msi /qn SITE=acme-isd ENROLL_TOKEN=pe_... (ask Panda Technologies for a token)" />

		<!-- Read once by the service on first start; the token value is deleted after a
		     successful enrollment, the key is removed on uninstall. -->
		<Component Id="Panda.Enroll" Directory="INSTALLFOLDER_INNER" Guid="7E0B1C3D-55A2-4F7B-9C1E-2B8D6A4F9013" Condition="SITE AND ENROLL_TOKEN">
			<RegistryKey Root="HKLM" Key="SOFTWARE\PandaRemote\Enroll" ForceDeleteOnUninstall="yes">
				<RegistryValue Name="Site" Type="string" Value="[SITE]" KeyPath="yes" />
				<RegistryValue Name="Token" Type="string" Value="[ENROLL_TOKEN]" />
			</RegistryKey>
		</Component>

		<CustomAction Id="Panda.Unenroll" FileRef="App.exe" ExeCommand="--panda-unenroll --purge"
			Execute="deferred" Impersonate="no" Return="ignore" />
		<InstallExecuteSequence>
			<Custom Action="Panda.Unenroll" Before="RemoveFiles"
				Condition="Installed AND REMOVE=&quot;ALL&quot; AND NOT UPGRADINGPRODUCTCODE" />
		</InstallExecuteSequence>
	</Fragment>
</Wix>
'''

DISPLAY = "Panda Remote Service"

LICENSE_RTF = r"""{\rtf1\ansi\deff0{\fonttbl{\f0 Segoe UI;}}\f0\fs20
{\b Panda Remote Service}\par
Copyright \'a9 Panda Technologies.\par\par
This program lets authorized Panda Technologies technicians provide remote support to this computer under the support agreement between Panda Technologies and your organization. Connections are logged (technician, time, duration). Depending on your organization's policy, you may be asked to accept each connection.\par\par
Panda Remote is based on RustDesk (https://github.com/rustdesk/rustdesk) and is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public License version 3 as published by the Free Software Foundation. It is distributed WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See https://www.gnu.org/licenses/agpl-3.0.html.\par\par
Complete corresponding source code: https://remote.pandatechs.com/source.html\par
}
"""


def main(msi_dir):
    d = pathlib.Path(msi_dir)
    (d / "Package/Components/Panda.wxs").write_text(PANDA_WXS, encoding="utf-8")

    pkg = d / "Package/Package.wxs"
    s = pkg.read_text(encoding="utf-8-sig")
    ref = '<ComponentRef Id="Panda.Enroll" />'
    if ref not in s:
        anchor = '<ComponentGroupRef Id="Components" />'
        assert anchor in s, "Package.wxs layout changed upstream: update panda_msi.py"
        s = s.replace(anchor, anchor + "\n\t\t\t" + ref, 1)
        pkg.write_text(s, encoding="utf-8")

    # Programs and Features shows the Package Name: "Panda Remote Service", not the
    # internal app name. UpgradeCode (derived from PandaRemote.exe) is unaffected.
    s = pkg.read_text(encoding="utf-8")
    if '<Package Name="$(var.Product)"' in s:
        s = s.replace('<Package Name="$(var.Product)"', f'<Package Name="{DISPLAY}"', 1)
        pkg.write_text(s, encoding="utf-8")
    assert f'<Package Name="{DISPLAY}"' in s, "Package.wxs <Package Name> changed upstream: update panda_msi.py"

    (d / "Package/License.rtf").write_text(LICENSE_RTF, encoding="ascii")

    # Display strings only (Value="..."), never identifiers.
    for wxl in (d / "Package/Language").glob("*.wxl"):
        t = wxl.read_text(encoding="utf-8-sig")
        t2 = re.sub(r'(Value="[^"]*?)\bPandaRemote\b', lambda m: m.group(1) + DISPLAY, t)
        t2 = t2.replace("RustDesk", DISPLAY)
        if t2 != t:
            wxl.write_text(t2, encoding="utf-8")
    print("panda_msi: Panda.wxs added, Package.wxs + language strings updated")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "res/msi")
