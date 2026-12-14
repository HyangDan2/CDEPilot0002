//! CHAI Desktop 셸 (WO-CHAI-B01-PHASE4 §3).
//!
//! 하는 일은 세 가지뿐이다:
//!   1) 로컬 CHAI Host(사이드카 바이너리)를 빈 포트에 띄우고 /healthz까지 기다린다.
//!   2) 검증된 프런트엔드(apps/web의 production 빌드)를 그 오리진에서 띄운다 — 셸 전용 UI는 복구 페이지만 소유한다.
//!   3) 앱이 끝날 때 사이드카를 SIGTERM으로 정상 종료한다(SQLite checkpoint/store close).
//!
//! FIX-05: 복구 권한(상태/재시작)은 셸이 직접 제공하는 로컬 복구 페이지만 가진다.
//! 사이드카 오리진은 기능 명령(정보/첨부/폴더/산출물)만 쓰고, 과거 포트·외부 페이지·복구 명령은
//! ACL과 런타임 오리진 가드에서 모두 거부한다.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use base64::Engine as _;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{Manager, State};

/// 셸이 소유한 백엔드 프로세스와 관찰 상태.
struct Chai {
    child: Mutex<Option<Child>>,
    /// 사이드카의 stdin. 셸이 이 핸들을 닫으면(정상 종료·크래시 공통) 사이드카가 EOF를 받고
    /// lifespan 종료 경로로 SQLite를 닫는다 — Windows에 SIGTERM이 없어서 이 경로가 정상 종료 신호다.
    stdin: Mutex<Option<std::process::ChildStdin>>,
    port: Mutex<u16>,
    /// 백엔드 stdout/stderr 마지막 120줄. 연결 실패 원인을 화면에 보여주기 위한 것이지 로그 파일이 아니다.
    /// (엔진 자체가 키를 로그에 쓰지 않는다 — COMPOSITION_PROTOCOL R10.4)
    log: Arc<Mutex<Vec<String>>>,
    data_dir: PathBuf,
    web_dir: PathBuf,
    sidecar: PathBuf,
    /// 셸이 처음 로드한 로컬 asset 오리진. 복구 명령은 이 오리진에서만 허용한다.
    shell_origin: Mutex<Option<String>>,
    restart_lock: Mutex<()>,
    restarting: AtomicBool,
    recovery_shown: AtomicBool,
    shutting_down: AtomicBool,
}

const HEALTH_TIMEOUT_SECS: u64 = 45;

// ------------------------------------------------------------------ 경로·포트

/// 번들 안의 사이드카 실행 파일. 개발(cargo run)에서는 CHAI_SIDECAR_BIN으로 지정한다.
fn sidecar_path(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    if let Ok(p) = std::env::var("CHAI_SIDECAR_BIN") {
        let path = PathBuf::from(p);
        if path.is_file() {
            return Ok(path);
        }
    }
    let dir = app
        .path()
        .resource_dir()
        .map_err(|e| format!("resource_dir 오류: {e}"))?;
    // MD-P02: Micro Agent sidecar (micro_backend, frozen) instead of chai-host.
    let exe = if cfg!(windows) { "micro-agent.exe" } else { "micro-agent" };
    let candidate = dir.join("sidecar").join("micro-agent").join(exe);
    if candidate.is_file() {
        return Ok(candidate);
    }
    Err(format!("Micro Agent 사이드카 없음: {}", candidate.display()))
}

fn web_dir_path(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    if let Ok(p) = std::env::var("CHAI_WEB_DIR") {
        let path = PathBuf::from(p);
        if path.is_dir() {
            return Ok(path);
        }
    }
    let dir = app
        .path()
        .resource_dir()
        .map_err(|e| format!("resource_dir 오류: {e}"))?;
    let candidate = dir.join("web");
    if candidate.join("index.html").is_file() {
        return Ok(candidate);
    }
    Err(format!("프런트 빌드 없음: {}", candidate.display()))
}

/// 선호 포트(기본 8787)가 비어 있으면 쓰고, 이미 쓰면 임시 포트를 골라 bind 시도까지 한다.
/// 포트 충돌을 '기동 실패'로 만들지 않는 것이 WO §3의 요구다.
fn pick_port(preferred: u16) -> u16 {
    for port in [preferred, 0] {
        if let Ok(listener) = TcpListener::bind(("127.0.0.1", port)) {
            if let Ok(addr) = listener.local_addr() {
                return addr.port();
            }
        }
    }
    preferred
}

