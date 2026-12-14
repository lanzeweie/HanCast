//! 更新渠道判定：单包双渠，运行时决定走 GitHub 还是 Microsoft Store。
//!
//! 判定在进程内只算一次（`OnceLock`）。宁可漏判回退 GitHub，也绝不把非商店版
//! 误判进商店通道——商店版不查询 GitHub，误判会让用户永久收不到更新。
//!
//! 三步短路链：
//! 1. Win32 包身份（`GetCurrentPackageFullName`）：无包即绿色包 / Inno 安装包 /
//!    开发态，直接走 GitHub，不触发任何 WinRT 激活。
//! 2. `Identity.Name` 与官方一致。
//! 3. `PackageSignatureKind::Store`（值 3）：自签名侧载 MSIX（Developer / Enterprise）
//!    在这一步被拦下，回退 GitHub。

use std::sync::OnceLock;

/// MSIX 清单里的官方 Identity.Name。
pub const IDENTITY_NAME: &str = "553787E6.HanCast";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum UpdateChannel {
    Github,
    Store,
    Off,
}

impl UpdateChannel {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Github => "github",
            Self::Store => "store",
            Self::Off => "off",
        }
    }
}

/// 包身份与更新渠道分开缓存：环境变量只覆盖渠道，不影响包身份。
#[derive(Clone, Copy)]
struct RuntimeIdentity {
    has_msix_identity: bool,
    channel: UpdateChannel,
}

static IDENTITY: OnceLock<RuntimeIdentity> = OnceLock::new();

fn identity() -> RuntimeIdentity {
    *IDENTITY.get_or_init(detect_runtime_identity)
}

/// 是否以 MSIX 包身份运行。
///
/// 只由 Win32 包身份决定，不受 `HANCAST_UPDATE_CHANNEL` 覆盖：开机自启据此在
/// StartupTask 与注册表之间二选一——侧载 MSIX 虽然更新走 GitHub，自启仍须走
/// StartupTask。
pub fn has_msix_identity() -> bool {
    identity().has_msix_identity
}

pub fn channel() -> UpdateChannel {
    identity().channel
}

pub fn is_store_build() -> bool {
    channel() == UpdateChannel::Store
}

/// 调试覆盖：仅环境变量，不向普通用户暴露关闭更新的开关。
fn channel_override() -> Option<UpdateChannel> {
    let raw = std::env::var("HANCAST_UPDATE_CHANNEL").ok()?;
    match raw.trim().to_ascii_lowercase().as_str() {
        "" => None,
        "store" => Some(UpdateChannel::Store),
        "github" => Some(UpdateChannel::Github),
        "off" => Some(UpdateChannel::Off),
        other => {
            eprintln!("[Update] 忽略非法的 HANCAST_UPDATE_CHANNEL={other}");
            None
        }
    }
}

#[cfg(not(target_os = "windows"))]
fn detect_runtime_identity() -> RuntimeIdentity {
    RuntimeIdentity {
        has_msix_identity: false,
        channel: channel_override().unwrap_or(UpdateChannel::Github),
    }
}

#[cfg(target_os = "windows")]
fn detect_runtime_identity() -> RuntimeIdentity {
    use windows::Win32::Storage::Packaging::Appx::GetCurrentPackageFullName;

    // 1. Win32 包身份快速短路：15700 = APPMODEL_ERROR_NO_PACKAGE。
    // 有包时传空缓冲返回 122（ERROR_INSUFFICIENT_BUFFER），同样视为有包。
    let mut length = 0u32;
    let code = unsafe { GetCurrentPackageFullName(&mut length, None) }.0;
    let has_package = code == 0 || code == 122;

    if let Some(channel) = channel_override() {
        return RuntimeIdentity {
            has_msix_identity: has_package,
            channel,
        };
    }
    if !has_package {
        return RuntimeIdentity {
            has_msix_identity: false,
            channel: UpdateChannel::Github,
        };
    }

    // 2/3. 身份名与商店签名；任一步失败都回退 GitHub。
    RuntimeIdentity {
        has_msix_identity: true,
        channel: if store_signature_matches() {
            UpdateChannel::Store
        } else {
            UpdateChannel::Github
        },
    }
}

