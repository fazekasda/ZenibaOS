// SPDX-License-Identifier: Apache-2.0
//! Optional captive-style portal rules (plan row N78). The module decides
//! only: the C binding (`firmware/runtime/znet_portal.c`) owns the HTTP
//! server, the N77 portal DNS endpoint, the N50 DHCP advertisement and the
//! teardown calls.
//!
//! The portal is a small local page served by the app on plain HTTP port 80
//! while its access point runs. It never proxies, never redirects to an
//! external host, never intercepts TLS and never collects credentials. Its
//! probe handling answers common operating-system connectivity checks and
//! foreign Host headers with one fixed local destination:
//! `http://192.168.4.1/<portal path>`. The Location value is built from the
//! fixed access point address, never from the request Host header.
//!
//! The app's own routes are still delivered to its request handler when the
//! Host is the local address and the target is not a connectivity probe.
//! The portal path itself is always an app route: a request for it reaches
//! the app, including when it is `/` and a browser opens the direct address.

/// The fixed local address of the access point, network byte order.
pub const AP_ADDRESS: [u8; 4] = [192, 168, 4, 1];
/// The plain HTTP port the portal server must be listening on.
pub const HTTP_PORT: u16 = 80;
/// Longest accepted portal path in bytes.
pub const MAX_PATH: usize = 255;
/// Longest fixed destination: `http://192.168.4.1` plus a 255-byte path.
pub const MAX_LOCATION: usize = 273;

/// C-visible result codes. They match the `ZNP_E_*` values in
/// `firmware/runtime/znet_portal.h`.
pub const E_INVAL: i32 = -1;
pub const E_STATE: i32 = -2;
pub const E_CLOSED: i32 = -3;
pub const E_OWNER: i32 = -4;
pub const E_NO_SERVICE: i32 = -5;
pub const E_NO_AP: i32 = -6;
pub const E_CONFLICT: i32 = -7;
pub const E_IO: i32 = -8;

/// Enable transaction steps, as bits of the completed set.
pub const STEP_PORT80: u32 = 1;
pub const STEP_DNS: u32 = 2;
pub const STEP_DHCP: u32 = 4;
pub const STEP_PROBES: u32 = 8;

/// Teardown triggers, as C passes them to `znx_portal_trigger`.
pub const TRIGGER_SERVER_CLOSE: u32 = 1;
pub const TRIGGER_OWNER_STOP: u32 = 2;
pub const TRIGGER_LINK_CHANGE: u32 = 3;
pub const TRIGGER_RESET: u32 = 4;

/// Link mode and phase values from `firmware/net/net_abi.h`.
pub const LINK_MODE_HOTSPOT: u8 = 2;
pub const LINK_PHASE_UP: u8 = 2;

/// What the HTTP layer does with one request while a portal is active.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Decision {
    /// Deliver the request to the app's route handler.
    Pass,
    /// Answer with `302 Found` and the fixed local destination.
    Redirect,
}

/// Probe paths used by common operating systems and captive browsers.
/// Matching is exact on the origin-form path (the query is already removed).
const PROBE_PATHS: [&[u8]; 12] = [
    b"/generate_204",                    // Android connectivity check
    b"/gen_204",                         // Android older probe
    b"/hotspot-detect.html",             // Apple captive browser and check
    b"/library/test/success.html",       // Apple legacy probe
    b"/connecttest.txt",                 // Windows NCSI probe
    b"/ncsi.txt",                        // Windows NCSI legacy probe
    b"/msftconnecttest/connecttest.txt", // Windows current probe
    b"/msftconnecttest/redirect.htm",    // Windows redirect probe
    b"/redirect",                        // Generic probe
    b"/success.txt",                     // Firefox probe
    b"/canonical.html",                  // Firefox canonical probe
    b"/mobile/status.php",               // Android mobile check
];

/// True when `path` is an origin-form path a portal may expose: one leading
/// slash, no empty, no query or fragment, no whitespace or control bytes,
/// printable ASCII only and at most [`MAX_PATH`] bytes.
pub fn valid_path(path: &[u8]) -> bool {
    if path.is_empty() || path.len() > MAX_PATH || path[0] != b'/' {
        return false;
    }
    path.iter()
        .all(|&b| (0x21..=0x7e).contains(&b) && b != b'?' && b != b'#')
}

/// True when the path is one of the common connectivity-probe targets.
pub fn is_probe_path(path: &[u8]) -> bool {
    PROBE_PATHS.iter().any(|probe| *probe == path)
}

