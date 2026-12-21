mod sidecar;
mod update;

use serde::{Deserialize, Serialize};
use sidecar::SidecarManager;
use std::sync::{Arc, Mutex};
use std::fs;
use std::path::PathBuf;
use tauri::{
    menu::{CheckMenuItemBuilder, MenuBuilder, MenuItemBuilder},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    Emitter, Manager, State,
};
use tauri_plugin_autostart::ManagerExt;
use tauri_plugin_clipboard_manager::ClipboardExt;
use chrono::Local;

#[cfg(target_os = "windows")]
use windows::{
    ApplicationModel::{StartupTask, StartupTaskState},
    core::HSTRING,
};

/// 窗口配置数据结构
#[derive(Debug, Serialize, Deserialize, Clone)]
struct WindowConfig {
    /// 窗口宽度
    width: f64,
    /// 窗口高度
    height: f64,
}

impl Default for WindowConfig {
    /// 无历史记录（配置文件缺失/损坏）时的哨兵值：宽高为 0。
    /// 0 表示「从未记录过尺寸」，启动时回落到 tauri.conf 的逻辑默认尺寸；
    /// 不能在这里写死像素值，因为不同的系统缩放档位下同一数值对应的实际大小不同。
    fn default() -> Self {
        Self {
            width: 0.0,
            height: 0.0,
        }
    }
}

/// 窗口配置状态（用于防抖）
#[derive(Clone)]
struct WindowConfigState {
    config: Arc<Mutex<WindowConfig>>,
    config_path: PathBuf,
    save_timer: Arc<Mutex<Option<tauri::async_runtime::JoinHandle<()>>>>,
}

impl WindowConfigState {
    /// 加载配置文件
    fn load(config_path: &PathBuf) -> Self {
        let config = if config_path.exists() {
            match std::fs::read_to_string(config_path) {
                Ok(content) => serde_json::from_str(&content).unwrap_or_default(),
                Err(_) => WindowConfig::default(),
            }
        } else {
            WindowConfig::default()
        };

        Self {
            config: Arc::new(Mutex::new(config)),
            config_path: config_path.clone(),
            save_timer: Arc::new(Mutex::new(None)),
        }
    }

    /// 更新配置并触发延迟保存（使用后台线程实现防抖）
    fn update_and_save(&self, new_config: WindowConfig) {
        // 更新内存中的配置
        {
            let mut config = self.config.lock().unwrap();
            *config = new_config;
        }

        // 取消之前的保存任务
        {
            let mut timer = self.save_timer.lock().unwrap();
            if let Some(handle) = timer.take() {
                handle.abort();
            }
        }

        // 启动新的延迟保存任务（500ms 防抖）
        let config_ref = self.config.clone();
        let path = self.config_path.clone();
        let timer_ref = self.save_timer.clone();

        let handle = tauri::async_runtime::spawn(async move {
            tokio::time::sleep(std::time::Duration::from_millis(500)).await;

            let config = config_ref.lock().unwrap().clone();
            if let Ok(json) = serde_json::to_string_pretty(&config) {
                if let Some(parent) = path.parent() {
                    let _ = std::fs::create_dir_all(parent);
                }
                let _ = std::fs::write(&path, json);
            }

            // 清除定时器引用
            let mut timer = timer_ref.lock().unwrap();
            *timer = None;
        });

        // 保存新的定时器句柄
        let mut timer = self.save_timer.lock().unwrap();
        *timer = Some(handle);
    }

    /// 获取当前配置
    fn get_config(&self) -> WindowConfig {
        self.config.lock().unwrap().clone()
    }
}

/// 当前投屏 URL 缓存（供托盘菜单使用）
struct CastUrlState {
    url: Arc<Mutex<String>>,
}

/// 应用数据目录 —— 与 Python 端 `utils/config.py`、`utils/logger.py` 使用同一处
///
/// Windows: %APPDATA%\HanCast
/// macOS:   ~/Library/Application Support/HanCast
/// Linux:   ~/.config/hancast
///
/// 日志、窗口尺寸等所有运行时数据都必须落在这里。
/// 不要改用 Tauri 的 `app_data_dir()`：它会再拼一层 bundle identifier，
/// 使同一个应用出现两套数据目录、两个 hancast.log。
fn hancast_data_dir() -> PathBuf {
    if cfg!(target_os = "windows") {
        return PathBuf::from(std::env::var("APPDATA").unwrap_or_default()).join("HanCast");
    }

    let home = PathBuf::from(std::env::var("HOME").unwrap_or_default());
    if cfg!(target_os = "macos") {
        return home.join("Library").join("Application Support").join("HanCast");
    }
    home.join(".config").join("hancast")
}

/// 会话日志：写入与 sidecar 共用的 hancast.log，同时输出到 stderr
struct SessionLogger {
    path: PathBuf,
}

impl SessionLogger {
    fn new(log_dir: &std::path::Path) -> Self {
        fs::create_dir_all(log_dir).ok();
        let path = log_dir.join("hancast.log");
        // 追加写入：同一个 hancast.log 由 sidecar 的 RotatingFileHandler 一并维护，
        // 启动时清空会抹掉 Python 侧已写入的历史日志。
        Self { path }
    }

