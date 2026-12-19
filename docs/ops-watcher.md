# Ops watcher: monitor, fix, auto-deploy

Claude Code (or you) watches the live server through a restricted SSH user. It fixes
server-side bugs in this repo and deploys them with an automatic rollback. Client-side
fixes wait for your approval.

```
 your machine (repo + Claude Code)                      remote.pandatechs.com
 ┌───────────────────────────────────┐   ssh (key)    ┌──────────────────────────────────┐
 │ ops/watch.py  ── checks ──────────┼──────────────► │ pandaops: forced command         │
 │   writes docs/ops-reports/*.md    │                │   /usr/local/sbin/panda-ops      │
 │ fix loop (WATCHER-PROMPT.md):     │                │   (sudo for that ONE program)    │
 │   reproduce → test → fix/ branch  │                │    status/errors/logs/security…  │
 │   → run-all.sh → merge → tag      │  git bundle    │    deploy → scripts/deploy.sh    │
 │ ops/deploy-fix.sh ────────────────┼──────────────► │      backup, snapshot, staged    │
 │                                   │                │      restart, health + smoke,    │
 │ outside checks: ports, TLS, portal│ ◄── https ──── │      auto-rollback               │
 │   downloads + SHA-256, connection │     21115-9    │    rollback                      │
 └───────────────────────────────────┘                └──────────────────────────────────┘
```

## 1. Set up the pandaops key (once)

On **your machine**:

```
ssh-keygen -t ed25519 -f ~/.ssh/panda-ops -C "panda-ops@$(hostname)"
```

Use a passphrase if a person runs the watcher by hand. For unattended cron runs, use no
passphrase, and rely on the restrictions below and the key file's permissions.

On the **server** (as your sudo user):

```
sudo /opt/panda-remote/server/scripts/add-ops-key.sh "$(cat panda-ops.pub)" --from "203.0.113.10/32"
```

- `--from` is your office public IP (or the IP of the machine that runs the watcher).
- If you leave it out, the script uses `OPS_ALLOW_CIDRS`, then `ADMIN_ALLOW_CIDRS`, from
  `server/.env`.
- Use `--from any` only if the watcher has no fixed IP.

The key is written with:
`restrict,from="…",command="/usr/local/sbin/panda-ops"`

That means:
- no shell, no port, agent or X11 forwarding, and no terminal;
- every login runs panda-ops, whatever the client asks for.

Other commands:
- List keys: `sudo server/scripts/add-ops-key.sh --list`
- Remove a key: `sudo server/scripts/add-ops-key.sh --remove <fingerprint-or-comment>`

Back on **your machine**:

1. Trust the host key once (compare it with `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`
   run on the server):
   ```
   ssh-keyscan remote.pandatechs.com >> ~/.ssh/known_hosts
   ```
2. Test the connection:
   ```
   ssh -i ~/.ssh/panda-ops pandaops@remote.pandatechs.com status
   ```
3. Optional: put non-default settings in `~/.config/panda-remote/ops.env`:
   ```
   PANDA_OPS_HOST=remote.pandatechs.com
   PANDA_OPS_KEY=~/.ssh/panda-ops
   ```

**Giving Claude Code the key** means telling it the path (`~/.ssh/panda-ops`, the default)
or setting `PANDA_OPS_KEY`.
- The private key never goes in the repo. `watch.py` refuses a key inside the repo, and
  `.gitignore` blocks `*.key`, `id_*` and `ops.env`.
- Revoke it any time with `add-ops-key.sh --remove`. That takes effect on the next login.

## 2. What pandaops can and cannot do

`/etc/sudoers.d/panda-remote-ops` allows exactly one program: `/usr/local/sbin/panda-ops`.

| Read-only (sanitized output) | Changes (recorded in `data/deploy/ops-actions.jsonl`) |
|---|---|
| `version`, `status` (containers, restarts, disk/RAM/CPU) | `restart SERVICE` (hbbs, hbbr, api, audit, caddy) |
| `errors [--since 24h]` (grouped, de-duplicated) | `pull`, `up` (docker compose for this stack) |
| `logs SERVICE [--since 1h] [--lines N]` | `deploy REF [--bundle] [--security] [--reason] [--wait MIN]` |
| `security` (failed logins, lockouts, denied enrollments: counts only) | `rollback [--to N] [--reason]` |
| `sessions` (counts), `audit-verify`, `backup-status`, `health`, `smoke`, `cert`, `pubkey`, `releases`, `deploy-log`, `journal UNIT`, `unit-status UNIT`, `firewall` | |

**It cannot**:
- read `data/keys` (only the PUBLIC key), `.env` (only a list of non-secret settings),
  the databases, address books, passwords or backup contents;
- delete data;
- change the firewall, SSH, users or sudoers;
- touch anything outside the stack.

**Deploys by pandaops are refused** if they change the files that define its own
privileges or the host's security:
- `install.sh`, `ops/panda-ops`, `add-ops-key.sh`, `add-deploy-key.sh`;
- `deploy.sh`, `lib-deploy.sh`, `rollback.sh`;
- `systemd/`.

You deploy those yourself: `sudo server/scripts/deploy.sh <tag>`.

**What remains:** a deploy runs the new version's Docker containers as configured in
`docker-compose.yml`, and Docker is root-equivalent. Guard this key like an admin key.
That is why it is `from=`-restricted and every deploy is logged with its commit.