/// The Host header names the local access point: `192.168.4.1`, or that
/// address with `:80`. Any other value, including another address, a name
/// or an empty header, is foreign.
pub fn host_is_local(host: &[u8]) -> bool {
    host == b"192.168.4.1" || host == b"192.168.4.1:80"
}

/// True for GET and HEAD; connectivity probes are only those methods.
fn probe_method(method: &[u8]) -> bool {
    method.eq_ignore_ascii_case(b"GET") || method.eq_ignore_ascii_case(b"HEAD")
}

/// Decide one request for an active portal serving `portal_path`.
///
/// - A GET or HEAD to a known probe path redirects, whatever the Host.
/// - A request with a foreign or missing Host redirects, whatever the target.
/// - A GET or HEAD to `/` when the portal path is elsewhere is the plain
///   local-address landing and redirects to the portal path.
/// - Everything else, including the portal path itself and other app routes
///   on the local Host, is delivered to the app.
pub fn decide(method: &[u8], path: &[u8], host: &[u8], portal_path: &[u8]) -> Decision {
    if probe_method(method) && is_probe_path(path) {
        return Decision::Redirect;
    }
    if !host_is_local(host) {
        return Decision::Redirect;
    }
    if probe_method(method) && path == b"/" && portal_path != b"/" {
        return Decision::Redirect;
    }
    Decision::Pass
}

/// Write the fixed local destination `http://192.168.4.1<portal_path>` into
/// `out` and return its length. Never uses a request value. `None` when the
/// path is invalid or the buffer is too small.
pub fn fixed_location(portal_path: &[u8], out: &mut [u8]) -> Option<usize> {
    if !valid_path(portal_path) {
        return None;
    }
    const PREFIX: &[u8] = b"http://192.168.4.1";
    let len = PREFIX.len() + portal_path.len();
    if len > out.len() || len > MAX_LOCATION {
        return None;
    }
    out[..PREFIX.len()].copy_from_slice(PREFIX);
    out[PREFIX.len()..len].copy_from_slice(portal_path);
    Some(len)
}

/// Why an enable request was refused before any service call. The values map
/// to the C `ZNP_E_*` codes.
pub fn check_enable(
    port: u16,
    open: bool,
    owned: bool,
    ap_active: bool,
    path: &[u8],
) -> Result<(), i32> {
    if !open {
        return Err(E_CLOSED);
    }
    if !owned {
        return Err(E_OWNER);
    }
    if !valid_path(path) {
        return Err(E_INVAL);
    }
    if port != HTTP_PORT {
        return Err(E_INVAL);
    }
    if !ap_active {
        return Err(E_NO_AP);
    }
    Ok(())
}

/// The steps completed before `failed_step` that the enable transaction must
/// undo. `failed_step` is one `STEP_*` bit (or 0), never an `E_*` error code;
/// the failed step itself was not applied. The C binding releases the bits in
/// reverse order (DHCP, DNS, port 80).
pub fn rollback_plan(done: u32, failed_step: u32) -> u32 {
    debug_assert!(
        failed_step == 0
            || failed_step == STEP_PORT80
            || failed_step == STEP_DNS
            || failed_step == STEP_DHCP
            || failed_step == STEP_PROBES,
        "rollback failed_step must be a step bit or 0"
    );
    let committed = STEP_PORT80 | STEP_DNS | STEP_DHCP;
    done & committed & !failed_step
}

/// Whether an active portal must tear down for a trigger. `mode` and `phase`
/// describe the new link snapshot, and `current_epoch` is its interface
/// epoch; `portal_epoch` is the epoch the portal was enabled in.
pub fn should_teardown(
    trigger: u32,
    mode: u8,
    phase: u8,
    current_epoch: u32,
    portal_epoch: u32,
) -> bool {
    match trigger {
        TRIGGER_SERVER_CLOSE | TRIGGER_OWNER_STOP | TRIGGER_RESET => true,
        TRIGGER_LINK_CHANGE => {
            mode != LINK_MODE_HOTSPOT || phase != LINK_PHASE_UP || current_epoch != portal_epoch
        }
        _ => false,
    }
}

/// One active portal configuration. A fixed buffer holds the path, so no
/// allocation is needed and nothing from a request is retained.
pub struct Portal {
    active: bool,
    path: [u8; MAX_PATH],
    path_len: usize,
}

