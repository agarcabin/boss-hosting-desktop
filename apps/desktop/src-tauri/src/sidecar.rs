//! Managed Python Sidecar process with Windows Job Object + Named Pipe JSON-RPC 2.0 IPC.
//!
//! Security properties:
//! - Child process is bound to a Windows Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`
//!   so normal workers exit with the host. Update helpers explicitly request breakaway.
//! - Named Pipe (`\\.\pipe\BossHostingDesktop_<pid>_<nonce>`) enforces current-user SID DACL
//!   and `PIPE_REJECT_REMOTE_CLIENTS`.
//! - 32-byte CSPRNG hex token is passed once via child `stdin` (never via command-line args)
//!   and verified via an explicit `auth.hello` JSON-RPC 2.0 handshake.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::Duration;

use rand::rngs::OsRng;
use rand::RngCore;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Runtime};

pub const MAX_RESTART_ATTEMPTS: u32 = 3;
pub const RPC_TIMEOUT_SECS: u64 = 30;
pub const LONG_RPC_TIMEOUT_SECS: u64 = 120;
/// BOSS job reading pages through long lists (12–30+ jobs) and the one-click self-check embeds it,
/// so both get an elastic 6-minute budget instead of a fixed 120s cut-off.
pub const JOB_PAGING_RPC_TIMEOUT_SECS: u64 = 360;

/// Resolve the RPC timeout for a given JSON-RPC method.
/// UIA scraping, virtual display setup, and update downloads receive a 120s budget;
/// the paged BOSS job read and the self-check receive 360s.
/// Record reads surface queue or transport delays sooner.
pub fn rpc_timeout_for_method(method: &str) -> Duration {
    match method {
        "updater.download" => Duration::from_secs(1800),
        "system.self_check" | "boss.fetch_published_jobs" => {
            Duration::from_secs(JOB_PAGING_RPC_TIMEOUT_SECS)
        }
        "boss.fetch_daily_performance"
        | "boss.sync_yesterday_performance"
        | "display.install_virtual_display"
        | "display.verify_switch"
        | "run.switch_display"
        | "run.start"
        | "run.force_start_from_current_resume"
        | "reply.force_current_dialog"
        | "updater.check" => Duration::from_secs(LONG_RPC_TIMEOUT_SECS),
        "run.greeting_records" | "reply.records.list" => Duration::from_secs(12),
        _ => Duration::from_secs(RPC_TIMEOUT_SECS),
    }
}

/// Generate a 32-byte (64 lowercase hex char) CSPRNG session token.
pub fn generate_session_token() -> String {
    let mut bytes = [0u8; 32];
    OsRng.fill_bytes(&mut bytes);
    hex::encode(bytes)
}

/// Generate a unique Named Pipe path scoped to this host PID and a random 8-byte nonce.
pub fn generate_pipe_name(pid: u32) -> String {
    let mut nonce = [0u8; 8];
    OsRng.fill_bytes(&mut nonce);
    format!(r"\\.\pipe\BossHostingDesktop_{}_{}", pid, hex::encode(nonce))
}

/// Exponential backoff schedule for up to 3 automatic restarts: 1s, 2s, 4s.
pub fn backoff_delay_ms(attempt: u32) -> Option<u64> {
    if attempt == 0 || attempt > MAX_RESTART_ATTEMPTS {
        return None;
    }
    Some(1000u64 << (attempt - 1))
}

/// Build a JSON-RPC 2.0 request frame.
pub fn build_rpc_request(id: u64, method: &str, params: Value) -> Value {
    json!({
        "jsonrpc": "2.0",
        "id": id,
        "method": method,
        "params": params
    })
}

/// Build the initial `auth.hello` handshake request frame.
pub fn build_auth_hello_request(id: u64, token: &str) -> Value {
    build_rpc_request(
        id,
        "auth.hello",
        json!({
            "token": token,
            "client": "boss-hosting-desktop",
            "protocol": "2.0"
        }),
    )
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub enum IncomingFrame {
    Response {
        id: u64,
        result: Option<Value>,
        error: Option<Value>,
    },
    Notification {
        method: String,
        params: Value,
    },
}

/// Parse one NDJSON line received from the Python Sidecar Named Pipe.
pub fn parse_ndjson_line(line: &str) -> Result<IncomingFrame, String> {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return Err("empty NDJSON frame".to_string());
    }
    let val: Value =
        serde_json::from_str(trimmed).map_err(|e| format!("invalid JSON-RPC frame: {e}"))?;

    if let Some(id) = val.get("id").and_then(|v| v.as_u64()) {
        return Ok(IncomingFrame::Response {
            id,
            result: val.get("result").cloned(),
            error: val.get("error").cloned(),
        });
    }

    if let Some(method) = val.get("method").and_then(|v| v.as_str()) {
        let params = val.get("params").cloned().unwrap_or_else(|| json!({}));
        return Ok(IncomingFrame::Notification {
            method: method.to_string(),
            params,
        });
    }

    Err("JSON-RPC frame missing both `id` and `method`".to_string())
}

