// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Panda Technologies. Part of Panda Remote, a modified RustDesk; see PANDA-NOTICE.
//! Panda Remote — branding, baked-in server config and security policy.
//!
//! Everything Panda-specific in the Rust core lives in this file. Upstream files
//! only receive one-line hooks (see client/patches/*.patch), which keeps the fork
//! rebase-friendly.
//!
//! Build-time inputs (environment variables read by `option_env!`, injected by CI
//! from GitHub secrets — never committed):
//!
//!   PANDA_EDITION            support | service | technician
//!   PANDA_RENDEZVOUS_SERVER  e.g. remote.pandatechs.com
//!   PANDA_RS_PUB_KEY         contents of the server's id_ed25519.pub
//!   PANDA_API_SERVER         e.g. https://remote.pandatechs.com
//!   PANDA_VERSION            Panda Remote release, e.g. 1.0.0 (CI: the git tag). Shown in
//!                            the UI footer and sent with enrollment/authorization.
//!                            crate::VERSION (upstream's 1.5.x) is NOT changed: peers
//!                            use it for protocol negotiation.
//!
//! Editions:
//!   support     "Panda Remote Support"  attended, run-once, one-time password AND an
//!               Accept click for every connection. The public download.
//!   service     "Panda Remote Service"  unattended, installed as a service on managed
//!               client machines (Phase 7). Enrolls itself with the server on first
//!               start; every connection needs the device password from the site's
//!               address book AND a server-side authorization tied to a logged-in
//!               technician. Per-client policy (consent / banner / notify) comes from
//!               the server and is cached in `policy_path()`.
//!   technician  "Panda Remote Technician" outgoing only, address book / login visible.

use base::config::keys;
use hbb_common::{
    config::{self, Config},
    log,
};
use std::collections::HashMap;

const fn or_empty(v: Option<&'static str>) -> &'static str {
    match v {
        Some(v) => v,
        None => "",
    }
}

pub const EDITION: &str = or_empty(option_env!("PANDA_EDITION"));
const RENDEZVOUS_SERVER: &str = or_empty(option_env!("PANDA_RENDEZVOUS_SERVER"));
const RS_PUB_KEY: &str = or_empty(option_env!("PANDA_RS_PUB_KEY"));
const API_SERVER: &str = or_empty(option_env!("PANDA_API_SERVER"));
const PANDA_VERSION: &str = or_empty(option_env!("PANDA_VERSION"));

/// Panda Remote release shown to people ("1.0.0"); upstream's version if not set.
pub fn version() -> &'static str {
    if PANDA_VERSION.is_empty() {
        crate::VERSION
    } else {
        PANDA_VERSION
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Edition {
    /// Not a Panda build (no PANDA_EDITION at compile time): behave exactly like upstream.
    None,
    Support,
    Service,
    Technician,
}

pub fn edition() -> Edition {
    match EDITION {
        "support" => Edition::Support,
        "service" => Edition::Service,
        "technician" | "tech" => Edition::Technician,
        _ => Edition::None,
    }
}

#[inline]
pub fn is_panda() -> bool {
    edition() != Edition::None
}

/// Internal app name. Drives config directory, IPC socket names and the Windows
/// service name, so it must not contain spaces (`sc create {app_name}` is unquoted
/// upstream). Display names live in flutter/lib/panda/panda_brand.dart.
pub fn app_name() -> &'static str {
    match edition() {
        Edition::Support => "PandaRemoteSupport",
        Edition::Service => "PandaRemote",
        Edition::Technician => "PandaRemoteTech",
        Edition::None => "RustDesk",
    }
}

/// "attended" / "unattended" / "technician" — recorded in every audit event.
pub fn mode() -> &'static str {
    match edition() {
        Edition::Support => "attended",
        Edition::Service => "unattended",
        Edition::Technician => "technician",
        Edition::None => "",
    }
}

// ---------------------------------------------------------------------------
// Unattended (service edition) policy, written by the installer.
// ---------------------------------------------------------------------------

/// Per-client policy for the service edition. Owned by the server (panda-admin site
/// set ...), cached here after enrollment / every authorization; absent fields fall
/// back to the safe defaults below. Consent is re-read from the server on every
/// connection; banner applies from the next service start.
#[derive(Debug, Clone, serde_derive::Deserialize, serde_derive::Serialize)]
#[serde(default)]
pub struct Policy {
    /// Client/site tag, e.g. "acme-isd". Used to group devices per client.
    pub site: String,
    /// Require the person at the machine to click Accept (default ON).
    pub consent: bool,
    /// Keep the "session active" window visible during sessions (default ON).
    pub banner: bool,
    /// Server-side notify-on-connect (webhook) for this client (default ON).
    pub notify: bool,
}