impl Portal {
    /// An inactive portal.
    pub const fn new() -> Self {
        Self {
            active: false,
            path: [0; MAX_PATH],
            path_len: 0,
        }
    }

    /// Stores the path and marks the portal active. Returns `Err(E_INVAL)`
    /// for an invalid path and changes nothing.
    pub fn configure(&mut self, path: &[u8]) -> Result<(), i32> {
        if !valid_path(path) {
            return Err(E_INVAL);
        }
        self.path[..path.len()].copy_from_slice(path);
        self.path_len = path.len();
        self.active = true;
        Ok(())
    }

    /// Stops probe handling and clears the stored path.
    pub fn clear(&mut self) {
        self.active = false;
        self.path_len = 0;
        self.path.fill(0);
    }

    /// True while probe handling is armed.
    pub fn active(&self) -> bool {
        self.active
    }

    /// The configured portal path, or empty while inactive.
    pub fn path(&self) -> &[u8] {
        &self.path[..self.path_len]
    }

    /// True when probe handling is disabled or the request passes to the app.
    pub fn decide(&self, method: &[u8], path: &[u8], host: &[u8]) -> Decision {
        if !self.active {
            return Decision::Pass;
        }
        decide(method, path, host, self.path())
    }
}

impl Default for Portal {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn path_rules() {
        assert!(valid_path(b"/"));
        assert!(valid_path(b"/portal"));
        assert!(valid_path(b"/welcome/page-1"));
        assert!(!valid_path(b""));
        assert!(!valid_path(b"portal"));
        assert!(!valid_path(b"/with space"));
        assert!(!valid_path(b"/with?query"));
        assert!(!valid_path(b"/with#frag"));
        assert!(!valid_path(b"/with\nctrl"));
        assert!(!valid_path(&[b'/', 0x80]));
        let mut long = [b'a'; MAX_PATH];
        long[0] = b'/';
        assert!(valid_path(&long));
        let mut over = [b'a'; MAX_PATH + 1];
        over[0] = b'/';
        assert!(!valid_path(&over));
    }

    #[test]
    fn probes_redirect_to_fixed_local_destination() {
        let paths: [&[u8]; 8] = [
            b"/generate_204",
            b"/gen_204",
            b"/hotspot-detect.html",
            b"/library/test/success.html",
            b"/connecttest.txt",
            b"/ncsi.txt",
            b"/msftconnecttest/connecttest.txt",
            b"/success.txt",
        ];
        for path in paths {
            assert!(is_probe_path(path));
            assert_eq!(
                decide(b"GET", path, b"connectivitycheck.gstatic.com", b"/portal"),
                Decision::Redirect
            );
            assert_eq!(
                decide(b"HEAD", path, b"192.168.4.1", b"/portal"),
                Decision::Redirect
            );
        }
        assert!(!is_probe_path(b"/portal"));
        assert!(!is_probe_path(b"/generate_204/extra"));
        let mut out = [0u8; 64];
        let n = fixed_location(b"/portal", &mut out).unwrap();
        assert_eq!(&out[..n], b"http://192.168.4.1/portal");
        let mut out = [0u8; 32];
        let n = fixed_location(b"/", &mut out).unwrap();
        assert_eq!(&out[..n], b"http://192.168.4.1/");
        assert_eq!(fixed_location(b"bad", &mut out), None);
        assert_eq!(fixed_location(b"/portal", &mut [0u8; 10]), None);
    }

    #[test]
    fn host_header_policy_and_fixed_redirect() {
        assert!(host_is_local(b"192.168.4.1"));
        assert!(host_is_local(b"192.168.4.1:80"));
        assert!(!host_is_local(b"192.168.4.1:8080"));
        assert!(!host_is_local(b"example.com"));
        assert!(!host_is_local(b"evil.example/192.168.4.1"));
        assert!(!host_is_local(b""));
        assert!(!host_is_local(b"192.168.4.2"));
        /* Foreign hosts redirect regardless of path and method. */
        assert_eq!(decide(b"GET", b"/portal", b"evil.example", b"/portal"), Decision::Redirect);
        assert_eq!(decide(b"POST", b"/data", b"evil.example", b"/portal"), Decision::Redirect);
        assert_eq!(decide(b"GET", b"/portal", b"", b"/portal"), Decision::Redirect);
        /* The redirect destination never contains the request Host. */
        let mut out = [0u8; 64];
        let n = fixed_location(b"/portal", &mut out).unwrap();
        assert_eq!(&out[..n], b"http://192.168.4.1/portal");
    }

