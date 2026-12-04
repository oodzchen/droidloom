//! The host's screen lock for Android's credential prompts. Root's supervisor
//! connects once per prompt and asks with [`Message::CredentialAsk`]; the
//! broker tries Denial's sheet (`protocol/denial-user-verify-v1.xml`) first,
//! reports [`Message::CredentialUnavailable`] on other compositors so the
//! supervisor can use Polkit, and serves a desktop password dialog fallback
//! (`kdialog` / `zenity` / `ksshaskpass`) if asked again.

use std::collections::VecDeque;
use std::env;
use std::fs;
use std::io::{self, Read};
use std::os::fd::{AsFd, AsRawFd};
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use droidloom_denial_ipc::{IpcError, SeqPacket};
use droidloom_device_protocol::{MAX_RECORD, MAX_SECRET, Message};
use wayland_client::globals::{GlobalListContents, registry_queue_init};
use wayland_client::protocol::wl_registry::WlRegistry;
use wayland_client::{Connection, Dispatch, EventQueue, QueueHandle, WEnum};

mod protocol {
    #![allow(
        dead_code,
        non_camel_case_types,
        non_upper_case_globals,
        non_snake_case,
        unused_imports,
        unused_unsafe,
        unused_variables,
        clippy::all,
        missing_docs
    )]
    use wayland_client;
    use wayland_client::protocol::*;
    pub mod __interfaces {
        use wayland_client::backend as wayland_backend;
        use wayland_client::protocol::__interfaces::*;
        wayland_scanner::generate_interfaces!("protocol/denial-user-verify-v1.xml");
    }
    use self::__interfaces::*;
    wayland_scanner::generate_client_code!("protocol/denial-user-verify-v1.xml");
}

use protocol::denial_user_verification_v1::{self as verification, DenialUserVerificationV1};
use protocol::denial_user_verifier_v1::{Credential, DenialUserVerifierV1};

#[derive(Default)]
struct State {
    /// Credentials typed and not yet handed on: the PIN or not, and its bytes.
    typed: VecDeque<(bool, Vec<u8>)>,
    /// The user turned from the fingerprint, not yet told.
    opened: bool,
    cancelled: bool,
}

impl Dispatch<WlRegistry, GlobalListContents> for State {
    fn event(
        _: &mut Self,
        _: &WlRegistry,
        _: wayland_client::protocol::wl_registry::Event,
        _: &GlobalListContents,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
    }
}

wayland_client::delegate_noop!(State: ignore DenialUserVerifierV1);

impl Dispatch<DenialUserVerificationV1, ()> for State {
    fn event(
        state: &mut Self,
        _: &DenialUserVerificationV1,
        event: verification::Event,
        _: &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        match event {
            verification::Event::Credential { kind, secret } => {
                let pin = matches!(kind, WEnum::Value(Credential::Pin));
                state.typed.push_back((pin, secret.into_bytes()));
            }
            verification::Event::Opened => state.opened = true,
            verification::Event::Cancelled => state.cancelled = true,
        }
    }
}

fn send(socket: &SeqPacket, message: &Message) -> bool {
    let mut encoded = message.encode();
    let ok = socket.send_record(&encoded, &[]).is_ok();
    wipe(&mut encoded);
    ok
}

fn wipe(bytes: &mut [u8]) {
    for byte in bytes.iter_mut() {
        // SAFETY: a valid, aligned byte of a live buffer.
        unsafe { std::ptr::write_volatile(byte, 0) };
    }
}

fn read_ask(socket: &SeqPacket, bytes: &mut [u8]) -> io::Result<Option<Message>> {
    loop {
        match socket.receive_record_into(bytes) {
            Ok(record) => return Message::decode(record.bytes).map(Some).map_err(io::Error::other),
            Err(IpcError::PeerClosed) => return Ok(None),
            Err(IpcError::Io(error)) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) => return Err(io::Error::other(error)),
        }
    }
}