#[cfg(target_os = "windows")]
fn store_signature_matches() -> bool {
    use windows::ApplicationModel::{Package, PackageSignatureKind};

    let package = match Package::Current() {
        Ok(package) => package,
        Err(e) => {
            eprintln!("[Update] 读取包身份失败，回退 GitHub: {e}");
            return false;
        }
    };

    // 2. 清单身份核对
    let name_ok = match package.Id().and_then(|id| id.Name()) {
        Ok(name) => name.to_string_lossy().eq_ignore_ascii_case(IDENTITY_NAME),
        Err(e) => {
            eprintln!("[Update] 读取包名失败，回退 GitHub: {e}");
            false
        }
    };
    if !name_ok {
        eprintln!("[Update] 包身份与官方 Identity.Name 不一致，回退 GitHub");
        return false;
    }

    // 3. 商店签名核对：Developer(1) / Enterprise(2) 的侧载包在这里被拦下
    match package.SignatureKind() {
        Ok(kind) if kind == PackageSignatureKind::Store => true,
        Ok(kind) => {
            eprintln!("[Update] 非商店签名（kind={}），回退 GitHub", kind.0);
            false
        }
        Err(e) => {
            eprintln!("[Update] 读取签名类型失败，回退 GitHub: {e}");
            false
        }
    }
}

// ── Microsoft Store 更新查询 ──

use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager};

/// 商店产品 ID（Partner Center 分配），用于拉起商店详情页。
pub const STORE_PRODUCT_ID: &str = "9NK1XWPG6HD5";

/// 单次商店查询结果。
///
/// `has_update` 的唯一判据是更新列表非空——`StorePackageUpdate.package.id.version`
/// 返回的是本地已安装版本，不能拿来和当前版本比大小。
#[derive(Debug, Clone, Copy)]
pub struct StoreCheckOutcome {
    pub has_update: bool,
    pub mandatory: bool,
}

#[derive(Debug, Clone)]
pub enum StoreCheckError {
    WinRt(u32),
    Timeout,
    #[allow(dead_code)] // 仅非 Windows 分支构造
    WrongChannel,
    NoWindow(String),
    Join(String),
}

impl StoreCheckError {
    /// 32 位十六进制 HRESULT，写日志与前端提示共用。
    pub fn hresult(&self) -> Option<String> {
        match self {
            Self::WinRt(code) => Some(format!("0x{code:08X}")),
            _ => None,
        }
    }

    pub fn message(&self) -> String {
        match self {
            Self::WinRt(code) => format!("商店查询失败 0x{code:08X}"),
            Self::Timeout => "商店查询超时".to_string(),
            Self::WrongChannel => "当前不是商店渠道".to_string(),
            Self::NoWindow(e) | Self::Join(e) => e.clone(),
        }
    }
}

/// 连续失败计数与"同一版本只兜底提醒一次"的落盘状态。
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct UpdateState {
    #[serde(default)]
    pub store_consecutive_failures: u32,
    #[serde(default)]
    pub last_store_hresult: Option<String>,
    #[serde(default)]
    pub store_fallback_notified_version: Option<String>,
}

pub struct UpdateStateStore {
    path: PathBuf,
}

/// 启动自动检查与设置页手动检查可能并发，状态文件串行写，避免临时文件互相覆盖。
static STATE_FILE_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

impl UpdateStateStore {
    pub fn new(_app: &AppHandle) -> Self {
        // 与 Python 端共用 %APPDATA%\HanCast；不要用 app_data_dir()，它会再拼一层 bundle id
        let path = crate::hancast_data_dir().join("update_state.json");
        Self { path }
    }

    pub fn load(&self) -> UpdateState {
        std::fs::read_to_string(&self.path)
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
            .unwrap_or_default()
    }