impl Default for Policy {
    fn default() -> Self {
        Self {
            site: String::new(),
            consent: true,
            banner: true,
            notify: true,
        }
    }
}

pub fn policy_path() -> std::path::PathBuf {
    #[cfg(windows)]
    {
        let base = std::env::var("ProgramData").unwrap_or_else(|_| "C:\\ProgramData".to_owned());
        std::path::PathBuf::from(base).join("PandaRemote").join("policy.json")
    }
    #[cfg(target_os = "macos")]
    {
        std::path::PathBuf::from("/Library/Application Support/PandaRemote/policy.json")
    }
    #[cfg(not(any(windows, target_os = "macos")))]
    {
        std::path::PathBuf::from("/etc/panda-remote/policy.json")
    }
}

lazy_static::lazy_static! {
    static ref POLICY: Policy = load_policy();
}

fn load_policy() -> Policy {
    if edition() != Edition::Service {
        return Policy::default();
    }
    let path = policy_path();
    match std::fs::read_to_string(&path) {
        Ok(s) => match serde_json::from_str::<Policy>(&s) {
            Ok(p) => p,
            Err(e) => {
                log::error!("Panda: invalid policy file {:?}: {}; using safe defaults", path, e);
                Policy::default()
            }
        },
        Err(_) => Policy::default(),
    }
}

pub fn policy() -> &'static Policy {
    &POLICY
}

// ---------------------------------------------------------------------------
// Startup: called first thing from `common::load_custom_client()`.
// ---------------------------------------------------------------------------