/// Serves one prompt of root's supervisor.
pub fn serve(socket: &SeqPacket) -> io::Result<()> {
    let mut bytes = vec![0; MAX_RECORD];
    let Some(ask) = read_ask(socket, &mut bytes)? else {
        return Ok(());
    };
    let Message::CredentialAsk {
        app,
        title,
        description,
        pin,
        fingerprint,
    } = ask
    else {
        return Err(io::Error::other("record for another endpoint"));
    };

    if let Some((connection, mut queue, verifier)) = connect_denial() {
        return serve_denial(
            socket,
            &mut bytes,
            &connection,
            &mut queue,
            &verifier,
            app,
            title,
            description,
            pin,
            fingerprint,
        );
    }

    if !send(socket, &Message::CredentialUnavailable) {
        return Ok(());
    }
    let Some(next) = read_ask(socket, &mut bytes)? else {
        return Ok(());
    };
    match next {
        Message::CredentialClose { .. } => Ok(()),
        Message::CredentialAsk {
            app,
            title,
            description,
            ..
        } => serve_desktop_dialog(socket, &app, &title, &description),
        _ => Err(io::Error::other("record for another endpoint")),
    }
}

fn connect_denial() -> Option<(Connection, EventQueue<State>, DenialUserVerifierV1)> {
    let connection = Connection::connect_to_env().ok()?;
    let (globals, queue) = registry_queue_init::<State>(&connection).ok()?;
    let handle = queue.handle();
    let verifier = globals
        .bind::<DenialUserVerifierV1, _, _>(&handle, 1..=1, ())
        .ok()?;
    Some((connection, queue, verifier))
}

#[allow(clippy::too_many_arguments)]
fn serve_denial(
    socket: &SeqPacket,
    bytes: &mut [u8],
    connection: &Connection,
    queue: &mut EventQueue<State>,
    verifier: &DenialUserVerifierV1,
    app: String,
    title: String,
    description: String,
    pin: bool,
    fingerprint: bool,
) -> io::Result<()> {
    let handle = queue.handle();
    let mut credentials = Credential::Password as u32;
    if pin {
        credentials |= Credential::Pin as u32;
    }
    if fingerprint {
        credentials |= Credential::Fingerprint as u32;
    }
    let sheet = verifier.verify(app, title, description, credentials, &handle, ());
    verifier.destroy();
    let mut state = State::default();
    let result = run_denial(connection, queue, &mut state, &sheet, socket, bytes);
    for (_, secret) in &mut state.typed {
        wipe(secret);
    }
    wipe(bytes);
    if !state.cancelled {
        sheet.destroy();
    }
    let _ = connection.flush();
    result
}