    fn log(&self, msg: &str) {
        let ts = Local::now().format("%Y-%m-%d %H:%M:%S");
        let line = format!("[{}] {}\n", ts, msg);
        eprint!("{}", line);
        fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)
            .and_then(|mut f| {
                use std::io::Write;
                f.write_all(line.as_bytes())
            })
            .ok();
    }
}

#[tauri::command]
fn minimize_window(window: tauri::Window) {
    window.minimize().ok();
}

#[tauri::command]
fn close_window(window: tauri::Window) {
    // Hide to tray instead of closing
    window.hide().ok();
}

/// 显示主窗口并尽量置顶。
/// Linux 下 tao 的 set_focus 会检查窗口当前可见/最小化状态，show()/unminimize()
/// 是异步入队，紧跟着调用 set_focus 常被直接跳过，结果窗口只显示不置顶；
/// 因此 Linux 下延迟到 GTK 状态稳定后再聚焦，并临时置顶一次把窗口提到最前。
fn show_main_window(app: &tauri::AppHandle) {
    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    let _ = window.show();
    let _ = window.unminimize();
    let _ = window.set_focus();

    #[cfg(target_os = "linux")]
    {
        let window = window.clone();
        tauri::async_runtime::spawn(async move {
            tokio::time::sleep(std::time::Duration::from_millis(150)).await;
            let _ = window.set_always_on_top(true);
            let _ = window.set_focus();
            tokio::time::sleep(std::time::Duration::from_millis(150)).await;
            let _ = window.set_always_on_top(false);
        });
    }
}

// ── Device management ──

#[tauri::command]
async fn get_devices(sidecar: State<'_, SidecarManager>) -> Result<serde_json::Value, String> {
    sidecar.send_command("get_devices", serde_json::json!({})).await
}

#[tauri::command]
async fn refresh_devices(sidecar: State<'_, SidecarManager>) -> Result<serde_json::Value, String> {
    sidecar.send_command("refresh_devices", serde_json::json!({})).await
}

#[tauri::command]
async fn set_default_device(sidecar: State<'_, SidecarManager>, id: String) -> Result<(), String> {
    sidecar
        .send_command("set_default_device", serde_json::json!({"id": id}))
        .await?;
    Ok(())
}

#[tauri::command]
async fn rename_device(
    sidecar: State<'_, SidecarManager>,
    id: String,
    name: String,
) -> Result<(), String> {
    sidecar
        .send_command("rename_device", serde_json::json!({"id": id, "name": name}))
        .await?;
    Ok(())
}

#[tauri::command]
async fn remove_device(sidecar: State<'_, SidecarManager>, id: String) -> Result<(), String> {
    sidecar
        .send_command("remove_device", serde_json::json!({"id": id}))
        .await?;
    Ok(())
}

#[tauri::command]
async fn hide_device(sidecar: State<'_, SidecarManager>, id: String) -> Result<(), String> {
    sidecar
        .send_command("hide_device", serde_json::json!({"id": id}))
        .await?;
    Ok(())
}

// ── Media parsing ──
// Frontend has two separate commands; Python has one `parse_media` with type param.

#[tauri::command]
async fn parse_media_file(
    sidecar: State<'_, SidecarManager>,
    file_path: String,
) -> Result<serde_json::Value, String> {
    sidecar
        .send_command(
            "parse_media",
            serde_json::json!({"type": "file", "path": file_path}),
        )
        .await
}

#[tauri::command]
async fn parse_media_url(
    sidecar: State<'_, SidecarManager>,
    url: String,
) -> Result<serde_json::Value, String> {
    sidecar
        .send_command(
            "parse_media",
            serde_json::json!({"type": "url", "url": url}),
        )
        .await
}

#[tauri::command]
async fn resolve_bilibili(
    sidecar: State<'_, SidecarManager>,
    url: String,
) -> Result<serde_json::Value, String> {
    sidecar
        .send_command("resolve_bilibili", serde_json::json!({"url": url}))
        .await
}

// ── Cast control ──

#[tauri::command]
async fn start_cast(
    sidecar: State<'_, SidecarManager>,
    device_id: String,
    media_uri: String,
) -> Result<(), String> {
    sidecar
        .send_command(
            "start_cast",
            serde_json::json!({"device_id": device_id, "media_uri": media_uri}),
        )
        .await?;
    Ok(())
}

#[tauri::command]
async fn stop_cast(
    sidecar: State<'_, SidecarManager>,
    device_id: Option<String>,
) -> Result<(), String> {
    sidecar
        .send_command("stop_cast", serde_json::json!({"device_id": device_id}))
        .await?;
    Ok(())
}

#[tauri::command]
async fn pause_cast(
    sidecar: State<'_, SidecarManager>,
    device_id: Option<String>,
) -> Result<(), String> {
    sidecar
        .send_command("pause_cast", serde_json::json!({"device_id": device_id}))
        .await?;
    Ok(())
}

#[tauri::command]
async fn resume_cast(
    sidecar: State<'_, SidecarManager>,
    device_id: Option<String>,
) -> Result<(), String> {
    sidecar
        .send_command("resume_cast", serde_json::json!({"device_id": device_id}))
        .await?;
    Ok(())
}