/// Apply Panda branding and lock-down. Returns true for Panda builds, in which case
/// the caller must NOT read an upstream `custom.txt` (we never honour one).
pub fn apply() -> bool {
    if !is_panda() {
        return false;
    }
    if RENDEZVOUS_SERVER.is_empty() || RS_PUB_KEY.is_empty() {
        // CI refuses to build without these (client/scripts/check-build-env.sh);
        // a local dev build just logs loudly.
        log::error!("Panda: PANDA_RENDEZVOUS_SERVER / PANDA_RS_PUB_KEY not set at build time");
    }
    *config::APP_NAME.write().unwrap() = app_name().to_owned();
    if !RENDEZVOUS_SERVER.is_empty() {
        *config::PROD_RENDEZVOUS_SERVER.write().unwrap() = RENDEZVOUS_SERVER.to_owned();
    }

    let e = edition();
    let pol = policy();

    // --- Settings that can never be changed by the user or remotely. ---------
    let mut o: HashMap<&str, String> = HashMap::new();
    let y = || "Y".to_owned();
    let n = || "N".to_owned();
    o.insert(keys::OPTION_CUSTOM_RENDEZVOUS_SERVER, RENDEZVOUS_SERVER.to_owned());
    o.insert(keys::OPTION_KEY, RS_PUB_KEY.to_owned());
    o.insert(keys::OPTION_API_SERVER, API_SERVER.to_owned());
    o.insert(keys::OPTION_RELAY_SERVER, String::new()); // hbbs hands out our relay
    o.insert(keys::OPTION_ALLOW_AUTO_UPDATE, n()); // never pull upstream RustDesk builds
    o.insert(keys::OPTION_ALLOW_REMOTE_CONFIG_MODIFICATION, n());
    o.insert(keys::OPTION_ENABLE_LAN_DISCOVERY, n());
    o.insert(keys::OPTION_DIRECT_SERVER, n()); // no direct-IP access bypassing hbbs
    o.insert(keys::OPTION_ENABLE_TUNNEL, n()); // no TCP tunnelling into customer LANs
    o.insert(keys::OPTION_ENABLE_RECORD_SESSION, n()); // no screen recording by default
    o.insert(keys::OPTION_ALLOW_AUTO_RECORD_INCOMING, n());
    o.insert(keys::OPTION_ENABLE_TRUSTED_DEVICES, n());
    o.insert(keys::OPTION_KEEP_AWAKE_DURING_INCOMING_SESSIONS, y());
    o.insert(keys::OPTION_WHITELIST, String::new());

    match e {
        Edition::Support => {
            // One-time password only, regenerated every launch (held in memory only).
            o.insert(keys::OPTION_VERIFICATION_METHOD, "use-temporary-password".to_owned());
            o.insert(keys::OPTION_APPROVE_MODE, "both".to_owned()); // gate below adds the click
            o.insert(keys::OPTION_TEMPORARY_PASSWORD_LENGTH, "8".to_owned());
            o.insert(keys::OPTION_ALLOW_NUMERNIC_ONE_TIME_PASSWORD, y()); // easy to read aloud
            o.insert(keys::OPTION_ALLOW_AUTO_DISCONNECT, y());
            o.insert(keys::OPTION_AUTO_DISCONNECT_TIMEOUT, "30".to_owned()); // idle minutes
        }
        Edition::Service => {
            // Long random per-device password generated at enrollment; no OTP.
            o.insert(keys::OPTION_VERIFICATION_METHOD, "use-permanent-password".to_owned());
            // Every login goes through panda_gate() (connection.rs), which decides
            // consent per connection from the server's answer. approve-mode only
            // matters for upstream's "hide connection window" rule below.
            let hide = !pol.consent && !pol.banner;
            o.insert(
                keys::OPTION_APPROVE_MODE,
                if hide { "password" } else { "both" }.to_owned(),
            );
            o.insert("allow-hide-cm", bool_yn(hide));
        }
        Edition::Technician | Edition::None => {}
    }
    {
        let mut w = config::OVERWRITE_SETTINGS.write().unwrap();
        for (k, v) in o {
            w.insert(k.to_owned(), v);
        }
    }
    {
        let mut w = config::OVERWRITE_LOCAL_SETTINGS.write().unwrap();
        w.insert(keys::OPTION_ENABLE_CHECK_UPDATE.to_owned(), "N".to_owned());
        w.insert(keys::OPTION_ALLOW_AUTO_RECORD_OUTGOING.to_owned(), "N".to_owned());
        w.insert(keys::OPTION_ENABLE_UDP_PUNCH.to_owned(), "Y".to_owned());
        w.insert(keys::OPTION_THEME.to_owned(), "light".to_owned());
    }

    // --- UI lock-down (builtin settings read by the Flutter UI). -------------
    {
        let mut b = config::BUILTIN_SETTINGS.write().unwrap();
        for k in [
            keys::OPTION_HIDE_SERVER_SETTINGS,
            keys::OPTION_HIDE_PROXY_SETTINGS,
            keys::OPTION_HIDE_WEBSOCKET_SETTINGS,
            keys::OPTION_HIDE_POWERED_BY_ME,
            keys::OPTION_HIDE_HELP_CARDS,
            keys::OPTION_DISABLE_CHANGE_ID,
            keys::OPTION_HIDE_TCP_TUNNELING_MENU,
            keys::OPTION_HIDE_TOOLBAR_TCP_TUNNELING,
            keys::OPTION_HIDE_TOOLBAR_SWITCH_SIDES,
            keys::OPTION_REMOVE_PRESET_PASSWORD_WARNING,
        ] {
            b.insert(k.to_owned(), "Y".to_owned());
        }
        b.insert(keys::OPTION_ALLOW_DEEP_LINK_SERVER_SETTINGS.to_owned(), "N".to_owned());
        b.insert(keys::OPTION_ALLOW_DEEP_LINK_PASSWORD.to_owned(), "N".to_owned());
        b.insert(keys::OPTION_ALLOW_HTTPS_21114.to_owned(), "N".to_owned());
        if e != Edition::Technician {
            for k in [
                keys::OPTION_HIDE_SECURITY_SETTINGS,
                keys::OPTION_HIDE_NETWORK_SETTINGS,
                keys::OPTION_DISABLE_CHANGE_PERMANENT_PASSWORD,
                keys::OPTION_HIDE_STOP_SERVICE,
            ] {
                b.insert(k.to_owned(), "Y".to_owned());
            }
            b.insert(keys::OPTION_MAIN_WINDOW_ALWAYS_ON_TOP.to_owned(), "N".to_owned());
        }
        if e == Edition::Support {
            b.insert(keys::OPTION_QUIT_BUTTON_TEXT.to_owned(), "End support".to_owned());
        }
    }

    // --- Hard settings: connection direction, installation, settings page. ---
    {
        let mut h = config::HARD_SETTINGS.write().unwrap();
        h.insert("panda-edition".to_owned(), EDITION.to_owned());
        h.insert("panda-mode".to_owned(), mode().to_owned());
        h.insert("panda-version".to_owned(), version().to_owned());
        match e {
            Edition::Support => {
                h.insert("conn-type".to_owned(), "incoming".to_owned());
                h.insert("disable-installation".to_owned(), "Y".to_owned());
                h.insert("disable-settings".to_owned(), "Y".to_owned());
                h.insert("disable-ab".to_owned(), "Y".to_owned());
                h.insert("disable-account".to_owned(), "Y".to_owned());
                h.insert("disable-tcp-listen".to_owned(), "Y".to_owned());
            }
            Edition::Service => {
                h.insert("conn-type".to_owned(), "incoming".to_owned());
                h.insert("disable-settings".to_owned(), "Y".to_owned());
                h.insert("disable-ab".to_owned(), "Y".to_owned());
                h.insert("disable-account".to_owned(), "Y".to_owned());
                h.insert("disable-tcp-listen".to_owned(), "Y".to_owned());
                h.insert("panda-site".to_owned(), pol.site.clone());
                h.insert("panda-banner".to_owned(), bool_yn(pol.banner));
                h.insert("panda-notify".to_owned(), bool_yn(pol.notify));
                h.insert("panda-consent".to_owned(), bool_yn(pol.consent));
            }
            Edition::Technician => {
                h.insert("conn-type".to_owned(), "outgoing".to_owned());
                h.insert("disable-tcp-listen".to_owned(), "Y".to_owned());
            }
            Edition::None => {}
        }
    }
    log::info!(
        "Panda Remote edition={} mode={} server={}",
        EDITION,
        mode(),
        RENDEZVOUS_SERVER
    );
    true
}