fn healthz(port: u16) -> bool {
    let addr = format!("127.0.0.1:{port}");
    let Ok(mut stream) = TcpStream::connect(&addr) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(1500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(1500)));
    if stream
        .write_all(b"GET /healthz HTTP/1.1\r\nHost: chai.local\r\nConnection: close\r\n\r\n")
        .is_err()
    {
        return false;
    }
    let mut buf = Vec::new();
    let _ = stream.read_to_end(&mut buf);
    buf.starts_with(b"HTTP/1.1 200")
}

// ------------------------------------------------------------------ 프로세스 생명주기

/// 파이프를 계속 비운다. 안 비우면 stdout 버퍼가 찬 백엔드가 블로킹에서 멈춘다(데스크톱에서 가장 흔한 죽음).
fn pump_pipe<R: Read + Send + 'static>(pipe: R, log: &Arc<Mutex<Vec<String>>>) {
    let sink = Arc::clone(log);
    std::thread::spawn(move || {
        for line in BufReader::new(pipe).lines().map_while(Result::ok) {
            let mut tail = sink.lock().unwrap();
            tail.push(line);
            if tail.len() > 120 {
                tail.remove(0);
            }
        }
    });
}

fn pump(child: &mut Child, log: &Arc<Mutex<Vec<String>>>) {
    if let Some(out) = child.stdout.take() {
        pump_pipe(out, log);
    }
    if let Some(err) = child.stderr.take() {
        pump_pipe(err, log);
    }
}

fn start_host(chai: &Chai, previous_port: Option<u16>) -> Result<u16, String> {
    let preferred = previous_port.filter(|p| *p != 0).unwrap_or_else(|| {
        std::env::var("CHAI_HOST_PORT")
            .ok()
            .and_then(|v| v.parse::<u16>().ok())
            .unwrap_or(8787)
    });
    let port = pick_port(preferred);
    let mut cmd = Command::new(&chai.sidecar);
    cmd.env("CHAI_HOST_BIND", "127.0.0.1")
        .env("CHAI_HOST_PORT", port.to_string())
        .env("CHAI_DATA_DIR", &chai.data_dir)
        .env("CHAI_WEB_DIR", &chai.web_dir)
        .env("CHAI_PRODUCT", "CHAI")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    // 사이드카는 console=True로 동결된다. Windows에서 부모가 GUI 프로세스이므로
    // CREATE_NO_WINDOW 없이 띄우면 콘솔 창이 함께 뜬다.
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("사이드카 기동 실패 {}: {e}", chai.sidecar.display()))?;
    pump(&mut child, &chai.log);
    *chai.stdin.lock().unwrap() = child.stdin.take();
    *chai.child.lock().unwrap() = Some(child);
    *chai.port.lock().unwrap() = port;
    Ok(port)
}

/// SIGTERM -> 최대 6초 대기 -> SIGKILL. lifespan에서 SQLite를 닫을 기회를 준다(UAT-09 데이터 유지).
fn stop_host(chai: &Chai) {
    // 사이드카가 끝나면 그 오리진 권한도 함께 회수한다. 과거 포트를 위한 전환 예외는 없다.
    *chai.port.lock().unwrap() = 0;
    let mut guard = chai.child.lock().unwrap();
    let Some(mut child) = guard.take() else {
        chai.stdin.lock().unwrap().take();
        return;
    };
    // stdin EOF가 모든 플랫폼의 정상 종료 신호다(host_entry.watch_parent_pipe).
    drop(chai.stdin.lock().unwrap().take());
    #[cfg(unix)]
    let _ = Command::new("/bin/kill")
        .arg("-TERM")
        .arg(child.id().to_string())
        .status();
    let deadline = Instant::now() + Duration::from_secs(6);
    let mut exited = false;
    while Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(_)) => {
                exited = true;
                break;
            }
            _ => std::thread::sleep(Duration::from_millis(100)),
        }
    }
    if !exited {
        // 정상 종료를 6초 기다렸는데 살아있으면 강제 종료한다(그 사이 lifespan은 이미 돌아갔을 가능성이 높다).
        let _ = child.kill();
        let _ = child.wait();
    }
}

// ------------------------------------------------------------------ IPC