#[cfg(any(windows, test))]
fn take_ndjson_frame(pending: &mut Vec<u8>) -> Option<Result<IncomingFrame, String>> {
    let newline = pending.iter().position(|&byte| byte == b'\n')?;
    let line: Vec<u8> = pending.drain(..=newline).collect();
    Some(
        std::str::from_utf8(&line)
            .map_err(|_| "invalid UTF-8 in JSON-RPC frame".to_string())
            .and_then(parse_ndjson_line),
    )
}

/// Build command-line arguments for launching the Python Sidecar (`server.py`).
/// Secret token is NEVER passed on argv (delivered once via private stdin);
/// `--parent-pid` gives the Sidecar a second orphan-prevention watchdog alongside the Job Object.
pub fn build_sidecar_spawn_args(
    script_path: &std::path::Path,
    pipe_name: &str,
    parent_pid: u32,
) -> Vec<String> {
    vec![
        script_path.to_string_lossy().to_string(),
        "--pipe".to_string(),
        pipe_name.to_string(),
        "--parent-pid".to_string(),
        parent_pid.to_string(),
    ]
}

/// Resolve the bundled or workspace Python interpreter and `engine/hosting_sidecar/server.py`.
pub fn resolve_sidecar_paths() -> Option<(PathBuf, PathBuf)> {
    let exe_dir = crate::startup::executable_directory()?;
    if !crate::startup::is_development_output(&exe_dir) {
        let python = exe_dir.join("runtime/python/python.exe");
        let script = exe_dir.join("engine/hosting_sidecar/server.py");
        return (python.is_file() && script.is_file()).then_some((python, script));
    }
    let cwd = std::env::current_dir().ok();

    // Development builds must use the checked-out workspace engine.  The Tauri process can
    // inherit a different current directory when launched from a shortcut, so make the source
    // tree path explicit instead of relying only on cwd ancestry.
    let workspace_root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..\\..\\..");
    let workspace_script = workspace_root.join("engine\\hosting_sidecar\\server.py");
    if workspace_script.is_file() {
        let python = std::env::var_os("BOSS_HOSTING_PYTHON")
            .map(PathBuf::from)
            .filter(|p| p.is_file())
            .or_else(|| {
                let known = PathBuf::from(
                    r"C:\Users\Ivan\AppData\Local\Programs\Python\Python312\python.exe",
                );
                known.is_file().then_some(known)
            })
            .unwrap_or_else(|| PathBuf::from("python"));
        return Some((python, workspace_script));
    }

    let mut search_roots: Vec<PathBuf> = exe_dir.ancestors().take(4).map(PathBuf::from).collect();
    if let Some(d) = cwd {
        search_roots.extend(d.ancestors().take(3).map(PathBuf::from));
    }

    let script = search_roots
        .iter()
        .map(|r| r.join("engine").join("hosting_sidecar").join("server.py"))
        .find(|p| p.is_file())?;

    let python = if let Ok(explicit) = std::env::var("BOSS_HOSTING_PYTHON") {
        PathBuf::from(explicit)
    } else {
        search_roots
            .iter()
            .flat_map(|r| {
                [
                    r.join("runtime").join("python").join("python.exe"),
                    r.join("python").join("python.exe"),
                ]
            })
            .find(|p| p.is_file())
            .unwrap_or_else(|| PathBuf::from("python"))
    };

    Some((python, script))
}

type PendingMap = HashMap<u64, mpsc::Sender<Result<Value, String>>>;

#[derive(Clone)]
pub struct SidecarManager {
    inner: Arc<SidecarShared>,
}

struct SidecarShared {
    next_id: AtomicU64,
    connected: AtomicBool,
    shutting_down: AtomicBool,
    pending: Mutex<PendingMap>,
    outbound_tx: Mutex<Option<mpsc::Sender<String>>>,
    #[cfg(windows)]
    active_pipe: Mutex<Option<isize>>,
}

impl SidecarManager {
    pub fn new() -> Self {
        Self {
            inner: Arc::new(SidecarShared {
                next_id: AtomicU64::new(1),
                connected: AtomicBool::new(false),
                shutting_down: AtomicBool::new(false),
                pending: Mutex::new(HashMap::new()),
                outbound_tx: Mutex::new(None),
                #[cfg(windows)]
                active_pipe: Mutex::new(None),
            }),
        }
    }

    pub fn is_connected(&self) -> bool {
        self.inner.connected.load(Ordering::SeqCst)
    }

    pub fn start<R: Runtime>(&self, app: AppHandle<R>) {
        #[cfg(windows)]
        {
            let shared = self.inner.clone();
            std::thread::Builder::new()
                .name("boss-sidecar-supervisor".to_string())
                .spawn(move || {
                    win_pipe::supervisor_loop(app, shared);
                })
                .ok();
        }
        #[cfg(not(windows))]
        {
            let _ = app;
        }
    }

    /// Forward a JSON-RPC 2.0 request to the connected Python Sidecar and await its reply.
    pub fn call_rpc(&self, method: &str, params: Value) -> Result<Value, String> {
        let timeout = rpc_timeout_for_method(method);
        self.call_rpc_with_timeout(method, params, timeout)
    }