#[tauri::command]
async fn seek_cast(
    sidecar: State<'_, SidecarManager>,
    position: String,
    device_id: Option<String>,
) -> Result<(), String> {
    sidecar
        .send_command(
            "seek_cast",
            serde_json::json!({"position": position, "device_id": device_id}),
        )
        .await?;
    Ok(())
}

#[tauri::command]
async fn get_cast_state(
    sidecar: State<'_, SidecarManager>,
    device_id: Option<String>,
) -> Result<serde_json::Value, String> {
    sidecar
        .send_command("get_cast_state", serde_json::json!({"device_id": device_id}))
        .await
}

#[tauri::command]
async fn get_cast_url(
    sidecar: State<'_, SidecarManager>,
    device_id: Option<String>,
) -> Result<serde_json::Value, String> {
    sidecar
        .send_command("get_cast_url", serde_json::json!({"device_id": device_id}))
        .await
}

#[tauri::command]
async fn set_volume(
    sidecar: State<'_, SidecarManager>,
    volume: u32,
    device_id: Option<String>,
) -> Result<u32, String> {
    let result = sidecar
        .send_command(
            "set_volume",
            serde_json::json!({"volume": volume, "device_id": device_id}),
        )
        .await?;
    Ok(result.as_u64().unwrap_or(volume as u64) as u32)
}

#[tauri::command]
async fn set_mute(
    sidecar: State<'_, SidecarManager>,
    muted: bool,
    device_id: Option<String>,
) -> Result<(), String> {
    sidecar
        .send_command(
            "set_mute",
            serde_json::json!({"muted": muted, "device_id": device_id}),
        )
        .await?;
    Ok(())
}

// ── Settings ──

#[tauri::command]
async fn get_settings(sidecar: State<'_, SidecarManager>) -> Result<serde_json::Value, String> {
    sidecar.send_command("get_settings", serde_json::json!({})).await
}

#[tauri::command]
async fn save_settings(
    sidecar: State<'_, SidecarManager>,
    settings: serde_json::Value,
) -> Result<(), String> {
    sidecar
        .send_command("save_settings", serde_json::json!({"settings": settings}))
        .await?;
    Ok(())
}

// ── Update Check ──

/// 更新检查的诊断日志：同时进 hancast.log 与 stderr。
fn log_update(app: &tauri::AppHandle, message: &str) {
    eprintln!("[Update] {message}");
    if let Some(logger) = app.try_state::<SessionLogger>() {
        logger.log(message);
    }
}

/// 按渠道分派更新检查。`manual` 区分手动（失败要给出路）与启动自动检查（失败静默）。
async fn dispatch_update_check(
    app: &tauri::AppHandle,
    sidecar: &SidecarManager,
    current_version: &str,
    force: bool,
    manual: bool,
) -> serde_json::Value {
    use update::{UpdateChannel, UpdateStateStore};

    let empty = |channel: &str, error: Option<String>, hresult: Option<String>| {
        serde_json::json!({
            "channel": channel,
            "has_update": false,
            "current": current_version,
            "latest": serde_json::Value::Null,
            "url": "",
            "body": "",
            "mandatory": false,
            "is_fallback": false,
            "error": error,
            "hresult": hresult,
        })
    };

    match update::channel() {
        // 仅调试环境变量会走到这里
        UpdateChannel::Off => empty("off", None, None),

        UpdateChannel::Store => {
            let store = UpdateStateStore::new(app);
            let mut state = store.load();
            match update::check_store_update(app).await {
                Ok(outcome) => {
                    // 任何一次成功都清零；原本为 0 就不写盘
                    if state.store_consecutive_failures != 0 || state.last_store_hresult.is_some() {
                        state.store_consecutive_failures = 0;
                        state.last_store_hresult = None;
                        store.save(&state);
                    }
                    serde_json::json!({
                        "channel": "store",
                        "has_update": outcome.has_update,
                        "current": current_version,
                        "latest": serde_json::Value::Null,
                        "url": "",
                        "body": "",
                        "mandatory": outcome.mandatory,
                        "is_fallback": false,
                        "error": serde_json::Value::Null,
                        "hresult": serde_json::Value::Null,
                    })
                }
                Err(e) => {
                    let hresult = e.hresult();
                    log_update(
                        app,
                        &format!(
                            "商店更新查询失败：{}（HRESULT {}）",
                            e.message(),
                            hresult.as_deref().unwrap_or("无")
                        ),
                    );
                    if manual {
                        // 手动检查失败不计入自动降级阈值，前端据此显示「打开微软商店」出口
                        return empty("store", Some("store_check_failed".to_string()), hresult);
                    }
                    state.store_consecutive_failures =
                        state.store_consecutive_failures.saturating_add(1);
                    state.last_store_hresult = hresult.clone();
                    store.save(&state);
                    if state.store_consecutive_failures < 5 {
                        return empty("store", None, hresult);
                    }
                    // 连续失败兜底：借道 GitHub 探测一次，防永久锁死旧版
                    let probe = sidecar
                        .send_command(
                            "check_update",
                            serde_json::json!({
                                "current_version": current_version,
                                "sources": ["github"],
                                "force": true,
                            }),
                        )
                        .await;
                    let Ok(result) = probe else {
                        return empty("store", None, hresult);
                    };
                    let has_update = result
                        .get("has_update")
                        .and_then(|v| v.as_bool())
                        .unwrap_or(false);
                    let latest = result.get("latest").and_then(|v| v.as_str()).unwrap_or("");
                    // 同一新版本最多提醒 1 次
                    if has_update
                        && !latest.is_empty()
                        && state.store_fallback_notified_version.as_deref() != Some(latest)
                    {
                        state.store_fallback_notified_version = Some(latest.to_string());
                        store.save(&state);
                        return serde_json::json!({
                            "channel": "store",
                            "has_update": true,
                            "current": current_version,
                            "latest": latest,
                            "url": "",
                            "body": "",
                            "mandatory": false,
                            "is_fallback": true,
                            "error": serde_json::Value::Null,
                            "hresult": hresult,
                        });
                    }
                    empty("store", None, hresult)
                }
            }
        }

        UpdateChannel::Github => {
            match sidecar
                .send_command(
                    "check_update",
                    serde_json::json!({
                        "current_version": current_version,
                        // Gitee 是同一渠道内的镜像源，不是独立渠道
                        "sources": ["github", "gitee"],
                        "force": force,
                    }),
                )
                .await
            {
                Ok(mut value) => {
                    if let Some(obj) = value.as_object_mut() {
                        obj.insert("channel".into(), serde_json::json!("github"));
                        obj.insert("mandatory".into(), serde_json::json!(false));
                        obj.insert("is_fallback".into(), serde_json::json!(false));
                        obj.entry("hresult").or_insert(serde_json::Value::Null);
                    }
                    value
                }
                Err(e) => empty("github", Some(e), None),
            }
        }
    }
}