    #[test]
    fn app_routes_and_landing() {
        /* Portal page and other app routes reach the app on the local Host. */
        assert_eq!(decide(b"GET", b"/portal", b"192.168.4.1", b"/portal"), Decision::Pass);
        assert_eq!(decide(b"GET", b"/data", b"192.168.4.1:80", b"/portal"), Decision::Pass);
        assert_eq!(decide(b"POST", b"/data", b"192.168.4.1", b"/portal"), Decision::Pass);
        /* Plain local-address landing redirects to a non-root portal path. */
        assert_eq!(decide(b"GET", b"/", b"192.168.4.1", b"/portal"), Decision::Redirect);
        /* With portal path "/", the direct address is the app page. */
        assert_eq!(decide(b"GET", b"/", b"192.168.4.1", b"/"), Decision::Pass);
        /* A non-probe method to a probe path is app traffic. */
        assert_eq!(decide(b"POST", b"/generate_204", b"192.168.4.1", b"/portal"), Decision::Pass);
    }

    #[test]
    fn portal_state_and_decisions() {
        let mut p = Portal::new();
        assert!(!p.active());
        assert_eq!(p.decide(b"GET", b"/generate_204", b"host"), Decision::Pass);
        assert_eq!(p.configure(b""), Err(E_INVAL));
        assert!(!p.active());
        assert_eq!(p.configure(b"/portal"), Ok(()));
        assert!(p.active());
        assert_eq!(p.path(), b"/portal");
        assert_eq!(p.decide(b"GET", b"/generate_204", b"host"), Decision::Redirect);
        assert_eq!(p.decide(b"GET", b"/portal", b"192.168.4.1"), Decision::Pass);
        p.clear();
        assert!(!p.active());
        assert_eq!(p.path(), b"");
        assert_eq!(p.decide(b"GET", b"/generate_204", b"host"), Decision::Pass);
    }

    #[test]
    fn enable_checks() {
        assert_eq!(check_enable(80, true, true, true, b"/"), Ok(()));
        assert_eq!(check_enable(8080, true, true, true, b"/"), Err(E_INVAL));
        assert_eq!(check_enable(80, false, true, true, b"/"), Err(E_CLOSED));
        assert_eq!(check_enable(80, true, false, true, b"/"), Err(E_OWNER));
        assert_eq!(check_enable(80, true, true, false, b"/"), Err(E_NO_AP));
        assert_eq!(check_enable(80, true, true, true, b"bad"), Err(E_INVAL));
        assert_eq!(check_enable(80, true, true, true, b"/a b"), Err(E_INVAL));
    }

    #[test]
    fn rollback_plan_covers_completed_steps_only() {
        assert_eq!(rollback_plan(0, STEP_PORT80), 0);
        assert_eq!(rollback_plan(STEP_PORT80, STEP_DNS), STEP_PORT80);
        assert_eq!(rollback_plan(STEP_PORT80, 0), STEP_PORT80);
        assert_eq!(
            rollback_plan(STEP_PORT80 | STEP_DNS, STEP_DHCP),
            STEP_PORT80 | STEP_DNS
        );
        assert_eq!(
            rollback_plan(STEP_PORT80 | STEP_DNS | STEP_DHCP, STEP_PROBES),
            STEP_PORT80 | STEP_DNS | STEP_DHCP
        );
    }

    #[test]
    fn teardown_triggers() {
        assert!(should_teardown(TRIGGER_SERVER_CLOSE, 2, 2, 7, 7));
        assert!(should_teardown(TRIGGER_OWNER_STOP, 2, 2, 7, 7));
        assert!(should_teardown(TRIGGER_RESET, 2, 2, 7, 7));
        assert!(!should_teardown(TRIGGER_LINK_CHANGE, 2, 2, 7, 7));
        assert!(should_teardown(TRIGGER_LINK_CHANGE, 1, 2, 7, 7)); // station
        assert!(should_teardown(TRIGGER_LINK_CHANGE, 0, 0, 7, 7)); // off
        assert!(should_teardown(TRIGGER_LINK_CHANGE, 2, 5, 7, 7)); // stopping
        assert!(should_teardown(TRIGGER_LINK_CHANGE, 2, 2, 8, 7)); // epoch
        assert!(!should_teardown(99, 1, 0, 8, 7));
    }
}