    /// Forward a JSON-RPC 2.0 request with an explicit caller-supplied timeout budget.
    pub fn call_rpc_with_timeout(
        &self,
        method: &str,
        params: Value,
        timeout: Duration,
    ) -> Result<Value, String> {
        let tx = {
            let guard = self
                .inner
                .outbound_tx
                .lock()
                .map_err(|_| "sidecar outbound lock poisoned".to_string())?;
            guard
                .clone()
                .ok_or_else(|| "Python 托管内核未连接，请稍候或检查自检状态".to_string())?
        };

        let id = self.inner.next_id.fetch_add(1, Ordering::SeqCst);
        let req = build_rpc_request(id, method, params);
        let mut line =
            serde_json::to_string(&req).map_err(|e| format!("failed to serialize RPC: {e}"))?;
        line.push('\n');

        let (resp_tx, resp_rx) = mpsc::channel();
        {
            let mut pending = self
                .inner
                .pending
                .lock()
                .map_err(|_| "sidecar pending lock poisoned".to_string())?;
            pending.insert(id, resp_tx);
        }

        if tx.send(line).is_err() {
            if let Ok(mut pending) = self.inner.pending.lock() {
                pending.remove(&id);
            }
            return Err("sidecar transport channel closed".to_string());
        }

        match resp_rx.recv_timeout(timeout) {
            Ok(res) => res,
            Err(_) => {
                if let Ok(mut pending) = self.inner.pending.lock() {
                    pending.remove(&id);
                }
                Err(format!(
                    "RPC `{method}` timed out after {}s",
                    timeout.as_secs()
                ))
            }
        }
    }

    pub fn shutdown(&self) {
        self.inner.shutting_down.store(true, Ordering::SeqCst);
        self.inner.connected.store(false, Ordering::SeqCst);
        if let Ok(mut tx_slot) = self.inner.outbound_tx.lock() {
            *tx_slot = None;
        }
        fail_all_pending(&self.inner, "sidecar shutting down");
        #[cfg(windows)]
        {
            if let Ok(guard) = self.inner.active_pipe.lock() {
                if let Some(raw_handle) = *guard {
                    win_pipe::cancel_pipe_io(raw_handle);
                }
            }
        }
    }
}

fn fail_all_pending(shared: &SidecarShared, reason: &str) {
    if let Ok(mut map) = shared.pending.lock() {
        for (_, sender) in map.drain() {
            let _ = sender.send(Err(reason.to_string()));
        }
    }
}

fn emit_health_alert<R: Runtime>(app: &AppHandle<R>, level: &str, code: &str, message: &str) {
    let _ = app.emit(
        crate::TAURI_EVENT_HEALTH_ALERT,
        json!({
            "level": level,
            "code": code,
            "message": message
        }),
    );
}

#[cfg(windows)]
mod win_pipe {
    use super::*;
    use std::ffi::c_void;
    use std::io::Write;
    use std::os::windows::io::AsRawHandle;
    use std::os::windows::process::CommandExt;
    use std::process::{Child, Command, Stdio};

    use windows::core::{PCWSTR, PWSTR};
    use windows::Win32::Foundation::{
        CloseHandle, BOOL, ERROR_BROKEN_PIPE, ERROR_IO_PENDING, ERROR_PIPE_CONNECTED, HANDLE,
        HLOCAL, INVALID_HANDLE_VALUE, LocalFree, WAIT_OBJECT_0,
    };
    use windows::Win32::Security::Authorization::{
        ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW,
        SDDL_REVISION_1,
    };
    use windows::Win32::Security::{
        GetTokenInformation, PSECURITY_DESCRIPTOR, SECURITY_ATTRIBUTES, TOKEN_QUERY, TOKEN_USER,
        TokenUser,
    };
    use windows::Win32::Storage::FileSystem::{
        FlushFileBuffers, ReadFile, WriteFile, FILE_FLAG_OVERLAPPED, PIPE_ACCESS_DUPLEX,
    };
    use windows::Win32::System::IO::{CancelIoEx, GetOverlappedResult, OVERLAPPED};
    use windows::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_BREAKAWAY_OK, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows::Win32::System::Pipes::{
        ConnectNamedPipe, CreateNamedPipeW, DisconnectNamedPipe, PIPE_READMODE_BYTE,
        PIPE_REJECT_REMOTE_CLIENTS, PIPE_TYPE_BYTE, PIPE_WAIT,
    };
    use windows::Win32::System::Threading::{
        CreateEventW, GetCurrentProcess, OpenProcessToken, ResetEvent, WaitForSingleObject,
    };

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    const CONNECT_TIMEOUT_MS: u32 = 10_000;

