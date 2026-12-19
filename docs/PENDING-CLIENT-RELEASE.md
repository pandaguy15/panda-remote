# Pending client releases

Client-side changes change the program on customer machines: the Support exe, the
Service MSI and installer, the Technician app, or the client build workflow. The ops
watcher may fix, build, test and merge them. It never tags a `v*` release or publishes
to the portal. Each such change is listed here until Seth decides.

**How Seth approves:**
1. Read the entry and its test results.
2. Run the CI dry run (Actions > Panda Remote client build > Run workflow, "dry run"
   ticked) on `main`.
3. Test on the spare PC (SETH-CHECKLIST, step 11).
4. Release: `git tag -a vX.Y.Z -m "..." && git push origin main vX.Y.Z`.
5. Change the entry's heading to end with `[released vX.Y.Z]`.
6. For unattended PCs, push the new MSI through RMM/GPO (docs/unattended.md, "Updating").

**To reject:** revert the commits on `main` and end the heading with `[rejected]`.

The watcher reports every entry that is still open on each run (escalation:
"pending client release").

## Template

Copy this block for each change.

```
## YYYY-MM-DD short title

- Why: the bug or need, with the ops report that found it (docs/ops-reports/...)
- Commits: abc1234 (merged to main as def5678)
- Affects: Support exe / Service MSI / Technician / all
- Tests: what ran and the results (unit, Linux build, screenshots, CI dry-run link)
- Not tested: what only a Windows/macOS runner or the spare PC can check
- Risk / rollback: how to undo (portal: server/scripts/rollback.sh portal; MSI: previous version)
```

<!-- Open entries go below this line, newest first. -->
