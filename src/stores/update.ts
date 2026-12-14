import { computed, ref, onMounted, onUnmounted } from 'vue'
import { defineStore } from 'pinia'
import type { UpdateChannel, UpdateInfo } from '@/types/update'
import {
  checkUpdate,
  ignoreUpdateVersion as apiIgnoreUpdateVersion,
  getUpdateChannel,
  openStorePage as apiOpenStorePage,
} from '@/api/commands'
import type { UnlistenFn } from '@tauri-apps/api/event'

export const useUpdateStore = defineStore('update', () => {
  // ── State ──
  const updateInfo = ref<UpdateInfo | null>(null)
  const showModal = ref(false)
  const loading = ref(false)
  const error = ref('')
  const channel = ref<UpdateChannel>('github')
  /** 兼容旧调用方：是否商店渠道 */
  const storeVersion = computed(() => channel.value === 'store')

  let unlistenFns: UnlistenFn[] = []
  let listenersSetup = false

  /** 初始化：取进程内判定好的更新渠道 */
  async function init() {
    try {
      channel.value = await getUpdateChannel()
    } catch {
      // IPC 异常按 GitHub 处理：宁可多查一次，也不要把用户锁死在收不到更新
      channel.value = 'github'
    }
  }

  // ── Actions ──

  /** 手动检查更新（设置页按钮调用） */
  async function check(currentVersion: string, force = true) {
    if (channel.value === 'off') {
      error.value = 'off'
      return null
    }
    loading.value = true
    error.value = ''
    try {
      const result = await checkUpdate(currentVersion, force)
      if (result.has_update) {
        updateInfo.value = result
        showModal.value = true
      } else if (force) {
        error.value = 'no_update'
      }
      return result
    } catch (e) {
      error.value = String(e)
      return null
    } finally {
      loading.value = false
    }
  }

  /** 用户选择"此版本不再提示"（仅 GitHub 渠道有意义） */
  async function ignoreVersion() {
    if (!updateInfo.value?.latest) return
    try {
      await apiIgnoreUpdateVersion(updateInfo.value.latest)
    } catch (e) {
      console.error('Failed to ignore update version:', e)
    }
    closeModal()
  }

  /** 关闭弹窗 */
  function closeModal() {
    showModal.value = false
  }

  /** 前往下载页（GitHub 渠道） */
  function openDownload() {
    if (updateInfo.value?.url) {
      window.open(updateInfo.value.url, '_blank')
    }
    closeModal()
  }

  /** 拉起微软商店详情页；协议失败回退网页 */
  async function openStore() {
    try {
      await apiOpenStorePage()
    } catch {
      window.open('https://apps.microsoft.com/detail/9NK1XWPG6HD5', '_blank')
    }
    closeModal()
  }

  // ── Event listeners (auto-check from Rust) ──

  async function setupListeners() {
    if (listenersSetup) return
    listenersSetup = true

    await init()

    // 只有调试关闭时跳过；商店与 GitHub 渠道都要接收启动检查结果
    if (channel.value === 'off') return

    try {
      const { listen } = await import('@tauri-apps/api/event')

      // Rust 启动时自动检查，发现更新后 emit 此事件
      const unlisten = await listen<UpdateInfo>('update-available', (event) => {
        updateInfo.value = event.payload
        showModal.value = true
      })
      unlistenFns.push(unlisten)
    } catch {
      // Not in Tauri environment — ignore
    }
  }

  function cleanup() {
    unlistenFns.forEach((fn) => fn())
    unlistenFns = []
    listenersSetup = false
  }

  // ── Lifecycle ──

  onMounted(() => {
    setupListeners()
  })

  onUnmounted(() => {
    cleanup()
  })

  return {
    updateInfo,
    showModal,
    loading,
    error,
    channel,
    storeVersion,
    check,
    ignoreVersion,
    closeModal,
    openDownload,
    openStore,
  }
})