    fn to_wide_null(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    pub fn cancel_pipe_io(raw_handle: isize) {
        if raw_handle != 0 {
            unsafe {
                let _ = CancelIoEx(HANDLE(raw_handle as *mut c_void), None);
            }
        }
    }

    struct JobObjectGuard {
        handle: HANDLE,
    }

    impl JobObjectGuard {
        fn create_and_assign(child: &Child) -> Result<Self, String> {
            unsafe {
                let job = CreateJobObjectW(None, PCWSTR::null())
                    .map_err(|e| format!("CreateJobObjectW failed: {e}"))?;

                let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
                // Keep ordinary children in the job. The verified updater must survive
                // safe_exit to replace the old installation and restart the host.
                info.BasicLimitInformation.LimitFlags =
                    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;

                if let Err(e) = SetInformationJobObject(
                    job,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const c_void,
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                ) {
                    let _ = CloseHandle(job);
                    return Err(format!("SetInformationJobObject failed: {e}"));
                }

                let child_handle = HANDLE(child.as_raw_handle());
                if let Err(e) = AssignProcessToJobObject(job, child_handle) {
                    let _ = CloseHandle(job);
                    return Err(format!("AssignProcessToJobObject failed: {e}"));
                }

                Ok(Self { handle: job })
            }
        }
    }

    impl Drop for JobObjectGuard {
        fn drop(&mut self) {
            if !self.handle.is_invalid() {
                unsafe {
                    let _ = CloseHandle(self.handle);
                }
            }
        }
    }

    struct CurrentUserSd {
        sd: PSECURITY_DESCRIPTOR,
    }

    impl CurrentUserSd {
        fn build() -> Result<Self, String> {
            let sid = current_user_sid_string()?;
            let sddl = format!("D:P(A;;GA;;;{sid})");
            let wide = to_wide_null(&sddl);
            let mut sd = PSECURITY_DESCRIPTOR::default();
            unsafe {
                ConvertStringSecurityDescriptorToSecurityDescriptorW(
                    PCWSTR(wide.as_ptr()),
                    SDDL_REVISION_1,
                    &mut sd,
                    None,
                )
                .map_err(|e| {
                    format!("ConvertStringSecurityDescriptorToSecurityDescriptorW failed: {e}")
                })?;
            }
            Ok(Self { sd })
        }

        fn security_attributes(&self) -> SECURITY_ATTRIBUTES {
            SECURITY_ATTRIBUTES {
                nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
                lpSecurityDescriptor: self.sd.0,
                bInheritHandle: BOOL(0),
            }
        }
    }

    impl Drop for CurrentUserSd {
        fn drop(&mut self) {
            if !self.sd.0.is_null() {
                unsafe {
                    let _ = LocalFree(HLOCAL(self.sd.0));
                }
            }
        }
    }

    fn current_user_sid_string() -> Result<String, String> {
        unsafe {
            let mut token = HANDLE::default();
            OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token)
                .map_err(|e| format!("OpenProcessToken failed: {e}"))?;

            let mut needed: u32 = 0;
            let _ = GetTokenInformation(token, TokenUser, None, 0, &mut needed);
            if needed == 0 {
                let _ = CloseHandle(token);
                return Err("GetTokenInformation returned zero length".to_string());
            }

            let mut buf = vec![0u8; needed as usize];
            let res = GetTokenInformation(
                token,
                TokenUser,
                Some(buf.as_mut_ptr() as *mut c_void),
                needed,
                &mut needed,
            );
            let _ = CloseHandle(token);
            res.map_err(|e| format!("GetTokenInformation failed: {e}"))?;

            let token_user = &*(buf.as_ptr() as *const TOKEN_USER);
            let mut sid_pwstr = PWSTR::null();
            ConvertSidToStringSidW(token_user.User.Sid, &mut sid_pwstr)
                .map_err(|e| format!("ConvertSidToStringSidW failed: {e}"))?;

            let sid_str = sid_pwstr
                .to_string()
                .map_err(|e| format!("SID UTF-16 decode error: {e}"))?;
            let _ = LocalFree(HLOCAL(sid_pwstr.0 as *mut c_void));
            Ok(sid_str)
        }
    }

    struct HandleGuard(HANDLE);
    impl Drop for HandleGuard {
        fn drop(&mut self) {
            if !self.0.is_invalid() {
                unsafe {
                    let _ = CloseHandle(self.0);
                }
            }
        }
    }

    fn write_all_overlapped(pipe: HANDLE, ev: HANDLE, data: &[u8]) -> Result<(), String> {
        let mut offset = 0usize;
        while offset < data.len() {
            unsafe {
                let _ = ResetEvent(ev);
                let mut ov = OVERLAPPED {
                    hEvent: ev,
                    ..Default::default()
                };
                let mut written: u32 = 0;
                let res = WriteFile(
                    pipe,
                    Some(&data[offset..]),
                    Some(&mut written as *mut u32),
                    Some(&mut ov as *mut OVERLAPPED),
                );
                match res {
                    Ok(()) => {}
                    Err(e) if e.code() == ERROR_IO_PENDING.into() => {
                        GetOverlappedResult(pipe, &ov, &mut written, true)
                            .map_err(|err| format!("WriteFile overlapped failed: {err}"))?;
                    }
                    Err(e) => return Err(format!("WriteFile failed: {e}")),
                }
                if written == 0 {
                    return Err("WriteFile wrote zero bytes".to_string());
                }
                offset += written as usize;
            }
        }
        unsafe {
            let _ = FlushFileBuffers(pipe);
        }
        Ok(())
    }

