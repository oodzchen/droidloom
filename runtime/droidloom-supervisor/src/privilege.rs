//! Host-managed stealth privilege bridges and external storage directory repair.
//!
//! Manages container-local privileged daemons (`Shizuku` and `App Manager`)
//! through Android `init`'s `droidloom-*-{root,adb}` services without placing
//! any `su` binary inside `/system/xbin` or relaxing `ro.debuggable`/`ro.secure`.
//! Granting `Root` requires host Polkit authentication (`org.droidloom.manage-privileges`)
//! when invoked by a non-root caller; revoking back to `Off` or `Adb` is always
//! immediate and tears down any residual UID 0 daemon processes inside the cell.

use std::ffi::CString;
use std::fs;
use std::io::Write;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use super::diagnostics;
use super::host_lock::{self, RETRY, Watch};
use super::{ControlError, android_init_pid, io_error, validate_package};
use crate::CellSpec;

pub(super) const POLICY_PATH: &str = "/etc/droidloom/privileges.json";
pub(super) const POLKIT_ACTION_MANAGE_PRIVILEGES: &str = "org.droidloom.manage-privileges";

const SHIZUKU_PKG: &str = "moe.shizuku.privileged.api";
const APPMANAGER_PKG: &str = "io.github.muntashirakon.AppManager";
const DEFAULT_AM_PORT: u16 = 60001;

/// Supported Android privilege bridge targets.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PrivilegeTarget {
    /// Rikka Shizuku server (`moe.shizuku.privileged.api`).
    Shizuku,
    /// MuntashirAkon App Manager server (`io.github.muntashirakon.AppManager`).
    AppManager,
}

impl PrivilegeTarget {
    /// Wire identifier string (`"shizuku"` or `"app_manager"`).
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Shizuku => "shizuku",
            Self::AppManager => "app_manager",
        }
    }

    /// Android package name for this target.
    pub const fn package(self) -> &'static str {
        match self {
            Self::Shizuku => SHIZUKU_PKG,
            Self::AppManager => APPMANAGER_PKG,
        }
    }
}

/// Configured execution privilege level for a target bridge.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PrivilegeMode {
    /// Disabled; any running daemon for this target is terminated.
    #[default]
    Off,
    /// Unprivileged ADB shell level (UID 2000).
    Adb,
    /// Container-scoped stealth UID 0 inside `droidloom_t` without `/system/xbin/su`.
    Root,
}

impl PrivilegeMode {
    /// Wire identifier string (`"off"`, `"adb"`, or `"root"`).
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::Adb => "adb",
            Self::Root => "root",
        }
    }
}

/// Persistent host-side privilege policy stored at `/etc/droidloom/privileges.json`.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct PrivilegePolicy {
    /// Policy schema version (`1`).
    pub schema: u32,
    /// Configured privilege mode for Shizuku.
    #[serde(default)]
    pub shizuku: PrivilegeMode,
    /// Configured privilege mode for App Manager.
    #[serde(default)]
    pub app_manager: PrivilegeMode,
}

impl Default for PrivilegePolicy {
    fn default() -> Self {
        Self {
            schema: 1,
            shizuku: PrivilegeMode::Off,
            app_manager: PrivilegeMode::Off,
        }
    }
}

impl PrivilegePolicy {
    /// Return configured mode for `target`.
    pub fn mode_for(&self, target: PrivilegeTarget) -> PrivilegeMode {
        match target {
            PrivilegeTarget::Shizuku => self.shizuku,
            PrivilegeTarget::AppManager => self.app_manager,
        }
    }

    /// Update configured mode for `target`.
    pub fn set_mode(&mut self, target: PrivilegeTarget, mode: PrivilegeMode) {
        match target {
            PrivilegeTarget::Shizuku => self.shizuku = mode,
            PrivilegeTarget::AppManager => self.app_manager = mode,
        }
    }

    /// Downgrade every `Root` entry back to `Off`; returns `true` if any changed.
    pub fn revoke_all_root(&mut self) -> bool {
        let mut changed = false;
        if self.shizuku == PrivilegeMode::Root {
            self.shizuku = PrivilegeMode::Off;
            changed = true;
        }
        if self.app_manager == PrivilegeMode::Root {
            self.app_manager = PrivilegeMode::Off;
            changed = true;
        }
        changed
    }

    /// Return `true` when at least one tool is not `Off`.
    pub fn has_any_enabled(&self) -> bool {
        self.shizuku != PrivilegeMode::Off || self.app_manager != PrivilegeMode::Off
    }
}

