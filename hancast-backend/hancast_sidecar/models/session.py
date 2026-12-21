"""
设备投屏会话 - 管理单个设备的投屏状态和控制
"""
import threading
import logging
import re
from typing import Optional, Callable, Any
from .cast import CastState
from ..protocol.dlna import DLNAProtocol
from .device import Device

logger = logging.getLogger("hancast.session")
_DURATION = re.compile(r"([0-9]+):([0-5][0-9]):([0-5][0-9])(?:\.([0-9]+))?")


def _has_duration(value):
    match = _DURATION.fullmatch(value) if isinstance(value, str) else None
    return bool(match and any(part and part.strip("0") for part in match.groups()))


class DeviceCastSession:
    """
    单个设备的投屏会话

    每个设备维护独立的：
    - DLNAProtocol 实例（协议控制）
    - CastState 状态（播放状态）
    - 进度轮询线程
    """

    def __init__(self, device: Device, media_server: Any):
        self.device = device
        self.device_id = device.id
        self.protocol = DLNAProtocol()
        self.protocol.set_device(device)
        if not self.protocol.has_control_url():
            # 没有控制地址时所有指令都会被跳过，与其假装投屏成功不如直接报错
            raise RuntimeError(f"Device has no DLNA control URL: {device.ip}:{device.port}")
        self.cast_state = CastState(device_id=self.device_id)
        self.media_server = media_server

        # 进度轮询
        self._poll_running = False
        self._poll_thread: Optional[threading.Thread] = None
        self._poll_callback: Optional[Callable] = None
        self._media_lock = threading.Lock()
        self._media_generation = 0
        self._media_uri = None
        self._using_duration_hint = False

        logger.info(f"DeviceCastSession created for: {device.display_name} ({device.ip})")

    def play(self, media_uri: str, mime_type: str = "", duration_hint: Optional[str] = None) -> None:
        """播放媒体"""
        # 如果是本地文件，通过媒体服务器提供 HTTP 访问
        if not media_uri.startswith("http"):
            media_uri = self.media_server.serve_file(media_uri)

        with self._media_lock:
            self._media_generation += 1
            self._media_uri = None
        self.protocol.play(media_uri)
        with self._media_lock:
            self._media_uri = media_uri
            self.cast_state.status = "playing"
            self.cast_state.position = self.protocol.get_state_position() or "00:00:00"
            self._using_duration_hint = _has_duration(duration_hint)
            self.cast_state.duration = duration_hint if self._using_duration_hint else "00:00:00"

        # 图片类媒体不需要轮询进度
        if mime_type.startswith("image/"):
            logger.info(f"Image cast, skip progress polling: {mime_type}")
        else:
            self.start_poll()

    def stop(self, notify_remote: bool = True) -> None:
        """停止播放

        本地状态无条件清理；远端可能已离线，Stop 通知失败不能阻断清理。
        notify_remote=False 用于设备已确认离线、无需再发 Stop 的场景。
        """
        with self._media_lock:
            self._media_generation += 1
            self._media_uri = None
        self.stop_poll()
        self.cast_state.status = "idle"
        if notify_remote:
            try:
                self.protocol.stop()
            except Exception as e:
                logger.warning(f"Failed to notify device stop: {e}")

    def pause(self) -> None:
        """暂停播放"""
        self.protocol.pause()
        self.cast_state.status = "paused"

    def resume(self) -> None:
        """恢复播放"""
        self.protocol.play()
        self.cast_state.status = "playing"

    def seek(self, position: str) -> None:
        """跳转进度"""
        self.protocol.seek(position)

    def set_volume(self, volume: int) -> int:
        """设置音量"""
        self.protocol.set_volume(volume)
        self.cast_state.volume = volume
        return volume

    def set_mute(self, muted: bool) -> None:
        """设置静音"""
        self.protocol.set_mute(muted)
        self.cast_state.is_muted = muted

    def get_state(self) -> dict:
        """获取投屏状态"""
        return self.cast_state.to_dict()

    def get_cast_info(self) -> dict:
        """获取详细的投屏信息"""
        url = self.protocol.get_state_url()
        title = self.protocol.get_state_title()
        # position/duration 由 _poll_loop 轮询远端设备后写入 cast_state，
        # protocol 内部 state 未同步这些值，因此必须从 cast_state 读取
        return {
            "device_id": self.device_id,
            "device_name": self.device.display_name,
            "url": url or "",
            "title": title or "",
            "duration": self.cast_state.duration or "00:00:00",
            "position": self.cast_state.position or "00:00:00",
            "status": self.cast_state.status or "idle",
            "cast_state": self.cast_state.to_dict(),
        }

    def set_poll_callback(self, callback: Callable) -> None:
        """设置进度轮询回调"""
        self._poll_callback = callback

    def start_poll(self) -> None:
        """启动进度轮询线程"""
        if self._poll_running:
            return
        self._poll_running = True
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        logger.debug(f"Progress polling started for device: {self.device.display_name}")

    def stop_poll(self) -> None:
        """停止进度轮询线程"""
        self._poll_running = False
        logger.debug(f"Progress polling stopped for device: {self.device.display_name}")

    def _update_progress(self, generation, pos_info):
        duration = pos_info.get('TrackDuration')
        position = pos_info.get('RelTime')
        remote_uri = pos_info.get('TrackURI')
        with self._media_lock:
            if generation != self._media_generation or self._media_uri is None:
                return
            if _has_duration(duration):
                self.cast_state.duration = duration
                self._using_duration_hint = False
            elif (self._using_duration_hint and remote_uri
                  and remote_uri != "NOT_IMPLEMENTED" and remote_uri != self._media_uri):
                self.cast_state.duration = "00:00:00"
                self._using_duration_hint = False
            if position and position != '00:00:00':
                self.cast_state.position = position

    def _poll_loop(self) -> None:
        """轮询远程设备的播放进度"""
        transport_check_counter = 0
        last_status = self.cast_state.status  # 记录上次状态，用于检测变化
        # 首次轮询前等待，让 DLNA 设备有时间加载媒体元数据
        # 部分设备在收到 SetAVTransportURI+Play 后需要 2-3 秒才返回正确的
        # TrackDuration/RelTime，否则持续返回 00:00:00
        threading.Event().wait(2.0)

        while self._poll_running:
            try:
                with self._media_lock:
                    generation = self._media_generation
                pos_info = self.protocol.get_position_info()
                self._update_progress(generation, pos_info)

                # 传输状态只每 3 秒查一次（变化不频繁，减少网络开销）
                transport_check_counter += 1
                if transport_check_counter >= 3:
                    transport_check_counter = 0
                    transport_info = self.protocol.get_transport_info()
                    state = transport_info.get('CurrentTransportState', '')
                    if state == 'STOPPED':
                        logger.info(f"Playback stopped on device: {self.device.display_name}")
                        self.cast_state.status = "idle"
                        self.stop_poll()
                        # 触发回调通知前端
                        if self._poll_callback:
                            self._poll_callback(self.device_id, "playback_stopped")
                        return
                    elif state == 'PLAYING':
                        self.cast_state.status = "playing"
                    elif state == 'PAUSED_PLAYBACK':
                        self.cast_state.status = "paused"

                    # 检测状态变化，触发回调通知前端
                    # 前端依赖 cast_state_changed 事件同步 simTimers 状态
                    if self.cast_state.status != last_status:
                        logger.info(f"Device {self.device.display_name} status changed: {last_status} -> {self.cast_state.status}")
                        last_status = self.cast_state.status
                        if self._poll_callback:
                            self._poll_callback(self.device_id, "status_changed")

                # 触发回调
                if self._poll_callback:
                    self._poll_callback(self.device_id, "progress_update")

            except Exception as e:
                logger.error(f"Polling failed for device {self.device.display_name}: {e}")

            # 轮询间隔
            threading.Event().wait(1.0)