    fn read_chunk_overlapped(pipe: HANDLE, ev: HANDLE, buf: &mut [u8]) -> Result<usize, String> {
        unsafe {
            let _ = ResetEvent(ev);
            let mut ov = OVERLAPPED {
                hEvent: ev,
                ..Default::default()
            };
            let mut read_bytes: u32 = 0;
            match ReadFile(
                pipe,
                Some(buf),
                Some(&mut read_bytes as *mut u32),
                Some(&mut ov as *mut OVERLAPPED),
            ) {
                Ok(()) => Ok(read_bytes as usize),
                Err(e) if e.code() == ERROR_IO_PENDING.into() => {
                    match GetOverlappedResult(pipe, &ov, &mut read_bytes, true) {
                        Ok(()) => Ok(read_bytes as usize),
                        Err(err) if err.code() == ERROR_BROKEN_PIPE.into() => Ok(0),
                        Err(err) => Err(format!("ReadFile overlapped failed: {err}")),
                    }
                }
                Err(e) if e.code() == ERROR_BROKEN_PIPE.into() => Ok(0),
                Err(e) => Err(format!("ReadFile failed: {e}")),
            }
        }
    }

    fn connect_pipe_with_timeout(pipe: HANDLE, ev: HANDLE) -> Result<(), String> {
        unsafe {
            let _ = ResetEvent(ev);
            let mut ov = OVERLAPPED {
                hEvent: ev,
                ..Default::default()
            };
            match ConnectNamedPipe(pipe, Some(&mut ov as *mut OVERLAPPED)) {
                Ok(()) => Ok(()),
                Err(e) if e.code() == ERROR_PIPE_CONNECTED.into() => Ok(()),
                Err(e) if e.code() == ERROR_IO_PENDING.into() => {
                    let wait = WaitForSingleObject(ev, CONNECT_TIMEOUT_MS);
                    if wait != WAIT_OBJECT_0 {
                        let _ = CancelIoEx(pipe, Some(&ov as *const OVERLAPPED));
                        return Err("sidecar timed out connecting to Named Pipe".to_string());
                    }
                    let mut transferred: u32 = 0;
                    GetOverlappedResult(pipe, &ov, &mut transferred, false)
                        .map_err(|err| format!("ConnectNamedPipe completion error: {err}"))
                }
                Err(e) => Err(format!("ConnectNamedPipe failed: {e}")),
            }
        }
    }

    pub fn supervisor_loop<R: Runtime>(app: AppHandle<R>, shared: Arc<SidecarShared>) {
        let mut restart_attempt: u32 = 0;

        while !shared.shutting_down.load(Ordering::SeqCst) {
            let Some((python_exe, script_path)) = resolve_sidecar_paths() else {
                emit_health_alert(
                    &app,
                    "warning",
                    "sidecar_missing",
                    "未检测到 Python 托管内核（engine/hosting_sidecar/server.py），当前仅展示桌面宿主界面",
                );
                return;
            };

            let run_result = run_single_session(&app, &shared, &python_exe, &script_path);
            shared.connected.store(false, Ordering::SeqCst);
            {
                use tauri::Manager;
                app.state::<crate::AppState>().fetch_overlay.force_hide();
            }
            if let Ok(mut tx_slot) = shared.outbound_tx.lock() {
                *tx_slot = None;
            }
            fail_all_pending(&shared, "sidecar disconnected");

            if shared.shutting_down.load(Ordering::SeqCst) {
                break;
            }

            restart_attempt += 1;
            let reason = run_result.err().unwrap_or_else(|| "sidecar exited".to_string());
            if let Some(delay_ms) = backoff_delay_ms(restart_attempt) {
                emit_health_alert(
                    &app,
                    "warning",
                    "sidecar_restarting",
                    &format!(
                        "Python 托管内核连接中断（{reason}），将在 {} 秒后进行第 {restart_attempt}/{MAX_RESTART_ATTEMPTS} 次自动重启",
                        delay_ms / 1000
                    ),
                );
                std::thread::sleep(Duration::from_millis(delay_ms));
            } else {
                emit_health_alert(
                    &app,
                    "error",
                    "sidecar_failed",
                    &format!(
                        "Python 托管内核连续 {MAX_RESTART_ATTEMPTS} 次重启失败（{reason}），已停止自动拉起，请查看诊断日志"
                    ),
                );
                break;
            }
        }
    }