fn bool_yn(b: bool) -> String {
    if b { "Y" } else { "N" }.to_owned()
}

// ---------------------------------------------------------------------------
// Consent gate (src/server/connection.rs hooks).
// ---------------------------------------------------------------------------

/// True when incoming logins go through the Panda gate (connection.rs
/// `panda_password_then_click`) instead of upstream's approve-mode logic:
///   support: password AND Accept click, always.
///   service: password, then server authorization (logged-in technician, device not
///            revoked), then an Accept click when the client's policy requires consent.
/// Upstream only offers password OR click.
pub fn require_password_and_click() -> bool {
    matches!(edition(), Edition::Support | Edition::Service)
}

/// Whether an Accept click from the connection manager may authorize this
/// connection. In Panda mode a click only counts after the password was verified
/// (and, for the service edition, the server authorized the technician), so a
/// stranger cannot get in by having the customer click Accept.
pub fn allow_click_authorize(password_ok: bool) -> bool {
    !require_password_and_click() || password_ok
}

// ---------------------------------------------------------------------------
// Audit decoration (src/server/connection.rs post_conn_audit hook).
// ---------------------------------------------------------------------------

/// Add Panda fields to every connection-audit event sent to the server.
/// The server-side panda-audit service records them (mode, site, consent policy).
pub fn decorate_audit(v: &mut serde_json::Value) {
    if !is_panda() {
        return;
    }
    v["panda_mode"] = serde_json::json!(mode());
    v["panda_edition"] = serde_json::json!(EDITION);
    v["panda_version"] = serde_json::json!(crate::VERSION);
    if edition() == Edition::Service {
        let p = policy();
        v["panda_site"] = serde_json::json!(p.site);
        v["panda_consent"] = serde_json::json!(p.consent);
    } else {
        v["panda_consent"] = serde_json::json!(require_password_and_click());
    }
    v["panda_hostname"] = serde_json::json!(crate::common::hostname());
}

// ---------------------------------------------------------------------------
// Phase 7: Panda Remote Service (unattended).
// ---------------------------------------------------------------------------
//
//   install (MSI, SITE= ENROLL_TOKEN=)  ->  HKLM\SOFTWARE\PandaRemote\Enroll
//   service first start  ->  random 32-char password set locally (hashed at rest),
//                            POST /api/panda/enroll  -> password stored ONLY in the
//                            site's shared address book; device_token kept here.
//   technician connects  ->  Technician app POSTs /api/panda/intent with its login
//   device login         ->  password ok  ->  POST /api/panda/authorize (device token,
//                            technician RustDesk ID)  ->  allow/deny + consent.
//   Server unreachable   ->  DENY (fail closed).

const DEVICE_TOKEN_KEY: &str = "panda-device-token";
const DEVICE_PASSWORD_LEN: usize = 32;

/// Result of the server-side check for one unattended login.
pub struct Authorization {
    pub allow: bool,
    pub consent: bool,
    pub reason: String,
    pub technician: String,
}

fn api_url(path: &str) -> String {
    let base = if API_SERVER.is_empty() {
        Config::get_option(keys::OPTION_API_SERVER)
    } else {
        API_SERVER.to_owned()
    };
    format!("{}{}", base.trim_end_matches('/'), path)
}