#[derive(serde::Serialize, Clone)]
struct BackendInfo {
    port: u16,
    origin: String,
    data_dir: String,
    web_dir: String,
    sidecar: String,
    alive: bool,
    healthy: bool,
    log_tail: Vec<String>,
}

#[derive(serde::Serialize)]
struct BackendStatus {
    alive: bool,
    port: u16,
    healthy: bool,
    log_tail: Vec<String>,
}

#[derive(serde::Serialize)]
struct RestartOutcome {
    port: u16,
    origin: String,
    origin_changed: bool,
    navigated: bool,
}

#[derive(serde::Serialize)]
struct Attachment {
    name: String,
    mime: String,
    data: String, // 이미지=base64, 텍스트=UTF-8 원문 (Host POST /v1/runs attachments 계약과 동일)
    bytes: usize,
    encoding: &'static str,
}

#[derive(serde::Serialize)]
#[serde(tag = "status")]
enum PickOutcome {
    #[serde(rename = "cancelled")]
    Cancelled,
    #[serde(rename = "picked")]
    Picked { file: Attachment },
}

#[derive(serde::Serialize)]
struct IpcError {
    code: &'static str,
    message: String,
    stage: &'static str,
    origin: String,
    backend_status: &'static str,
    dialog_entry: bool,
}

fn ipc_error_full(
    code: &'static str,
    message: impl Into<String>,
    stage: &'static str,
    origin: impl Into<String>,
    backend_status: &'static str,
    dialog_entry: bool,
) -> IpcError {
    IpcError {
        code,
        message: message.into(),
        stage,
        origin: origin.into(),
        backend_status,
        dialog_entry,
    }
}

#[derive(Clone)]
struct FeatureOrigin {
    origin: String,
    backend_status: &'static str,
}

/// 셸이 소유한 사이드카 프로세스가 실제로 살아 있는지 확인한다. 중지·크래시 후에는
/// 직전 포트를 IPC 권한으로 재사용하지 않는다.
fn backend_child_alive(chai: &Chai) -> bool {
    let mut guard = chai.child.lock().unwrap();
    match guard.as_mut() {
        Some(child) => matches!(child.try_wait(), Ok(None)),
        None => false,
    }
}

fn backend_status_label(alive: bool) -> &'static str {
    if alive { "alive" } else { "dead" }
}

/// 현재 오리진을 scheme://host[:port]만 남겨 진단에 쓴다. 경로·쿼리·userinfo·파일명은 남기지 않는다.
fn origin_of(url: &tauri::Url) -> String {
    let host = url.host_str().unwrap_or("-");
    match url.port() {
        Some(port) => format!("{}://{}:{}", url.scheme(), host, port),
        None => format!("{}://{}", url.scheme(), host),
    }
}

fn default_shell_origin() -> String {
    if cfg!(windows) {
        "http://tauri.localhost".to_string()
    } else {
        "tauri://localhost".to_string()
    }
}

fn is_shell_origin(origin: &str) -> bool {
    matches!(
        origin,
        "tauri://localhost" | "http://tauri.localhost" | "https://tauri.localhost"
    )
}

fn current_window_url(window: &tauri::WebviewWindow) -> Result<tauri::Url, IpcError> {
    window.url().map_err(|_| {
        ipc_error_full(
            "ipc_origin_unavailable",
            "현재 오리진을 읽지 못했습니다",
            "origin_guard",
            "unknown",
            "unknown",
            false,
        )
    })
}

/// FIX-05 복구 가드: 셸이 처음 로드한 로컬 asset 오리진만 상태/재시작 명령을 쓸 수 있다.
fn ensure_recovery_origin(window: &tauri::WebviewWindow, chai: &Chai) -> Result<String, IpcError> {
    let url = current_window_url(window)?;
    let origin = origin_of(&url);
    let status = backend_status_label(backend_child_alive(chai));
    if !url.username().is_empty() || url.password().is_some() {
        return Err(ipc_error_full(
            "ipc_origin_denied",
            "userinfo가 포함된 오리진은 허용하지 않습니다",
            "origin_guard",
            &origin,
            status,
            false,
        ));
    }
    let expected = chai.shell_origin.lock().unwrap().clone();
    match expected {
        Some(base) if base == origin => Ok(origin),
        _ => Err(ipc_error_full(
            "ipc_origin_denied",
            "신뢰된 로컬 셸 오리진이 아닙니다",
            "origin_guard",
            &origin,
            status,
            false,
        )),
    }
}

