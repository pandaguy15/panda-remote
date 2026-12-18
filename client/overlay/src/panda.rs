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
//!
//! Editions:
//!   support     "Panda Remote Support"  attended, run-once, one-time password AND an
//!               Accept click for every connection. The public download.
//!   service     "Panda Remote Service"  unattended, installed as a service on managed
//!               client machines. Policy (site tag, consent, banner) comes from the
//!               policy file the installer writes (see `policy_path`).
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

/// Per-device policy for the service edition. Written by the MSI / install script
/// (Phase 7); absent fields fall back to the safe defaults below.
#[derive(Debug, Clone, serde_derive::Deserialize)]
#[serde(default)]
pub struct Policy {
    /// Client/site tag, e.g. "acme-isd". Used to group devices per client.
    pub site: String,
    /// Require the person at the machine to click Accept (default ON).
    pub consent: bool,
    /// Keep the "session active" window visible during sessions (default ON).
    pub banner: bool,
    /// Show a desktop notification when a session starts (default ON).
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
            // Long random per-device password set at install (Phase 7); no OTP.
            o.insert(keys::OPTION_VERIFICATION_METHOD, "use-permanent-password".to_owned());
            o.insert(
                keys::OPTION_APPROVE_MODE,
                if pol.consent { "both" } else { "password" }.to_owned(),
            );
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

/// True when an incoming connection needs BOTH a valid password AND an Accept
/// click from the person at the machine. Upstream only offers password OR click.
///   support: always.
///   service: when the device policy says consent (default ON).
pub fn require_password_and_click() -> bool {
    match edition() {
        Edition::Support => true,
        Edition::Service => policy().consent,
        _ => false,
    }
}

/// Whether an Accept click from the connection manager may authorize this
/// connection. In Panda mode a click only counts after the password was verified,
/// so a stranger cannot get in by having the customer click Accept.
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

#[allow(dead_code)]
pub fn is_option_locked(k: &str) -> bool {
    is_panda() && config::OVERWRITE_SETTINGS.read().unwrap().contains_key(k)
}

#[allow(dead_code)]
pub fn configured_api_server() -> String {
    Config::get_option(keys::OPTION_API_SERVER)
}