/// Live privilege status for one target tool inside the Android cell.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ToolPrivilegeStatus {
    /// Target identifier.
    pub target: PrivilegeTarget,
    /// Persisted mode configured in host policy.
    pub configured_mode: PrivilegeMode,
    /// Whether the Android package is installed inside the cell.
    pub installed: bool,
    /// Whether the companion server process is currently alive inside the cell.
    pub running: bool,
    /// Live Android UID of the running companion server, if alive.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub running_uid: Option<u32>,
    /// Live host PID of the running companion server, if alive.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub running_pid: Option<u32>,
    /// Android `init` service state string.
    pub init_state: String,
    /// Whether runtime parameters (e.g., App Manager `l_token` + jars) are ready.
    pub token_ready: bool,
    /// Configured TCP loopback port (for App Manager).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub port: Option<u16>,
    /// Whether `/storage/emulated/0/Android/data/<pkg>/{cache,files}` exist.
    pub external_dirs_ready: bool,
}

/// Aggregate cell privilege report exposed over control IPC and `droidloomctl --json`.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct PrivilegeStatusReport {
    /// True when neither `/system/xbin/su` nor `/system/bin/su` exists in the cell.
    pub no_su_enforced: bool,
    /// True only if `ro.debuggable` equals `1`.
    pub ro_debuggable: bool,
    /// Number of targets currently running at container UID `0`.
    pub active_root_count: usize,
    /// Per-tool status breakdown.
    pub tools: Vec<ToolPrivilegeStatus>,
}

pub(super) fn load_policy() -> Result<PrivilegePolicy, ControlError> {
    load_policy_from(Path::new(POLICY_PATH))
}

pub(super) fn save_policy(policy: &PrivilegePolicy) -> Result<(), ControlError> {
    save_policy_to(Path::new(POLICY_PATH), policy)
}

fn load_policy_from(path: &Path) -> Result<PrivilegePolicy, ControlError> {
    match fs::read(path) {
        Ok(bytes) => serde_json::from_slice(&bytes).map_err(|error| {
            ControlError::Invalid(format!("invalid privilege policy {}: {error}", path.display()))
        }),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(PrivilegePolicy::default()),
        Err(source) => Err(io_error("read privilege policy", source)),
    }
}

fn save_policy_to(path: &Path, policy: &PrivilegePolicy) -> Result<(), ControlError> {
    let parent = path
        .parent()
        .ok_or_else(|| ControlError::Invalid("privilege policy path lacks parent".into()))?;
    fs::create_dir_all(parent).map_err(|source| io_error("create privilege policy dir", source))?;
    let mut encoded = serde_json::to_vec_pretty(policy)?;
    encoded.push(b'\n');

    let tmp_path = parent.join(format!(".privileges.{}.tmp", std::process::id()));
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .open(&tmp_path)
        .map_err(|source| io_error("create temporary privilege policy", source))?;
    file.write_all(&encoded)
        .and_then(|()| file.sync_all())
        .map_err(|source| {
            let _ = fs::remove_file(&tmp_path);
            io_error("write temporary privilege policy", source)
        })?;
    fs::set_permissions(&tmp_path, fs::Permissions::from_mode(0o644))
        .map_err(|source| io_error("set privilege policy permissions", source))?;
    fs::rename(&tmp_path, path).map_err(|source| {
        let _ = fs::remove_file(&tmp_path);
        io_error("commit privilege policy", source)
    })
}

/// Discovered App Manager local server parameters (`l_token`, `adb_local_server_port`, `am.jar`).
#[derive(Clone, Debug, Eq, PartialEq)]
struct AppManagerServerConfig {
    port: u16,
    token: Option<String>,
    jars_ready: bool,
}

fn find_android_app_external_dir(spec: &CellSpec, package: &str) -> Option<PathBuf> {
    for rel in [
        format!("data/media/0/Android/data/{package}"),
        format!("media/0/Android/data/{package}"),
    ] {
        let candidate = spec.data_dir.join(rel);
        if candidate.is_dir() {
            return Some(candidate);
        }
    }
    None
}

fn find_android_app_private_dir(spec: &CellSpec, package: &str) -> Option<PathBuf> {
    for rel in [
        format!("data/data/{package}"),
        format!("data/user/0/{package}"),
    ] {
        let candidate = spec.data_dir.join(rel);
        if candidate.is_dir() {
            return Some(candidate);
        }
    }
    None
}

fn extract_xml_attr(line: &str, attr: &str) -> Option<String> {
    let needle = format!("{attr}=\"");
    let start = line.find(&needle)? + needle.len();
    let rest = &line[start..];
    let end = rest.find('"')?;
    Some(rest[..end].to_owned())
}