    /// 原子写：先建目录、写临时文件再 rename。失败只记日志，绝不阻塞更新流程。
    pub fn save(&self, state: &UpdateState) {
        let Ok(text) = serde_json::to_string_pretty(state) else {
            return;
        };
        let _guard = STATE_FILE_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(parent) = self.path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let tmp = self.path.with_extension("json.tmp");
        if std::fs::write(&tmp, text).is_err() || std::fs::rename(&tmp, &self.path).is_err() {
            eprintln!("[Update] 无法写入更新状态文件: {}", self.path.display());
        }
    }
}

/// 查询商店更新：10 秒超时后主动 Cancel，避免 InstallService 冷启动卡死托盘。
pub async fn check_store_update(app: &AppHandle) -> Result<StoreCheckOutcome, StoreCheckError> {
    let handle = app.clone();
    tauri::async_runtime::spawn_blocking(move || store_query_blocking(&handle))
        .await
        .map_err(|e| StoreCheckError::Join(e.to_string()))?
}

#[cfg(not(target_os = "windows"))]
fn store_query_blocking(_app: &AppHandle) -> Result<StoreCheckOutcome, StoreCheckError> {
    Err(StoreCheckError::WrongChannel)
}

#[cfg(target_os = "windows")]
fn store_query_blocking(app: &AppHandle) -> Result<StoreCheckOutcome, StoreCheckError> {
    // HWND 的裸指针不是 Send，跨线程只传地址值，线程内重建句柄。
    let raw = main_window_hwnd(app)?;
    // StoreContext 要求 STA + 本进程窗口句柄：专开一条 STA 线程，
    // 既满足绑定要求，又不阻塞 UI 消息泵。
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let _ = tx.send(store_query_on_sta(raw));
    });
    rx.recv_timeout(Duration::from_secs(12))
        .map_err(|_| StoreCheckError::Timeout)?
}

#[cfg(target_os = "windows")]
fn main_window_hwnd(app: &AppHandle) -> Result<isize, StoreCheckError> {
    let window = app
        .get_webview_window("main")
        .ok_or_else(|| StoreCheckError::NoWindow("主窗口尚未创建".to_string()))?;
    // tauri 内部用 windows 0.61 的 HWND，这里只取裸指针地址，线程内重建 0.62 的句柄。
    let raw = window
        .hwnd()
        .map_err(|e| StoreCheckError::NoWindow(e.to_string()))?
        .0;
    Ok(raw as isize)
}

#[cfg(target_os = "windows")]
fn store_query_on_sta(hwnd_raw: isize) -> Result<StoreCheckOutcome, StoreCheckError> {
    use windows::Services::Store::StoreContext;
    use windows::Win32::Foundation::HWND;
    use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};
    use windows::Win32::UI::Shell::IInitializeWithWindow;
    use windows::core::Interface;

    struct ComGuard;
    impl Drop for ComGuard {
        fn drop(&mut self) {
            unsafe { CoUninitialize() };
        }
    }

    let hr = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
    if hr.is_err() {
        return Err(StoreCheckError::WinRt(hr.0 as u32));
    }
    let _guard = ComGuard;

    let hwnd = HWND(hwnd_raw as *mut core::ffi::c_void);
    let context =
        StoreContext::GetDefault().map_err(|e| StoreCheckError::WinRt(e.code().0 as u32))?;
    let init: IInitializeWithWindow = context
        .cast()
        .map_err(|e| StoreCheckError::WinRt(e.code().0 as u32))?;
    unsafe { init.Initialize(hwnd) }.map_err(|e| StoreCheckError::WinRt(e.code().0 as u32))?;

    let operation = context
        .GetAppAndOptionalStorePackageUpdatesAsync()
        .map_err(|e| StoreCheckError::WinRt(e.code().0 as u32))?;
    let cancel = operation.clone();

    // 10 秒超时后主动 Cancel，避免 InstallService 冷启动把托盘卡死。
    let updates = poll_operation(operation, move || {
        let _ = cancel.Cancel();
    })?;

    let count = updates
        .Size()
        .map_err(|e| StoreCheckError::WinRt(e.code().0 as u32))?;
    let mut mandatory = false;
    for index in 0..count {
        if let Ok(update) = updates.GetAt(index) {
            if update.Mandatory().unwrap_or(false) {
                mandatory = true;
            }
        }
    }

    Ok(StoreCheckOutcome {
        has_update: count > 0,
        mandatory,
    })
}

