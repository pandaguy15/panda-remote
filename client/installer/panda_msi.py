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
		<Property Id="Panda.StoreEnroll" Hidden="yes" />

		<Launch Condition="Installed OR WIX_UPGRADE_DETECTED OR (SITE AND ENROLL_TOKEN)"
			Message="Panda Remote Service needs SITE and ENROLL_TOKEN. Example: msiexec /i PandaRemoteService.msi /qn SITE=acme-isd ENROLL_TOKEN=pe_... (ask Panda Technologies for a token)" />

		<!-- HKLM\SOFTWARE\PandaRemote\Enroll (Site, Token) is read once by the service on
		     first start; it deletes the token after a successful enrollment. It is written
		     by the PandaStoreEnroll DLL action (HideTarget), NOT the Registry table: Windows
		     Installer logs every Registry-table value in a verbose log (/l*v), hidden
		     property or not. This component only removes the key on uninstall. -->
		<Component Id="Panda.Enroll" Directory="INSTALLFOLDER_INNER" Guid="3B6F0E2A-8D41-4C57-A1E9-5F2C7D9B0A64">
			<RegistryValue Root="HKLM" Key="SOFTWARE\PandaRemote\Msi" Name="Installed" Type="integer" Value="1" KeyPath="yes" />
			<RemoveRegistryKey Root="HKLM" Key="SOFTWARE\PandaRemote\Enroll" Action="removeOnUninstall" />
		</Component>

		<SetProperty Id="Panda.StoreEnroll" Value="[SITE]&#9;[ENROLL_TOKEN]" Sequence="execute"
			Before="Panda.StoreEnroll" Condition="SITE AND ENROLL_TOKEN AND NOT REMOVE" />
		<CustomAction Id="Panda.StoreEnroll" BinaryRef="Custom_Actions_Dll" DllEntry="PandaStoreEnroll"
			Execute="deferred" Impersonate="no" HideTarget="yes" Return="check" />

		<CustomAction Id="Panda.Unenroll" FileRef="App.exe" ExeCommand="--panda-unenroll --purge"
			Execute="deferred" Impersonate="no" Return="ignore" />
		<InstallExecuteSequence>
			<Custom Action="Panda.StoreEnroll" Before="CreateStartService" Condition="SITE AND ENROLL_TOKEN AND NOT REMOVE" />
			<Custom Action="Panda.Unenroll" Before="RemoveFiles"
				Condition="Installed AND REMOVE=&quot;ALL&quot; AND NOT UPGRADINGPRODUCTCODE" />
		</InstallExecuteSequence>
	</Fragment>
</Wix>
'''

DISPLAY = "Panda Remote Service"

# Added to upstream's CustomActions.dll (res/msi/CustomActions/CustomActions.cpp).
PANDA_CA_CPP = r"""

// ---- Panda Remote (client/installer/panda_msi.py) ------------------------------------
// Writes HKLM\SOFTWARE\PandaRemote\Enroll (Site, Token) from CustomActionData
// "SITE<TAB>TOKEN". A deferred action with HideTarget="yes": unlike the Registry table,
// its data never appears in a verbose MSI log, so the enrollment token stays out of
// RMM / msiexec /l*v logs.
UINT __stdcall PandaStoreEnroll(__in MSIHANDLE hInstall)
{
    HRESULT hr = S_OK;
    DWORD er = ERROR_SUCCESS;
    LPWSTR pwzData = NULL;
    LPWSTR pwzTab = NULL;
    HKEY hKey = NULL;
    LSTATUS st = ERROR_SUCCESS;
    size_t cchData = 0;

    hr = WcaInitialize(hInstall, "PandaStoreEnroll");
    ExitOnFailure(hr, "Failed to initialize");
    hr = WcaGetProperty(L"CustomActionData", &pwzData);
    ExitOnFailure(hr, "failed to get CustomActionData");
    cchData = wcslen(pwzData);
    pwzTab = wcschr(pwzData, L'\t');
    if (pwzTab == NULL || pwzTab == pwzData || pwzTab[1] == L'\0') {
        WcaLog(LOGMSG_STANDARD, "PandaStoreEnroll: SITE or ENROLL_TOKEN missing, nothing stored");
        goto LExit;
    }
    *pwzTab = L'\0';
    st = RegCreateKeyExW(HKEY_LOCAL_MACHINE, L"SOFTWARE\\PandaRemote\\Enroll", 0, NULL, 0,
                         KEY_SET_VALUE | KEY_WOW64_64KEY, NULL, &hKey, NULL);
    if (st == ERROR_SUCCESS) {
        st = RegSetValueExW(hKey, L"Site", 0, REG_SZ, (const BYTE*)pwzData,
                            (DWORD)((wcslen(pwzData) + 1) * sizeof(wchar_t)));
    }
    if (st == ERROR_SUCCESS) {
        st = RegSetValueExW(hKey, L"Token", 0, REG_SZ, (const BYTE*)(pwzTab + 1),
                            (DWORD)((wcslen(pwzTab + 1) + 1) * sizeof(wchar_t)));
    }
    if (hKey != NULL) {
        RegCloseKey(hKey);
    }
    if (st != ERROR_SUCCESS) {
        hr = HRESULT_FROM_WIN32(st);
        ExitOnFailure(hr, "PandaStoreEnroll: cannot write HKLM\\SOFTWARE\\PandaRemote\\Enroll");
    }
    WcaLog(LOGMSG_STANDARD, "PandaStoreEnroll: enrollment stored for site %ls", pwzData);

LExit:
    if (pwzData != NULL) {
        SecureZeroMemory(pwzData, cchData * sizeof(wchar_t));
    }
    ReleaseStr(pwzData);
    er = SUCCEEDED(hr) ? ERROR_SUCCESS : ERROR_INSTALL_FAILURE;
    return WcaFinalize(er);
}
"""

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

    cpp = d / "CustomActions/CustomActions.cpp"
    c = cpp.read_text(encoding="utf-8-sig")
    if "PandaStoreEnroll" not in c:
        cpp.write_text(c.rstrip() + "\n" + PANDA_CA_CPP, encoding="utf-8")
    dfile = d / "CustomActions/CustomActions.def"
    df = dfile.read_text(encoding="utf-8-sig")
    if "PandaStoreEnroll" not in df:
        assert "EXPORTS" in df, "CustomActions.def layout changed upstream: update panda_msi.py"
        dfile.write_text(df.rstrip() + "\n    PandaStoreEnroll\n", encoding="utf-8")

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