fn run_denial(
    connection: &Connection,
    queue: &mut EventQueue<State>,
    state: &mut State,
    sheet: &DenialUserVerificationV1,
    socket: &SeqPacket,
    bytes: &mut [u8],
) -> io::Result<()> {
    let wayland = connection.as_fd().as_raw_fd();
    loop {
        queue.dispatch_pending(state).map_err(io::Error::other)?;
        while let Some((pin, mut secret)) = state.typed.pop_front() {
            let sent = send(
                socket,
                &Message::CredentialSecret {
                    pin,
                    secret: std::mem::take(&mut secret),
                },
            );
            wipe(&mut secret);
            if !sent {
                return Ok(());
            }
        }
        if std::mem::take(&mut state.opened) && !send(socket, &Message::CredentialOpened) {
            return Ok(());
        }
        if state.cancelled {
            send(socket, &Message::CredentialCancelled);
            return Ok(());
        }
        queue.flush().map_err(io::Error::other)?;
        let Some(guard) = queue.prepare_read() else {
            continue;
        };
        let mut descriptors = [
            libc::pollfd {
                fd: wayland,
                events: libc::POLLIN,
                revents: 0,
            },
            libc::pollfd {
                fd: socket.as_fd().as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            },
        ];
        // SAFETY: two valid pollfd entries that outlive the call.
        if unsafe { libc::poll(descriptors.as_mut_ptr(), 2, -1) } < 0 {
            let error = io::Error::last_os_error();
            if error.kind() == io::ErrorKind::Interrupted {
                continue;
            }
            return Err(error);
        }
        if descriptors[0].revents != 0 {
            match guard.read() {
                Ok(_) => {}
                Err(wayland_client::backend::WaylandError::Io(error))
                    if error.kind() == io::ErrorKind::WouldBlock => {}
                Err(error) => return Err(io::Error::other(error)),
            }
        } else {
            drop(guard);
        }
        if descriptors[1].revents == 0 {
            continue;
        }
        let record = match socket.receive_record_into(bytes) {
            Ok(record) => record,
            Err(IpcError::PeerClosed) => return Ok(()),
            Err(IpcError::Io(error)) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(io::Error::other(error)),
        };
        match Message::decode(record.bytes).map_err(io::Error::other)? {
            Message::CredentialWrong { retry_ms } => sheet.rejected(retry_ms),
            Message::CredentialClose { accepted } => {
                if accepted {
                    sheet.accepted();
                }
                return Ok(());
            }
            _ => return Err(io::Error::other("record for another endpoint")),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
enum DialogBackend {
    KDialog(PathBuf),
    Zenity(PathBuf),
    Askpass(PathBuf),
}

fn dialog_candidates(desktop: Option<&str>) -> [&'static str; 3] {
    let is_kde = desktop.is_some_and(|value| value.to_ascii_lowercase().contains("kde"));
    if is_kde {
        ["kdialog", "zenity", "ksshaskpass"]
    } else {
        ["zenity", "kdialog", "ksshaskpass"]
    }
}

fn find_executable(name: &str, path_var: Option<&std::ffi::OsStr>) -> Option<PathBuf> {
    let path_var = path_var?;
    for dir in env::split_paths(path_var) {
        let candidate = dir.join(name);
        let Ok(meta) = fs::metadata(&candidate) else {
            continue;
        };
        if meta.is_file() && meta.permissions().mode() & 0o111 != 0 {
            return Some(candidate);
        }
    }
    None
}

fn discover_dialog_backend() -> Option<DialogBackend> {
    let desktop = env::var("XDG_CURRENT_DESKTOP").ok();
    let path_var = env::var_os("PATH");
    for candidate in dialog_candidates(desktop.as_deref()) {
        if let Some(path) = find_executable(candidate, path_var.as_deref()) {
            return Some(match candidate {
                "kdialog" => DialogBackend::KDialog(path),
                "zenity" => DialogBackend::Zenity(path),
                _ => DialogBackend::Askpass(path),
            });
        }
    }
    None
}

fn sanitize_dialog_text(text: &str) -> String {
    text.chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

fn escape_pango(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            _ => out.push(ch),
        }
    }
    out
}

fn build_dialog_title(app: &str, title: &str) -> String {
    let app = sanitize_dialog_text(app);
    let title = sanitize_dialog_text(title);
    match (app.is_empty(), title.is_empty()) {
        (false, false) if app != title => format!("{app} — {title}"),
        (false, _) => app,
        (true, false) => title,
        (true, true) => "Authentication Required".to_owned(),
    }
}

fn build_dialog_prompt(
    app: &str,
    title: &str,
    description: &str,
    retry_notice: Option<&str>,
) -> String {
    let mut lines: Vec<String> = Vec::new();
    if let Some(notice) = retry_notice {
        let notice = sanitize_dialog_text(notice);
        if !notice.is_empty() {
            lines.push(notice);
        }
    }
    let app = sanitize_dialog_text(app);
    let title = sanitize_dialog_text(title);
    let description = sanitize_dialog_text(description);
    if !app.is_empty() {
        lines.push(format!("{app} requests host authentication."));
    }
    if !title.is_empty() && title != app {
        lines.push(title);
    }
    if !description.is_empty() && description != app {
        lines.push(description);
    }
    if lines.is_empty() {
        lines.push("Enter your host password to continue:".to_owned());
    } else {
        lines.push("Enter your host password:".to_owned());
    }
    let joined = lines.join("\n");
    if joined.starts_with('-') {
        format!("Authentication required\n{joined}")
    } else {
        joined
    }
}

fn build_dialog_command(
    backend: &DialogBackend,
    dialog_title: &str,
    prompt_text: &str,
) -> Command {
    match backend {
        DialogBackend::KDialog(path) => {
            let mut command = Command::new(path);
            command.args(["--title", dialog_title, "--password", prompt_text]);
            command
        }
        DialogBackend::Zenity(path) => {
            let mut command = Command::new(path);
            let escaped = escape_pango(prompt_text);
            command.args([
                "--entry",
                "--hide-text",
                "--title",
                dialog_title,
                "--text",
                &escaped,
            ]);
            command
        }
        DialogBackend::Askpass(path) => {
            let mut command = Command::new(path);
            command.arg(prompt_text);
            command
        }
    }
}

fn serve_desktop_dialog(
    socket: &SeqPacket,
    app: &str,
    title: &str,
    description: &str,
) -> io::Result<()> {
    let Some(backend) = discover_dialog_backend() else {
        send(socket, &Message::CredentialCancelled);
        return Ok(());
    };
    let dialog_title = build_dialog_title(app, title);
    let mut retry_notice: Option<&'static str> = None;
    let mut reply_buf = vec![0; MAX_RECORD];

    loop {
        let prompt_text = build_dialog_prompt(app, title, description, retry_notice);
        let mut command = build_dialog_command(&backend, &dialog_title, &prompt_text);
        match run_dialog_command(socket, &mut command)? {
            DialogInput::Secret(mut secret) => {
                let sent = send(
                    socket,
                    &Message::CredentialSecret {
                        pin: false,
                        secret: std::mem::take(&mut secret),
                    },
                );
                wipe(&mut secret);
                if !sent {
                    return Ok(());
                }
            }
            DialogInput::Cancelled => {
                send(socket, &Message::CredentialCancelled);
                return Ok(());
            }
            DialogInput::SupervisorAborted => return Ok(()),
        }

        let Some(reply) = read_ask(socket, &mut reply_buf)? else {
            return Ok(());
        };
        match reply {
            Message::CredentialClose { .. } => return Ok(()),
            Message::CredentialWrong { retry_ms } => {
                if !wait_retry_delay(socket, retry_ms)? {
                    return Ok(());
                }
                retry_notice = Some("Incorrect password. Please try again.");
            }
            _ => return Err(io::Error::other("record for another endpoint")),
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
enum DialogInput {
    Secret(Vec<u8>),
    Cancelled,
    SupervisorAborted,
}

fn run_dialog_command(socket: &SeqPacket, command: &mut Command) -> io::Result<DialogInput> {
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    let mut child = command.spawn()?;
    let mut stdout = child
        .stdout
        .take()
        .ok_or_else(|| io::Error::other("dialog stdout missing"))?;

    let stdout_fd = stdout.as_raw_fd();
    // SAFETY: `stdout_fd` is a valid pipe fd owned by `stdout`.
    let flags = unsafe { libc::fcntl(stdout_fd, libc::F_GETFL) };
    if flags < 0 {
        let error = io::Error::last_os_error();
        terminate_child(&mut child);
        return Err(error);
    }
    // SAFETY: `stdout_fd` is a valid pipe fd owned by `stdout`.
    if unsafe { libc::fcntl(stdout_fd, libc::F_SETFL, flags | libc::O_NONBLOCK) } < 0 {
        let error = io::Error::last_os_error();
        terminate_child(&mut child);
        return Err(error);
    }

    let mut buffer = Vec::new();
    let mut chunk = [0_u8; 256];
    let socket_fd = socket.as_fd().as_raw_fd();
    let max_bytes = MAX_SECRET + 2;

    loop {
        let mut descriptors = [
            libc::pollfd {
                fd: stdout_fd,
                events: libc::POLLIN,
                revents: 0,
            },
            libc::pollfd {
                fd: socket_fd,
                events: libc::POLLIN,
                revents: 0,
            },
        ];
        // SAFETY: two valid pollfd entries that outlive the call.
        if unsafe { libc::poll(descriptors.as_mut_ptr(), 2, -1) } < 0 {
            let error = io::Error::last_os_error();
            if error.kind() == io::ErrorKind::Interrupted {
                continue;
            }
            wipe(&mut buffer);
            wipe(&mut chunk);
            terminate_child(&mut child);
            return Err(error);
        }

        if descriptors[1].revents != 0 {
            wipe(&mut buffer);
            wipe(&mut chunk);
            terminate_child(&mut child);
            return Ok(DialogInput::SupervisorAborted);
        }

        if descriptors[0].revents != 0 {
            match stdout.read(&mut chunk) {
                Ok(0) => break,
                Ok(n) => {
                    if buffer.len() + n > max_bytes {
                        wipe(&mut buffer);
                        wipe(&mut chunk);
                        terminate_child(&mut child);
                        return Ok(DialogInput::Cancelled);
                    }
                    buffer.extend_from_slice(&chunk[..n]);
                    wipe(&mut chunk[..n]);
                }
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {}
                Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                Err(error) => {
                    wipe(&mut buffer);
                    wipe(&mut chunk);
                    terminate_child(&mut child);
                    return Err(error);
                }
            }
        }
    }
    wipe(&mut chunk);

    let status = child.wait()?;
    if !status.success() {
        wipe(&mut buffer);
        return Ok(DialogInput::Cancelled);
    }
    if buffer.ends_with(b"\n") {
        buffer.pop();
        if buffer.ends_with(b"\r") {
            buffer.pop();
        }
    }
    if buffer.len() > MAX_SECRET {
        wipe(&mut buffer);
        return Ok(DialogInput::Cancelled);
    }
    Ok(DialogInput::Secret(buffer))
}

fn terminate_child(child: &mut Child) {
    let Ok(pid) = i32::try_from(child.id()) else {
        let _ = child.kill();
        let _ = child.wait();
        return;
    };
    // SAFETY: `pid` belongs to the live child process not yet reaped.
    unsafe { libc::kill(pid, libc::SIGTERM) };
    let deadline = Instant::now() + Duration::from_millis(300);
    loop {
        match child.try_wait() {
            Ok(Some(_)) => return,
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(20)),
            Ok(None) | Err(_) => {
                let _ = child.kill();
                let _ = child.wait();
                return;
            }
        }
    }
}

fn wait_retry_delay(socket: &SeqPacket, retry_ms: u32) -> io::Result<bool> {
    if retry_ms == 0 {
        return Ok(true);
    }
    let deadline = Instant::now() + Duration::from_millis(u64::from(retry_ms));
    loop {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Ok(true);
        }
        let timeout_ms = i32::try_from(remaining.as_millis()).unwrap_or(i32::MAX);
        let mut pfd = libc::pollfd {
            fd: socket.as_fd().as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        // SAFETY: `pfd` is a valid pollfd entry outliving the call.
        let rc = unsafe { libc::poll(&raw mut pfd, 1, timeout_ms) };
        if rc < 0 {
            let error = io::Error::last_os_error();
            if error.kind() == io::ErrorKind::Interrupted {
                continue;
            }
            return Err(error);
        }
        if rc > 0 {
            return Ok(false);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn desktop_ordering_prefers_native_toolkit() {
        assert_eq!(
            dialog_candidates(Some("KDE")),
            ["kdialog", "zenity", "ksshaskpass"]
        );
        assert_eq!(
            dialog_candidates(Some("GNOME")),
            ["zenity", "kdialog", "ksshaskpass"]
        );
        assert_eq!(
            dialog_candidates(None),
            ["zenity", "kdialog", "ksshaskpass"]
        );
    }

    #[test]
    fn pango_and_prompt_formatting_are_safe() {
        assert_eq!(escape_pango("a & b < c > d"), "a &amp; b &lt; c &gt; d");
        let prompt = build_dialog_prompt(
            "-weird-app",
            "-flag",
            "desc",
            Some("Incorrect password."),
        );
        assert!(!prompt.starts_with('-'));
        assert!(prompt.contains("Incorrect password."));
        assert!(prompt.contains("-weird-app"));
    }

    #[test]
    fn dialog_command_captures_secret_strips_newline_and_cancels_on_failure() {
        let (left, _right) = SeqPacket::pair().unwrap();
        let mut ok_cmd = Command::new("/bin/sh");
        ok_cmd.args(["-c", "printf 's3cr3t\\n'"]);
        assert_eq!(
            run_dialog_command(&left, &mut ok_cmd).unwrap(),
            DialogInput::Secret(b"s3cr3t".to_vec())
        );

        let mut cancel_cmd = Command::new("/bin/sh");
        cancel_cmd.args(["-c", "exit 1"]);
        assert_eq!(
            run_dialog_command(&left, &mut cancel_cmd).unwrap(),
            DialogInput::Cancelled
        );
    }

    #[test]
    fn dialog_command_terminates_child_when_socket_closes() {
        let (left, right) = SeqPacket::pair().unwrap();
        let mut slow_cmd = Command::new("/bin/sh");
        slow_cmd.args(["-c", "sleep 30"]);
        let waiter = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(50));
            drop(right);
        });
        let started = Instant::now();
        let result = run_dialog_command(&left, &mut slow_cmd).unwrap();
        waiter.join().unwrap();
        assert_eq!(result, DialogInput::SupervisorAborted);
        assert!(started.elapsed() < Duration::from_secs(5));
    }
}