async fn post_json(path: &str, body: serde_json::Value, header: &str) -> Option<serde_json::Value> {
    let fut = crate::common::post_request(api_url(path), body.to_string(), header);
    match hbb_common::tokio::time::timeout(std::time::Duration::from_secs(10), fut).await {
        Ok(Ok(text)) => match serde_json::from_str(&text) {
            Ok(v) => Some(v),
            Err(_) => {
                let brief: String = text.chars().take(160).collect();
                log::warn!("Panda: POST {} returned non-JSON: {}", path, brief);
                None
            }
        },
        Ok(Err(e)) => {
            log::warn!("Panda: POST {} failed: {}", path, e);
            None
        }
        Err(_) => {
            log::warn!("Panda: POST {} timed out", path);
            None
        }
    }
}

/// Sign-in token handed to the rendezvous server when a session starts.
///
/// Upstream sends the technician's access token in the hole-punch request (it is read by
/// RustDesk Server Pro) and, whenever a token is present, insists on a key exchange that the
/// server has to start. The open-source hbbs we run never starts one and ignores the token,
/// so a signed-in technician would time out on every connection ("Failed to secure tcp:
/// deadline has elapsed"). We therefore never give the token to hbbs: technician identity
/// reaches the device through `/api/panda/intent` over HTTPS instead.
pub fn rendezvous_token() -> String {
    String::new()
}

/// Device side, called from the Panda gate after the password matched.
pub async fn authorize_unattended(peer_id: &str, peer_name: &str) -> Authorization {
    let deny = |reason: &str| Authorization {
        allow: false,
        consent: true,
        reason: reason.to_owned(),
        technician: String::new(),
    };
    let token = Config::get_option(DEVICE_TOKEN_KEY);
    if token.is_empty() {
        return deny("This computer is not enrolled with Panda Technologies yet");
    }
    let body = serde_json::json!({
        "device_id": Config::get_id(),
        "device_token": token,
        "peer_id": peer_id,
        "peer_name": peer_name,
        "version": version(),
    });
    let Some(v) = post_json("/api/panda/authorize", body, "").await else {
        return deny("Panda Remote server unreachable; unattended access refused");
    };
    let allow = v["allow"].as_bool().unwrap_or(false);
    if allow {
        // Refresh the cached policy (banner etc. apply from the next start).
        let pol = Policy {
            site: v["site"].as_str().unwrap_or_default().to_owned(),
            consent: v["consent"].as_bool().unwrap_or(true),
            banner: v["banner"].as_bool().unwrap_or(true),
            notify: v["notify"].as_bool().unwrap_or(true),
        };
        save_policy(&pol);
    }
    Authorization {
        allow,
        // Missing field = consent required (fail safe).
        consent: v["consent"].as_bool().unwrap_or(true),
        reason: v["reason"].as_str().unwrap_or("denied").to_owned(),
        technician: v["technician"].as_str().unwrap_or_default().to_owned(),
    }
}

/// Technician side, called right before connecting (src/client/io_loop.rs hook).
/// Registers a short-lived, single-use "intent" bound to this technician's login
/// token and RustDesk ID. Harmless for attended (Support) targets.
pub async fn technician_intent(target_id: &str) {
    if edition() != Edition::Technician {
        return;
    }
    let token = hbb_common::config::LocalConfig::get_option("access_token");
    if token.is_empty() {
        log::info!("Panda: not signed in; unattended devices will refuse this connection");
        return;
    }
    let body = serde_json::json!({ "device_id": target_id, "tech_rustdesk_id": Config::get_id() });
    match post_json("/api/panda/intent", body, &format!("Authorization: Bearer {}", token)).await {
        Some(v) if v.get("error").is_some() => {
            log::warn!("Panda: intent for {} refused: {}", target_id, v["error"])
        }
        Some(_) => {}
        None => log::warn!("Panda: could not register intent for {}", target_id),
    }
}

fn save_policy(p: &Policy) {
    let path = policy_path();
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    if let Ok(s) = serde_json::to_string_pretty(p) {
        if let Err(e) = std::fs::write(&path, s) {
            log::warn!("Panda: cannot write policy {:?}: {}", path, e);
        }
    }
}