/// 轮询 WinRT 异步操作，10 秒未完成则调用 `on_timeout` 取消。
///
/// `IAsyncOperation` 只实现 `IntoFuture`，在专用 STA 线程里用最小 poll 循环等待，
/// 不引入额外运行时，也不阻塞 UI 消息泵。
#[cfg(target_os = "windows")]
fn poll_operation<T>(
    operation: windows_future::IAsyncOperation<T>,
    on_timeout: impl FnOnce(),
) -> Result<T, StoreCheckError>
where
    T: windows::core::RuntimeType,
{
    use std::future::{Future, IntoFuture};
    use std::task::{Context, Poll, Wake, Waker};

    struct NoopWake;
    impl Wake for NoopWake {
        fn wake(self: std::sync::Arc<Self>) {}
    }

    let waker = Waker::from(std::sync::Arc::new(NoopWake));
    let mut context = Context::from_waker(&waker);
    let mut future = std::pin::pin!(operation.into_future());
    let deadline = Instant::now() + Duration::from_secs(10);

    loop {
        match future.as_mut().poll(&mut context) {
            Poll::Ready(result) => {
                return result.map_err(|e| StoreCheckError::WinRt(e.code().0 as u32));
            }
            Poll::Pending => {
                if Instant::now() >= deadline {
                    on_timeout();
                    return Err(StoreCheckError::Timeout);
                }
                // STA 线程必须泵消息：WinRT 的完成回调可能投递到本套间的隐藏窗口，
                // 只 sleep 会让操作永远等不到完成。
                pump_messages();
                std::thread::sleep(Duration::from_millis(20));
            }
        }
    }
}

/// 清空当前线程的 Win32 消息队列（STA 等待 WinRT 完成回调时用）。
#[cfg(target_os = "windows")]
fn pump_messages() {
    use windows::Win32::UI::WindowsAndMessaging::{
        DispatchMessageW, PeekMessageW, TranslateMessage, MSG, PM_REMOVE,
    };

    unsafe {
        let mut message = MSG::default();
        while PeekMessageW(&mut message, None, 0, 0, PM_REMOVE).as_bool() {
            let _ = TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
}

/// 拉起商店详情页：优先 `ms-windows-store://` 协议，失败回退网页。
/// tauri-plugin-shell 的默认 scope 只放行 http(s)/mailto/tel，所以必须走这里。
pub async fn open_store_page_impl() -> Result<&'static str, String> {
    #[cfg(target_os = "windows")]
    {
        use windows::Foundation::Uri;
        use windows::System::{LaunchQuerySupportStatus, LaunchQuerySupportType, Launcher};
        use windows::core::HSTRING;

        let protocol = Uri::CreateUri(&HSTRING::from(format!(
            "ms-windows-store://pdp/?ProductId={STORE_PRODUCT_ID}"
        )))
        .map_err(|e| e.to_string())?;

        if let Ok(support_op) = Launcher::QueryUriSupportAsync(&protocol, LaunchQuerySupportType::Uri)
        {
            if let Ok(support) = support_op.await {
                if support == LaunchQuerySupportStatus::Available {
                    if let Ok(launch_op) = Launcher::LaunchUriAsync(&protocol) {
                        if matches!(launch_op.await, Ok(true)) {
                            return Ok("protocol");
                        }
                    }
                }
            }
        }

        let web = Uri::CreateUri(&HSTRING::from(format!(
            "https://apps.microsoft.com/detail/{STORE_PRODUCT_ID}"
        )))
        .map_err(|e| e.to_string())?;
        let launched = Launcher::LaunchUriAsync(&web)
            .map_err(|e| e.to_string())?
            .await
            .map_err(|e| e.to_string())?;
        if launched {
            Ok("web")
        } else {
            // 系统没能拉起浏览器：交给前端 window.open 兜底
            Err("无法打开微软商店页面".to_string())
        }
    }

    #[cfg(not(target_os = "windows"))]
    {
        Err("仅 Windows 商店版支持".to_string())
    }
}
