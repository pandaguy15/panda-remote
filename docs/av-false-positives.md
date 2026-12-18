# Antivirus false-positive checklist

Remote-access tools are a favourite of tech-support scammers, so AV engines treat them warily. Unsigned
RustDesk forks get flagged as `PUA:Win32/RemoteAdmin`, `RiskWare.RemoteAdmin`, `HackTool`, etc.
Work through this list for **every release**. The first release takes the most effort, and reputation builds
from there.

## Before release

- [ ] **Sign everything** (exe, dlls, portable exe, MSI) with the same OV certificate and a timestamp. See
      [build-and-release.md](build-and-release.md). This is the single biggest factor.
- [ ] Keep the publisher name, product name ("Panda Remote") and file names **stable** between releases.
      Reputation attaches to signer + file.
- [ ] Don't pack or obfuscate further. The portable exe is upstream's self-extractor. No UPX.
- [ ] Version info is filled in: CompanyName *Panda Technologies*, ProductName, FileDescription,
      LegalCopyright (patch 0003).
- [ ] Publish the SHA-256 hashes (CI does this: `SHA256SUMS.txt`, portal table, GitHub Release).

## Release day

- [ ] Scan the exact published files on **VirusTotal** (upload `PandaRemoteSupport.exe`,
      `PandaRemoteTechnician.exe`, `PandaRemoteService.msi`). Save the report links.
- [ ] For each engine that flags them, submit a false-positive report with the file, the hash, a short
      description (*"Panda Technologies' own remote support tool, attended mode, open source (AGPL),
      source: https://remote.pandatechs.com/source.html"*) and the download URL:

  | Vendor | Where |
  |---|---|
  | **Microsoft Defender / SmartScreen** | https://www.microsoft.com/en-us/wdsi/filesubmission ("Software developer", "Incorrectly detected"). Also covers SmartScreen reputation |
  | Sophos | https://support.sophos.com/support/s/filesubmission |
  | ESET | https://support.eset.com/en/kb141 (samples@eset.com, password-protected zip "infected") |
  | Bitdefender | https://www.bitdefender.com/consumer/support/answer/29358/ |
  | Kaspersky | https://opentip.kaspersky.com/ (false positive) |
  | Malwarebytes | https://forums.malwarebytes.com/forum/122-false-positives/ |
  | Trend Micro | https://www.trendmicro.com/en_us/about/legal/detection-reevaluation.html |
  | Norton / Gen (Avast, AVG) | https://www.avast.com/false-positive-file-form.php and https://submit.norton.com/ |
  | CrowdStrike, SentinelOne, Huntress | Through the customer's console/support (EDR at many schools and municipalities) |
  | Webroot / OpenText | Webroot support portal → "False Positive" submission |

  Vendor URLs move. If a link is dead, search for "<vendor> false positive submission".

- [ ] Re-check VirusTotal after 24–72 h.

## Customer environments (schools, police, municipalities)

- [ ] Send the customer's IT contact the publisher name, hashes and download URL in advance, so they can
      **allowlist by certificate/publisher** in Defender for Endpoint, Intune, GPO AppLocker/WDAC,
      CrowdStrike or Sophos Central.
- [ ] Firewall/proxy allowlist for them: `remote.pandatechs.com` on TCP 443, 21115–21119 and UDP 21116.
- [ ] Web filters (Securly, GoGuardian, Lightspeed, Cisco Umbrella, Fortinet) sometimes block "remote
      access" categories. Ask them to allowlist the domain.
- [ ] CJIS sites: their policy may require advanced authentication for remote access. Our model (technician
      login + per-session customer consent) is documented in [security.md](security.md).

## If a release gets flagged after the fact

1. Don't rebuild with tweaks just to dodge one engine. That resets reputation. Submit the FP report instead.
2. If Defender flags it, also file the WDSI submission under the **signing certificate**, so it covers future versions.
3. Keep a log (date, version, engine, ticket number, outcome) in the release issue.
