# Ops reports

`python3 ops/watch.py` writes one report per run into this folder:

- `YYYY-MM-DD-HHMMZ.md` is for people. It has these sections:
  - **Result**: OK / ATTENTION / ESCALATE / UNREACHABLE.
  - **Escalations**: what Seth must look at.
  - **Findings**: a table by severity. "Class" says how the watcher treats each one: `bug-server` (fixed and deployed automatically), `bug-client` (fixed, waits for Seth), `ops` (restart or config), `security` / `integrity` (escalated, never changed automatically) or `info`.
  - **Conclusions**: what was concluded and done.
  - **Evidence**: raw JSON.
- `YYYY-MM-DD-HHMMZ.json` holds the same data, for tools and for the fix loop.

The evidence is sanitized on the server before it leaves:
- IP addresses and device IDs become keyed tags (`ip#1a2b3c`, `id#4d5e6f`). The same address gives the same tag across reports, so patterns stay visible, but the tag cannot be reversed without the server's salt.
- E-mail addresses, passwords, tokens and keys are removed.
- There are no customer names, file names or session contents.

Commit the reports you want to keep (they are useful history). Delete the rest freely.
The deploy history is in `docs/ops-log.md` (local) and `panda-ops deploy-log` (server).