    fn run_single_session<R: Runtime>(
        app: &AppHandle<R>,
        shared: &Arc<SidecarShared>,
        python_exe: &PathBuf,
        script_path: &PathBuf,
    ) -> Result<(), String> {
        let token = generate_session_token();
        let pipe_name = generate_pipe_name(std::process::id());
        let wide_pipe = to_wide_null(&pipe_name);

        let user_sd = CurrentUserSd::build()?;
        let sa = user_sd.security_attributes();

        let pipe_handle = unsafe {
            CreateNamedPipeW(
                PCWSTR(wide_pipe.as_ptr()),
                PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED,
                PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
                1,
                65536,
                65536,
                0,
                Some(&sa as *const SECURITY_ATTRIBUTES),
            )
        };
        if pipe_handle == INVALID_HANDLE_VALUE || pipe_handle.is_invalid() {
            return Err("CreateNamedPipeW failed".to_string());
        }
        let _pipe_guard = HandleGuard(pipe_handle);
        if let Ok(mut slot) = shared.active_pipe.lock() {
            *slot = Some(pipe_handle.0 as isize);
        }

        let connect_ev = HandleGuard(unsafe {
            CreateEventW(None, true, false, PCWSTR::null())
                .map_err(|e| format!("CreateEventW(connect) failed: {e}"))?
        });
        let read_ev = HandleGuard(unsafe {
            CreateEventW(None, true, false, PCWSTR::null())
                .map_err(|e| format!("CreateEventW(read) failed: {e}"))?
        });
        let write_ev = HandleGuard(unsafe {
            CreateEventW(None, true, false, PCWSTR::null())
                .map_err(|e| format!("CreateEventW(write) failed: {e}"))?
        });

        // Launch Python Sidecar with pipe name + parent PID; secret token is NEVER placed in argv.
        let spawn_args = build_sidecar_spawn_args(script_path, &pipe_name, std::process::id());
        let mut child = Command::new(python_exe)
            .args(&spawn_args)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("failed to spawn Python sidecar: {e}"))?;

        let _job_guard = JobObjectGuard::create_and_assign(&child)?;

        // Deliver one-time CSPRNG token over private stdin pipe and close EOF immediately.
        if let Some(mut stdin) = child.stdin.take() {
            let bootstrap = json!({
                "token": token,
                "pipe": pipe_name
            });
            let payload = format!("{bootstrap}\n");
            stdin
                .write_all(payload.as_bytes())
                .map_err(|e| format!("failed to write token to sidecar stdin: {e}"))?;
            let _ = stdin.flush();
        }

        connect_pipe_with_timeout(pipe_handle, connect_ev.0)?;

        // Perform explicit `auth.hello` JSON-RPC 2.0 handshake before opening general traffic.
        let hello_id = shared.next_id.fetch_add(1, Ordering::SeqCst);
        let mut hello_line = serde_json::to_string(&build_auth_hello_request(hello_id, &token))
            .map_err(|e| format!("serialize auth.hello failed: {e}"))?;
        hello_line.push('\n');
        write_all_overlapped(pipe_handle, write_ev.0, hello_line.as_bytes())?;

        let mut read_buf = vec![0u8; 8192];
        let mut line_acc = Vec::new();
        let mut authenticated = false;

        while !authenticated {
            let n = read_chunk_overlapped(pipe_handle, read_ev.0, &mut read_buf)?;
            if n == 0 {
                return Err("sidecar closed pipe during auth.hello".to_string());
            }
            line_acc.extend_from_slice(&read_buf[..n]);
            while let Some(frame) = take_ndjson_frame(&mut line_acc) {
                if let Ok(IncomingFrame::Response { id, result, error }) = frame {
                    if id == hello_id {
                        if let Some(err) = error {
                            return Err(format!("auth.hello rejected: {err}"));
                        }
                        if result.is_some() {
                            authenticated = true;
                            break;
                        }
                    }
                }
            }
        }

        // Spawn dedicated writer thread consuming outbound RPC lines.
        let (out_tx, out_rx) = mpsc::channel::<String>();
        if let Ok(mut slot) = shared.outbound_tx.lock() {
            *slot = Some(out_tx);
        }
        shared.connected.store(true, Ordering::SeqCst);

        let pipe_raw = pipe_handle.0 as isize;
        let write_ev_raw = write_ev.0 .0 as isize;
        let writer_handle = std::thread::Builder::new()
            .name("boss-sidecar-writer".to_string())
            .spawn(move || {
                let p = HANDLE(pipe_raw as *mut c_void);
                let ev = HANDLE(write_ev_raw as *mut c_void);
                while let Ok(frame) = out_rx.recv() {
                    if write_all_overlapped(p, ev, frame.as_bytes()).is_err() {
                        break;
                    }
                }
            })
            .ok();

