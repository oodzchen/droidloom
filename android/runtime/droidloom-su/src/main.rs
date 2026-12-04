use std::collections::HashSet;
use std::env;
use std::ffi::CString;
use std::fs;
use std::io::{Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

const ALLOWLIST_PATH: &str = "/dev/.droidloom-su-allow";
const STAGING_ROOT: &str = "/dev/.droidloom-su";
const STAGING_XBIN: &str = "/dev/.droidloom-su/xbin";
const DAEMON_SOCK_PATH: &str = "/dev/.droidloom-su/xbin/.sud";
const CLIENT_SOCK_PATH: &str = "/system/xbin/.sud";
const DEFAULT_SHELL: &str = "/system/bin/sh";
const VERSION_STR: &str = "27000:DROIDLOOM-SU";
const VERSION_CODE: &str = "27000";
const MAX_PAYLOAD_BYTES: usize = 512 * 1024;

static SHUTDOWN_FLAG: AtomicBool = AtomicBool::new(false);
static RECONCILE_FLAG: AtomicBool = AtomicBool::new(false);

extern "C" fn handle_term(_sig: libc::c_int) {
    SHUTDOWN_FLAG.store(true, Ordering::SeqCst);
}

extern "C" fn handle_usr1(_sig: libc::c_int) {
    RECONCILE_FLAG.store(true, Ordering::SeqCst);
}

#[derive(Clone, Debug, Eq, PartialEq)]
struct SuOptions {
    target_uid: u32,
    target_gid: u32,
    preserve_env: bool,
    login: bool,
    shell: String,
    command: Option<String>,
    positional_args: Vec<String>,
    show_version_str: bool,
    show_version_code: bool,
    show_help: bool,
}

impl Default for SuOptions {
    fn default() -> Self {
        Self {
            target_uid: 0,
            target_gid: 0,
            preserve_env: false,
            login: false,
            shell: DEFAULT_SHELL.to_owned(),
            command: None,
            positional_args: Vec::new(),
            show_version_str: false,
            show_version_code: false,
            show_help: false,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
struct SuRequest {
    target_uid: u32,
    target_gid: u32,
    preserve_env: bool,
    login: bool,
    cwd: String,
    shell: String,
    argv: Vec<String>,
    env: Vec<String>,
}

#[derive(Clone, Copy, Debug)]
struct ActiveSession {
    caller_uid: u32,
    pgid: libc::pid_t,
}

fn parse_target_user(raw: &str) -> Option<(u32, u32)> {
    match raw {
        "root" => Some((0, 0)),
        "system" => Some((1000, 1000)),
        "shell" => Some((2000, 2000)),
        _ => raw.parse::<u32>().ok().map(|uid| (uid, uid)),
    }
}

fn parse_su_args(args: &[String]) -> Result<SuOptions, String> {
    let mut opts = SuOptions::default();
    let mut i = 0usize;
    let mut saw_user = false;
    let mut stop_flags = false;

    while i < args.len() {
        let arg = &args[i];
        if stop_flags {
            opts.positional_args.push(arg.clone());
            i += 1;
            continue;
        }
        match arg.as_str() {
            "-v" | "--version" => {
                opts.show_version_str = true;
                return Ok(opts);
            }
            "-V" => {
                opts.show_version_code = true;
                return Ok(opts);
            }
            "-h" | "--help" => {
                opts.show_help = true;
                return Ok(opts);
            }
            "--" => {
                stop_flags = true;
            }
            "-" | "-l" | "--login" => {
                opts.login = true;
            }
            "-p" | "-m" | "--preserve-environment" => {
                opts.preserve_env = true;
            }
            "-mm" | "-M" | "--mount-master" => {
                // Daemon executes inside container master mount namespace already.
            }
            "-cn" | "--context" => {
                if i + 1 >= args.len() {
                    return Err("option requires an argument -- context".to_owned());
                }
                i += 1;
            }
            "-s" | "--shell" => {
                i += 1;
                if i >= args.len() {
                    return Err("option requires an argument -- shell".to_owned());
                }
                opts.shell = args[i].clone();
            }
            "-c" | "--command" => {
                i += 1;
                if i >= args.len() {
                    return Err("option requires an argument -- command".to_owned());
                }
                opts.command = Some(args[i..].join(" "));
                break;
            }
            s if s.starts_with("--command=") => {
                opts.command = Some(s["--command=".len()..].to_owned());
            }
            s if s.starts_with("--shell=") => {
                opts.shell = s["--shell=".len()..].to_owned();
            }
            s if s.starts_with('-') => {
                return Err(format!("unrecognized option '{s}'"));
            }
            _ => {
                if !saw_user
                    && let Some((uid, gid)) = parse_target_user(arg)
                {
                    opts.target_uid = uid;
                    opts.target_gid = gid;
                    saw_user = true;
                } else {
                    opts.positional_args.extend(args[i..].iter().cloned());
                    break;
                }
            }
        }
        i += 1;
    }

    Ok(opts)
}

fn build_exec_argv(opts: &SuOptions) -> Vec<String> {
    if !opts.positional_args.is_empty() {
        return opts.positional_args.clone();
    }
    let sh_name = Path::new(&opts.shell)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("sh");
    let argv0 = if opts.login {
        format!("-{sh_name}")
    } else {
        sh_name.to_owned()
    };
    if let Some(cmd) = &opts.command {
        vec![argv0, "-c".to_owned(), cmd.clone()]
    } else {
        vec![argv0]
    }
}

fn push_bytes(buf: &mut Vec<u8>, bytes: &[u8]) {
    let len = u32::try_from(bytes.len()).unwrap_or(u32::MAX);
    buf.extend_from_slice(&len.to_be_bytes());
    buf.extend_from_slice(&bytes[..len as usize]);
}

fn push_str(buf: &mut Vec<u8>, s: &str) {
    push_bytes(buf, s.as_bytes());
}

fn push_str_list(buf: &mut Vec<u8>, list: &[String]) {
    let count = u32::try_from(list.len()).unwrap_or(u32::MAX);
    buf.extend_from_slice(&count.to_be_bytes());
    for item in list.iter().take(count as usize) {
        push_str(buf, item);
    }
}

fn take_u32(slice: &mut &[u8]) -> Result<u32, String> {
    if slice.len() < 4 {
        return Err("truncated u32".to_owned());
    }
    let val = u32::from_be_bytes([slice[0], slice[1], slice[2], slice[3]]);
    *slice = &slice[4..];
    Ok(val)
}

fn take_str(slice: &mut &[u8]) -> Result<String, String> {
    let len = take_u32(slice)? as usize;
    if slice.len() < len {
        return Err("truncated string".to_owned());
    }
    let out = String::from_utf8(slice[..len].to_vec())
        .map_err(|_| "invalid utf-8 in su request".to_owned())?;
    *slice = &slice[len..];
    Ok(out)
}

fn take_str_list(slice: &mut &[u8]) -> Result<Vec<String>, String> {
    let count = take_u32(slice)? as usize;
    if count > 4096 {
        return Err("excessive list length".to_owned());
    }
    let mut out = Vec::with_capacity(count);
    for _ in 0..count {
        out.push(take_str(slice)?);
    }
    Ok(out)
}

fn encode_request(req: &SuRequest) -> Vec<u8> {
    let mut body = Vec::new();
    body.extend_from_slice(&req.target_uid.to_be_bytes());
    body.extend_from_slice(&req.target_gid.to_be_bytes());
    body.push(u8::from(req.preserve_env));
    body.push(u8::from(req.login));
    push_str(&mut body, &req.cwd);
    push_str(&mut body, &req.shell);
    push_str_list(&mut body, &req.argv);
    push_str_list(&mut body, &req.env);
    body
}

fn decode_request(mut bytes: &[u8]) -> Result<SuRequest, String> {
    let target_uid = take_u32(&mut bytes)?;
    let target_gid = take_u32(&mut bytes)?;
    if bytes.len() < 2 {
        return Err("truncated flags".to_owned());
    }
    let preserve_env = bytes[0] != 0;
    let login = bytes[1] != 0;
    bytes = &bytes[2..];
    let cwd = take_str(&mut bytes)?;
    let shell = take_str(&mut bytes)?;
    let argv = take_str_list(&mut bytes)?;
    let env = take_str_list(&mut bytes)?;
    Ok(SuRequest {
        target_uid,
        target_gid,
        preserve_env,
        login,
        cwd,
        shell,
        argv,
        env,
    })
}

fn parse_allowlist(raw: &str) -> HashSet<u32> {
    raw.split_whitespace()
        .filter_map(|tok| tok.parse::<u32>().ok())
        .collect()
}

fn read_allowlist() -> HashSet<u32> {
    match fs::read_to_string(ALLOWLIST_PATH) {
        Ok(raw) => parse_allowlist(&raw),
        Err(_) => HashSet::new(),
    }
}

fn send_with_stdio_fds(sock: &UnixStream, payload: &[u8], fds: [RawFd; 3]) -> Result<(), String> {
    let len_hdr = u32::try_from(payload.len())
        .map_err(|_| "payload too large".to_owned())?
        .to_be_bytes();

    // Send 4-byte length header together with SCM_RIGHTS stdio file descriptors.
    let mut iov = libc::iovec {
        iov_base: len_hdr.as_ptr() as *mut libc::c_void,
        iov_len: len_hdr.len(),
    };
    let cmsg_space = unsafe { libc::CMSG_SPACE(std::mem::size_of::<[RawFd; 3]>() as u32) } as usize;
    let mut cbuf = vec![0u8; cmsg_space];

    let mut msg: libc::msghdr = unsafe { std::mem::zeroed() };
    msg.msg_iov = &mut iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cbuf.as_mut_ptr() as *mut libc::c_void;
    msg.msg_controllen = cmsg_space as _;

    unsafe {
        let cmsg = libc::CMSG_FIRSTHDR(&msg);
        (*cmsg).cmsg_level = libc::SOL_SOCKET;
        (*cmsg).cmsg_type = libc::SCM_RIGHTS;
        (*cmsg).cmsg_len = libc::CMSG_LEN(std::mem::size_of::<[RawFd; 3]>() as u32) as _;
        std::ptr::copy_nonoverlapping(
            fds.as_ptr() as *const u8,
            libc::CMSG_DATA(cmsg),
            std::mem::size_of::<[RawFd; 3]>(),
        );
    }

    let sent = unsafe { libc::sendmsg(sock.as_raw_fd(), &msg, 0) };
    if sent != 4 {
        return Err(format!(
            "sendmsg failed: {}",
            std::io::Error::last_os_error()
        ));
    }

    let mut s = sock;
    s.write_all(payload)
        .map_err(|e| format!("write payload failed: {e}"))
}

fn recv_with_stdio_fds(sock: &mut UnixStream) -> Result<(Vec<u8>, [OwnedFd; 3]), String> {
    let mut len_hdr = [0u8; 4];
    let mut iov = libc::iovec {
        iov_base: len_hdr.as_mut_ptr() as *mut libc::c_void,
        iov_len: len_hdr.len(),
    };
    let cmsg_space = unsafe { libc::CMSG_SPACE(std::mem::size_of::<[RawFd; 3]>() as u32) } as usize;
    let mut cbuf = vec![0u8; cmsg_space];

    let mut msg: libc::msghdr = unsafe { std::mem::zeroed() };
    msg.msg_iov = &mut iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cbuf.as_mut_ptr() as *mut libc::c_void;
    msg.msg_controllen = cmsg_space as _;

    let n = unsafe { libc::recvmsg(sock.as_raw_fd(), &mut msg, libc::MSG_CMSG_CLOEXEC) };
    if n <= 0 {
        return Err("connection closed before request header".to_owned());
    }
    if n != 4 {
        return Err("short header in su request".to_owned());
    }

    let mut received_fds: Option<[RawFd; 3]> = None;
    unsafe {
        let mut cmsg = libc::CMSG_FIRSTHDR(&msg);
        while !cmsg.is_null() {
            if (*cmsg).cmsg_level == libc::SOL_SOCKET && (*cmsg).cmsg_type == libc::SCM_RIGHTS {
                let data_len = (*cmsg).cmsg_len as usize
                    - libc::CMSG_LEN(0) as usize;
                if data_len >= std::mem::size_of::<[RawFd; 3]>() {
                    let mut fds = [-1 as RawFd; 3];
                    std::ptr::copy_nonoverlapping(
                        libc::CMSG_DATA(cmsg),
                        fds.as_mut_ptr() as *mut u8,
                        std::mem::size_of::<[RawFd; 3]>(),
                    );
                    received_fds = Some(fds);
                    break;
                }
            }
            cmsg = libc::CMSG_NXTHDR(&msg, cmsg);
        }
    }

    let raw_fds = received_fds.ok_or_else(|| "missing stdio fds in SCM_RIGHTS".to_owned())?;
    let owned_fds = unsafe {
        [
            OwnedFd::from_raw_fd(raw_fds[0]),
            OwnedFd::from_raw_fd(raw_fds[1]),
            OwnedFd::from_raw_fd(raw_fds[2]),
        ]
    };

    let payload_len = u32::from_be_bytes(len_hdr) as usize;
    if payload_len > MAX_PAYLOAD_BYTES {
        return Err(format!("su payload too large: {payload_len}"));
    }
    let mut payload = vec![0u8; payload_len];
    sock.read_exact(&mut payload)
        .map_err(|e| format!("read payload failed: {e}"))?;

    Ok((payload, owned_fds))
}

fn ensure_valid_stdio_fds() -> ([RawFd; 3], Vec<OwnedFd>) {
    let mut extra = Vec::new();
    let mut result = [0, 1, 2];
    for target in 0..3 {
        let flags = unsafe { libc::fcntl(target, libc::F_GETFD) };
        if flags < 0 {
            let devnull = CString::new("/dev/null").expect("static");
            let fd = unsafe { libc::open(devnull.as_ptr(), libc::O_RDWR) };
            if fd >= 0 {
                result[target as usize] = fd;
                unsafe { extra.push(OwnedFd::from_raw_fd(fd)) };
            }
        }
    }
    (result, extra)
}

fn peer_uid(sock: &UnixStream) -> Result<u32, String> {
    let mut cred: libc::ucred = unsafe { std::mem::zeroed() };
    let mut len = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    let rc = unsafe {
        libc::getsockopt(
            sock.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            &mut cred as *mut _ as *mut libc::c_void,
            &mut len,
        )
    };
    if rc != 0 {
        return Err(format!(
            "SO_PEERCRED failed: {}",
            std::io::Error::last_os_error()
        ));
    }
    Ok(cred.uid)
}

fn build_child_env(req: &SuRequest) -> Vec<CString> {
    let mut pairs: Vec<String> = Vec::new();
    let default_path =
        "/product/bin:/apex/com.android.runtime/bin:/apex/com.android.art/bin:/system_ext/bin:/system/bin:/system/xbin:/odm/bin:/vendor/bin:/vendor/xbin:/dev/.droidloom-su/xbin";

    if req.preserve_env {
        let mut has_path = false;
        for entry in &req.env {
            if let Some(val) = entry.strip_prefix("PATH=") {
                has_path = true;
                pairs.push(format!("PATH={val}:/dev/.droidloom-su/xbin"));
            } else {
                pairs.push(entry.clone());
            }
        }
        if !has_path {
            pairs.push(format!("PATH={default_path}"));
        }
    } else {
        for entry in &req.env {
            if let Some((k, _)) = entry.split_once('=')
                && matches!(
                    k,
                    "ANDROID_ROOT"
                        | "ANDROID_DATA"
                        | "ANDROID_STORAGE"
                        | "ANDROID_ART_ROOT"
                        | "ANDROID_I18N_ROOT"
                        | "ANDROID_TZDATA_ROOT"
                        | "BOOTCLASSPATH"
                        | "DEX2OATBOOTCLASSPATH"
                        | "SYSTEMSERVERCLASSPATH"
                        | "CLASSPATH"
                        | "TMPDIR"
                        | "TERM"
                )
            {
                pairs.push(entry.clone());
            }
        }
        pairs.push(format!("PATH={default_path}"));
        pairs.push("USER=root".to_owned());
        pairs.push("LOGNAME=root".to_owned());
        pairs.push("HOME=/data/local/tmp".to_owned());
    }

    pairs
        .into_iter()
        .filter_map(|s| CString::new(s).ok())
        .collect()
}

fn set_fd_cloexec(fd: RawFd, enable: bool) {
    let flags = unsafe { libc::fcntl(fd, libc::F_GETFD) };
    if flags >= 0 {
        let next = if enable {
            flags | libc::FD_CLOEXEC
        } else {
            flags & !libc::FD_CLOEXEC
        };
        unsafe { libc::fcntl(fd, libc::F_SETFD, next) };
    }
}

fn close_fds_above_stderr() {
    let Ok(entries) = fs::read_dir("/proc/self/fd") else {
        for fd in 3..1024 {
            unsafe { libc::close(fd) };
        }
        return;
    };
    let to_close: Vec<RawFd> = entries
        .flatten()
        .filter_map(|e| e.file_name().to_str()?.parse::<RawFd>().ok())
        .filter(|&fd| fd >= 3)
        .collect();
    for fd in to_close {
        unsafe { libc::close(fd) };
    }
}

fn handle_client(mut stream: UnixStream, active: Arc<Mutex<Vec<ActiveSession>>>) {
    let caller_uid = match peer_uid(&stream) {
        Ok(uid) => uid,
        Err(err) => {
            eprintln!("droidloom-sud: peer check failed: {err}");
            return;
        }
    };

    let allow = read_allowlist();
    if caller_uid != 0 && !allow.contains(&caller_uid) {
        eprintln!("droidloom-sud: denied unauthorized uid {caller_uid}");
        let _ = stream.write_all(&126_i32.to_be_bytes());
        return;
    }

    let (payload, fds) = match recv_with_stdio_fds(&mut stream) {
        Ok(res) => res,
        Err(err) => {
            eprintln!("droidloom-sud: request error from uid {caller_uid}: {err}");
            return;
        }
    };
    let req = match decode_request(&payload) {
        Ok(r) => r,
        Err(err) => {
            eprintln!("droidloom-sud: bad payload from uid {caller_uid}: {err}");
            let _ = stream.write_all(&1_i32.to_be_bytes());
            return;
        }
    };

    // Prepare CStrings in parent before fork() so child only calls async-signal-safe syscalls.
    let exec_path = if !req.argv.is_empty() && req.argv[0].contains('/') {
        req.argv[0].clone()
    } else if req.shell.is_empty() {
        DEFAULT_SHELL.to_owned()
    } else {
        req.shell.clone()
    };
    let exec_cstr = CString::new(exec_path.clone())
        .unwrap_or_else(|_| CString::new(DEFAULT_SHELL).expect("static"));
    let mut argv_c: Vec<CString> = req
        .argv
        .iter()
        .filter_map(|s| CString::new(s.as_str()).ok())
        .collect();
    if argv_c.is_empty() {
        argv_c.push(CString::new("sh").expect("static"));
    }
    let argv_ptrs: Vec<*const libc::c_char> = argv_c
        .iter()
        .map(|s| s.as_ptr())
        .chain(std::iter::once(std::ptr::null()))
        .collect();

    let env_c = build_child_env(&req);
    let env_ptrs: Vec<*const libc::c_char> = env_c
        .iter()
        .map(|s| s.as_ptr())
        .chain(std::iter::once(std::ptr::null()))
        .collect();

    let cwd_c = CString::new(req.cwd.as_str()).ok();
    let fallback_cwd = CString::new("/").expect("static");

    // Pre-build fallback `sh -c "<joined>"` argv before fork() so child stays allocation-free.
    let fb_sh_c = CString::new(DEFAULT_SHELL).expect("static");
    let fb_sh0 = CString::new("sh").expect("static");
    let fb_cflag = CString::new("-c").expect("static");
    let fb_joined = (!req.argv.is_empty() && !req.argv[0].contains('/'))
        .then(|| CString::new(req.argv.join(" ")).ok())
        .flatten();
    let fb_ptrs: Option<[*const libc::c_char; 4]> = fb_joined.as_ref().map(|joined| {
        [
            fb_sh0.as_ptr(),
            fb_cflag.as_ptr(),
            joined.as_ptr(),
            std::ptr::null(),
        ]
    });

    let fd0 = fds[0].as_raw_fd();
    let fd1 = fds[1].as_raw_fd();
    let fd2 = fds[2].as_raw_fd();

    let pid = unsafe { libc::fork() };
    if pid < 0 {
        eprintln!(
            "droidloom-sud: fork failed: {}",
            std::io::Error::last_os_error()
        );
        let _ = stream.write_all(&1_i32.to_be_bytes());
        return;
    }

    if pid == 0 {
        unsafe {
            libc::setpgid(0, 0);
            libc::signal(libc::SIGPIPE, libc::SIG_DFL);
            libc::dup2(fd0, 0);
            libc::dup2(fd1, 1);
            libc::dup2(fd2, 2);
            set_fd_cloexec(0, false);
            set_fd_cloexec(1, false);
            set_fd_cloexec(2, false);
        }
        close_fds_above_stderr();
        unsafe {
            if let Some(ref cwd) = cwd_c {
                if libc::chdir(cwd.as_ptr()) != 0 {
                    libc::chdir(fallback_cwd.as_ptr());
                }
            } else {
                libc::chdir(fallback_cwd.as_ptr());
            }
            if libc::setresgid(req.target_gid, req.target_gid, req.target_gid) != 0 {
                libc::_exit(126);
            }
            if libc::setresuid(req.target_uid, req.target_uid, req.target_uid) != 0 {
                libc::_exit(126);
            }
            libc::execve(exec_cstr.as_ptr(), argv_ptrs.as_ptr(), env_ptrs.as_ptr());
            if let Some(ref ptrs) = fb_ptrs {
                libc::execve(fb_sh_c.as_ptr(), ptrs.as_ptr(), env_ptrs.as_ptr());
            }
            libc::_exit(127);
        }
    }

    drop(fds);
    {
        let mut list = active.lock().unwrap();
        list.push(ActiveSession {
            caller_uid,
            pgid: pid,
        });
    }

    let mut exit_code = 1_i32;
    let mut client_closed_sent_hup = false;
    loop {
        let mut status: libc::c_int = 0;
        let rc = unsafe { libc::waitpid(pid, &mut status, libc::WNOHANG) };
        if rc == pid {
            if libc::WIFEXITED(status) {
                exit_code = libc::WEXITSTATUS(status);
            } else if libc::WIFSIGNALED(status) {
                exit_code = 128 + libc::WTERMSIG(status);
            }
            break;
        } else if rc < 0 {
            break;
        }

        if !client_closed_sent_hup {
            let mut pfd = libc::pollfd {
                fd: stream.as_raw_fd(),
                events: libc::POLLHUP | libc::POLLERR,
                revents: 0,
            };
            let pr = unsafe { libc::poll(&mut pfd, 1, 50) };
            if pr > 0 && (pfd.revents & (libc::POLLHUP | libc::POLLERR)) != 0 {
                client_closed_sent_hup = true;
                unsafe { libc::kill(-pid, libc::SIGHUP) };
            }
        } else {
            thread::sleep(Duration::from_millis(50));
        }
    }

    {
        let mut list = active.lock().unwrap();
        list.retain(|s| s.pgid != pid);
    }
    let _ = stream.write_all(&exit_code.to_be_bytes());
}

fn kill_disallowed_sessions(active: &Arc<Mutex<Vec<ActiveSession>>>, kill_all: bool) {
    let allow = if kill_all {
        HashSet::new()
    } else {
        read_allowlist()
    };
    let pgids: Vec<libc::pid_t> = {
        let list = active.lock().unwrap();
        list.iter()
            .filter(|s| kill_all || (s.caller_uid != 0 && !allow.contains(&s.caller_uid)))
            .map(|s| s.pgid)
            .collect()
    };
    for pgid in pgids {
        unsafe { libc::kill(-pgid, libc::SIGKILL) };
    }
}

fn prepare_staging_tree() -> Result<(), String> {
    fs::create_dir_all(STAGING_ROOT).map_err(|e| format!("mkdir {STAGING_ROOT}: {e}"))?;
    fs::set_permissions(STAGING_ROOT, fs::Permissions::from_mode(0o700))
        .map_err(|e| format!("chmod {STAGING_ROOT}: {e}"))?;

    fs::create_dir_all(STAGING_XBIN).map_err(|e| format!("mkdir {STAGING_XBIN}: {e}"))?;
    fs::set_permissions(STAGING_XBIN, fs::Permissions::from_mode(0o755))
        .map_err(|e| format!("chmod {STAGING_XBIN}: {e}"))?;

    let readme_path = Path::new(STAGING_XBIN).join("README");
    fs::write(&readme_path, b"Droidloom leaves su out of Android.\n")
        .map_err(|e| format!("write README: {e}"))?;
    fs::set_permissions(&readme_path, fs::Permissions::from_mode(0o644))
        .map_err(|e| format!("chmod README: {e}"))?;

    let exe = fs::read_link("/proc/self/exe").map_err(|e| format!("readlink exe: {e}"))?;
    let su_tmp = Path::new(STAGING_XBIN).join(".su.tmp");
    let su_dst = Path::new(STAGING_XBIN).join("su");
    fs::copy(&exe, &su_tmp).map_err(|e| format!("copy self to {}: {e}", su_tmp.display()))?;
    fs::set_permissions(&su_tmp, fs::Permissions::from_mode(0o755))
        .map_err(|e| format!("chmod {}: {e}", su_tmp.display()))?;
    fs::rename(&su_tmp, &su_dst).map_err(|e| format!("rename to {}: {e}", su_dst.display()))?;

    Ok(())
}

fn run_daemon() -> i32 {
    unsafe {
        if libc::geteuid() != 0 {
            eprintln!("droidloom-sud: must run as root");
            return 1;
        }
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
        libc::signal(libc::SIGTERM, handle_term as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, handle_term as *const () as libc::sighandler_t);
        libc::signal(libc::SIGUSR1, handle_usr1 as *const () as libc::sighandler_t);
    }

    if let Err(err) = prepare_staging_tree() {
        eprintln!("droidloom-sud: staging init failed: {err}");
        return 1;
    }

    let _ = fs::remove_file(DAEMON_SOCK_PATH);
    let listener = match UnixListener::bind(DAEMON_SOCK_PATH) {
        Ok(l) => l,
        Err(err) => {
            eprintln!("droidloom-sud: bind {DAEMON_SOCK_PATH} failed: {err}");
            return 1;
        }
    };
    if let Err(err) = fs::set_permissions(DAEMON_SOCK_PATH, fs::Permissions::from_mode(0o666)) {
        eprintln!("droidloom-sud: chmod {DAEMON_SOCK_PATH} failed: {err}");
        return 1;
    }
    set_fd_cloexec(listener.as_raw_fd(), true);
    if let Err(err) = listener.set_nonblocking(true) {
        eprintln!("droidloom-sud: set_nonblocking failed: {err}");
        return 1;
    }

    let active: Arc<Mutex<Vec<ActiveSession>>> = Arc::new(Mutex::new(Vec::new()));
    let watcher_active = Arc::clone(&active);
    thread::spawn(move || {
        while !SHUTDOWN_FLAG.load(Ordering::SeqCst) {
            if RECONCILE_FLAG.swap(false, Ordering::SeqCst) {
                kill_disallowed_sessions(&watcher_active, false);
            }
            thread::sleep(Duration::from_millis(50));
        }
    });

    while !SHUTDOWN_FLAG.load(Ordering::SeqCst) {
        match listener.accept() {
            Ok((stream, _)) => {
                let _ = stream.set_nonblocking(false);
                set_fd_cloexec(stream.as_raw_fd(), true);
                let active_ref = Arc::clone(&active);
                thread::spawn(move || handle_client(stream, active_ref));
            }
            Err(err) if err.kind() == std::io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(30));
            }
            Err(err) => {
                eprintln!("droidloom-sud: accept error: {err}");
                thread::sleep(Duration::from_millis(50));
            }
        }
    }

    kill_disallowed_sessions(&active, true);
    let _ = fs::remove_file(DAEMON_SOCK_PATH);
    0
}

fn print_help() {
    println!(
        "Usage: su [OPTION]... [USER [ARG]...]\n\
         Container-scoped Droidloom stealth su bridge.\n\n\
         Options:\n\
         \x20 -c, --command=COMMAND     pass COMMAND to the invoked shell\n\
         \x20 -l, --login, -            start the shell as a login shell\n\
         \x20 -p, --preserve-environment preserve entire environment\n\
         \x20 -s, --shell=SHELL         run SHELL instead of {DEFAULT_SHELL}\n\
         \x20 -mm, --mount-master       connect to global container mount namespace\n\
         \x20 -v, --version             display version string and exit\n\
         \x20 -V                        display version code and exit"
    );
}

fn run_client(args: &[String]) -> i32 {
    let opts = match parse_su_args(args) {
        Ok(o) => o,
        Err(err) => {
            eprintln!("su: {err}");
            return 1;
        }
    };
    if opts.show_version_str {
        println!("{VERSION_STR}");
        return 0;
    }
    if opts.show_version_code {
        println!("{VERSION_CODE}");
        return 0;
    }
    if opts.show_help {
        print_help();
        return 0;
    }

    let sock_path = if Path::new(CLIENT_SOCK_PATH).exists() {
        CLIENT_SOCK_PATH
    } else if unsafe { libc::geteuid() } == 0 && Path::new(DAEMON_SOCK_PATH).exists() {
        DAEMON_SOCK_PATH
    } else {
        eprintln!("su: permission denied");
        return 126;
    };

    let mut stream = match UnixStream::connect(sock_path) {
        Ok(s) => s,
        Err(_) => {
            eprintln!("su: permission denied");
            return 126;
        }
    };

    let cwd = env::current_dir()
        .map(|p| String::from_utf8_lossy(p.as_os_str().as_bytes()).into_owned())
        .unwrap_or_else(|_| "/".to_owned());
    let env_list: Vec<String> = env::vars_os()
        .map(|(k, v)| {
            format!(
                "{}={}",
                k.to_string_lossy(),
                v.to_string_lossy()
            )
        })
        .collect();

    let req = SuRequest {
        target_uid: opts.target_uid,
        target_gid: opts.target_gid,
        preserve_env: opts.preserve_env,
        login: opts.login,
        cwd,
        shell: opts.shell.clone(),
        argv: build_exec_argv(&opts),
        env: env_list,
    };
    let payload = encode_request(&req);
    let (stdio_fds, _owned_extra) = ensure_valid_stdio_fds();
    if let Err(err) = send_with_stdio_fds(&stream, &payload, stdio_fds) {
        eprintln!("su: {err}");
        return 1;
    }

    let mut code_buf = [0u8; 4];
    match stream.read_exact(&mut code_buf) {
        Ok(()) => i32::from_be_bytes(code_buf),
        Err(_) => 1,
    }
}

fn main() {
    let all_args: Vec<String> = env::args().collect();
    let argv0 = all_args.first().map(String::as_str).unwrap_or("su");
    let prog_name = Path::new(argv0)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("su");
    let rest = if all_args.len() > 1 {
        &all_args[1..]
    } else {
        &[]
    };

    let code = if prog_name == "droidloom-sud" || rest.first().is_some_and(|a| a == "--daemon") {
        run_daemon()
    } else {
        run_client(rest)
    };
    std::process::exit(code);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(items: &[&str]) -> Vec<String> {
        items.iter().map(|v| (*v).to_owned()).collect()
    }

    #[test]
    fn parses_standard_su_flags_and_commands() {
        let o1 = parse_su_args(&s(&["-v"])).unwrap();
        assert!(o1.show_version_str);

        let o2 = parse_su_args(&s(&["-V"])).unwrap();
        assert!(o2.show_version_code);

        let o3 = parse_su_args(&s(&["-mm", "-c", "id -u"])).unwrap();
        assert_eq!(o3.target_uid, 0);
        assert_eq!(o3.command.as_deref(), Some("id -u"));
        assert_eq!(build_exec_argv(&o3), s(&["sh", "-c", "id -u"]));

        let o4 = parse_su_args(&s(&["-p", "-s", "/system/bin/sh", "2000", "whoami"])).unwrap();
        assert!(o4.preserve_env);
        assert_eq!(o4.shell, "/system/bin/sh");
        assert_eq!(o4.target_uid, 2000);
        assert_eq!(build_exec_argv(&o4), s(&["whoami"]));

        let o5 = parse_su_args(&s(&["0", "sh", "-c", "id"])).unwrap();
        assert_eq!(o5.target_uid, 0);
        assert_eq!(build_exec_argv(&o5), s(&["sh", "-c", "id"]));
    }

    #[test]
    fn parses_allowlist_uids() {
        let set = parse_allowlist("10116\n  10234 \r\n#bad\n10300\n");
        assert!(set.contains(&10116));
        assert!(set.contains(&10234));
        assert!(set.contains(&10300));
        assert!(!set.contains(&10000));
    }

    #[test]
    fn encodes_and_decodes_request() {
        let req = SuRequest {
            target_uid: 0,
            target_gid: 0,
            preserve_env: true,
            login: false,
            cwd: "/data/local/tmp".to_owned(),
            shell: DEFAULT_SHELL.to_owned(),
            argv: s(&["sh", "-c", "id"]),
            env: s(&["TERM=xterm-256color"]),
        };
        let encoded = encode_request(&req);
        let decoded = decode_request(&encoded).unwrap();
        assert_eq!(decoded, req);
    }
}