fn extract_xml_string_value(xml: &str, name: &str) -> Option<String> {
    let marker = format!("name=\"{name}\"");
    for line in xml.lines() {
        let trimmed = line.trim();
        if !trimmed.contains(&marker) || !trimmed.starts_with("<string") {
            continue;
        }
        let open_end = trimmed.find('>')?;
        let close_start = trimmed[open_end + 1..].find("</string>")?;
        let value = trimmed[open_end + 1..open_end + 1 + close_start].trim();
        if is_safe_token(value) {
            return Some(value.to_owned());
        }
    }
    None
}

fn extract_xml_int_value(xml: &str, name: &str) -> Option<u16> {
    let marker = format!("name=\"{name}\"");
    for line in xml.lines() {
        let trimmed = line.trim();
        if !trimmed.contains(&marker) || !trimmed.starts_with("<int") {
            continue;
        }
        let raw = extract_xml_attr(trimmed, "value")?;
        if let Ok(port) = raw.parse::<u16>()
            && port >= 1024
        {
            return Some(port);
        }
    }
    None
}

fn is_safe_token(token: &str) -> bool {
    (4..=128).contains(&token.len())
        && token
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

fn read_appmanager_config(spec: &CellSpec) -> AppManagerServerConfig {
    let mut port = DEFAULT_AM_PORT;
    let mut token = None;

    if let Some(priv_dir) = find_android_app_private_dir(spec, APPMANAGER_PKG) {
        let prefs_dir = priv_dir.join("shared_prefs");
        if let Ok(server_cfg) = fs::read_to_string(prefs_dir.join("server_config.xml")) {
            token = extract_xml_string_value(&server_cfg, "l_token");
        }
        if let Ok(prefs_xml) = fs::read_to_string(prefs_dir.join("preferences.xml"))
            && let Some(parsed_port) = extract_xml_int_value(&prefs_xml, "adb_local_server_port")
        {
            port = parsed_port;
        }
    }

    let jars_ready = find_android_app_external_dir(spec, APPMANAGER_PKG)
        .is_some_and(|dir| dir.join("cache/am.jar").is_file() && dir.join("cache/main.jar").is_file());

    AppManagerServerConfig {
        port,
        token,
        jars_ready,
    }
}

fn copy_selinux_xattr(reference: &Path, target: &Path) {
    let Ok(attr_name) = CString::new("security.selinux") else {
        return;
    };
    let Ok(ref_c) = CString::new(reference.as_os_str().as_bytes()) else {
        return;
    };
    let Ok(tgt_c) = CString::new(target.as_os_str().as_bytes()) else {
        return;
    };
    let mut buf = vec![0_u8; 512];
    // SAFETY: `ref_c` and `attr_name` are NUL-terminated C strings and `buf` is sized to `buf.len()`.
    let len = unsafe {
        libc::lgetxattr(
            ref_c.as_ptr(),
            attr_name.as_ptr(),
            buf.as_mut_ptr().cast(),
            buf.len(),
        )
    };
    if len <= 0 {
        return;
    }
    let slice = &buf[..len as usize];
    // SAFETY: `tgt_c`, `attr_name`, and `slice` are valid for `len` bytes.
    unsafe {
        libc::lsetxattr(
            tgt_c.as_ptr(),
            attr_name.as_ptr(),
            slice.as_ptr().cast(),
            slice.len(),
            0,
        );
    }
}

fn ensure_subdir_matching_parent(parent: &Path, sub: &str) -> Result<(), ControlError> {
    let child = parent.join(sub);
    if !child.exists() {
        fs::create_dir(&child).map_err(|source| io_error("create external subdir", source))?;
    }
    let meta = fs::symlink_metadata(parent)
        .map_err(|source| io_error("inspect parent external dir", source))?;
    let uid = meta.uid();
    let gid = meta.gid();
    let mode = meta.mode() & 0o7777;

    let child_c = CString::new(child.as_os_str().as_bytes())
        .map_err(|_| ControlError::Invalid("invalid path NUL byte".into()))?;
    // SAFETY: `child_c` is a NUL-terminated path with numeric host uid/gid copied from its parent.
    let rc = unsafe { libc::lchown(child_c.as_ptr(), uid, gid) };
    if rc != 0 {
        return Err(io_error(
            "match external subdir ownership",
            std::io::Error::last_os_error(),
        ));
    }
    fs::set_permissions(&child, fs::Permissions::from_mode(mode))
        .map_err(|source| io_error("match external subdir mode", source))?;
    copy_selinux_xattr(parent, &child);
    Ok(())
}

/// Repair `cache/` and `files/` directories inside an app's emulated external storage dir
/// when Android `vold` fails `SetQuotaProjectId` with `EOPNOTSUPP` on host `btrfs`.
pub(super) fn repair_app_external_dirs(spec: &CellSpec, package: &str) -> Result<String, ControlError> {
    validate_package(package)?;
    let Some(pkg_dir) = find_android_app_external_dir(spec, package) else {
        return Err(ControlError::Invalid(format!(
            "external data directory for {package} does not exist yet; open the app once first"
        )));
    };
    ensure_subdir_matching_parent(&pkg_dir, "cache")?;
    ensure_subdir_matching_parent(&pkg_dir, "files")?;
    Ok(format!("repaired cache/ and files/ under {}", pkg_dir.display()))
}

fn check_external_dirs_ready(spec: &CellSpec, package: &str) -> bool {
    find_android_app_external_dir(spec, package)
        .is_some_and(|dir| dir.join("cache").is_dir() && dir.join("files").is_dir())
}

fn in_cell(pid: u32, command: &[&str]) -> Result<String, ControlError> {
    let mut nsenter = droidloom_cpu_placement::command("/usr/bin/timeout");
    nsenter
        .args(["--kill-after=1s", "10s", "/usr/bin/nsenter", "--target"])
        .arg(pid.to_string())
        .args([
            "--mount", "--uts", "--ipc", "--net", "--pid", "--cgroup", "--root", "--wd", "--env",
            "--",
        ])
        .args(command);
    diagnostics::capture_with_stdin(&mut nsenter, Stdio::null())
}

fn render_mode_policy_file(
    mode: PrivilegeMode,
    policy: &PrivilegePolicy,
    am_cfg: &AppManagerServerConfig,
) -> String {
    let shizuku_on = u8::from(policy.shizuku == mode);
    let am_on = u8::from(
        policy.app_manager == mode && am_cfg.jars_ready && am_cfg.token.is_some(),
    );
    let mut out = format!("SHIZUKU={shizuku_on}\nAPP_MANAGER={am_on}\n");
    if am_on == 1 {
        if let Some(token) = &am_cfg.token {
            out.push_str(&format!("AM_PORT={}\nAM_TOKEN={token}\n", am_cfg.port));
        }
    }
    out
}

fn write_cell_dev_policy(
    init_pid: u32,
    filename: &str,
    content: &str,
    mode: u32,
    gid: u32,
) -> Result<(), ControlError> {
    let dev_dir = PathBuf::from(format!("/proc/{init_pid}/root/dev"));
    let target = dev_dir.join(filename);
    let tmp = dev_dir.join(format!(".{filename}.{}.tmp", std::process::id()));

    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .open(&tmp)
        .map_err(|source| io_error("create cell privilege policy file", source))?;
    file.write_all(content.as_bytes()).map_err(|source| {
        let _ = fs::remove_file(&tmp);
        io_error("write cell privilege policy file", source)
    })?;
    drop(file);

    let tmp_c = CString::new(tmp.as_os_str().as_bytes())
        .map_err(|_| ControlError::Invalid("invalid dev policy path".into()))?;
    // SAFETY: `tmp_c` is a valid path inside the cell's `/dev` owned by host root (and mapped gid).
    unsafe { libc::lchown(tmp_c.as_ptr(), 0, gid) };
    fs::set_permissions(&tmp, fs::Permissions::from_mode(mode))
        .map_err(|source| io_error("set cell privilege policy mode", source))?;
    fs::rename(&tmp, &target).map_err(|source| {
        let _ = fs::remove_file(&tmp);
        io_error("publish cell privilege policy file", source)
    })
}

#[derive(Clone, Debug)]
struct ObservedProc {
    pid: u32,
    uid: u32,
    is_primary: bool,
}

fn read_pid_ns(pid: u32) -> Option<PathBuf> {
    fs::read_link(format!("/proc/{pid}/ns/pid")).ok()
}

fn parse_status_real_uid(status: &str) -> Option<u32> {
    for line in status.lines() {
        if let Some(rest) = line.strip_prefix("Uid:") {
            return rest.split_whitespace().next()?.parse::<u32>().ok();
        }
    }
    None
}

fn find_cell_server_procs(init_pid: u32, target: PrivilegeTarget) -> Vec<ObservedProc> {
    let Some(cell_ns) = read_pid_ns(init_pid) else {
        return Vec::new();
    };
    let mut matches = Vec::new();
    let Ok(entries) = fs::read_dir("/proc") else {
        return matches;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Ok(pid) = name.to_string_lossy().parse::<u32>() else {
            continue;
        };
        if read_pid_ns(pid).as_ref() != Some(&cell_ns) {
            continue;
        }
        let Ok(raw_cmd) = fs::read(entry.path().join("cmdline")) else {
            continue;
        };
        let cmd = String::from_utf8_lossy(&raw_cmd).replace('\0', " ");
        let trimmed = cmd.trim();
        let (is_match, is_primary) = match target {
            PrivilegeTarget::Shizuku => {
                let primary = trimmed == "shizuku_server" || trimmed.starts_with("shizuku_server ");
                (primary, primary)
            }
            PrivilegeTarget::AppManager => {
                let primary =
                    trimmed == "am_local_server" || trimmed.starts_with("am_local_server ");
                let helper = trimmed.contains("io.github.muntashirakon.AppManager:priv:")
                    || trimmed.contains("/librun_server.so");
                (primary || helper, primary)
            }
        };
        if !is_match {
            continue;
        }
        if let Ok(status) = fs::read_to_string(entry.path().join("status"))
            && let Some(uid) = parse_status_real_uid(&status)
        {
            matches.push(ObservedProc {
                pid,
                uid,
                is_primary,
            });
        }
    }
    matches
}

fn kill_cell_server_procs(init_pid: u32, target: PrivilegeTarget, expected_uid: Option<u32>) {
    for proc_info in find_cell_server_procs(init_pid, target) {
        if expected_uid.is_some_and(|want| proc_info.uid == want) {
            continue;
        }
        if let Ok(host_pid) = i32::try_from(proc_info.pid) {
            // SAFETY: PID belongs strictly to the same cell PID namespace and matched server argv.
            unsafe { libc::kill(host_pid, libc::SIGKILL) };
        }
    }
}

fn read_prop(init_pid: u32, prop: &str) -> String {
    in_cell(init_pid, &["/system/bin/getprop", prop])
        .map(|s| s.trim().to_owned())
        .unwrap_or_default()
}

fn set_prop(init_pid: u32, prop: &str, value: &str) {
    let _ = in_cell(init_pid, &["/system/bin/setprop", prop, value]);
}

fn service_names(target: PrivilegeTarget) -> (&'static str, &'static str) {
    match target {
        PrivilegeTarget::Shizuku => ("droidloom-shizuku-root", "droidloom-shizuku-adb"),
        PrivilegeTarget::AppManager => ("droidloom-appmanager-root", "droidloom-appmanager-adb"),
    }
}

fn is_package_installed(init_pid: u32, package: &str) -> bool {
    in_cell(init_pid, &["/system/bin/cmd", "package", "path", package])
        .is_ok_and(|out| out.trim().starts_with("package:"))
}

fn cell_file_exists(init_pid: u32, path: &str) -> bool {
    let rel = path.trim_start_matches('/');
    PathBuf::from(format!("/proc/{init_pid}/root/{rel}")).exists()
}

pub(super) fn inspect_status(
    spec: &CellSpec,
    init_pid: Option<u32>,
    policy: &PrivilegePolicy,
) -> PrivilegeStatusReport {
    let am_cfg = read_appmanager_config(spec);
    let mut no_su_enforced = true;
    let mut ro_debuggable = false;
    let mut active_root_count = 0;

    if let Some(pid) = init_pid {
        no_su_enforced = !cell_file_exists(pid, "/system/xbin/su")
            && !cell_file_exists(pid, "/system/bin/su");
        ro_debuggable = read_prop(pid, "ro.debuggable") == "1";
    }

    let mut tools = Vec::new();
    for target in [PrivilegeTarget::Shizuku, PrivilegeTarget::AppManager] {
        let configured_mode = policy.mode_for(target);
        let external_dirs_ready = check_external_dirs_ready(spec, target.package());
        let (token_ready, port) = match target {
            PrivilegeTarget::Shizuku => (true, None),
            PrivilegeTarget::AppManager => {
                (am_cfg.token.is_some() && am_cfg.jars_ready, Some(am_cfg.port))
            }
        };

        let (installed, running, running_uid, running_pid, init_state) = if let Some(pid) = init_pid
        {
            let installed = is_package_installed(pid, target.package());
            let procs = find_cell_server_procs(pid, target);
            let primary = procs
                .iter()
                .find(|p| p.is_primary && p.uid == 0)
                .or_else(|| procs.iter().find(|p| p.is_primary))
                .or_else(|| procs.iter().find(|p| p.uid == 0))
                .or_else(|| procs.first())
                .cloned();
            let has_primary = procs.iter().any(|p| p.is_primary);
            let has_root_proc = procs.iter().any(|p| p.uid == 0);
            let (root_svc, adb_svc) = service_names(target);
            let root_st = read_prop(pid, &format!("init.svc.{root_svc}"));
            let adb_st = read_prop(pid, &format!("init.svc.{adb_svc}"));
            let init_state = if root_st == "running" {
                format!("{root_svc}:running")
            } else if adb_st == "running" {
                format!("{adb_svc}:running")
            } else if !root_st.is_empty() {
                format!("{root_svc}:{root_st}")
            } else if !adb_st.is_empty() {
                format!("{adb_svc}:{adb_st}")
            } else {
                "stopped".to_owned()
            };
            if has_root_proc {
                active_root_count += 1;
            }
            (
                installed,
                has_primary,
                primary.as_ref().map(|p| p.uid),
                primary.as_ref().map(|p| p.pid),
                init_state,
            )
        } else {
            (false, false, None, None, "cell_stopped".to_owned())
        };

        tools.push(ToolPrivilegeStatus {
            target,
            configured_mode,
            installed,
            running,
            running_uid,
            running_pid,
            init_state,
            token_ready,
            port,
            external_dirs_ready,
        });
    }

    PrivilegeStatusReport {
        no_su_enforced,
        ro_debuggable,
        active_root_count,
        tools,
    }
}

fn rewrite_xml_string_pref(xml: &str, name: &str, value: &str) -> Option<String> {
    let marker = format!("name=\"{name}\"");
    let mut lines: Vec<String> = Vec::new();
    let mut found = false;
    let mut changed = false;

    for raw_line in xml.split_inclusive('\n') {
        let (content, eol) = if let Some(stripped) = raw_line.strip_suffix("\r\n") {
            (stripped, "\r\n")
        } else if let Some(stripped) = raw_line.strip_suffix('\n') {
            (stripped, "\n")
        } else {
            (raw_line, "")
        };
        let trimmed = content.trim();
        if trimmed.starts_with("<string")
            && trimmed.contains(&marker)
            && let Some(rel_open_end) = content.find('>')
            && let Some(rel_close) = content[rel_open_end + 1..].find("</string>")
        {
            found = true;
            let val_start = rel_open_end + 1;
            let val_end = val_start + rel_close;
            let current = content[val_start..val_end].trim();
            if current == value {
                return None;
            }
            changed = true;
            let mut updated_line = String::with_capacity(content.len() + value.len() + eol.len());
            updated_line.push_str(&content[..val_start]);
            updated_line.push_str(value);
            updated_line.push_str(&content[val_end..]);
            updated_line.push_str(eol);
            lines.push(updated_line);
            continue;
        }
        lines.push(raw_line.to_owned());
    }

    if found {
        return changed.then(|| lines.concat());
    }

    if let Some(close_idx) = xml.rfind("</map>") {
        let mut updated = String::with_capacity(xml.len() + 64);
        updated.push_str(&xml[..close_idx]);
        if close_idx > 0 && !xml[..close_idx].ends_with('\n') {
            updated.push('\n');
        }
        updated.push_str(&format!("    <string name=\"{name}\">{value}</string>\n"));
        updated.push_str(&xml[close_idx..]);
        return Some(updated);
    }

    None
}

/// Ensure App Manager uses `adb_tcp` mode so it attaches cleanly to the UID 0/2000 remote
/// `am_local_server` on startup instead of probing `su` or falling back to no-root.
fn ensure_appmanager_remote_mode(spec: &CellSpec, init_pid: u32) -> Result<bool, ControlError> {
    let Some(priv_dir) = find_android_app_private_dir(spec, APPMANAGER_PKG) else {
        return Ok(false);
    };
    let prefs_dir = priv_dir.join("shared_prefs");
    let prefs_path = prefs_dir.join("preferences.xml");
    if !prefs_path.is_file() {
        return Ok(false);
    }
    let xml = fs::read_to_string(&prefs_path)
        .map_err(|source| io_error("read App Manager preferences.xml", source))?;
    let Some(updated_xml) = rewrite_xml_string_pref(&xml, "mode_of_ops", "adb_tcp") else {
        return Ok(false);
    };

    // Stop App Manager first so its in-memory SharedPreferences cache cannot overwrite our edit.
    let _ = in_cell(init_pid, &["/system/bin/am", "force-stop", APPMANAGER_PKG]);

    let meta = fs::symlink_metadata(&prefs_path)
        .map_err(|source| io_error("inspect App Manager preferences.xml", source))?;
    let uid = meta.uid();
    let gid = meta.gid();
    let mode = meta.mode() & 0o7777;

    let tmp_path = prefs_dir.join(format!(".preferences.xml.{}.tmp", std::process::id()));
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .open(&tmp_path)
        .map_err(|source| io_error("create temp App Manager preferences.xml", source))?;
    file.write_all(updated_xml.as_bytes())
        .and_then(|()| file.sync_all())
        .map_err(|source| {
            let _ = fs::remove_file(&tmp_path);
            io_error("write temp App Manager preferences.xml", source)
        })?;
    drop(file);

    let tmp_c = CString::new(tmp_path.as_os_str().as_bytes())
        .map_err(|_| ControlError::Invalid("invalid preferences temp path".into()))?;
    // SAFETY: `tmp_c` is a NUL-terminated path with numeric uid/gid preserved from `preferences.xml`.
    let rc = unsafe { libc::lchown(tmp_c.as_ptr(), uid, gid) };
    if rc != 0 {
        let err = std::io::Error::last_os_error();
        let _ = fs::remove_file(&tmp_path);
        return Err(io_error("preserve App Manager preferences.xml ownership", err));
    }
    if let Err(source) = fs::set_permissions(&tmp_path, fs::Permissions::from_mode(mode)) {
        let _ = fs::remove_file(&tmp_path);
        return Err(io_error("preserve App Manager preferences.xml mode", source));
    }
    copy_selinux_xattr(&prefs_path, &tmp_path);
    fs::rename(&tmp_path, &prefs_path).map_err(|source| {
        let _ = fs::remove_file(&tmp_path);
        io_error("commit App Manager preferences.xml", source)
    })?;
    Ok(true)
}

/// Apply `policy` to a live Android container, ensuring clean revocation of any disallowed UID 0
/// processes before starting enabled services.
pub(super) fn apply_policy(
    spec: &CellSpec,
    init_pid: u32,
    policy: &PrivilegePolicy,
) -> Result<PrivilegeStatusReport, ControlError> {
    let mut am_force_stopped = false;
    if policy.app_manager != PrivilegeMode::Off {
        if find_android_app_external_dir(spec, APPMANAGER_PKG).is_some() {
            let _ = repair_app_external_dirs(spec, APPMANAGER_PKG);
        }
        if let Err(error) = ensure_appmanager_remote_mode(spec, init_pid).map(|changed| {
            if changed {
                am_force_stopped = true;
            }
        }) {
            return Err(error);
        }
    }

    let am_cfg = read_appmanager_config(spec);
    let root_text = render_mode_policy_file(PrivilegeMode::Root, policy, &am_cfg);
    let adb_text = render_mode_policy_file(PrivilegeMode::Adb, policy, &am_cfg);

    write_cell_dev_policy(init_pid, ".droidloom-privilege-root", &root_text, 0o600, 0)?;
    write_cell_dev_policy(init_pid, ".droidloom-privilege-adb", &adb_text, 0o640, 2000)?;

    for target in [PrivilegeTarget::Shizuku, PrivilegeTarget::AppManager] {
        let mode = policy.mode_for(target);
        let (root_svc, adb_svc) = service_names(target);
        let expected_uid = match mode {
            PrivilegeMode::Off => None,
            PrivilegeMode::Adb => Some(2000),
            PrivilegeMode::Root => Some(0),
        };

        if mode != PrivilegeMode::Root {
            set_prop(init_pid, "ctl.stop", root_svc);
        }
        if mode != PrivilegeMode::Adb {
            set_prop(init_pid, "ctl.stop", adb_svc);
        }

        // Immediately terminate any leftover server processes not matching the requested UID.
        let had_wrong_uid = find_cell_server_procs(init_pid, target)
            .iter()
            .any(|p| expected_uid != Some(p.uid));
        kill_cell_server_procs(init_pid, target, expected_uid);

        if target == PrivilegeTarget::AppManager && had_wrong_uid && !am_force_stopped {
            // Force-stop App Manager client UI so it does not hold onto a stale root/adb handle.
            let _ = in_cell(init_pid, &["/system/bin/am", "force-stop", APPMANAGER_PKG]);
            am_force_stopped = true;
        }

        if !is_package_installed(init_pid, target.package()) {
            continue;
        }
        if target == PrivilegeTarget::AppManager && (am_cfg.token.is_none() || !am_cfg.jars_ready) {
            continue;
        }

        let want_svc = match mode {
            PrivilegeMode::Off => None,
            PrivilegeMode::Adb => Some(adb_svc),
            PrivilegeMode::Root => Some(root_svc),
        };
        if let Some(svc) = want_svc {
            let already_ok = expected_uid.is_some_and(|u| {
                find_cell_server_procs(init_pid, target)
                    .iter()
                    .any(|p| p.is_primary && p.uid == u)
            });
            if !already_ok {
                set_prop(init_pid, "ctl.start", svc);
                let deadline = Instant::now() + Duration::from_secs(3);
                while Instant::now() < deadline {
                    if expected_uid.is_some_and(|u| {
                        find_cell_server_procs(init_pid, target)
                            .iter()
                            .any(|p| p.is_primary && p.uid == u)
                    }) {
                        break;
                    }
                    thread::sleep(Duration::from_millis(120));
                }
                if target == PrivilegeTarget::AppManager && !am_force_stopped {
                    let _ = in_cell(init_pid, &["/system/bin/am", "force-stop", APPMANAGER_PKG]);
                    am_force_stopped = true;
                }
            }
        }
    }

    Ok(inspect_status(spec, Some(init_pid), policy))
}

/// Spawn a non-blocking boot watcher on cell startup that reconciles persisted `/etc/droidloom/privileges.json`
/// once `sys.boot_completed` reaches `1`.
pub(super) fn start_boot_reconcile(spec: &CellSpec) -> Option<Watch> {
    let spec = spec.clone();
    host_lock::spawn("privilege-boot", move |stop| async move {
        let Ok(policy) = load_policy() else {
            return;
        };
        if !policy.has_any_enabled() {
            return;
        }
        loop {
            if let Ok(Some(init_pid)) = android_init_pid(&spec)
                && read_prop(init_pid, "sys.boot_completed") == "1"
            {
                if let Err(error) = apply_policy(&spec, init_pid, &policy) {
                    eprintln!("privilege boot reconcile failed: {error}");
                }
                return;
            }
            let stopped = futures_lite::future::or(
                async {
                    let _ = stop.readable().await;
                    true
                },
                async {
                    async_io::Timer::after(RETRY).await;
                    false
                },
            )
            .await;
            if stopped {
                return;
            }
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn policy_json_round_trip_and_revoke_all_root() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("privileges.json");
        let mut policy = PrivilegePolicy {
            schema: 1,
            shizuku: PrivilegeMode::Root,
            app_manager: PrivilegeMode::Adb,
        };
        save_policy_to(&path, &policy).unwrap();
        assert_eq!(load_policy_from(&path).unwrap(), policy);

        assert!(policy.revoke_all_root());
        assert_eq!(policy.shizuku, PrivilegeMode::Off);
        assert_eq!(policy.app_manager, PrivilegeMode::Adb);
        assert!(!policy.revoke_all_root());
    }

    #[test]
    fn parses_appmanager_xml_token_and_port() {
        let server_xml = r#"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>
<map>
    <string name="l_token">slit-mouth-easel-gecko</string>
    <int name="adb_port" value="5555" />
</map>"#;
        let prefs_xml = r#"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>
<map>
    <int name="adb_local_server_port" value="60011" />
</map>"#;
        assert_eq!(
            extract_xml_string_value(server_xml, "l_token").as_deref(),
            Some("slit-mouth-easel-gecko")
        );
        assert_eq!(
            extract_xml_int_value(prefs_xml, "adb_local_server_port"),
            Some(60011)
        );
        assert_eq!(extract_xml_int_value("<map><int name=\"adb_local_server_port\" value=\"80\" /></map>", "adb_local_server_port"), None);
    }

    #[test]
    fn renders_separate_root_and_adb_policy_files() {
        let policy = PrivilegePolicy {
            schema: 1,
            shizuku: PrivilegeMode::Root,
            app_manager: PrivilegeMode::Adb,
        };
        let cfg = AppManagerServerConfig {
            port: 60001,
            token: Some("abc-123_XYZ".into()),
            jars_ready: true,
        };
        assert_eq!(
            render_mode_policy_file(PrivilegeMode::Root, &policy, &cfg),
            "SHIZUKU=1\nAPP_MANAGER=0\n"
        );
        assert_eq!(
            render_mode_policy_file(PrivilegeMode::Adb, &policy, &cfg),
            "SHIZUKU=0\nAPP_MANAGER=1\nAM_PORT=60001\nAM_TOKEN=abc-123_XYZ\n"
        );
    }

    #[test]
    fn rewrites_appmanager_mode_of_ops_to_adb_tcp() {
        let with_root = "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n    <string name=\"mode_of_ops\">root</string>\n</map>\n";
        let updated = rewrite_xml_string_pref(with_root, "mode_of_ops", "adb_tcp").unwrap();
        assert!(updated.contains("    <string name=\"mode_of_ops\">adb_tcp</string>\n"));
        assert_eq!(rewrite_xml_string_pref(&updated, "mode_of_ops", "adb_tcp"), None);

        let with_no_root = "<map>\n    <string name=\"mode_of_ops\">no-root</string>\n</map>\n";
        let updated2 = rewrite_xml_string_pref(with_no_root, "mode_of_ops", "adb_tcp").unwrap();
        assert!(updated2.contains("<string name=\"mode_of_ops\">adb_tcp</string>"));

        let missing = "<map>\n    <int name=\"adb_local_server_port\" value=\"60001\" />\n</map>\n";
        let inserted = rewrite_xml_string_pref(missing, "mode_of_ops", "adb_tcp").unwrap();
        assert!(inserted.contains("    <string name=\"mode_of_ops\">adb_tcp</string>\n</map>"));
    }
}