        // Main reader loop dispatches JSON-RPC responses and forwards `event.*` to WebView2.
        loop {
            if shared.shutting_down.load(Ordering::SeqCst) {
                break;
            }
            let n = read_chunk_overlapped(pipe_handle, read_ev.0, &mut read_buf)?;
            if n == 0 {
                break;
            }
            line_acc.extend_from_slice(&read_buf[..n]);
            while let Some(frame) = take_ndjson_frame(&mut line_acc) {
                match frame {
                    Ok(IncomingFrame::Response { id, result, error }) => {
                        let sender = shared
                            .pending
                            .lock()
                            .ok()
                            .and_then(|mut map| map.remove(&id));
                        if let Some(tx) = sender {
                            if let Some(err) = error {
                                let msg = err
                                    .get("message")
                                    .and_then(|m| m.as_str())
                                    .map(|s| s.to_string())
                                    .unwrap_or_else(|| err.to_string());
                                let _ = tx.send(Err(msg));
                            } else {
                                let _ = tx.send(Ok(result.unwrap_or(Value::Null)));
                            }
                        }
                    }
                    Ok(IncomingFrame::Notification { method, params }) => {
                        if method == "event.boss_process_exited" {
                            // Cleanup needs this reader to continue servicing RPC responses.
                            let handle = app.clone();
                            std::thread::spawn(move || crate::perform_safe_exit(&handle));
                        } else if method == "event.reply_layout" {
                            // Keep the pipe reader free to receive the acknowledgement.
                            let handle = app.clone();
                            let ticket = params["ticket"].as_u64().unwrap_or_default();
                            std::thread::spawn(move || {
                                use tauri::Manager;
                                let state = handle.state::<crate::AppState>();
                                let mut collapsed = false;
                                if matches!(state.dock.current_mode(), crate::dock_geometry::DockMode::DockedDrawer
                                           | crate::dock_geometry::DockMode::PinnedSplit) {
                                    crate::relax_window_min_size_for_docking(&handle);
                                    if let Ok(ev) = state.dock.give_chat_space() {
                                        collapsed = ev.mode == crate::dock_geometry::DockMode::DockedStrip;
                                        if collapsed {
                                            let _ = handle.emit(crate::TAURI_EVENT_BOSS_WINDOW, &ev);
                                        }
                                    }
                                }
                                let _ = state.sidecar.call_rpc_with_timeout(
                                    "reply.layout_ready", serde_json::json!({"ticket":ticket,"collapsed":collapsed}),
                                    Duration::from_secs(2),
                                );
                            });
                        } else if method == "event.boss_tray_wake" {
                            // Internal pipe event only. Never expose native paths to the webview.
                            use tauri::Manager;
                            if let (Some(pid), Some(birth), Some(path)) = (
                                params["pid"].as_u64().and_then(|v| u32::try_from(v).ok()),
                                params["birth"].as_u64(),
                                params["path"].as_str(),
                            ) {
                                let dock = &app.state::<crate::AppState>().dock;
                                if dock.wake_verified_tray(pid, birth, std::path::Path::new(path)).is_err() {
                                    eprintln!("BOSS tray activation failed");
                                }
                            }
                        } else if method == "event.boss_render_relaunch" {
                            // The old process is gone. Launch outside the sidecar job so BOSS
                            // survives a subsequent desktop exit. Never accept extra arguments.
                            use tauri::Manager;
                            let path = std::path::Path::new(params["path"].as_str().unwrap_or(""));
                            if path.is_absolute() && path.is_file()
                                && path.file_name().and_then(|n| n.to_str()).unwrap_or("").eq_ignore_ascii_case("boss-zhipin.exe")
                            {
                                if app.state::<crate::AppState>().dock.launch_verified_boss(path, false).is_err() {
                                    eprintln!("BOSS relaunch failed");
                                }
                            }
                        } else if method == "event.boss_workbench_ready" {
                            use tauri::Manager;
                            if let (Some(pid), Some(hwnd)) = (params["pid"].as_u64(), params["hwnd"].as_i64()) {
                                app.state::<crate::AppState>().dock.startup_workbench_ready(pid as u32, hwnd as isize);
                            }
                        } else if method == "event.boss_window" {
                            use tauri::Manager;
                            app.state::<crate::AppState>().dock.signal_reconcile();
                        } else {
                            let tauri_ev = crate::tauri_event_name(&method);
                            let _ = app.emit(&tauri_ev, &params);
                            if method == "event.health_alert" {
                                let _ = crate::alerts::handle_incoming_health_alert(app, &params);
                            } else if method == "event.boss_jobs_fetch_state" {
                                use tauri::Manager;
                                let app_state = app.state::<crate::AppState>();
                                let fallback_hwnd = app_state.dock.current_boss_hwnd();
                                app_state.fetch_overlay.handle_event(&params, fallback_hwnd);
                                if matches!(params["phase"].as_str(), Some("started" | "update_target")) {
                                    app_state.dock.signal_reconcile();
                                }
                            }
                        }
                    }
                    Err(_) => {}
                }
            }
        }

        if let Ok(mut slot) = shared.outbound_tx.lock() {
            *slot = None;
        }
        if let Some(handle) = writer_handle {
            let _ = handle.join();
        }
        if let Ok(mut slot) = shared.active_pipe.lock() {
            *slot = None;
        }
        unsafe {
            let _ = DisconnectNamedPipe(pipe_handle);
        }
        let _ = child.kill();
        let _ = child.wait();
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_session_token_and_pipe_name_generation() {
        let t1 = generate_session_token();
        let t2 = generate_session_token();
        assert_eq!(t1.len(), 64);
        assert_eq!(t2.len(), 64);
        assert_ne!(t1, t2);
        assert!(t1.chars().all(|c| c.is_ascii_hexdigit()));

        let pipe = generate_pipe_name(4242);
        assert!(pipe.starts_with(r"\\.\pipe\BossHostingDesktop_4242_"));
        assert_eq!(pipe.len(), r"\\.\pipe\BossHostingDesktop_4242_".len() + 16);
    }