/// Enrollment data left by the installer: (site, token).
fn read_enrollment() -> Option<(String, String)> {
    #[cfg(windows)]
    {
        use winreg::{enums::HKEY_LOCAL_MACHINE, RegKey};
        let k = RegKey::predef(HKEY_LOCAL_MACHINE)
            .open_subkey("SOFTWARE\\PandaRemote\\Enroll")
            .ok()?;
        let site: String = k.get_value("Site").ok()?;
        let token: String = k.get_value("Token").ok()?;
        return (!site.is_empty() && !token.is_empty()).then_some((site, token));
    }
    #[cfg(not(windows))]
    {
        let path = policy_path().with_file_name("enroll.json");
        let v: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(path).ok()?).ok()?;
        let site = v["site"].as_str()?.to_owned();
        let token = v["token"].as_str()?.to_owned();
        (!site.is_empty() && !token.is_empty()).then_some((site, token))
    }
}

fn clear_enrollment_token() {
    #[cfg(windows)]
    {
        use winreg::{enums::*, RegKey};
        if let Ok(k) = RegKey::predef(HKEY_LOCAL_MACHINE)
            .open_subkey_with_flags("SOFTWARE\\PandaRemote\\Enroll", KEY_SET_VALUE)
        {
            let _ = k.delete_value("Token");
        }
    }
    #[cfg(not(windows))]
    {
        let _ = std::fs::remove_file(policy_path().with_file_name("enroll.json"));
    }
}

fn random_password() -> String {
    use hbb_common::rand::{distributions::Alphanumeric, rngs::OsRng, Rng};
    OsRng
        .sample_iter(&Alphanumeric)
        .take(DEVICE_PASSWORD_LEN)
        .map(char::from)
        .collect()
}

/// The UI lock forbids changing the permanent password; enrollment is the one
/// place allowed to, so lift the lock for this call only.
fn set_device_password(pw: &str) -> bool {
    let k = keys::OPTION_DISABLE_CHANGE_PERMANENT_PASSWORD;
    let prev = config::BUILTIN_SETTINGS.write().unwrap().remove(k);
    let ok = Config::set_permanent_password(pw);
    if let Some(v) = prev {
        config::BUILTIN_SETTINGS.write().unwrap().insert(k.to_owned(), v);
    }
    ok
}

async fn enroll_once() -> Result<bool, String> {
    if !Config::get_option(DEVICE_TOKEN_KEY).is_empty() {
        // Already enrolled (e.g. an MSI upgrade re-ran with SITE/ENROLL_TOKEN): keep the
        // existing enrollment and password, and do not leave the token in the registry.
        clear_enrollment_token();
        return Ok(true);
    }
    let Some((site, token)) = read_enrollment() else {
        return Err("no enrollment data (install with SITE= and ENROLL_TOKEN=)".into());
    };
    let id = Config::get_id();
    if id.is_empty() {
        return Err("RustDesk ID not assigned yet".into());
    }
    let pw = random_password();
    if !set_device_password(&pw) {
        return Err("could not set device password".into());
    }
    let body = serde_json::json!({
        "enroll_token": token, "site": site, "id": id, "password": pw,
        "hostname": crate::common::hostname(), "platform": std::env::consts::OS,
        "version": version(), "uuid": crate::encode64(hbb_common::get_uuid()),
    });
    let v = post_json("/api/panda/enroll", body, "")
        .await
        .ok_or("server unreachable")?;
    let Some(dt) = v["device_token"].as_str() else {
        // Unknown password now; the next attempt generates a new one.
        return Err(format!("enrollment refused: {}", v["error"]));
    };
    Config::set_option(DEVICE_TOKEN_KEY.to_owned(), dt.to_owned());
    clear_enrollment_token();
    let p = &v["policy"];
    save_policy(&Policy {
        site: p["site"].as_str().unwrap_or(&site).to_owned(),
        consent: p["consent"].as_bool().unwrap_or(true),
        banner: p["banner"].as_bool().unwrap_or(true),
        notify: p["notify"].as_bool().unwrap_or(true),
    });
    log::info!("Panda: enrolled {} for site {}", id, site);
    Ok(true)
}

/// Hook from `server::start_server(is_server = true)`: the root/SYSTEM server
/// process of an installed Service edition enrolls in the background.
pub fn on_server_start() {
    if edition() != Edition::Service {
        return;
    }
    std::thread::spawn(|| {
        let rt = match hbb_common::tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
        {
            Ok(rt) => rt,
            Err(e) => return log::error!("Panda: enrollment runtime: {}", e),
        };
        let mut delay = 15;
        loop {
            match rt.block_on(enroll_once()) {
                Ok(_) => return,
                Err(e) => log::warn!("Panda: enrollment pending: {}", e),
            }
            std::thread::sleep(std::time::Duration::from_secs(delay));
            delay = (delay * 2).min(900);
        }
    });
}

