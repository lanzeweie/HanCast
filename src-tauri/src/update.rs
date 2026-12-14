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
        channel: UpdateChannel::Github,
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