#[tauri::command]
async fn check_update(
    app: tauri::AppHandle,
    sidecar: State<'_, SidecarManager>,
    current_version: String,
    force: Option<bool>,
) -> Result<serde_json::Value, String> {
    let value = dispatch_update_check(
        &app,
        &sidecar,
        &current_version,
        force.unwrap_or(false),
        true,
    )
    .await;
    // GitHub 渠道失败保持旧行为：让 invoke reject，前端才会提示"检查失败"而不是"已是最新"
    if value.get("channel").and_then(|v| v.as_str()) == Some("github") {
        if let Some(error) = value.get("error").and_then(|v| v.as_str()) {
            return Err(error.to_string());
        }
    }
    Ok(value)
}

#[tauri::command]
async fn open_store_page() -> Result<&'static str, String> {
    update::open_store_page_impl().await
}

#[tauri::command]
async fn ignore_update_version(
    sidecar: State<'_, SidecarManager>,
    version: String,
) -> Result<bool, String> {
    let result = sidecar
        .send_command("ignore_update_version", serde_json::json!({"version": version}))
        .await?;
    Ok(result.as_bool().unwrap_or(false))
}

// ── Device Guard (投屏确认) ──

#[tauri::command]
async fn respond_cast_confirm(
    sidecar: State<'_, SidecarManager>,
    request_id: String,
    approved: bool,
    policy: String,
) -> Result<bool, String> {
    let result = sidecar
        .send_command(
            "respond_cast_confirm",
            serde_json::json!({"request_id": request_id, "approved": approved, "policy": policy}),
        )
        .await?;
    Ok(result.as_bool().unwrap_or(false))
}

#[tauri::command]
async fn get_guard_devices(sidecar: State<'_, SidecarManager>) -> Result<serde_json::Value, String> {
    sidecar
        .send_command("get_guard_devices", serde_json::json!({}))
        .await
}

#[tauri::command]
async fn remove_guard_device(
    sidecar: State<'_, SidecarManager>,
    device_key: String,
) -> Result<bool, String> {
    let result = sidecar
        .send_command(
            "remove_guard_device",
            serde_json::json!({"device_key": device_key}),
        )
        .await?;
    Ok(result.as_bool().unwrap_or(false))
}

#[tauri::command]
async fn set_guard_policy(
    sidecar: State<'_, SidecarManager>,
    device_key: String,
    policy: String,
) -> Result<bool, String> {
    let result = sidecar
        .send_command(
            "set_guard_policy",
            serde_json::json!({"device_key": device_key, "policy": policy}),
        )
        .await?;
    Ok(result.as_bool().unwrap_or(false))
}

#[tauri::command]
async fn get_guard_settings(sidecar: State<'_, SidecarManager>) -> Result<serde_json::Value, String> {
    sidecar
        .send_command("get_guard_settings", serde_json::json!({}))
        .await
}

#[tauri::command]
async fn save_guard_settings(
    sidecar: State<'_, SidecarManager>,
    settings: serde_json::Value,
) -> Result<(), String> {
    sidecar
        .send_command("save_guard_settings", settings)
        .await?;
    Ok(())
}

// ── Microsoft Store Detection ──

/// 是否为微软商店正式签名版（供前端与更新检查使用）。
///
/// 判定收口在 `update` 模块：Win32 包身份 → Identity.Name → 商店签名。
/// 绿色包、Inno 安装包与自签名侧载 MSIX 都会回退 GitHub。
#[tauri::command]
fn is_store_version() -> bool {
    update::is_store_build()
}

/// 更新渠道：`github`｜`store`｜`off`（`off` 仅来自调试环境变量）。
#[tauri::command]
fn get_update_channel() -> &'static str {
    update::channel().as_str()
}

// ── MPV Management ──