/// Panda command-line verbs, handled before upstream's (core_main.rs hook).
/// Returns Some(exit code) when handled.
///   --panda-unenroll [--purge]  (MSI uninstall, SYSTEM) tell the server this device is
///                     gone; --purge also deletes the service's local state (config,
///                     policy) so nothing is left behind
///   --panda-status     print edition / version / enrollment state (one line, key=value)
pub fn handle_cli() -> Option<i32> {
    let arg = std::env::args().nth(1)?;
    match arg.as_str() {
        "--panda-status" if is_panda() => {
            println!(
                "edition={} version={} mode={} id={} enrolled={} site={} password_fp={}",
                EDITION,
                version(),
                mode(),
                Config::get_id(),
                !Config::get_option(DEVICE_TOKEN_KEY).is_empty(),
                policy().site,
                password_fingerprint()
            );
            Some(0)
        }
        "--panda-unenroll" if edition() == Edition::Service => {
            let purge = std::env::args().any(|a| a == "--purge");
            #[cfg(windows)]
            {
                // Windows Installer gives deferred actions the INSTALLING USER's environment,
                // and Windows expands the AppData known folder from %USERPROFILE%, so
                // Config::path would point into that user's profile instead of the
                // service's. Re-run once with SYSTEM's profile: hbb_common maps
                // ...\system32\config\systemprofile to ...\ServiceProfiles\LocalService.
                let cfg = Config::path("").display().to_string();
                if !is_service_config_path(&cfg) {
                    if std::env::var("PANDA_UNENROLL_CHILD").is_ok() {
                        uninstall_note(&format!("unenroll refused: {} is not the service's config", cfg));
                        return Some(1);
                    }
                    let root = std::env::var("SystemRoot").unwrap_or_else(|_| "C:\\Windows".into());
                    let prof = format!("{}\\system32\\config\\systemprofile", root);
                    uninstall_note(&format!("config resolved to {}; re-running with the service profile", cfg));
                    let code = std::env::current_exe()
                        .and_then(|exe| {
                            std::process::Command::new(exe)
                                .args(std::env::args().skip(1))
                                .env("USERPROFILE", &prof)
                                .env("APPDATA", format!("{}\\AppData\\Roaming", prof))
                                .env("LOCALAPPDATA", format!("{}\\AppData\\Local", prof))
                                .env("PANDA_UNENROLL_CHILD", "1")
                                .status()
                        })
                        .map(|st| st.code().unwrap_or(1))
                        .unwrap_or(1);
                    return Some(code);
                }
            }
            let token = Config::get_option(DEVICE_TOKEN_KEY);
            uninstall_note(&format!(
                "unenroll start: purge={} enrolled={} config={}",
                purge,
                !token.is_empty(),
                Config::path("").display()
            ));
            if token.is_empty() {
                if purge {
                    purge_local_state();
                }
                return Some(0);
            }
            let body = serde_json::json!({ "device_id": Config::get_id(), "device_token": token });
            let ok = hbb_common::tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
                .ok()
                .and_then(|rt| rt.block_on(post_json("/api/panda/unenroll", body, "")))
                .is_some();
            Config::set_option(DEVICE_TOKEN_KEY.to_owned(), String::new());
            let _ = set_device_password(&random_password()); // forget the shared one
            let _ = std::fs::remove_file(policy_path());
            println!("unenroll {}", if ok { "ok" } else { "failed (revoke in panda-admin)" });
            uninstall_note(if ok { "server unenroll: ok" } else { "server unenroll: FAILED (revoke the device in panda-admin)" });
            if purge {
                purge_local_state();
            }
            Some(0)
        }
        _ => None,
    }
}

/// The Windows service keeps its config under ...\ServiceProfiles\LocalService\...
/// Uninstall must never unenroll or purge anything else (such as a user's own
/// Panda Remote folder).
#[cfg(windows)]
fn is_service_config_path(p: &str) -> bool {
    p.to_lowercase().contains("\\serviceprofiles\\localservice\\")
}

/// MSI uninstall runs us without a console: leave a short trace (no secrets) where
/// installer logs normally go, so a failed unenroll can be diagnosed.
fn uninstall_note(line: &str) {
    log::info!("Panda: {}", line);
    #[cfg(windows)]
    {
        use std::io::Write;
        let p = std::path::Path::new(&std::env::var("SystemRoot").unwrap_or_else(|_| "C:\\Windows".into()))
            .join("Temp")
            .join("PandaRemote-uninstall.log");
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(p) {
            let _ = writeln!(f, "{} {}", chrono::Local::now().format("%Y-%m-%d %H:%M:%S"), line);
        }
    }
}