**Sanitizing:**
- IPs and device IDs become keyed tags (`ip#…`, `id#…`; the salt never leaves the
  server, in `/etc/panda-remote/ops-salt`).
- E-mail addresses, tokens, passwords and keys are removed.
- Audit data is only ever returned as counts.

## 3. Run the watcher

```
python3 ops/watch.py              # full check (downloads the client binaries to verify SHA-256)
python3 ops/watch.py --quick      # skip the binary downloads
python3 ops/watch.py --since 6h   # shorter look-back
```

What it checks:
- **Containers:** state, health, restarts since the last run, OOM kills.
- **Logs:** errors and stack traces in hbbs, hbbr, api, audit and caddy, grouped, with
  known internet noise filtered out.
- **Security:** failed enrollments, failed logins, lockout spikes, revoked devices still
  calling in.
- **Integrity:** the audit-log hash chain; backup age, result and placement.
- **Server:** the healthcheck and a real rendezvous/relay connection test, run on the server.
- **Host:** disk, RAM and CPU.
- **From outside:** TCP 80, 443 and 21115–21119 reachable; TLS certificate days left; the
  portal page; every download link present in the manifest; each binary's SHA-256 against
  `manifest.json` and `SHA256SUMS.txt`; a connection test from the internet.
- **Deploy history:** failed rollbacks, repeated rollbacks.
- **Pending client releases.**

It writes `docs/ops-reports/YYYY-MM-DD-HHMMZ.md` and `.json`. Exit codes: `0` OK,
`1` findings, `2` ESCALATE, `3` unreachable. A problem seen in 3 runs in a row is
escalated automatically. State is kept in `~/.local/state/panda-remote-watch/`.

**Reading a report:** see [ops-reports/README.md](ops-reports/README.md).
- **ESCALATE** means read the Escalations section now.
- **ATTENTION** means the watcher (or you) should fix the listed items.
- **OK** means nothing to do.

## 4. Let Claude Code fix and deploy

Give Claude Code the instructions in [`ops/WATCHER-PROMPT.md`](../ops/WATCHER-PROMPT.md).
The loop is: check, classify, reproduce locally, write a failing test, fix on
`fix/<name>`, run `server/tests/run-all.sh`, merge to main, then:

- **Server-side:** `ops/release-server-fix.sh` tags `server-vX.Y.Z` (the patch bump),
  then `ops/deploy-fix.sh` deploys it.
  - The `server-v` prefix keeps the client build workflow (which runs on `v*` tags) from
    publishing a client.
- **Client-side:** merged and tested, then listed in
  [PENDING-CLIENT-RELEASE.md](PENDING-CLIENT-RELEASE.md). Never tagged or published. You
  are alerted.

**On the server, a deploy:**
1. refuses downgrades, protected files (from pandaops) and a dirty tree;
2. validates the new tree (compose config, Caddyfile, Python, shell syntax);
3. defers while a technician session is active (exit 75), unless `--security` is given;
4. takes an encrypted pre-deploy backup and a snapshot (commit, `.env`, exact image IDs;
   the last 3 are kept);
5. restarts in stages (audit, then api, caddy, hbbr, hbbs);
6. runs the healthcheck and the connection smoke test;
7. on any failure, rolls back to the snapshot and verifies it the same way.

Every outcome goes to `data/deploy/deploy-log.jsonl` (`panda-ops deploy-log`) and, from
your machine, to `docs/ops-log.md`.

**Undo by hand:**
- From the watcher: `ssh … pandaops@HOST rollback`.
- On the server: `sudo server/scripts/rollback.sh stack`. Use `list` to see the
  snapshots, and `--to 2` to go further back.

## 5. Schedule it

- **On demand:** in Claude Code, in this repo, say "Run the ops watcher per
  ops/WATCHER-PROMPT.md".
- **Every few hours while Claude Code is open:** `/loop 4h run the ops watcher per ops/WATCHER-PROMPT.md`.
- **Checks only, no fixes (cron, no Claude):**
  ```
  # crontab -e   (every 30 min; reports only, exit 2 sends cron mail if configured)
  */30 * * * * cd ~/panda-remote && python3 ops/watch.py --quick >/dev/null || [ $? -ne 2 ] || echo "Panda Remote: ESCALATE, see docs/ops-reports"
  ```
- **Full fix loop, headless (cron + Claude Code):**
  ```
  0 */6 * * * cd ~/panda-remote && claude -p "$(cat ops/WATCHER-PROMPT.md)" \
      --allowedTools "Bash,Read,Edit,Write" >> ~/.local/state/panda-remote-watch/claude.log 2>&1
  ```
  Headless runs act on their own. Start with the on-demand mode until you trust it.
- Cloud-scheduled agents can't reach the key on your machine, so keep the watcher local.

## 6. Lab test

`server/tests/vm-install-test.sh` builds a throwaway Ubuntu 24.04 "VM" (systemd + sshd +
its own Docker). It installs the server, then tests pandaops, deploys, rollbacks and
uninstall. To point the watcher at such a lab VM, set:
- `PANDA_OPS_HOST=remote.example.test`
- `PANDA_OPS_RESOLVE=<vm ip>`
- `PANDA_OPS_INSECURE_TLS=1`

These are lab-only settings. To keep lab host keys out of your normal `~/.ssh/known_hosts`, also set
`PANDA_OPS_KNOWN_HOSTS=<file>`.