#[tauri::command]
async fn check_mpv(sidecar: State<'_, SidecarManager>) -> Result<serde_json::Value, String> {
    sidecar.send_command("check_mpv", serde_json::json!({})).await
}

#[tauri::command]
async fn set_mpv_path(
    sidecar: State<'_, SidecarManager>,
    path: String,
) -> Result<serde_json::Value, String> {
    sidecar
        .send_command("set_mpv_path", serde_json::json!({"path": path}))
        .await
}

// ── Export Logs ──

#[tauri::command]
async fn export_logs(app: tauri::AppHandle) -> Result<bool, String> {
    use tauri_plugin_dialog::DialogExt;

    // 与 Python 端 utils/logger.py 指向同一个文件：
    //   Windows: %APPDATA%\HanCast\logs\hancast.log
    let log_path = hancast_data_dir().join("logs").join("hancast.log");

    if !log_path.exists() {
        return Err("日志文件不存在".to_string());
    }

    // 打开文件保存对话框
    let file_path = app
        .dialog()
        .file()
        .set_title("导出日志")
        .set_file_name("hancast.log")
        .add_filter("日志文件", &["log"])
        .add_filter("所有文件", &["*"])
        .blocking_save_file();

    match file_path {
        Some(path) => {
            let path_buf = path.into_path().map_err(|e| format!("Invalid path: {e}"))?;
            std::fs::copy(&log_path, &path_buf)
                .map_err(|e| format!("复制日志文件失败: {e}"))?;
            Ok(true)
        }
        None => Ok(false), // 用户取消了对话框
    }
}

/// 托盘菜单项：复制当前投屏地址（固定文本，有 URL 时可点击）
const CAST_URL_LABEL: &str = "复制当前投屏地址";

/// 托盘菜单里显示的投屏协议（只读，切换只在设置页进行）
fn protocol_menu_label(protocol: &str) -> String {
    match protocol {
        "dlna" => "投屏协议：DLNA".to_string(),
        "nva" => "投屏协议：哔哩必连".to_string(),
        _ => "投屏协议：—".to_string(),
    }
}

/// MSIX StartupTask ID（与 AppxManifest.xml 中的 TaskId 一致）
#[cfg(target_os = "windows")]
const STARTUP_TASK_ID: &str = "HanCastStartup";

// ── Autostart ──

/// MSIX 环境下获取开机自启状态（使用 WinRT StartupTask API）
#[cfg(target_os = "windows")]
async fn get_autostart_msix() -> Result<bool, String> {
    let task_id = HSTRING::from(STARTUP_TASK_ID);
    let task = StartupTask::GetAsync(&task_id)
        .map_err(|e| format!("获取启动任务失败: {e}"))?
        .await
        .map_err(|e| format!("等待启动任务失败: {e}"))?;

    let state = task
        .State()
        .map_err(|e| format!("获取启动任务状态失败: {e}"))?;

    Ok(state == StartupTaskState::Enabled)
}

/// MSIX 环境下设置开机自启状态（使用 WinRT StartupTask API）
/// 参数通过 uap10:Parameters="--autostart" 在 AppxManifest.xml 中配置
#[cfg(target_os = "windows")]
async fn set_autostart_msix(enabled: bool) -> Result<(), String> {
    let task_id = HSTRING::from(STARTUP_TASK_ID);
    let task = StartupTask::GetAsync(&task_id)
        .map_err(|e| format!("获取启动任务失败: {e}"))?
        .await
        .map_err(|e| format!("等待启动任务失败: {e}"))?;

    if enabled {
        task.RequestEnableAsync()
            .map_err(|e| format!("请求启用启动任务失败: {e}"))?
            .await
            .map_err(|e| format!("等待启用结果失败: {e}"))?;
        eprintln!("[Autostart] MSIX 开机自启已启用");
    } else {
        task.Disable()
            .map_err(|e| format!("禁用启动任务失败: {e}"))?;
        eprintln!("[Autostart] MSIX 开机自启已禁用");
    }

    Ok(())
}

/// 非 Windows 平台不存在 MSIX StartupTask，保留平台分支所需的最小兜底。
#[cfg(not(target_os = "windows"))]
async fn get_autostart_msix() -> Result<bool, String> {
    Ok(false)
}

#[cfg(not(target_os = "windows"))]
async fn set_autostart_msix(_enabled: bool) -> Result<(), String> {
    Err("MSIX 开机自启仅支持 Windows".to_string())
}

/// 统一获取开机自启状态（根据环境自动选择实现）
async fn get_autostart_state(app: &tauri::AppHandle) -> bool {
    if update::has_msix_identity() {
        get_autostart_msix().await.unwrap_or(false)
    } else {
        app.autolaunch().is_enabled().unwrap_or(false)
    }
}