/// FIX-05 기능 가드: 현재 셸이 관리하는 살아 있는 사이드카의 loopback 오리진만 기능 명령을 쓸 수 있다.
/// 과거 포트 이력은 허용하지 않으며, 죽은 포트를 점유한 페이지에도 권한을 열지 않는다.
fn ensure_feature_origin(
    window: &tauri::WebviewWindow,
    chai: &Chai,
) -> Result<FeatureOrigin, IpcError> {
    let url = current_window_url(window)?;
    let origin = origin_of(&url);
    let alive = backend_child_alive(chai);
    let status = backend_status_label(alive);
    if !url.username().is_empty() || url.password().is_some() {
        return Err(ipc_error_full(
            "ipc_origin_denied",
            "userinfo가 포함된 오리진은 허용하지 않습니다",
            "origin_guard",
            &origin,
            status,
            false,
        ));
    }
    if url.scheme() != "http" || url.host_str() != Some("127.0.0.1") {
        return Err(ipc_error_full(
            "ipc_origin_denied",
            "허용되지 않은 오리진입니다",
            "origin_guard",
            &origin,
            status,
            false,
        ));
    }
    let port = url.port_or_known_default().unwrap_or(0);
    let active_port = *chai.port.lock().unwrap();
    if active_port != 0 && active_port == port {
        if alive {
            return Ok(FeatureOrigin {
                origin,
                backend_status: status,
            });
        }
        return Err(ipc_error_full(
            "backend_unavailable",
            "백엔드가 실행 중이 아닙니다",
            "origin_guard",
            &origin,
            status,
            false,
        ));
    }
    Err(ipc_error_full(
        "ipc_origin_denied",
        if alive {
            "현재 셸이 관리하는 포트가 아닙니다"
        } else {
            "현재 셸이 관리하는 오리진이 아닙니다"
        },
        "origin_guard",
        &origin,
        status,
        false,
    ))
}

fn join_error(
    code: &'static str,
    stage: &'static str,
    origin: &str,
    backend_status: &'static str,
    dialog_entry: bool,
) -> IpcError {
    ipc_error_full(
        code,
        "네이티브 작업을 완료하지 못했습니다",
        stage,
        origin,
        backend_status,
        dialog_entry,
    )
}

fn navigate_recovery(window: &tauri::WebviewWindow, chai: &Chai) -> bool {
    let Some(base) = chai.shell_origin.lock().unwrap().clone() else {
        chai.recovery_shown.store(false, Ordering::SeqCst);
        return false;
    };
    let Ok(url) = format!("{base}/recovery.html").parse::<tauri::Url>() else {
        chai.recovery_shown.store(false, Ordering::SeqCst);
        return false;
    };
    match window.navigate(url) {
        Ok(()) => true,
        Err(_) => {
            chai.recovery_shown.store(false, Ordering::SeqCst);
            false
        }
    }
}

fn show_recovery(window: &tauri::WebviewWindow, chai: &Chai) {
    if !chai.recovery_shown.swap(true, Ordering::SeqCst) {
        navigate_recovery(window, chai);
    }
}

struct ResetFlag<'a>(&'a AtomicBool);
impl Drop for ResetFlag<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

const TEXT_LIMIT_BYTES: usize = 200_000;
/// Host Attachment.data 상한(800_000 base64 chars) 안에 정확히 들어가는 원본 크기.
const IMAGE_LIMIT_BYTES: usize = 600_000;

fn mime_for(name: &str) -> Option<&'static str> {
    let ext = name.rsplit('.').next().unwrap_or("").to_lowercase();
    match ext.as_str() {
        "png" => Some("image/png"),
        "jpg" | "jpeg" => Some("image/jpeg"),
        "webp" => Some("image/webp"),
        "gif" => Some("image/gif"),
        "txt" => Some("text/plain"),
        "md" | "markdown" => Some("text/markdown"),
        "csv" => Some("text/csv"),
        "json" => Some("application/json"),
        _ => None,
    }
}

fn image_matches(mime: &str, head: &[u8]) -> bool {
    match mime {
        "image/png" => head.starts_with(&[0x89, b'P', b'N', b'G', 0x0d, 0x0a, 0x1a, 0x0a]),
        "image/jpeg" => head.starts_with(&[0xff, 0xd8, 0xff]),
        "image/gif" => head.starts_with(b"GIF87a") || head.starts_with(b"GIF89a"),
        "image/webp" => head.len() >= 12 && head.starts_with(b"RIFF") && &head[8..12] == b"WEBP",
        _ => false,
    }
}

