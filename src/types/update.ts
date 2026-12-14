/**
 * 更新渠道：绿色包/安装包/侧载 MSIX 走 github，商店正式签名版走 store。
 * `off` 只来自调试环境变量 HANCAST_UPDATE_CHANNEL=off。
 */
export type UpdateChannel = 'github' | 'store' | 'off'

/**
 * Update check result from backend（Rust 统一契约）
 */
export interface UpdateInfo {
  channel: UpdateChannel
  has_update: boolean
  current: string
  /** GitHub 渠道为远端 tag 版本；商店常规路径恒为 null */
  latest: string | null
  /** GitHub Release 页；商店渠道为空字符串 */
  url: string
  body: string
  /** GitHub / Gitee 镜像来源 */
  source?: 'github' | 'gitee'
  /** StorePackageUpdate.Mandatory，仅作文案提示 */
  mandatory: boolean
  /** 商店连续失败后借道 GitHub 探测命中 */
  is_fallback: boolean
  error: string | null
  /** 商店失败时的 32 位十六进制 HRESULT */
  hresult: string | null
}

/**
 * Update modal state
 */
export type UpdateModalState = 'hidden' | 'checking' | 'available' | 'latest' | 'error'