/// 补全 Linux 自启条目的图标与含空格路径的 Exec 引号。
/// tauri-plugin-autostart 底层的 auto-launch 不写 Icon=，GNOME 的“开机启动程序”
/// 因此显示占位图；路径含空格时 Exec 也会被拆开。
#[cfg(target_os = "linux")]
fn patch_linux_autostart_entry() {
    let home = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_default();
    let desktop_path = home
        .join(".config")
        .join("autostart")
        .join("HanCast.desktop");
    let Ok(content) = fs::read_to_string(&desktop_path) else {
        return;
    };

    let icon = std::env::current_exe()
        .ok()
        .and_then(|exe| {
            exe.parent()
                .map(|dir| dir.join("icons").join("HanCast-256.png"))
        })
        .filter(|path| path.is_file())
        .map(|path| path.display().to_string())
        .unwrap_or_else(|| "HanCast".to_string());

    let mut lines: Vec<String> = content.lines().map(str::to_string).collect();
    let mut has_icon = false;
    for line in &mut lines {
        if let Some(value) = line.strip_prefix("Icon=") {
            has_icon = true;
            if value.trim().is_empty() {
                *line = format!("Icon={icon}");
            }
        }
    }
    if !has_icon {
        lines.push(format!("Icon={icon}"));
    }

    if let Some(exe) = std::env::current_exe()
        .ok()
        .map(|path| path.display().to_string())
        .filter(|path| path.contains(' '))
    {
        for line in &mut lines {
            if let Some(rest) = line.strip_prefix("Exec=") {
                if rest.starts_with(&exe) && !rest.starts_with('"') {
                    *line = format!("Exec=\"{exe}\"{}", &rest[exe.len()..]);
                }
            }
        }
    }

    let mut updated = lines.join("\n");
    updated.push('\n');
    if updated != content {
        let _ = fs::write(&desktop_path, updated);
    }
}

#[tauri::command]
async fn get_autostart(app: tauri::AppHandle) -> Result<bool, String> {
    if update::has_msix_identity() {
        // MSIX 环境：使用 WinRT StartupTask API
        get_autostart_msix().await
    } else {
        // 非 MSIX 环境：使用 tauri-plugin-autostart
        app.autolaunch()
            .is_enabled()
            .map_err(|e| e.to_string())
    }
}

