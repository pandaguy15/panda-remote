# Technician guide: Panda Remote Technician

For Panda Technologies staff (Seth, Zubair, …). The Technician app is the same codebase as the customer
app, built in "outgoing only" mode. It is locked to our server and key, so it can't reach any other
RustDesk server, and nothing else can reach ours.

## Install

1. Download `PandaRemoteTechnician.exe` from the GitHub Release or CI artifacts. It is **not**
   linked from the public portal.
2. Put it somewhere permanent (e.g. `C:\Tools\PandaRemoteTechnician.exe`) and pin it. It is portable and
   needs no install.
3. Start it, then **sign in** with your rustdesk-api account (the account/person icon, then *Login*). The
   server address is built in. Your account is created by the admin in `https://remote.pandatechs.com/_admin/`.
   - Use a unique, strong password. Tokens expire after `API_TOKEN_EXPIRE` (72 h by default), after which you sign in again.
   - Signing in gives you your address book, the shared address books of the clients you are allowed to
     support, and the right to connect to **unattended** devices.

## Attended session (customer ran Panda Remote Support)

1. The customer goes to **remote.pandatechs.com**, clicks **Download Panda Remote**, and opens the file.
   No install and no admin rights are needed. SmartScreen may warn on unsigned builds: *More info → Run anyway*.
2. They read you the **Session code** (9 digits) and the **One-time password** (8 digits).
3. In the Technician app, type the session code in **Control Remote Desktop** and click **Connect**. Enter
   the one-time password when asked.
4. You'll see *"Please wait for the remote side to accept your session request…"*. The customer gets a
   Panda prompt with **Accept / Dismiss**. The prompt only appears after the password was correct, so
   a stranger guessing codes can't even make it pop up.
5. During the session the customer sees a red **"Panda Technologies remote session"** bar and a
   **Disconnect** button. They can end the session at any time.
6. When the customer closes Panda Remote Support (or clicks **End support and close**), the session ends and
   the password is gone. Next time they run it they get a new password. The session code (ID) normally
   stays the same on that PC.

Tips:
- File transfer: toolbar → *File transfer*. It is logged (path, direction) in the audit log.
- Repeated wrong passwords trigger a temporary lockout on the customer side. Ask the customer to close and reopen the app for a new password.
- The Support app auto-disconnects after 30 minutes of inactivity.

## Unattended session (Panda Remote Service installed at a managed client)

1. Sign in (see above). You must have access to that client: the admin ran
   `panda-admin site grant <client> --group technicians` (or `--user you`).
2. Open the client's shared address book, e.g. **Site: acme-isd**. Devices appear with their host names.
3. Double-click the device. The device password is filled in from the address book. You never see or type it.
4. Behind the scenes:
   - The app registers a single-use connect intent with the server, tied to your login.
   - The device checks its password, then asks the server whether **you** may connect right now.
   - If the client's policy requires consent (always the default for schools, police, fire and
     municipalities), the person at the machine must click **Accept**. Otherwise you are in, and the
     session window is still shown unless the client chose "no banner".
5. If you see **"Access denied: …"**, the reason is in the message:

   | Message | Meaning / fix |
   |---|---|
   | technician not signed in to Panda Remote Technician | Sign in again (token expired), then reconnect. Intents last 2 minutes |
   | no access to this client | Ask the admin for a site grant |
   | device revoked / site disabled | Intentional. Talk to the admin |
   | Panda Remote server unreachable | The device can't reach remote.pandatechs.com over HTTPS. Unattended access fails closed |
   | not enrolled with Panda Technologies yet | Install didn't finish enrollment. See [unattended.md](unattended.md) troubleshooting |

## Recent sessions and address book

- The **Recent sessions** list is local to your PC.
- Your personal address book syncs to the server, so you can use it from another PC after signing in.
- **Do not** save customer one-time passwords. They are useless after the customer closes the app anyway.
- Shared client address books are maintained by the server (enrollment). Don't edit device passwords
  there by hand, or the device will no longer match.

## Rules of the road (CJIS / FERPA)

- Only connect for an open ticket. Every connection is logged with your name, the device, time and duration.
- Do not view or copy student records or CJI beyond what the ticket needs. Don't move files off the
  customer machine unless the ticket requires it. File transfers are logged.
- Never share your login. If a laptop is lost, tell the admin immediately. `panda-admin tech revoke <you>`
  cuts your unattended access at once.
