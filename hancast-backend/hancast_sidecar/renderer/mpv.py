"""
MPV 渲染器

改动点:
- 移除 GUI 回调
- 移除 cherrypy 依赖
- 简化为纯播放器控制
- 进程生命周期: start_mpv 线程持有 Popen 对象，stop()/shutdown() 通过 proc_lock 安全终止
"""

import os
import sys
import json
import math
import time
import socket
import random
import subprocess
import logging
import threading
from enum import Enum

from .base import Renderer

logger = logging.getLogger("hancast.mpv")

if os.name == 'nt':
    import ctypes
    import ctypes.wintypes
    import _winapi
    from multiprocessing.connection import PipeConnection

    # Windows Job Object API constants
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JobObjectExtendedLimitInformation = 9

    # 显式声明 argtypes/restype：64 位 Windows 下 HANDLE 是指针大小，
    # ctypes 默认 restype=c_int 会截断句柄，必须显式设为 HANDLE
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.CreateJobObjectW.argtypes = [
        ctypes.c_void_p, ctypes.wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = ctypes.wintypes.HANDLE

    _kernel32.SetInformationJobObject.argtypes = [
        ctypes.wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
        ctypes.wintypes.DWORD]
    _kernel32.SetInformationJobObject.restype = ctypes.wintypes.BOOL

    _kernel32.AssignProcessToJobObject.argtypes = [
        ctypes.wintypes.HANDLE, ctypes.wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = ctypes.wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    _kernel32.CloseHandle.restype = ctypes.wintypes.BOOL

    # 播放器窗口几何：mpv 没有可读的窗口坐标属性，只能从 HWND 取客户区矩形。
    # 取到的值要能直接写成 mpv 的 --geometry：mpv 的窗口几何计算（
    # vo_calc_window_geometry）用的就是屏幕物理像素，所以本线程先切成
    # per-monitor DPI aware，坐标才对得上。
    _HWND = ctypes.wintypes.HWND
    _RECT = ctypes.wintypes.RECT
    _POINT = ctypes.wintypes.POINT
    _EnumWindowsProc = ctypes.WINFUNCTYPE(
        ctypes.wintypes.BOOL, _HWND, ctypes.wintypes.LPARAM)

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.EnumWindows.argtypes = [_EnumWindowsProc, ctypes.wintypes.LPARAM]
    _user32.EnumWindows.restype = ctypes.wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [
        _HWND, ctypes.POINTER(ctypes.wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
    _user32.IsWindow.argtypes = [_HWND]
    _user32.IsWindow.restype = ctypes.wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [_HWND]
    _user32.IsWindowVisible.restype = ctypes.wintypes.BOOL
    _user32.ShowWindow.argtypes = [_HWND, ctypes.c_int]
    _user32.ShowWindow.restype = ctypes.wintypes.BOOL
    _user32.IsIconic.argtypes = [_HWND]
    _user32.IsIconic.restype = ctypes.wintypes.BOOL
    _user32.IsZoomed.argtypes = [_HWND]
    _user32.IsZoomed.restype = ctypes.wintypes.BOOL
    _user32.GetWindowRect.argtypes = [_HWND, ctypes.POINTER(_RECT)]
    _user32.GetWindowRect.restype = ctypes.wintypes.BOOL
    _user32.GetClientRect.argtypes = [_HWND, ctypes.POINTER(_RECT)]
    _user32.GetClientRect.restype = ctypes.wintypes.BOOL
    _user32.ClientToScreen.argtypes = [_HWND, ctypes.POINTER(_POINT)]
    _user32.ClientToScreen.restype = ctypes.wintypes.BOOL
    _user32.SetWindowPos.argtypes = [
        _HWND, _HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.wintypes.UINT]
    _user32.SetWindowPos.restype = ctypes.wintypes.BOOL

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.wintypes.DWORD),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", ctypes.wintypes.DWORD),
        ]

    _MONITOR_DEFAULTTONEAREST = 2
    _user32.MonitorFromPoint.argtypes = [_POINT, ctypes.wintypes.DWORD]
    _user32.MonitorFromPoint.restype = ctypes.wintypes.HMONITOR
    _user32.MonitorFromWindow.argtypes = [_HWND, ctypes.wintypes.DWORD]
    _user32.MonitorFromWindow.restype = ctypes.wintypes.HMONITOR
    _user32.GetMonitorInfoW.argtypes = [
        ctypes.wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    _user32.GetMonitorInfoW.restype = ctypes.wintypes.BOOL

    _SWP_NOZORDER = 0x0004
    _SWP_NOACTIVATE = 0x0010
    _SWP_NOOWNERZORDER = 0x0200
    _SW_HIDE = 0
    _SW_SHOW = 5
    _GWL_EXSTYLE = -20
    _WS_EX_LAYERED = 0x00080000
    _LWA_ALPHA = 0x00000002

    _LONG_PTR = ctypes.c_ssize_t
    _GetWindowLongPtrW = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
    _SetWindowLongPtrW = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
    _GetWindowLongPtrW.argtypes = [_HWND, ctypes.c_int]
    _GetWindowLongPtrW.restype = _LONG_PTR
    _SetWindowLongPtrW.argtypes = [_HWND, ctypes.c_int, _LONG_PTR]
    _SetWindowLongPtrW.restype = _LONG_PTR
    _user32.SetLayeredWindowAttributes.argtypes = [
        _HWND, ctypes.wintypes.COLORREF, ctypes.c_ubyte, ctypes.wintypes.DWORD]
    _user32.SetLayeredWindowAttributes.restype = ctypes.wintypes.BOOL

    def _set_window_cloaked(hwnd, cloaked: bool):
        """用 WS_EX_LAYERED(alpha=0) 隐身，防止 mpv 在 vo_w32_config 抢先 ShowWindow 闪现。
        恢复可见时立即移除 WS_EX_LAYERED，避免对 HDR / d3d11 合成产生任何影响。
        """
        ex_style = _GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
        if cloaked:
            if not (ex_style & _WS_EX_LAYERED):
                _SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, ex_style | _WS_EX_LAYERED)
            _user32.SetLayeredWindowAttributes(hwnd, 0, 0, _LWA_ALPHA)
        else:
            if ex_style & _WS_EX_LAYERED:
                _user32.SetLayeredWindowAttributes(hwnd, 0, 255, _LWA_ALPHA)
                _SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, ex_style & ~_WS_EX_LAYERED)

    def _set_thread_dpi_awareness():
        """把当前线程标成 per-monitor DPI aware，屏幕坐标即为物理像素。"""
        try:
            _user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            _user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == (HANDLE)-4
            _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            logger.debug("SetThreadDpiAwarenessContext 不可用，窗口坐标可能被系统缩放")

    def _find_player_window(pid: int):
        """返回 mpv 进程面积最大的可见顶层窗口，避开右键菜单之类的小窗。"""
        best = [None, 0]

        def callback(hwnd, _lparam):
            owner = ctypes.wintypes.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value != pid or not _user32.IsWindowVisible(hwnd):
                return True
            rect = _RECT()
            if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if width < 160 or height < 90:
                return True
            if width * height > best[1]:
                best[0] = hwnd
                best[1] = width * height
            return True

        _user32.EnumWindows(_EnumWindowsProc(callback), 0)
        return best[0]

    def _player_client_rect(hwnd):
        """窗口图像区（客户区）在屏幕上的矩形：x, y, w, h，物理像素。"""
        rect = _RECT()
        if not _user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return None
        origin = _POINT(0, 0)
        if not _user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            return None
        return (origin.x, origin.y, rect.right - rect.left, rect.bottom - rect.top)

    def _apply_client_rect(hwnd, target):
        """兜底：把窗口客户区摆成 target 矩形（geometry 没生效时才走这里）。"""
        current = _player_client_rect(hwnd)
        window = _RECT()
        if current is None or not _user32.GetWindowRect(hwnd, ctypes.byref(window)):
            return False
        dx, dy = target[0] - current[0], target[1] - current[1]
        dw, dh = target[2] - current[2], target[3] - current[3]
        return bool(_user32.SetWindowPos(
            hwnd, None, window.left + dx, window.top + dy,
            (window.right - window.left) + dw, (window.bottom - window.top) + dh,
            _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_NOOWNERZORDER))

    def _window_frame_size(hwnd):
        """窗口外框与客户区的宽高差（border=no 时通常为 0, 0）。"""
        client = _player_client_rect(hwnd)
        window = _RECT()
        if client is None or not _user32.GetWindowRect(hwnd, ctypes.byref(window)):
            return (0, 0)
        fw = max(0, (window.right - window.left) - client[2])
        fh = max(0, (window.bottom - window.top) - client[3])
        return (fw, fh)

    def _monitor_work_area(cx, cy, hwnd=None):
        """返回 (cx, cy) 所在显示器的工作区矩形 (left, top, right, bottom)，物理像素。"""
        hmon = _user32.MonitorFromPoint(
            _POINT(round(cx), round(cy)), _MONITOR_DEFAULTTONEAREST)
        if not hmon and hwnd is not None:
            hmon = _user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return None
        rc = info.rcWork
        return (rc.left, rc.top, rc.right, rc.bottom)


def _video_orientation(dw: float, dh: float) -> str:
    """根据旋转后的显示宽高判断视频朝向。"""
    return 'landscape' if dw >= dh else 'portrait'


def _compute_target_rect(
    aspect: float,
    anchor_center: tuple,
    orientation_areas: dict,
    work_area: tuple = None,
    frame_size: tuple = (0, 0),
    min_side: int = 160,
):
    """按视频宽高比、中心点锚点、横竖屏记忆面积计算目标客户区矩形 (x, y, w, h)。

    - 当前朝向有记忆面积时用本朝向面积；首次切到另一朝向时沿用另一朝向面积
      （等面积推导，视觉大小自然衔接）。
    - 保持视频精确宽高比，并在当前显示器工作区内做等比缩放与边界钳位。
    """
    if aspect <= 0 or not orientation_areas:
        return None
    orientation = 'landscape' if aspect >= 1.0 else 'portrait'
    other = 'portrait' if orientation == 'landscape' else 'landscape'
    area = orientation_areas.get(orientation) or orientation_areas.get(other)
    if not area or area <= 0:
        return None

    h = math.sqrt(area / aspect)
    w = h * aspect

    # 保底最小边长，防止极端比例下窗口小到难以拖动
    if min(w, h) < min_side:
        scale_up = min_side / min(w, h)
        w *= scale_up
        h *= scale_up

    max_w = max_h = None
    if work_area is not None:
        wl, wt, wr, wb = work_area
        fw, fh = frame_size
        max_w = max(1, (wr - wl) - fw)
        max_h = max(1, (wb - wt) - fh)
        if w > max_w or h > max_h:
            scale_down = min(max_w / w, max_h / h)
            w *= scale_down
            h *= scale_down

    w_int = max(1, round(w))
    h_int = max(1, round(h))
    if max_w is not None:
        w_int = min(w_int, max_w)
        h_int = min(h_int, max_h)

    cx, cy = anchor_center
    x = round(cx - w_int / 2)
    y = round(cy - h_int / 2)

    if work_area is not None:
        wl, wt, wr, wb = work_area
        fw, fh = frame_size
        max_x = wr - w_int - fw
        max_y = wb - h_int - fh
        x = max(wl, min(x, max_x))
        y = max(wt, min(y, max_y))

    return (x, y, w_int, h_int)


class ObserveProperty(Enum):
    volume = 1
    time_pos = 2
    pause = 3
    mute = 4
    duration = 5
    track_list = 6
    speed = 7
    sub = 8
    fullscreen = 9
    video_out_params = 10


def _start_option(start) -> str:
    """把起播位置转成 loadfile 的 start 选项。

    loadfile 的参数位是 url [flags [index [options]]]：start 必须放进第 4 位的
    options 里，写成第 3 位会被当成 index 解析，报 "The loadfile option must be
    an integer"，整条命令被拒（表现为黑屏）。
    接受整数秒、"90"、"00:01:30" 三种写法；无法解释的一律从头播放。
    """
    if start is None:
        return ""
    if isinstance(start, (int, float)):
        return f"start={int(start)}" if start > 0 else ""

    text = str(start).strip()
    if not text:
        return ""
    if ":" in text:
        # 时间串交给 mpv 自己解析（已验证 start=00:01:30 可用）
        return "" if text.strip("0:") == "" else f"start={text}"
    try:
        seconds = int(float(text))
    except ValueError:
        return ""
    return f"start={seconds}" if seconds > 0 else ""


class MPVRenderer(Renderer):
    """MPV 渲染器实现"""

    def __init__(self, path="mpv"):
        super().__init__()
        mpv_rand = random.randint(0, 9999)
        if os.name == 'nt':
            self.mpv_sock = f"\\\\.\\pipe\\hancast_mpvsocket{mpv_rand}"
        else:
            self.mpv_sock = f'/tmp/hancast_mpvsocket{mpv_rand}'
        self.path = path
        self.proc = None
        self.title = "HanCast"
        self.mpv_thread = None
        self.ipc_thread = None
        self.ipc_sock = None
        self.pause = False  # changed with pause action
        self.playing = False  # changed with start and stop
        self.ipc_running = False
        self.ipc_once_connected = False
        self.command_lock = threading.Lock()
        self._recast_lock = threading.Lock()
        self._recast_url = None
        self._recast_duration = None
        self._recast_request_id = 0
        self._recast_pending = None
        self.proc_lock = threading.Lock()  # 保护 self.proc 的并发访问
        self._replacing_file = False  # loadfile replace 期间抑制 end-file 状态推送
        self._job_handle = None  # Windows Job Object handle
        self._stopping = False  # 停止请求标志：start_mpv 据此决定是否创建新进程
        # 播放器窗口位置/大小记忆：只存在本次运行的内存里，不写任何配置。
        # 位置（窗口中心点）与形状（横/竖屏各自的面积）解耦，切换横竖屏时
        # 原地自适应视频宽高比，不再把所有视频硬塞进第一个视频的框里。
        self.win_thread = None
        self._win_lock = threading.Lock()
        self._win_event = threading.Event()
        self._window_center = None  # (cx, cy)，物理像素
        self._orientation_areas = {}  # {'landscape': area, 'portrait': area}
        self._video_dims = None  # (dw, dh)，当前视频旋转后的显示宽高
        self._pending_fit = False  # 是否有待按新视频比例调整窗口
        self._last_applied_rect = None  # 最近一次已适配/记录的客户区矩形
        self._is_fullscreen = False
        self._restore_fullscreen = False  # 空闲前是全屏：下次起播时恢复
        # 空闲隐藏复用：首次起播后启用 force-window=yes，进入 idle 时隐藏窗口而非销毁，
        # 下次投屏先在隐藏态按新视频比例摆好位置再 SW_SHOW，避免屏幕正中闪现再瞬移。
        self._force_window_enabled = False
        self._hidden_hwnd = None
        self._want_hide = False
        self._playback_ready = False  # playback-restart 到达，vo_reconfig 已完成
        self._last_origin = None  # (x, y) 最近一次可见窗口左上角，供新建窗时给 geometry 传位置

    # ── 媒体控制 ──

    def set_media_stop(self):
        with self._recast_lock:
            self._clear_recast_source()
        self.send_command(['stop'])

    def set_media_pause(self):
        self.send_command(['set_property', 'pause', True])
        self.set_media_text('Pause')

    def set_media_resume(self):
        self.send_command(['set_property', 'pause', False])
        self.set_media_text('Resume')

    def set_media_volume(self, data):
        """ data : int, range from 0 to 100 """
        self.send_command(['set_property', 'volume', data])
        self.set_media_text(f'Volume: {data}')

    def set_media_mute(self, data):
        """ data : bool """
        self.send_command(['set_property', 'mute', "yes" if data else "no"])
        self.set_media_text(f'Mute: {data}')

    def set_media_url(self, url, start="0", *, recast_source=False):
        """ data : string

        :param start: 起播位置：整数秒、"90" 或 "00:01:30"，0 表示从头
        """
        # 标记正在替换文件，抑制 end-file 事件中的 set_state_stop()
        # 防止 DLNA 控制器收到 STOPPED 后重发 SetAVTransportURI 导致播放归零
        # 电视端切清晰度/切集也是同一条路径
        self._replacing_file = True

        # 在 loadfile 之前发送 script-message，确保 Lua 脚本在 file-loaded 之前收到标题
        if self.title and self.title != "HanCast":
            self.send_command(['script-message', 'set-hancast-title', self.title])

        # 切视频前清空旧视频尺寸与就绪标志：等新视频的 video-out-params 与
        # playback-restart 都就绪（mpv 内部 vo_reconfig 完成）后再一次性落位显示，
        # 避免中间态触发窗口先放大再缩回。
        if os.name == 'nt':
            origin = None
            has_hidden = False
            with self._win_lock:
                self._video_dims = None
                self._want_hide = False
                self._playback_ready = False
                has_hidden = self._hidden_hwnd is not None
                if self._window_center is not None:
                    self._pending_fit = True
                    origin = self._last_origin
            # 仅在没有可复用隐藏窗口、mpv 真的要新建窗时才设 options/geometry=+X+Y。
            # 复用隐藏窗口时不要动 geometry，否则会触发 mpv 按 autofit=50% 重算放大窗口。
            if origin is not None and not has_hidden and not self.playing and not self._is_fullscreen:
                ox, oy = origin
                if ox >= 0 and oy >= 0:
                    self.send_command(['set_property', 'options/geometry', f"+{ox}+{oy}"])
                else:
                    self.send_command(['set_property', 'options/geometry', ''])

        start_option = _start_option(start)
        command = ['loadfile', url, 'replace']
        if start_option:
            command.extend(['-1', start_option])
        with self._recast_lock:
            self._clear_recast_source()
            if self.send_command(command) and recast_source:
                self._recast_url = url

    def _clear_recast_source(self):
        self._recast_url = None
        self._recast_duration = None
        self._recast_pending = None

    def get_recast_duration(self, url):
        with self._recast_lock:
            return self._recast_duration if url == self._recast_url else None

    def _request_recast_duration(self):
        with self._recast_lock:
            if not self._recast_url or self._recast_pending is not None:
                return
            self._recast_request_id += 1
            # Read the active playlist entry, duration and path in one mpv command.
            # A replaced entry can still emit events, but it is no longer entry 0.
            snapshot = "${playlist/0/playing:no}\n${=duration:}\n${=path:}"
            if self.send_command(['expand-text', snapshot], self._recast_request_id):
                self._recast_pending = self._recast_request_id

    def _accept_recast_duration(self, response):
        with self._recast_lock:
            if self._recast_pending is None or response['request_id'] != self._recast_pending:
                return
            self._recast_pending = None
            data = response.get('data')
            if response.get('error') != 'success' or not isinstance(data, str):
                return
            parts = data.split('\n', 2)
            if len(parts) != 3 or parts[0] != 'yes' or parts[2] != self._recast_url:
                return
            try:
                seconds = float(parts[1])
            except ValueError:
                return
            if math.isfinite(seconds) and seconds >= 1:
                seconds = int(seconds)
                self._recast_duration = '%d:%02d:%02d' % (
                    seconds // 3600, (seconds % 3600) // 60, seconds % 60)

    def audio_add(self, url: str):
        """追加音轨：B 站 DASH 把音视频拆成两路，文件加载后单独挂进来"""
        self.send_command(['audio-add', url, 'select'])

    def set_media_http_headers(self, headers: dict):
        """设置后续网络请求附带的 HTTP 头，传空 dict 清除。

        走 mpv 全局属性而不是 loadfile 的 per-file options：DASH 音轨由
        audio-add 单独加载，per-file options 对它不生效。
        """
        value = ",".join(f"{key}: {val}" for key, val in (headers or {}).items())
        self.send_command(['set_property', 'http-header-fields', value])

    def set_media_title(self, data):
        """ data : string """
        self.title = data
        self.send_command(['set_property', 'title', data])
        # 同时发送 IPC 命令给 Lua 脚本，让它存储标题
        self.send_command(['script-message', 'set-hancast-title', data])

    def set_media_position(self, data):
        """ data : position, 00:00:00 """
        self.send_command(['seek', data, 'absolute'])

    def set_media_sub_file(self, data):
        self.send_command(['sub-add', data['url'], 'select', data['title']])

    def set_media_sub_show(self, data: bool):
        self.send_command(['set_property', 'sub-visibility', "yes" if data else "no"])

    def set_media_text(self, data: str, duration: int = 1000):
        self.send_command(['show-text', data, duration])

    def set_media_speed(self, data: float = 1):
        """
        :param data: range(0.01 - 100)
        """
        self.send_command(['set_property', 'speed', data])

    # ── IPC 观察 ──

    def set_observe(self):
        """Set several property that needed observe"""
        # 新 IPC 连接（含 mpv 进程重启后重连）重置进程级窗口状态，保留记忆
        with self._win_lock:
            self._force_window_enabled = False
            self._hidden_hwnd = None
            self._want_hide = False
            self._playback_ready = False
            self._video_dims = None
            self._last_applied_rect = None
            self._is_fullscreen = False
            self._restore_fullscreen = False
        self.send_command(
            ['observe_property', ObserveProperty.volume.value, 'volume'])
        self.send_command(
            ['observe_property', ObserveProperty.time_pos.value, 'time-pos'])
        self.send_command(
            ['observe_property', ObserveProperty.pause.value, 'pause'])
        self.send_command(
            ['observe_property', ObserveProperty.mute.value, 'mute'])
        self.send_command(
            ['observe_property', ObserveProperty.duration.value, 'duration'])
        self.send_command(
            ['observe_property', ObserveProperty.track_list.value, 'track-list'])
        self.send_command(
            ['observe_property', ObserveProperty.speed.value, 'speed'])
        self.send_command(
            ['observe_property', ObserveProperty.sub.value, 'sub-visibility'])
        # 全屏时的窗口矩形不是用户调好的尺寸，记下状态避免把它写进记忆
        self.send_command(
            ['observe_property', ObserveProperty.fullscreen.value, 'fullscreen'])
        # 观察视频实际输出宽高（已含旋转与像素宽高比），用于横竖屏自适应窗口
        self.send_command(
            ['observe_property', ObserveProperty.video_out_params.value, 'video-out-params'])

        logger.info("observe 命令已发送")
        self.set_media_volume(100)

    def update_state(self, res):
        """Update player state from mpv"""
        res = json.loads(res)
        if res.get('request_id'):
            self._accept_recast_duration(res)
            return
        logger.debug(f"MPV STATE: {res}")
        if 'id' in res:
            if res['id'] == ObserveProperty.volume.value:
                logger.info(res)
                if 'data' in res and res['data'] is not None:
                    self.set_state_volume(int(res['data']))
            elif res['id'] == ObserveProperty.time_pos.value:
                if 'data' not in res or res['data'] is None:
                    position = '00:00:00'
                else:
                    sec = int(res['data'])
                    position = '%d:%02d:%02d' % (sec // 3600, (sec % 3600) // 60, sec % 60)
                self.set_state_position(position)
            elif res['id'] == ObserveProperty.pause.value:
                logger.info(res)
                if self.playing is False:
                    return
                if res['data'] and res['data'] is not None:
                    self.pause = True
                    self.set_state_pause()
                else:
                    self.pause = False
                    self.set_state_play()
            elif res['id'] == ObserveProperty.mute.value:
                self.set_state_mute(res['data'])
            elif res['id'] == ObserveProperty.duration.value:
                if 'data' not in res or res['data'] is None:
                    duration = '00:00:00'
                else:
                    sec = int(res['data'])
                    duration = '%d:%02d:%02d' % (sec // 3600, (sec % 3600) // 60, sec % 60)
                    logger.info("update duration " + duration)
                self.set_state_duration(duration)
                if duration != '00:00:00':
                    self._request_recast_duration()
            elif res['id'] == ObserveProperty.track_list.value:
                if res['data'] and res['data'] is not None:
                    tracks = len(res['data'])
                    self.set_state('CurrentTrack', 0 if tracks == 0 else 1)
                    self.set_state('NumberOfTracks', tracks)
            elif res['id'] == ObserveProperty.speed.value:
                data = res.get('data', None)
                if data is not None:
                    self.set_state_speed(data)
            elif res['id'] == ObserveProperty.sub.value:
                data = res.get('data', None)
                if data is not None:
                    self.set_state_subtitle(data)
            elif res['id'] == ObserveProperty.fullscreen.value:
                with self._win_lock:
                    was_fs = self._is_fullscreen
                    self._is_fullscreen = bool(res.get('data'))
                    left_fs = was_fs and not self._is_fullscreen
                if left_fs:
                    self._win_event.set()
            elif res['id'] == ObserveProperty.video_out_params.value:
                data = res.get('data')
                if isinstance(data, dict):
                    dw = data.get('dw') or data.get('w')
                    dh = data.get('dh') or data.get('h')
                    if dw and dh and dw > 0 and dh > 0:
                        enable_fw = False
                        with self._win_lock:
                            self._video_dims = (float(dw), float(dh))
                            if self._window_center is not None or self._hidden_hwnd is not None:
                                self._pending_fit = True
                            if os.name == 'nt' and not self._force_window_enabled:
                                self._force_window_enabled = True
                                enable_fw = True
                        if enable_fw:
                            # 首次视频起播后再开 force-window，避免软件启动未投屏时弹黑窗
                            self.send_command(['set_property', 'force-window', 'yes'])
                        self._win_event.set()
                else:
                    with self._win_lock:
                        self._video_dims = None
        elif 'event' in res:
            logger.info(res)
            if res['event'] == 'end-file':
                self.playing = False
                if self._replacing_file:
                    logger.debug("end-file during file replacement, skip set_state_stop")
                    self._replacing_file = False
                elif 'reason' not in res:
                    self.set_state_stop()
                elif res['reason'] == 'error':
                    self.set_state_transport_error()
                elif res['reason'] == 'eof':
                    self.set_state_eof()
                else:
                    self.set_state_stop()
            elif res['event'] == 'start-file':
                self.playing = True
                self._replacing_file = False
            elif res['event'] == 'file-loaded':
                self._request_recast_duration()
            elif res['event'] == 'seek':
                pass
            elif res['event'] == 'idle':
                self.playing = False
                self.set_state_stop()
                if os.name == 'nt':
                    # 空闲时隐藏窗口而非销毁，下次投屏先在隐藏态摆位再显示，避免闪烁
                    with self._win_lock:
                        exit_fullscreen = self._is_fullscreen
                        if exit_fullscreen:
                            self._restore_fullscreen = True
                        self._video_dims = None
                        self._playback_ready = False
                        self._want_hide = True
                    if exit_fullscreen:
                        self.send_command(['set_property', 'fullscreen', False])
                    self._win_event.set()
            elif res['event'] == 'playback-restart':
                if os.name == 'nt':
                    with self._win_lock:
                        self._playback_ready = True
                    self._win_event.set()
                if self.pause:
                    self.set_state_pause()
                else:
                    self.set_state_play()
        else:
            logger.debug(res)

    # ── IPC 通信 ──

    def send_command(self, command, request_id=None):
        """Sending command to mpv"""
        logger.info(f"MPV CMD: {command}")
        with self.proc_lock:
            proc = self.proc
            if proc is None or proc.poll() is not None:
                logger.error(f"MPV 进程不可用，跳过命令: {command[0] if command else '?'}")
                return False
        data = {"command": command}
        if request_id is not None:
            data["request_id"] = request_id
        msg = json.dumps(data) + '\n'
        with self.command_lock:
            try:
                if os.name == 'nt':
                    self.ipc_sock.send_bytes(msg.encode())
                else:
                    self.ipc_sock.sendall(msg.encode())
                logger.info(f"MPV CMD sent OK: {command[0] if command else '?'}")
                return True
            except Exception as e:
                logger.error(f"MPV CMD FAILED: {command} error: {e}")
                return False

    def start_ipc(self):
        """Start ipc thread"""
        if self.ipc_running:
            logger.error("mpv ipc is already running")
            return
        self.ipc_running = True
        while self.ipc_running and self.running and self.mpv_thread.is_alive():
            try:
                time.sleep(0.5)
                logger.debug("mpv ipc socket start connect")
                if os.name == 'nt':
                    handler = _winapi.CreateFile(
                        self.mpv_sock,
                        _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, 0,
                        _winapi.NULL, _winapi.OPEN_EXISTING,
                        _winapi.FILE_FLAG_OVERLAPPED, _winapi.NULL)
                    self.ipc_sock = PipeConnection(handler)
                else:
                    self.ipc_sock = socket.socket(socket.AF_UNIX,
                                                  socket.SOCK_STREAM)
                    self.ipc_sock.connect(self.mpv_sock)
                self.ipc_once_connected = True
                logger.info(f"MPV IPC connected OK, socket: {self.mpv_sock}")
                self.set_observe()
                logger.info("observe 命令已发送, IPC 接收循环开始")
            except Exception as e:
                logger.debug("mpv ipc socket reconnecting: {}".format(str(e)))
                continue
            res = b''
            msgs = None
            while self.ipc_running:
                try:
                    if os.name == 'nt':
                        data = self.ipc_sock.recv_bytes(1048576)
                    else:
                        data = self.ipc_sock.recv(1048576)
                    if data == b'':
                        break
                    res += data
                    logger.debug(f"IPC 收到 {len(data)} 字节")
                    if data[-1] != 10:
                        continue
                except Exception as e:
                    logger.debug(e)
                    break
                try:
                    msgs = res.decode().strip().split('\n')
                    for msg in msgs:
                        logger.debug(f"MPV IPC收到: {msg}")
                        self.update_state(msg)
                except Exception as e:
                    logger.error("decode error: {}".format(e))
                finally:
                    res = b''
            self.ipc_sock.close()
            logger.info("mpv ipc stopped")

    # ── MPV 进程管理 ──

    def _create_job_object_windows(self):
        """Windows: 创建 Job Object（KILL_ON_JOB_CLOSE），确保进程树随持有者终止"""
        if os.name != 'nt':
            return None
        try:
            job = _kernel32.CreateJobObjectW(None, None)
            if not job:
                logger.error("CreateJobObjectW failed, err=%d",
                             ctypes.get_last_error())
                return None

            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", ctypes.wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.wintypes.DWORD),
                    ("Affinity", ctypes.POINTER(ctypes.c_ulong)),
                    ("PriorityClass", ctypes.wintypes.DWORD),
                    ("SchedulingClass", ctypes.wintypes.DWORD),
                ]

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

            if not _kernel32.SetInformationJobObject(
                job, JobObjectExtendedLimitInformation,
                ctypes.byref(info), ctypes.sizeof(info),
            ):
                logger.error("SetInformationJobObject failed, err=%d",
                             ctypes.get_last_error())
                _kernel32.CloseHandle(job)
                return None

            logger.info("Windows Job Object created (KILL_ON_JOB_CLOSE)")
            return job
        except Exception as e:
            logger.error(f"Failed to create Job Object: {e}")
            return None

    def _assign_to_job_windows(self, proc) -> bool:
        """将 MPV 进程加入 Job Object。返回 True 表示保护已建立。
        API 调用在 proc_lock 内执行，防止与 _close_job_object 的
        句柄关闭操作并发使用同一句柄。"""
        if os.name != 'nt':
            return False
        with self.proc_lock:
            job = self._job_handle
            if job is None:
                return False
            try:
                ok = _kernel32.AssignProcessToJobObject(job, int(proc._handle))
                if not ok:
                    err = ctypes.get_last_error()
                    logger.error(
                        "AssignProcessToJobObject failed (err=%d), "
                        "MPV NOT protected by Job Object", err)
                    return False
                logger.info(f"MPV assigned to Job Object (pid={proc.pid})")
                return True
            except Exception as e:
                logger.error(f"AssignProcessToJobObject exception: {e}")
                return False

    def _restore_fullscreen_if_needed(self) -> bool:
        """消费空闲前的全屏记忆并补回 mpv；命令发不出去时不留下假全屏态。"""
        with self._win_lock:
            if not self._restore_fullscreen:
                return False
            self._restore_fullscreen = False
            # 先记全屏态，避免 observe 回包前把全屏后的矩形写进窗口记忆
            self._is_fullscreen = True
        if not self.send_command(['set_property', 'fullscreen', True]):
            with self._win_lock:
                self._is_fullscreen = False
        return True

    def _track_player_window(self):
        """记住播放器窗口位置与横/竖屏大小，并在切视频时按视频宽高比自适应。

        - 位置记窗口中心点 (cx, cy)，横竖切换时在原地旋转，再按所在显示器工作区
          做边界钳位（支持多屏与负坐标，避免被任务栏遮挡）。
        - 大小按横/竖屏分开记面积；首次切到另一朝向时沿用另一朝向的面积等面积
          推导，直到用户手动调整该朝向窗口大小后才写入独立槽位。
        - 全部状态仅存本次运行的内存，进程退出即丢。
        """
        if os.name != 'nt':
            return
        _set_thread_dpi_awareness()
        last_hwnd = None
        while self.running and not self._stopping:
            self._win_event.wait(timeout=0.2)
            self._win_event.clear()
            if not self.running or self._stopping:
                break

            with self.proc_lock:
                proc = self.proc
            if proc is None or proc.poll() is not None:
                last_hwnd = None
                with self._win_lock:
                    self._hidden_hwnd = None
                continue

            with self._win_lock:
                hidden_hwnd = self._hidden_hwnd
                want_hide = self._want_hide
                is_fullscreen = self._is_fullscreen

            is_hidden = False
            if hidden_hwnd is not None:
                if _user32.IsWindow(hidden_hwnd):
                    hwnd = hidden_hwnd
                    is_hidden = True
                else:
                    with self._win_lock:
                        self._hidden_hwnd = None
                    hwnd = _find_player_window(proc.pid)
            else:
                hwnd = _find_player_window(proc.pid)

            if hwnd is None:
                if last_hwnd is not None:
                    last_hwnd = None  # 窗口已关闭，保留中心点与横竖屏记忆
                    self._is_fullscreen = False
                with self._win_lock:
                    self._last_applied_rect = None
                    self._want_hide = False
                continue

            if want_hide:
                if not is_hidden:
                    # 先设完全透明再 SW_HIDE：即使新视频进来时 mpv 内部抢先 ShowWindow，
                    # 在我们 SetWindowPos 摆位完成前人眼也看不到居中闪烁。
                    _set_window_cloaked(hwnd, True)
                    _user32.ShowWindow(hwnd, _SW_HIDE)
                with self._win_lock:
                    self._hidden_hwnd = hwnd
                    self._want_hide = False
                    self._last_applied_rect = None
                last_hwnd = hwnd
                continue

            if hwnd != last_hwnd:
                last_hwnd = hwnd
                with self._win_lock:
                    self._last_applied_rect = None
                    if self._window_center is not None:
                        self._pending_fit = True

            if not is_hidden and (
                is_fullscreen or _user32.IsIconic(hwnd) or _user32.IsZoomed(hwnd)
            ):
                continue  # 全屏/最小化/最大化的矩形不是用户调好的窗口尺寸

            rect = _player_client_rect(hwnd)
            if rect is None:
                continue

            with self._win_lock:
                pending = self._pending_fit
                video_dims = self._video_dims
                playback_ready = self._playback_ready
                anchor = self._window_center
                areas = dict(self._orientation_areas)
                last_rect = self._last_applied_rect

            if is_hidden and (video_dims is None or not playback_ready):
                # 窗口处于空闲隐藏态，等新视频 vo_reconfig 与首帧就绪后再摆位显示
                continue

            if pending or is_hidden:
                if video_dims is None or not playback_ready:
                    # 等新视频 vo_reconfig 与首帧就绪，避免被 mpv 中间态放大后再缩回
                    continue
                applied_rect = rect
                if anchor is not None and areas:
                    aspect = video_dims[0] / video_dims[1]
                    work_area = _monitor_work_area(anchor[0], anchor[1], hwnd)
                    frame_size = _window_frame_size(hwnd)
                    target = _compute_target_rect(
                        aspect, anchor, areas,
                        work_area=work_area, frame_size=frame_size,
                    )
                    if target is not None:
                        if any(abs(a - b) > 2 for a, b in zip(rect, target)):
                            _apply_client_rect(hwnd, target)
                        applied_rect = target
                if is_hidden:
                    _user32.ShowWindow(hwnd, _SW_SHOW)
                    _set_window_cloaked(hwnd, False)
                    with self._win_lock:
                        self._hidden_hwnd = None
                with self._win_lock:
                    self._last_applied_rect = applied_rect
                    self._last_origin = (applied_rect[0], applied_rect[1])
                    # 仅当 video_dims 没在计算期间又变了时清除 pending
                    if self._video_dims == video_dims:
                        self._pending_fit = False
                self._restore_fullscreen_if_needed()
                continue

            if video_dims is None:
                continue

            if playback_ready and self._restore_fullscreen_if_needed():
                continue

            x, y, w, h = rect
            orientation = _video_orientation(video_dims[0], video_dims[1])

            if last_rect is None:
                # 首次自然建窗：记下中心点与当前朝向的面积
                with self._win_lock:
                    self._window_center = (x + w / 2.0, y + h / 2.0)
                    self._orientation_areas[orientation] = float(w * h)
                    self._last_applied_rect = rect
                    self._last_origin = (x, y)
                continue

            lx, ly, lw, lh = last_rect
            moved = abs(x - lx) > 2 or abs(y - ly) > 2
            resized = abs(w - lw) > 2 or abs(h - lh) > 2
            if moved or resized:
                with self._win_lock:
                    self._window_center = (x + w / 2.0, y + h / 2.0)
                    if resized:
                        self._orientation_areas[orientation] = float(w * h)
                    self._last_applied_rect = rect
                    self._last_origin = (x, y)

    def start_mpv(self):
        """Start mpv thread"""
        error_time = 3
        while self.running and not self._stopping and error_time > 0:
            self.set_state_speed('1')
            # mpv default params
            params = [
                self.path,
                '--input-ipc-server={}'.format(self.mpv_sock),
                '--image-display-duration=inf',
                '--idle=yes',
                '--no-terminal',
                '--on-all-workspaces',
                '--hwdec=yes',
                '--save-position-on-quit=yes',
                # 换片不重排窗口：mpv 默认 auto-window-resize=yes，视频尺寸或
                # 宽高比一变就按 mpv.conf 的 autofit 重算窗口大小，表现为切换
                # 视频后播放器位置/大小被重置。关掉后窗口在本次运行内保持原样。
                '--auto-window-resize=no',
            ]

            # Linux 随包 mpv 不会自动读取同级的 portable_config；显式指定配置目录，
            # 并覆盖 thumbfast 配置里仅适用于 Windows mpv.net 的 mpv_path。
            if sys.platform.startswith('linux'):
                mpv_path = os.path.abspath(self.path)
                portable_config = os.path.join(os.path.dirname(mpv_path), 'portable_config')
                # 让桌面环境把播放器窗口归到 HanCast 图标下：Wayland 读 app_id，
                # X11 读 WM_CLASS 实例名，均对应桌面入口里的 StartupWMClass。
                params += [
                    '--wayland-app-id=HanCast',
                    '--x11-name=HanCast',
                ]
                if os.path.isdir(portable_config):
                    params += [
                        f'--config-dir={portable_config}',
                        f'--script-opts=thumbfast-mpv_path={mpv_path}',
                    ]

            # set darwin only options
            if sys.platform == 'darwin':
                params += [
                    '--ontop-level=system',
                    '--on-all-workspaces',
                    '--macos-app-activation-policy=accessory',
                ]

            # start mpv
            logger.info("mpv starting")
            try:
                popen_kwargs = dict(
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,  # 不捕获 stderr，避免管道阻塞
                    stdin=subprocess.PIPE,
                )
                if os.name == 'nt':
                    popen_kwargs['creationflags'] = (
                        subprocess.CREATE_NO_WINDOW  # 不创建控制台窗口
                    )

                # _stopping 检查必须在 proc_lock 内，与 Popen 原子化：
                # stop() 先设 _stopping 再拿锁，此处拿锁后检查，
                # 保证 stop() 要么在 Popen 前看到无进程、要么在此处看到停止标志
                with self.proc_lock:
                    if self._stopping:
                        break
                    self.proc = subprocess.Popen(params, **popen_kwargs)
                    proc = self.proc

                # 创建后再次检查：stop() 可能在锁释放后、此处之前执行
                if self._stopping:
                    with self.proc_lock:
                        p = self.proc
                        self.proc = None
                    if p is not None:
                        try:
                            p.kill()
                            p.wait(timeout=2.0)
                        except Exception:
                            pass
                    break

                # Windows: 将 MPV 加入 Job Object（进程树随 sidecar 终止）
                self._assign_to_job_windows(proc)

                # 等待 MPV 退出（轮询标志，stop() 可随时中断）
                while self.running and not self._stopping and proc.poll() is None:
                    try:
                        proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        pass
            except Exception as e:
                logger.error(e)
            logger.info("mpv stopped")
            if self.running and not self._stopping and not self.ipc_once_connected:
                # There should be a problem with the MPV startup parameters
                time.sleep(1)
                error_time -= 1
                logger.error("mpv restarting")
        if error_time <= 0:
            logger.error("mpv cannot start")

    # ── 生命周期 ──

    def start(self):
        """Start mpv and mpv ipc"""
        super().start()
        logger.info("starting mpv and mpv ipc")
        # Windows: 创建 Job Object，保护 MPV 进程树
        if os.name == 'nt':
            self._job_handle = self._create_job_object_windows()
        self.mpv_thread = threading.Thread(target=self.start_mpv, daemon=True)
        self.mpv_thread.start()
        self.ipc_thread = threading.Thread(target=self.start_ipc, daemon=True)
        self.ipc_thread.start()
        if os.name == 'nt':
            self.win_thread = threading.Thread(
                target=self._track_player_window, daemon=True)
            self.win_thread.start()

    def stop(self):
        """Stop mpv and mpv ipc — 正常关闭路径（优雅优先）"""
        self._stopping = True
        super().stop()
        logger.info("stopping mpv and mpv ipc")

        # 1. 停止 IPC 接收循环
        self.ipc_running = False
        self._win_event.set()

        # 2. 通过 IPC 发送 quit（best-effort）
        self.send_command(['quit'])

        # 3. 等待 MPV 正常退出，超时后强制终止
        self._terminate_mpv(graceful=True)

        # 4. 等待后台线程结束
        self._join_threads()

        # 5. 关闭 Job Object（Windows: 释放后 OS 自动终止残留进程）
        self._close_job_object()

    def shutdown(self):
        """外部强制关闭（Rust SidecarManager 调用）— 幂等，检查实际资源而非 running 标志"""
        self._stopping = True
        self.running = False
        self.ipc_running = False
        self._win_event.set()

        logger.info("MPV shutdown requested")

        # 尝试 IPC quit（best-effort）
        try:
            self.send_command(['quit'])
        except Exception:
            pass

        # 强制终止并回收进程
        self._terminate_mpv(graceful=False)

        # 等待线程
        self._join_threads()

        # 关闭 Job Object
        self._close_job_object()

    def _terminate_mpv(self, graceful: bool):
        """统一的进程终止逻辑：优雅等待（可选）→ kill → wait 回收。
        由 stop() 和 shutdown() 共用，确保所有路径都正确回收进程。"""
        with self.proc_lock:
            proc = self.proc
        if proc is None:
            return

        if proc.poll() is not None:
            # 进程已退出，只需回收（wait 清除僵尸状态）
            try:
                proc.wait(timeout=0.5)
            except Exception:
                pass
            return

        if graceful:
            # 先等待正常退出
            try:
                proc.wait(timeout=1.0)
                return  # 正常退出
            except subprocess.TimeoutExpired:
                logger.warning("MPV did not exit gracefully, force killing")

        # 强制终止
        try:
            proc.kill()
        except OSError:
            pass

        # 回收进程（kill 后必须 wait，否则产生僵尸进程）
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            logger.error("MPV did not exit after kill (pid=%s)", proc.pid)

    def _join_threads(self):
        """等待后台线程结束。超时后记录错误（线程可能仍在执行）。"""
        if self.mpv_thread is not None and self.mpv_thread.is_alive():
            self.mpv_thread.join(timeout=2.0)
            if self.mpv_thread.is_alive():
                logger.error("mpv_thread did not exit within 2s (daemon thread)")
        if self.ipc_thread is not None and self.ipc_thread.is_alive():
            self.ipc_thread.join(timeout=2.0)
            if self.ipc_thread.is_alive():
                logger.error("ipc_thread did not exit within 2s (daemon thread)")
        if self.win_thread is not None and self.win_thread.is_alive():
            self.win_thread.join(timeout=1.0)
            if self.win_thread.is_alive():
                logger.error("win_thread did not exit within 1s (daemon thread)")

    def _close_job_object(self):
        """关闭 Windows Job Object（KILL_ON_JOB_CLOSE：关闭后 OS 终止 Job 内所有进程）。
        取走、置空、CloseHandle 全部在 proc_lock 内完成，
        防止与 _assign_to_job_windows 的 API 调用并发使用同一句柄。"""
        if os.name != 'nt':
            return
        with self.proc_lock:
            job = self._job_handle
            self._job_handle = None
            if job is not None:
                if not _kernel32.CloseHandle(job):
                    logger.error("CloseHandle(job) failed, err=%d",
                                 ctypes.get_last_error())
                else:
                    logger.debug("Job Object closed")