fn run_dialog<T, F>(origin: &str, status: &'static str, f: F) -> Result<Option<T>, IpcError>
where
    F: FnOnce() -> Option<T> + std::panic::UnwindSafe,
{
    match std::panic::catch_unwind(f) {
        Ok(value) => Ok(value),
        Err(_) => Err(ipc_error_full(
            "dialog_open_failed",
            "네이티브 대화상자를 열지 못했습니다",
            "dialog_open",
            origin,
            status,
            true,
        )),
    }
}

#[tauri::command]
async fn chai_backend_info(
    window: tauri::WebviewWindow,
    chai: State<'_, Arc<Chai>>,
) -> Result<BackendInfo, IpcError> {
    let ctx = ensure_feature_origin(&window, chai.inner().as_ref())?;
    let chai = Arc::clone(chai.inner());
    let origin = ctx.origin;
    let status = ctx.backend_status;
    let joined = tauri::async_runtime::spawn_blocking(move || {
        let port = *chai.port.lock().unwrap();
        let alive = backend_child_alive(&chai);
        let healthy = alive && port != 0 && healthz(port);
        BackendInfo {
            port,
            origin: format!("http://127.0.0.1:{port}"),
            data_dir: chai.data_dir.display().to_string(),
            web_dir: chai.web_dir.display().to_string(),
            sidecar: chai.sidecar.display().to_string(),
            alive,
            healthy,
            log_tail: chai.log.lock().unwrap().clone(),
        }
    })
    .await;
    match joined {
        Ok(info) => Ok(info),
        Err(_) => Err(join_error(
            "backend_info_failed",
            "native_action",
            &origin,
            status,
            false,
        )),
    }
}

/// 셸 소유 로컬 복구 페이지 전용 상태 관찰. alive=프로세스 생존, healthy=/healthz 200.
#[tauri::command]
async fn chai_backend_status(
    window: tauri::WebviewWindow,
    chai: State<'_, Arc<Chai>>,
) -> Result<BackendStatus, IpcError> {
    let origin = ensure_recovery_origin(&window, chai.inner().as_ref())?;
    let chai = Arc::clone(chai.inner());
    let origin_err = origin.clone();
    let joined = tauri::async_runtime::spawn_blocking(move || {
        let port = *chai.port.lock().unwrap();
        let alive = backend_child_alive(&chai);
        let healthy = alive && port != 0 && healthz(port);
        BackendStatus {
            alive,
            port,
            healthy,
            log_tail: chai.log.lock().unwrap().clone(),
        }
    })
    .await;
    match joined {
        Ok(status) => Ok(status),
        Err(_) => Err(join_error(
            "backend_status_failed",
            "native_action",
            &origin_err,
            "unknown",
            false,
        )),
    }
}

/// 셸 소유 로컬 복구 페이지 전용 재시작. 같은 포트가 비어 있으면 재사용하고, 점유됐으면 새 포트를 쓴다.
/// 성공하면 셸이 새 Sidecar Origin으로 WebView를 실제 이동한다.
#[tauri::command]
async fn chai_restart_backend(
    window: tauri::WebviewWindow,
    chai: State<'_, Arc<Chai>>,
) -> Result<RestartOutcome, IpcError> {
    let local_origin = ensure_recovery_origin(&window, chai.inner().as_ref())?;
    let chai = Arc::clone(chai.inner());
    let origin_err = local_origin.clone();
    let origin_task = local_origin;
    let joined = tauri::async_runtime::spawn_blocking(move || {
        let origin_err = origin_task;
        let _restart_lock = chai.restart_lock.lock().unwrap();
        chai.restarting.store(true, Ordering::SeqCst);
        let _reset = ResetFlag(&chai.restarting);
        let old_port = *chai.port.lock().unwrap();
        stop_host(&chai);
        let port = start_host(&chai, Some(old_port)).map_err(|e| {
            ipc_error_full(
                "backend_restart_failed",
                e,
                "backend_start",
                &origin_err,
                "dead",
                false,
            )
        })?;
        let deadline = Instant::now() + Duration::from_secs(HEALTH_TIMEOUT_SECS);
        let mut healthy = false;
        while Instant::now() < deadline {
            if chai.shutting_down.load(Ordering::SeqCst) {
                stop_host(&chai);
                return Err(ipc_error_full(
                    "backend_restart_failed",
                    "앱 종료 중 재시작이 취소되었습니다",
                    "health_check",
                    &origin_err,
                    "dead",
                    false,
                ));
            }
            if healthz(port) {
                healthy = true;
                break;
            }
            std::thread::sleep(Duration::from_millis(250));
        }
        if !healthy {
            stop_host(&chai);
            return Err(ipc_error_full(
                "backend_restart_failed",
                format!("{port}에서 /healthz 응답 없음"),
                "health_check",
                &origin_err,
                "dead",
                false,
            ));
        }
        let origin = format!("http://127.0.0.1:{port}");
        let origin_changed = old_port != 0 && old_port != port;
        let navigated = origin
            .parse::<tauri::Url>()
            .map(|url| window.navigate(url).is_ok())
            .unwrap_or(false);
        if navigated {
            chai.recovery_shown.store(false, Ordering::SeqCst);
        }
        Ok(RestartOutcome {
            port,
            origin,
            origin_changed,
            navigated,
        })
    })
    .await;
    match joined {
        Ok(result) => result,
        Err(_) => Err(join_error(
            "backend_restart_failed",
            "backend_start",
            &origin_err,
            "dead",
            false,
        )),
    }
}

/// 데스크톱 워크스페이스 등록: 네이티브 폴더 선택 -> 절대 경로.
/// 경로 검증·등록은 호스트(`POST /v1/workspaces`)가 한다 — 셸은 선택만 한다.
/// FIX-01: OS 다이얼로그는 blocking 명령 스레드가 아니라 별도 스레드에서 연다.
#[tauri::command]
async fn chai_pick_folder(
    window: tauri::WebviewWindow,
    chai: State<'_, Arc<Chai>>,
) -> Result<Option<String>, IpcError> {
    let ctx = ensure_feature_origin(&window, chai.inner().as_ref())?;
    let origin = ctx.origin;
    let origin_err = origin.clone();
    let status = ctx.backend_status;
    let joined = tauri::async_runtime::spawn_blocking(move || {
        let picked = run_dialog(&origin, status, || {
            rfd::FileDialog::new().pick_folder()
        })?;
        Ok(picked.map(|path| path.display().to_string()))
    })
    .await;
    match joined {
        Ok(result) => result,
        Err(_) => Err(join_error(
            "dialog_open_failed",
            "dialog_open",
            &origin_err,
            status,
            false,
        )),
    }
}

/// 데스크톱 첨부: 네이티브 파일 선택 -> 검증된 첨부. 취소와 읽기/형식/크기 실패를 구분한다
/// (FIX-02: 이미지=base64, 텍스트=UTF-8 원문, 지원하지 않는 바이너리는 명시 거부).
#[tauri::command]
async fn chai_pick_attachment(
    window: tauri::WebviewWindow,
    chai: State<'_, Arc<Chai>>,
) -> Result<PickOutcome, IpcError> {
    let ctx = ensure_feature_origin(&window, chai.inner().as_ref())?;
    let origin = ctx.origin;
    let origin_err = origin.clone();
    let status = ctx.backend_status;
    let joined = tauri::async_runtime::spawn_blocking(move || {
        let picked = run_dialog(&origin, status, || {
            rfd::FileDialog::new().pick_file()
        })?;
        let Some(path) = picked else {
            return Ok(PickOutcome::Cancelled);
        };
        let name = path
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .ok_or_else(|| {
                ipc_error_full(
                    "read_failed",
                    "파일 이름을 읽지 못했습니다",
                    "read_validate",
                    &origin,
                    status,
                    true,
                )
            })?;
        let mime = mime_for(&name).ok_or_else(|| {
            ipc_error_full(
                "unsupported_type",
                "지원하지 않는 형식입니다",
                "read_validate",
                &origin,
                status,
                true,
            )
        })?;
        let meta = fs::metadata(&path).map_err(|_| {
            ipc_error_full(
                "read_failed",
                "파일 정보를 읽지 못했습니다",
                "read_validate",
                &origin,
                status,
                true,
            )
        })?;
        let is_image = mime.starts_with("image/");
        let limit = if is_image { IMAGE_LIMIT_BYTES } else { TEXT_LIMIT_BYTES };
        if meta.len() as usize > limit {
            return Err(ipc_error_full(
                "too_large",
                format!("허용 크기({limit}B)를 넘습니다"),
                "read_validate",
                &origin,
                status,
                true,
            ));
        }
        let bytes = fs::read(&path).map_err(|_| {
            ipc_error_full(
                "read_failed",
                "파일을 읽지 못했습니다",
                "read_validate",
                &origin,
                status,
                true,
            )
        })?;
        if is_image {
            if !image_matches(mime, &bytes) {
                return Err(ipc_error_full(
                    "invalid_image",
                    "실제 이미지 형식이 확장자와 다릅니다",
                    "read_validate",
                    &origin,
                    status,
                    true,
                ));
            }
            return Ok(PickOutcome::Picked {
                file: Attachment {
                    name,
                    mime: mime.to_string(),
                    bytes: bytes.len(),
                    data: base64::engine::general_purpose::STANDARD.encode(&bytes),
                    encoding: "base64",
                },
            });
        }
        if bytes.contains(&0) {
            return Err(ipc_error_full(
                "invalid_encoding",
                "텍스트가 아닙니다 (NUL 바이트 포함)",
                "read_validate",
                &origin,
                status,
                true,
            ));
        }
        let text = String::from_utf8(bytes).map_err(|_| {
            ipc_error_full(
                "invalid_encoding",
                "UTF-8 텍스트가 아닙니다",
                "read_validate",
                &origin,
                status,
                true,
            )
        })?;
        Ok(PickOutcome::Picked {
            file: Attachment {
                bytes: text.len(),
                name,
                mime: mime.to_string(),
                data: text,
                encoding: "utf-8",
            },
        })
    })
    .await;
    match joined {
        Ok(result) => result,
        Err(_) => Err(join_error(
            "dialog_open_failed",
            "dialog_open",
            &origin_err,
            status,
            false,
        )),
    }
}

/// 데스크톱 산출물 다운로드: 저장 경로 다이얼로그 -> 쓰기. 브라우저 다운로드 UI에 의존하지 않는다.
#[tauri::command]
async fn chai_save_attachment(
    window: tauri::WebviewWindow,
    chai: State<'_, Arc<Chai>>,
    name: String,
    data: String,
) -> Result<Option<String>, IpcError> {
    let ctx = ensure_feature_origin(&window, chai.inner().as_ref())?;
    let origin = ctx.origin;
    let origin_err = origin.clone();
    let status = ctx.backend_status;
    let joined = tauri::async_runtime::spawn_blocking(move || {
        let picked = run_dialog(&origin, status, || {
            rfd::FileDialog::new().set_file_name(&name).save_file()
        })?;
        let Some(path) = picked else {
            return Ok(None);
        };
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(data.as_bytes())
            .map_err(|_| {
                ipc_error_full(
                    "invalid_encoding",
                    "base64 디코딩 실패",
                    "write",
                    &origin,
                    status,
                    true,
                )
            })?;
        fs::write(&path, bytes).map_err(|_| {
            ipc_error_full(
                "write_failed",
                "쓰기 실패",
                "write",
                &origin,
                status,
                true,
            )
        })?;
        Ok(Some(path.display().to_string()))
    })
    .await;
    match joined {
        Ok(result) => result,
        Err(_) => Err(join_error(
            "native_task_failed",
            "write",
            &origin_err,
            status,
            false,
        )),
    }
}

/// 릴리스 문서·백업 절차에서 쓰는 '데이터 폴더 열기'.
#[tauri::command]
async fn chai_open_data_dir(
    window: tauri::WebviewWindow,
    chai: State<'_, Arc<Chai>>,
) -> Result<(), IpcError> {
    let ctx = ensure_feature_origin(&window, chai.inner().as_ref())?;
    let origin = ctx.origin;
    let origin_err = origin.clone();
    let status = ctx.backend_status;
    let dir = chai.data_dir.display().to_string();
    let joined = tauri::async_runtime::spawn_blocking(move || {
        #[cfg(target_os = "macos")]
        let spawned = Command::new("open").arg(&dir).status();
        #[cfg(target_os = "windows")]
        let spawned = Command::new("explorer").arg(&dir).status();
        #[cfg(all(unix, not(target_os = "macos")))]
        let spawned = Command::new("xdg-open").arg(&dir).status();
        spawned.map(|_| ()).map_err(|_| {
            ipc_error_full(
                "open_failed",
                "폴더 열기 실패",
                "native_action",
                &origin,
                status,
                false,
            )
        })
    })
    .await;
    match joined {
        Ok(result) => result,
        Err(_) => Err(join_error(
            "open_failed",
            "native_action",
            &origin_err,
            status,
            false,
        )),
    }
}

// ------------------------------------------------------------------ 부팅

/// MD-P02: `portable.flag` next to the executable (or MICRO_PORTABLE=1) -> `<exe dir>/data`.
fn portable_data_dir() -> Option<PathBuf> {
    let exe_dir = std::env::current_exe().ok()?.parent()?.to_path_buf();
    let forced = matches!(std::env::var("MICRO_PORTABLE").as_deref(), Ok("1") | Ok("true") | Ok("yes"));
    if forced || exe_dir.join("portable.flag").is_file() {
        Some(exe_dir.join("data"))
    } else {
        None
    }
}

fn main() {
    let app = tauri::Builder::default()
        .setup(|app| {
            // MD-P02: portable mode keeps all data next to the executable (portable.flag beside the exe).
            let data_dir = match portable_data_dir() {
                Some(dir) => dir,
                None => app
                    .path()
                    .app_data_dir()
                    .map_err(|e| format!("app_data_dir 오류: {e}"))?,
            };
            fs::create_dir_all(&data_dir).map_err(|e| format!("데이터 폴더 생성 실패: {e}"))?;
            let sidecar = sidecar_path(app.handle())?;
            let web_dir = web_dir_path(app.handle())?;
            let window = app
                .get_webview_window("main")
                .ok_or_else(|| "main 윈도우 없음".to_string())?;
            let shell_origin = window
                .url()
                .ok()
                .map(|url| origin_of(&url))
                .filter(|origin| is_shell_origin(origin))
                .unwrap_or_else(default_shell_origin);
            let chai = Arc::new(Chai {
                child: Mutex::new(None),
                stdin: Mutex::new(None),
                port: Mutex::new(0),
                log: Arc::new(Mutex::new(Vec::new())),
                data_dir,
                web_dir,
                sidecar,
                shell_origin: Mutex::new(Some(shell_origin)),
                restart_lock: Mutex::new(()),
                restarting: AtomicBool::new(false),
                recovery_shown: AtomicBool::new(false),
                shutting_down: AtomicBool::new(false),
            });
            let port = start_host(&chai, None)?;
            app.manage(Arc::clone(&chai));

            let startup_window = window.clone();
            let startup_chai = Arc::clone(&chai);
            std::thread::spawn(move || {
                let deadline = Instant::now() + Duration::from_secs(HEALTH_TIMEOUT_SECS);
                while Instant::now() < deadline {
                    if startup_chai.shutting_down.load(Ordering::SeqCst) {
                        return;
                    }
                    if healthz(port) {
                        if let Ok(url) = format!("http://127.0.0.1:{port}/").parse::<tauri::Url>() {
                            if startup_window.navigate(url).is_ok() {
                                startup_chai.recovery_shown.store(false, Ordering::SeqCst);
                                return;
                            }
                        }
                        show_recovery(&startup_window, &startup_chai);
                        return;
                    }
                    if !backend_child_alive(&startup_chai) {
                        show_recovery(&startup_window, &startup_chai);
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(200));
                }
                show_recovery(&startup_window, &startup_chai);
            });

            let monitor_window = window.clone();
            let monitor_chai = Arc::clone(&chai);
            std::thread::spawn(move || loop {
                std::thread::sleep(Duration::from_millis(400));
                if monitor_chai.shutting_down.load(Ordering::SeqCst) {
                    return;
                }
                if !backend_child_alive(&monitor_chai)
                    && !monitor_chai.restarting.load(Ordering::SeqCst)
                {
                    show_recovery(&monitor_window, &monitor_chai);
                }
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            chai_backend_info,
            chai_backend_status,
            chai_restart_backend,
            chai_pick_folder,
            chai_pick_attachment,
            chai_save_attachment,
            chai_open_data_dir
        ])
        .build(tauri::generate_context!())
        .expect("Micro Agent 데스크톱 셸 빌드 실패");

    app.run(|app_handle, event| {
        if let tauri::RunEvent::Exit = event {
            if let Some(chai) = app_handle.try_state::<Arc<Chai>>() {
                chai.shutting_down.store(true, Ordering::SeqCst);
                stop_host(chai.inner().as_ref());
            }
        }
    });
}