    #[test]
    fn cumulative_reply_frame_preserves_a_full_name_split_across_reads() {
        let line = concat!(
            r#"{"jsonrpc":"2.0","id":7,"result":{"sent_records":[{"candidate_name":"样本甲乙"}]}}"#,
            "\n"
        );
        let split = line.find('样').unwrap() + 1;
        let mut pending = line.as_bytes()[..split].to_vec();
        assert!(take_ndjson_frame(&mut pending).is_none());
        pending.extend_from_slice(&line.as_bytes()[split..]);
        assert_eq!(
            take_ndjson_frame(&mut pending),
            Some(Ok(IncomingFrame::Response {
                id: 7,
                result: Some(json!({"sent_records": [{"candidate_name": "样本甲乙"}]})),
                error: None,
            }))
        );
        assert!(pending.is_empty());
    }

    #[test]
    fn test_backoff_schedule_caps_at_three_restarts() {
        assert_eq!(backoff_delay_ms(0), None);
        assert_eq!(backoff_delay_ms(1), Some(1000));
        assert_eq!(backoff_delay_ms(2), Some(2000));
        assert_eq!(backoff_delay_ms(3), Some(4000));
        assert_eq!(backoff_delay_ms(4), None);
    }

    #[test]
    fn test_auth_hello_and_ndjson_parsing() {
        let hello = build_auth_hello_request(7, "abc123");
        assert_eq!(hello["jsonrpc"], "2.0");
        assert_eq!(hello["id"], 7);
        assert_eq!(hello["method"], "auth.hello");
        assert_eq!(hello["params"]["token"], "abc123");

        let resp_frame = parse_ndjson_line(r#"{"jsonrpc":"2.0","id":7,"result":{"ok":true}}"#)
            .expect("valid response");
        assert_eq!(
            resp_frame,
            IncomingFrame::Response {
                id: 7,
                result: Some(json!({"ok": true})),
                error: None
            }
        );

        let event_frame = parse_ndjson_line(
            r#"{"jsonrpc":"2.0","method":"event.run_state","params":{"state":"running"}}"#,
        )
        .expect("valid event notification");
        assert_eq!(
            event_frame,
            IncomingFrame::Notification {
                method: "event.run_state".to_string(),
                params: json!({"state": "running"})
            }
        );
    }

    #[test]
    fn test_rpc_timeout_for_method_grants_two_minutes_to_long_running_rpcs() {
        assert_eq!(rpc_timeout_for_method("updater.download"), Duration::from_secs(1800));
        for paging_method in ["system.self_check", "boss.fetch_published_jobs"] {
            assert_eq!(
                rpc_timeout_for_method(paging_method),
                Duration::from_secs(360),
                "expected 360s timeout for {paging_method}"
            );
        }
        for long_method in [
            "boss.fetch_daily_performance",
            "boss.sync_yesterday_performance",
            "display.install_virtual_display",
            "display.verify_switch",
            "run.switch_display",
            "run.start",
            "run.force_start_from_current_resume",
            "reply.force_current_dialog",
            "updater.check",
        ] {
            assert_eq!(
                rpc_timeout_for_method(long_method),
                Duration::from_secs(120),
                "expected 120s timeout for {long_method}"
            );
        }
        for fast_method in ["system.health", "config.get", "run.status", "run.pause"] {
            assert_eq!(
                rpc_timeout_for_method(fast_method),
                Duration::from_secs(30),
                "expected 30s timeout for {fast_method}"
            );
        }
        for method in ["run.greeting_records", "reply.records.list"] {
            assert_eq!(rpc_timeout_for_method(method), Duration::from_secs(12));
        }
    }

    #[test]
    fn test_tauri_event_names_contain_only_tauri2_allowed_characters() {
        for rpc_ev in [
            "event.boss_window",
            "event.run_state",
            "event.reply_queue",
            "event.log",
            "event.health_alert",
            "event.update_status",
            "event.followup_progress",
            "event.boss_jobs_fetch_state",
        ] {
            let mapped = crate::tauri_event_name(rpc_ev);
            assert!(
                !mapped.contains('.'),
                "Tauri 2 rejects dots in event names: {mapped}"
            );
            assert!(
                mapped
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '/' | ':' | '_')),
                "invalid Tauri 2 event name: {mapped}"
            );
        }
    }

    #[test]
    fn test_build_sidecar_spawn_args_includes_parent_pid_and_no_secret() {
        let args = build_sidecar_spawn_args(
            std::path::Path::new("C:\\app\\engine\\hosting_sidecar\\server.py"),
            r"\\.\pipe\BossHostingDesktop_1234_abcd",
            1234,
        );
        assert_eq!(args[1], "--pipe");
        assert_eq!(args[2], r"\\.\pipe\BossHostingDesktop_1234_abcd");
        assert_eq!(args[3], "--parent-pid");
        assert_eq!(args[4], "1234");
        assert!(!args.iter().any(|a| a.contains("token")));
    }
}