#[tauri::command]
async fn set_autostart(app: tauri::AppHandle, enabled: bool) -> Result<(), String> {
    if update::has_msix_identity() {
        // MSIX 环境：使用 WinRT StartupTask API（参数通过 uap10:Parameters 传递）
        set_autostart_msix(enabled).await?;
    } else {
        // 非 MSIX 环境：使用 tauri-plugin-autostart
        if enabled {
            app.autolaunch()
                .enable()
                .map_err(|e| e.to_string())?;
            #[cfg(target_os = "linux")]
            patch_linux_autostart_entry();
        } else {
            app.autolaunch()
                .disable()
                .map_err(|e| e.to_string())?;
        }
    }
    // 通知托盘菜单同步 CheckMenuItem 状态
    let _ = app.emit("autostart-changed", enabled);
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            Some(vec!["--minimized"]),
        ))
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            // 当第二个实例启动时，聚焦到已运行的窗口
            show_main_window(app);
        }))
        .on_menu_event(|app, event| {
            if event.id() == "show" {
                show_main_window(app);
            } else if event.id() == "copy_cast_url" {
                // 从状态中读取完整 URL 并复制到剪贴板
                if let Some(state) = app.try_state::<CastUrlState>() {
                    let url = state.url.lock().unwrap().clone();
                    if !url.is_empty() {
                        app.clipboard().write_text(url).ok();
                    }
                }
            } else if event.id() == "quit" {
                // 优雅关闭：先通知 sidecar 清理（杀 MPV 等），再退出应用
                let app_handle = app.clone();
                tauri::async_runtime::spawn(async move {
                    let sidecar = app_handle.state::<SidecarManager>();
                    sidecar.shutdown().await;
                    app_handle.exit(0);
                });
            } else if event.id() == "autostart" {
                // CheckMenuItem 已自动切换 checked 状态，执行实际操作
                let app_handle = app.clone();
                tauri::async_runtime::spawn(async move {
                    let current = get_autostart_state(&app_handle).await;
                    if update::has_msix_identity() {
                        set_autostart_msix(!current).await.ok();
                    } else {
                        if current {
                            app_handle.autolaunch().disable().ok();
                        } else {
                            app_handle.autolaunch().enable().ok();
                            #[cfg(target_os = "linux")]
                            patch_linux_autostart_entry();
                        }
                    }
                    // 通知前端同步状态
                    let enabled = get_autostart_state(&app_handle).await;
                    let _ = app_handle.emit("autostart-changed", enabled);
                });
            }
        })
        .setup(|app| {
            // 旧版本生成的自启条目缺少图标，启动时补全一次
            #[cfg(target_os = "linux")]
            patch_linux_autostart_entry();

            // 初始化会话日志（写入与 sidecar 共用的 %APPDATA%\HanCast\logs\hancast.log）
            let logger = SessionLogger::new(&hancast_data_dir().join("logs"));
            logger.log("=== HanCast 启动 ===");
            app.manage(logger);

            // 加载窗口配置（与 Python 端配置同目录，避免出现第二套数据目录）
            let config_path = hancast_data_dir().join("window_config.json");

            let window_config_state = WindowConfigState::load(&config_path);

            // 开发模式下自动打开 DevTools
            #[cfg(debug_assertions)]
            if let Some(window) = app.get_webview_window("main") {
                window.open_devtools();
            }

            // 开机自启检测（必须在窗口显示之前）
            // 非 MSIX: 通过 --minimized 参数检测（tauri-plugin-autostart 通过注册表传递）
            // MSIX: 通过 --autostart 参数检测（uap10:Parameters 在 AppxManifest.xml 中配置）
            let should_start_minimized = std::env::args().any(|a| a == "--autostart" || a == "--minimized");

            if should_start_minimized {
                eprintln!("[Startup] 检测到启动参数，最小化到托盘");
            }

            // 恢复窗口尺寸（窗口默认隐藏，设置好后再显示，避免闪烁）
            let mut window_size_msg: Option<String> = None;
            if let Some(window) = app.get_webview_window("main") {
                let config = window_config_state.get_config();
                let scale = window.scale_factor().unwrap_or(1.0);

                // 最小尺寸保护（防止配置丢失时窗口变成 1x1）
                const MIN_WIDTH: u32 = 336;
                const MIN_HEIGHT: u32 = 480;
                // 无历史记录时回落到 tauri.conf 的逻辑默认尺寸，按当前缩放换算成物理像素，
                // 否则在 125%/150% 缩放下窗口会比设计尺寸小一截
                const DEFAULT_LOGICAL_WIDTH: f64 = 434.0;
                const DEFAULT_LOGICAL_HEIGHT: f64 = 634.0;

                let stored_width = if config.width > 0.0 { config.width } else { DEFAULT_LOGICAL_WIDTH * scale };
                let stored_height = if config.height > 0.0 { config.height } else { DEFAULT_LOGICAL_HEIGHT * scale };
                let width = (stored_width as u32).max(MIN_WIDTH);
                let height = (stored_height as u32).max(MIN_HEIGHT);

                // 设置窗口尺寸
                let _ = window.set_size(tauri::Size::Physical(tauri::PhysicalSize {
                    width,
                    height,
                }));

                // 打印窗口尺寸（启动时一次性记录）
                let msg = format!(
                    "窗口尺寸: {}x{} px (config: {}x{}, scale: {:.2}, min: {}x{})",
                    width, height, config.width, config.height, scale, MIN_WIDTH, MIN_HEIGHT
                );
                let logger = app.state::<SessionLogger>();
                logger.log(&msg);
                window_size_msg = Some(msg);

                // 禁用最大化（阻止双击标题栏最大化）
                window.set_maximizable(false).ok();

                // 监听窗口事件
                let window_config_clone = window_config_state.clone();
                let app_handle_for_close = app.handle().clone();
                window.on_window_event(move |event| {
                    match event {
                        tauri::WindowEvent::Resized(size) => {
                            // 最小化时系统上报 0x0（Windows 的 SIZE_MINIMIZED），
                            // 若把它钳到最小尺寸再持久化，下次启动窗口就会缩到最小尺寸；
                            // 低于最小尺寸的同理，都不是用户拖动产生的有效尺寸。
                            if size.width == 0 || size.height == 0 {
                                return;
                            }
                            if size.width < MIN_WIDTH || size.height < MIN_HEIGHT {
                                return;
                            }
                            let mut config = window_config_clone.get_config();
                            config.width = size.width as f64;
                            config.height = size.height as f64;
                            window_config_clone.update_and_save(config);
                        }
                        // 拦截关闭请求，隐藏到托盘而不是真正关闭
                        tauri::WindowEvent::CloseRequested { api, .. } => {
                            // 阻止默认关闭行为
                            api.prevent_close();
                            // 隐藏窗口到托盘
                            if let Some(window) = app_handle_for_close.get_webview_window("main") {
                                window.hide().ok();
                            }
                        }
                        _ => {}
                    }
                });

                // 根据启动参数决定是否显示窗口
                if !should_start_minimized {
                    show_main_window(app.handle());
                }
            }

            app.manage(window_config_state);

            // Initialize Python sidecar
            let sidecar = SidecarManager::new(app.handle().clone())?;
            app.manage(sidecar);

            // 同步启动窗口尺寸到 sidecar 日志（导出的日志中可见）
            if let Some(msg) = window_size_msg {
                let handle = app.handle().clone();
                tauri::async_runtime::spawn(async move {
                    let sidecar = handle.state::<SidecarManager>();
                    let _ = sidecar.send_command("log", serde_json::json!({"msg": msg})).await;
                });
            }

            // Initialize cast URL state
            let cast_url = Arc::new(Mutex::new(String::new()));
            app.manage(CastUrlState {
                url: cast_url.clone(),
            });

            // Build tray menu
            let protocol_item = MenuItemBuilder::with_id("protocol", protocol_menu_label(""))
                .enabled(false)
                .build(app)?;
            let cast_url_item = MenuItemBuilder::with_id("copy_cast_url", CAST_URL_LABEL)
                .enabled(false)
                .build(app)?;
            let show = MenuItemBuilder::with_id("show", "显示窗口")
                .build(app)?;
            let autostart_item = CheckMenuItemBuilder::with_id("autostart", "开机自启")
                .checked(tauri::async_runtime::block_on(get_autostart_state(app.handle())))
                .build(app)?;
            let quit = MenuItemBuilder::with_id("quit", "退出")
                .build(app)?;
            let menu = MenuBuilder::new(app)
                .item(&protocol_item)
                .item(&cast_url_item)
                .item(&show)
                .item(&autostart_item)
                .item(&quit)
                .build()?;

            // Build tray icon (禁用左键弹出菜单，左键只显示窗口)
            let tray = TrayIconBuilder::new()
                .icon(app.default_window_icon().unwrap().clone())
                .tooltip(format!("HanCast v{}", env!("CARGO_PKG_VERSION")))
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        show_main_window(tray.app_handle());
                    }
                })
                .build(app)?;

            // Background task: startup update check (non-blocking)
            let app_handle_update = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                // 等待 sidecar 就绪（商店渠道只在兜底时用到它）
                tokio::time::sleep(std::time::Duration::from_secs(3)).await;

                let current_version = app_handle_update
                    .config()
                    .version
                    .clone()
                    .unwrap_or_else(|| "0.0.0".to_string());

                let sidecar = app_handle_update.state::<SidecarManager>();
                let result = dispatch_update_check(
                    &app_handle_update,
                    &sidecar,
                    &current_version,
                    false,
                    false,
                )
                .await;

                if result
                    .get("has_update")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false)
                {
                    let _ = app_handle_update.emit("update-available", &result);
                    eprintln!(
                        "[Update] 发现新版本（渠道 {}，兜底 {}）：{} → {}",
                        result
                            .get("channel")
                            .and_then(|v| v.as_str())
                            .unwrap_or("?"),
                        result
                            .get("is_fallback")
                            .and_then(|v| v.as_bool())
                            .unwrap_or(false),
                        current_version,
                        result.get("latest").and_then(|v| v.as_str()).unwrap_or("?"),
                    );
                }
            });

            // Background task: poll get_cast_url every second and update tray menu
            let app_handle = app.handle().clone();
            let tray_id = tray.id().clone();
            tauri::async_runtime::spawn(async move {
                let mut last_url = String::new();
                let mut last_autostart = get_autostart_state(&app_handle).await;
                let mut last_protocol = String::new();
                loop {
                    tokio::time::sleep(std::time::Duration::from_secs(1)).await;

                    // 一次 IPC 同时取 URL 与协议，避免每秒两条 stdin/stdout 往返
                    let sidecar = app_handle.state::<SidecarManager>();
                    let snapshot = sidecar
                        .send_command("get_cast_url", serde_json::json!({}))
                        .await
                        .unwrap_or(serde_json::Value::Null);
                    let new_url = snapshot
                        .get("url")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string();
                    // 协议只用于托盘显示，切换在设置页触发；取不到时沿用上一次的值
                    let cur_protocol = snapshot
                        .get("protocol")
                        .and_then(|v| v.as_str())
                        .map(str::to_string)
                        .unwrap_or_else(|| last_protocol.clone());

                    let cur_autostart = get_autostart_state(&app_handle).await;
                    let url_changed = new_url != last_url;
                    let autostart_changed = cur_autostart != last_autostart;
                    let protocol_changed = cur_protocol != last_protocol;

                    // Only update menu when something changed
                    if url_changed || autostart_changed || protocol_changed {
                        last_url = new_url.clone();
                        last_autostart = cur_autostart;
                        last_protocol = cur_protocol.clone();
                        // Update state for clipboard copy
                        if let Some(state) = app_handle.try_state::<CastUrlState>() {
                            *state.url.lock().unwrap() = new_url.clone();
                        }
                        // Update tray menu item label
                        if let Some(tray) = app_handle.tray_by_id(&tray_id) {
                            let protocol_item = MenuItemBuilder::with_id(
                                "protocol",
                                protocol_menu_label(&cur_protocol),
                            )
                            .enabled(false)
                            .build(&app_handle)
                            .unwrap();
                            let new_item = MenuItemBuilder::with_id(
                                "copy_cast_url",
                                CAST_URL_LABEL,
                            )
                            .enabled(!new_url.is_empty())
                            .build(&app_handle)
                            .unwrap();
                            let show_item = MenuItemBuilder::with_id("show", "显示窗口")
                                .build(&app_handle)
                                .unwrap();
                            let autostart_item = CheckMenuItemBuilder::with_id(
                                "autostart",
                                "开机自启",
                            )
                            .checked(cur_autostart)
                            .build(&app_handle)
                            .unwrap();
                            let quit_item = MenuItemBuilder::with_id("quit", "退出")
                                .build(&app_handle)
                                .unwrap();
                            let new_menu = MenuBuilder::new(&app_handle)
                                .item(&protocol_item)
                                .item(&new_item)
                                .item(&show_item)
                                .item(&autostart_item)
                                .item(&quit_item)
                                .build()
                                .unwrap();
                            tray.set_menu(Some(new_menu)).ok();
                        }
                    }
                }
            });

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            minimize_window,
            close_window,
            get_devices,
            refresh_devices,
            set_default_device,
            rename_device,
            remove_device,
            hide_device,
            parse_media_file,
            parse_media_url,
            resolve_bilibili,
            start_cast,
            stop_cast,
            pause_cast,
            resume_cast,
            seek_cast,
            get_cast_state,
            get_cast_url,
            set_volume,
            set_mute,
            get_settings,
            save_settings,
            check_update,
            ignore_update_version,
            respond_cast_confirm,
            get_guard_devices,
            remove_guard_device,
            set_guard_policy,
            get_guard_settings,
            save_guard_settings,
            check_mpv,
            set_mpv_path,
            export_logs,
            is_store_version,
            get_update_channel,
            open_store_page,
            get_autostart,
            set_autostart,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