/// Short, non-reversible fingerprint of the stored device password: lets a technician
/// (or the CI smoke test) confirm an upgrade kept the password without revealing it.
fn password_fingerprint() -> String {
    use hbb_common::sha2::{Digest, Sha256};
    let (storage, salt) = Config::get_local_permanent_password_storage_and_salt();
    if storage.is_empty() {
        return "none".to_owned();
    }
    let h = Sha256::digest(format!("{}\n{}", salt, storage).as_bytes());
    h.iter().take(6).map(|b| format!("{:02x}", b)).collect()
}

/// Uninstall (not upgrade): stop the service and delete what it kept outside the install
/// folder: its config directory (ID, device token, device password) and the policy
/// directory. Directory names are checked before anything is removed.
fn purge_local_state() {
    #[cfg(windows)]
    {
        let svc = app_name();
        let _ = std::process::Command::new("sc").args(["stop", svc]).output();
        for _ in 0..20 {
            let q = std::process::Command::new("sc").args(["query", svc]).output();
            match q {
                Ok(o) if String::from_utf8_lossy(&o.stdout).contains("RUNNING")
                    || String::from_utf8_lossy(&o.stdout).contains("STOP_PENDING") =>
                {
                    std::thread::sleep(std::time::Duration::from_millis(500))
                }
                _ => break,
            }
        }
        // Enrollment / install-state keys: Windows Installer removes the values it wrote
        // but can leave the empty HKLM\SOFTWARE\PandaRemote tree behind.
        use winreg::{enums::HKEY_LOCAL_MACHINE, RegKey};
        match RegKey::predef(HKEY_LOCAL_MACHINE).delete_subkey_all("SOFTWARE\\PandaRemote") {
            Ok(_) => println!("removed HKLM\\SOFTWARE\\PandaRemote"),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => println!("could not remove HKLM\\SOFTWARE\\PandaRemote: {}", e),
        }
    }
    let mut dirs = Vec::new();
    // Windows: %APPDATA%\PandaRemote\config -> remove %APPDATA%\PandaRemote (for the
    // service: ...\ServiceProfiles\LocalService\AppData\Roaming\PandaRemote).
    // Elsewhere the config dir is the app dir itself (~/.config/pandaremote).
    #[cfg(windows)]
    {
        if let Some(d) = Config::path("").parent() {
            if is_service_config_path(&format!("{}\\", d.display())) {
                dirs.push(d.to_path_buf());
            } else {
                uninstall_note(&format!("purge skipped {}: not the service's config", d.display()));
            }
        }
    }
    #[cfg(not(windows))]
    {
        dirs.push(Config::path(""));
    }
    if let Some(d) = policy_path().parent() {
        dirs.push(d.to_path_buf()); // ProgramData\PandaRemote, /etc/panda-remote
    }
    for d in dirs {
        let name = d.file_name().and_then(|n| n.to_str()).unwrap_or_default().to_owned();
        let ok = [app_name().to_owned(), app_name().to_lowercase(), "PandaRemote".into(), "panda-remote".into()]
            .contains(&name);
        if !ok {
            log::warn!("Panda: purge skipped unexpected directory {:?}", d);
            continue;
        }
        match std::fs::remove_dir_all(&d) {
            Ok(_) => uninstall_note(&format!("removed {}", d.display())),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => {
                uninstall_note(&format!("could not remove {} yet: {}", d.display(), e));
                // Usually a file this very process (or a just-stopped one) still has open,
                // such as its own log. Retry from a detached cmd once we have exited.
                #[cfg(windows)]
                {
                    use std::os::windows::process::CommandExt;
                    const DETACHED_PROCESS: u32 = 0x0000_0008;
                    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
                    let cmd = format!(
                        "ping -n 4 127.0.0.1 >nul & rmdir /s /q \"{}\"",
                        d.display()
                    );
                    let _ = std::process::Command::new("cmd")
                        .arg("/c")
                        .raw_arg(&cmd) // cmd.exe parses its own quoting
                        .creation_flags(DETACHED_PROCESS | CREATE_NO_WINDOW)
                        .spawn();
                }
            }
        }
    }
}

#[allow(dead_code)]
pub fn is_option_locked(k: &str) -> bool {
    is_panda() && config::OVERWRITE_SETTINGS.read().unwrap().contains_key(k)
}

#[allow(dead_code)]
pub fn configured_api_server() -> String {
    Config::get_option(keys::OPTION_API_SERVER)
}
