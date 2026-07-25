"""
AI-PEN 录音笔蓝牙管理工具 - BLE Worker
"""

import os, asyncio, datetime, struct, platform
from typing import Optional, List, Dict, Tuple

from PyQt6.QtCore import QThread, pyqtSignal, QObject
from PyQt6.QtWidgets import QMessageBox

from bleak import BleakScanner

from .constants import UUID_FFF1, UUID_FFE1, UUID_FFE2, FILE_FORMAT
from .utils import crc16, build_frame, fmt_size, parse_audio_frame, resolve_audio_packet_profile
from .protocol import AIPenProtocol


class AsyncThread(QThread):
    """asyncio 后台线程"""

    def __init__(self, worker):
        super().__init__()
        self.worker = worker
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    def run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.worker.set_loop(self.loop)
        self.loop.run_forever()

    def stop(self):
        if self.loop:
            self.loop.call_soon_threadsafe(self.loop.stop)


class BleWorker(QObject):
    # ── 信号 ──────────────────────────────────────
    device_found = pyqtSignal(dict)
    scan_finished = pyqtSignal()
    connected = pyqtSignal(dict)
    disconnected = pyqtSignal()
    device_info = pyqtSignal(dict)
    file_list_ready = pyqtSignal(list)
    download_progress = pyqtSignal(int, int)
    download_done = pyqtSignal(str, float)
    download_error = pyqtSignal(str)
    delete_done = pyqtSignal(str, bool)
    reset_done = pyqtSignal(bool)
    wifi_done = pyqtSignal(str, bool)
    wifi_info = pyqtSignal(dict)
    wifi_config = pyqtSignal(dict)
    wifi_connected = pyqtSignal(bool, str)
    wifi_ftp_ready = pyqtSignal(dict)
    ftp_file_list_ready = pyqtSignal(list)
    ftp_download_done = pyqtSignal(str, str)
    ftp_download_error = pyqtSignal(str, str)
    ftp_delete_done = pyqtSignal(str, bool)
    ftp_clear_done = pyqtSignal(bool)
    recording_started = pyqtSignal(bool)
    recording_stopped = pyqtSignal(bool)
    transcription_status = pyqtSignal(dict)
    transcription_text = pyqtSignal(str)
    ota_progress = pyqtSignal(int, int, str)
    ota_completed = pyqtSignal(bool, str)
    custom_cmd_burst_done = pyqtSignal(bool, str)
    log_msg = pyqtSignal(str, str)
    status_msg = pyqtSignal(str)
    wifi_dialog_requested = pyqtSignal(str, str)  # title, text — shown on main thread

    def __init__(self):
        super().__init__()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._client: Optional[AIPenProtocol] = None
        self._scanning = False
        self._streaming = False
        self._save_dir: str = os.path.expanduser("~")
        self._current_device = None
        self._dialog_event: Optional[asyncio.Event] = None
        self._dialog_result: int = 0
        self._custom_cmd_burst_abort = False

    def set_loop(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop

    def submit(self, coro):
        if self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, self.loop)

    async def _set_dialog_result(self, result: int):
        """Called from main thread via submit() after user closes dialog."""
        self._dialog_result = result
        if self._dialog_event and not self._dialog_event.is_set():
            self._dialog_event.set()

    # ── 公开 API ──────────────────────────────────────
    def start_scan(self, duration: float = 8.0, name_filter: str = "", show_all: bool = False):
        self.submit(self._scan(duration, name_filter, show_all))

    def stop_scan(self):
        self._scanning = False

    def connect_device(self, device):
        self.submit(self._connect(device))

    def disconnect_device(self):
        self.submit(self._disconnect())

    def refresh_info(self):
        self.submit(self._refresh_info())

    def list_files(self):
        self.submit(self._list_files())

    def download_file(self, filename: str, fmt_code: int, save_dir: str):
        self.submit(self._download_file(filename, fmt_code, save_dir))

    def delete_file(self, filename: str):
        self.submit(self._delete_file(filename))

    def reset_device(self):
        self.submit(self._reset_device())

    def power_off(self):
        self.submit(self._power_off())

    def get_wifi_info(self):
        self.submit(self._get_wifi_info())

    def get_wifi_config(self):
        self.submit(self._get_wifi_config())

    def auto_connect_wifi(self, ssid: str, password: str):
        self.submit(self._auto_connect_wifi(ssid, password))

    def set_wifi(self, enable: bool):
        self.submit(self._set_wifi(enable))

    def clear_all_files(self):
        self.submit(self._clear_all_files())

    def ftp_list_files(self, ftp_info: dict):
        self.submit(self._ftp_list_files(ftp_info))

    def ftp_download_file(self, filename: str, ftp_info: dict, save_dir: str):
        self.submit(self._ftp_download_file(filename, ftp_info, save_dir))

    def ftp_download_selected(self, files: list, ftp_info: dict, save_dir: str):
        self.submit(self._ftp_download_selected(files, ftp_info, save_dir))

    def ftp_delete_file(self, filename: str, ftp_info: dict):
        self.submit(self._ftp_delete_file(filename, ftp_info))

    def ftp_clear_all(self, ftp_info: dict):
        self.submit(self._ftp_clear_all(ftp_info))

    def start_recording(self):
        self.submit(self._start_recording())

    def stop_recording(self):
        self.submit(self._stop_recording())

    def pause_recording(self):
        self.submit(self._pause_recording())

    def resume_recording(self):
        self.submit(self._resume_recording())

    def get_record_state(self):
        self.submit(self._get_record_state())

    def get_transcription_status(self):
        self.submit(self._get_transcription_status())

    def set_realtime_asr(self, enable: bool):
        self.submit(self._set_realtime_asr(enable))

    def start_realtime_stream(self, save_dir: str = ""):
        self._streaming = True
        if save_dir:
            self._save_dir = save_dir
        self.submit(self._start_realtime_stream())

    def stop_realtime_stream(self):
        self._streaming = False
        self.submit(self._stop_realtime_stream())

    def query_fw_version(self):
        self.submit(self._query_fw_version())

    def query_dsp_version(self):
        self.submit(self._query_dsp_version())

    def start_ota_bluetooth(self, firmware_path: str):
        self.submit(self._start_ota_bluetooth(firmware_path))

    def start_ota_wifi(self, firmware_path: str, ftp_info: dict):
        self.submit(self._start_ota_wifi(firmware_path, ftp_info))

    def send_custom_hex(
        self,
        hex_text: str,
        *,
        raw_frame: bool = False,
        use_ffe1: bool = False,
        wait_resp: bool = True,
    ):
        self.submit(
            self._send_custom_hex(
                hex_text, raw_frame=raw_frame, use_ffe1=use_ffe1, wait_resp=wait_resp
            )
        )

    def send_custom_hex_burst(
        self,
        hex_text: str,
        *,
        count: int,
        interval_ms: int,
        raw_frame: bool = False,
        use_ffe1: bool = False,
        wait_resp: bool = True,
    ):
        self._custom_cmd_burst_abort = False
        self.submit(
            self._send_custom_hex_burst(
                hex_text,
                count=count,
                interval_ms=interval_ms,
                raw_frame=raw_frame,
                use_ffe1=use_ffe1,
                wait_resp=wait_resp,
            )
        )

    def stop_custom_hex_burst(self):
        self._custom_cmd_burst_abort = True

    # ── 内部异步实现 ─────────────────────────────────
    async def _scan(self, duration: float, name_filter: str, show_all: bool):
        self._scanning = True
        self.log_msg.emit(f"🔍 开始扫描 (时长 {duration:.0f}s, 过滤: '{name_filter or '无'}')", "info")
        self.status_msg.emit("正在扫描蓝牙设备...")
        found: dict[str, dict] = {}

        def cb(device, adv):
            if not self._scanning:
                return
            addr = device.address
            name = device.name or adv.local_name or "Unknown"
            rssi = adv.rssi if adv.rssi is not None else getattr(device, "rssi", None)
            if rssi is None:
                rssi = -100
            match = True
            if name_filter and not show_all:
                match = name_filter.lower() in name.lower()
            elif not show_all and name_filter == "":
                match = True
            if not match:
                return
            prev = found.get(addr)
            info = {"device": device, "name": name, "address": addr, "rssi": rssi}
            if prev and prev.get("rssi") == rssi:
                return
            is_new = prev is None
            found[addr] = info
            self.device_found.emit(info)
            if is_new:
                self.log_msg.emit(f"  发现: {name} [{addr}] RSSI={rssi}", "rx")

        try:
            async with BleakScanner(cb):
                end_t = asyncio.get_event_loop().time() + duration
                while self._scanning and asyncio.get_event_loop().time() < end_t:
                    await asyncio.sleep(0.2)
        except Exception as e:
            self.log_msg.emit(f"扫描出错: {e}", "err")

        self._scanning = False
        self.scan_finished.emit()
        self.log_msg.emit(f"✅ 扫描完成，共发现 {len(found)} 台设备", "ok")
        self.status_msg.emit("扫描完成")

    async def _connect(self, device):
        self.log_msg.emit(f"🔗 正在连接 {device.address} ...", "info")
        self.status_msg.emit(f"正在连接 {device.address}...")
        proto = AIPenProtocol(self)
        ok = await proto.connect(device)
        if ok:
            self._client = proto
            info = await proto.get_all_info()
            self.connected.emit(info)
            self.device_info.emit(info)
            self.status_msg.emit(f"已连接: {device.name or device.address}")
        else:
            self.status_msg.emit("连接失败")

    async def _disconnect(self):
        if self._client:
            await self._client.disconnect()
            self._client = None
        self._current_device = None
        self.disconnected.emit()
        self.status_msg.emit("已断开连接")

    async def _refresh_info(self):
        if not self._client:
            return
        info = await self._client.get_all_info()
        self.device_info.emit(info)

    async def _list_files(self):
        if not self._client:
            self.log_msg.emit("未连接设备", "warn")
            return
        self.log_msg.emit("📋 查询文件列表...", "info")
        self.status_msg.emit("正在获取文件列表...")
        files = await self._client.list_files()
        self.file_list_ready.emit(files)
        self.log_msg.emit(f"✅ 获取到 {len(files)} 个文件", "ok")
        self.status_msg.emit(f"文件列表: {len(files)} 个文件")

    async def _download_file(self, filename: str, fmt_code: int, save_dir: str):
        if not self._client:
            self.log_msg.emit("未连接设备", "warn")
            return
        self.log_msg.emit(f"📥 开始下载: {filename}", "info")
        self.status_msg.emit(f"正在下载: {filename}")
        result = await self._client.download_file(
            filename, fmt_code, save_dir,
            progress_cb=lambda cur, tot: self.download_progress.emit(cur, tot),
        )
        if result:
            speed = result.get("speed_kbs", 0)
            path = result.get("path", "")
            self.download_done.emit(path, speed)
            self.log_msg.emit(f"✅ 下载完成: {path} ({speed:.1f} KB/s)", "ok")
            self.status_msg.emit(f"下载完成: {os.path.basename(path)}")
        else:
            self.download_error.emit(filename)
            self.log_msg.emit(f"❌ 下载失败: {filename}", "err")
            self.status_msg.emit("下载失败")

    async def _delete_file(self, filename: str):
        if not self._client:
            return
        self.log_msg.emit(f"🗑️  删除文件: {filename}", "info")
        ok = await self._client.delete_file(filename)
        self.delete_done.emit(filename, ok)
        self.log_msg.emit(f"{'✅' if ok else '❌'} 删除{'成功' if ok else '失败'}: {filename}", "ok" if ok else "err")

    async def _reset_device(self):
        if not self._client:
            return
        self.log_msg.emit("🔄 重置设备...", "warn")
        ok = await self._client.reset_device()
        self.reset_done.emit(ok)
        self.log_msg.emit(f"{'✅' if ok else '❌'} 重置{'成功' if ok else '失败'}", "ok" if ok else "err")

    async def _power_off(self):
        if not self._client:
            return
        self.log_msg.emit("🔌 关机...", "warn")
        await self._client.power_off()

    async def _get_wifi_info(self):
        if not self._client:
            return
        self.log_msg.emit("📡 获取 WiFi 信息...", "info")
        info = await self._client.get_wifi_info()
        self.wifi_info.emit(info)

    async def _get_wifi_config(self):
        if not self._client:
            return
        self.log_msg.emit("📋 获取WiFi配置信息（SSID/密码）...", "info")
        config = await self._client.get_wifi_config()
        self.wifi_config.emit(config)

    async def _set_wifi(self, enable: bool):
        if not self._client:
            return
        action = "开启" if enable else "关闭"
        self.log_msg.emit(f"📡 {action} WiFi...", "info")
        ok = await self._client.set_wifi(enable)
        self.wifi_done.emit(action, ok)
        self.log_msg.emit(f"{'✅' if ok else '❌'} WiFi {action}{'成功' if ok else '失败'}", "ok" if ok else "err")

    async def _clear_all_files(self):
        if not self._client:
            return
        self.log_msg.emit("🗑️  清空所有录音文件...", "warn")
        ok = await self._client.clear_all_files()
        self.log_msg.emit(f"{'✅' if ok else '❌'} 清空{'成功' if ok else '失败'}", "ok" if ok else "err")

    # ── 录音控制 ─────────────────────────────────────────────────
    async def _start_recording(self):
        if not self._client:
            self.log_msg.emit("未连接设备", "warn")
            return
        self.log_msg.emit("🎤 开始录音...", "info")
        result = await self._client.start_recording()
        ok = result.get("ok", False)
        error = result.get("error", "")
        file_id = result.get("file_id", "")
        if not ok:
            self.log_msg.emit(f"❌ 录音失败: {error}", "err")
            self.recording_started.emit(False)
            return
        self.log_msg.emit(f"✅ 录音开始  文件ID: {file_id}", "ok")
        self.recording_started.emit(True)
        self.transcription_status.emit({"_file_id": file_id})

    async def _stop_recording(self):
        if not self._client:
            self.log_msg.emit("未连接设备", "warn")
            return
        self.log_msg.emit("⏹️ 停止录音...", "info")
        result = await self._client.stop_recording()
        ok = result.get("ok", False)
        file_id = result.get("file_id", "")
        self.log_msg.emit(f"{'✅' if ok else '❌'} 录音{'已停止' if ok else '停止失败'}  文件ID: {file_id}", "ok" if ok else "err")
        self.recording_stopped.emit(ok)

    async def _pause_recording(self):
        if not self._client:
            return
        ok = await self._client.pause_recording()
        self.log_msg.emit(f"{'✅' if ok else '❌'} 录音{'已暂停' if ok else '暂停失败'}", "ok" if ok else "err")
        self.recording_started.emit(not ok)

    async def _resume_recording(self):
        if not self._client:
            return
        ok = await self._client.resume_recording()
        self.log_msg.emit(f"{'✅' if ok else '❌'} 录音{'已恢复' if ok else '恢复失败'}", "ok" if ok else "err")

    async def _get_record_state(self):
        if not self._client:
            return
        state = await self._client.get_record_state()
        self.transcription_status.emit({"_record_state": state})

    # ── 实时转录 ─────────────────────────────────────────────────
    async def _get_transcription_status(self):
        if not self._client:
            return
        self.log_msg.emit("📝 获取转录状态...", "info")
        status = await self._client.get_transcription_status()
        self.transcription_status.emit(status)

    async def _set_realtime_asr(self, enable: bool):
        if not self._client:
            return
        action = "开启" if enable else "关闭"
        self.log_msg.emit(f"📝 {action}实时转录...", "info")
        ok = await self._client.set_realtime_asr(enable)
        self.log_msg.emit(f"{'✅' if ok else '❌'} 实时转录{action}{'成功' if ok else '失败'}", "ok" if ok else "err")
        self.transcription_status.emit({"_asr_set": enable, "_asr_ok": ok})

    async def _start_realtime_stream(self):
        if not self._client:
            self.log_msg.emit("未连接设备", "warn")
            return

        ok = await self._client.set_realtime_asr(True)
        if not ok:
            self.log_msg.emit("⚠️ 实时转录开启失败，仍继续录音", "warn")
        else:
            self.log_msg.emit("✅ 实时转录已开启", "ok")

        info = await self._client.get_all_info()
        fmt_code = info.get("fmt_code", 0x03)
        data_size = 240 if fmt_code == 0x02 else 288

        result = await self._client.start_recording()
        if not result.get("ok"):
            error = result.get("error", "未知错误")
            self.log_msg.emit(f"❌ 录音启动失败: {error}", "err")
            self.recording_started.emit(False)
            return

        file_id = result.get("file_id", "")
        self.log_msg.emit(f"✅ 实时转录录音开始  文件ID: {file_id}", "ok")
        self.recording_started.emit(True)
        self.transcription_status.emit({"_file_id": file_id, "_stream_mode": True})

        proto = self._client
        raw_chunks: Dict[int, bytes] = {}
        asr_buf = b""
        asr_state = 0
        pkt_counter = 0

        self.log_msg.emit("📡 开始接收实时音频流...", "info")

        while self._streaming:
            pkt = None
            try:
                pkt = await asyncio.wait_for(proto._stream_queue.get(), timeout=0.2)
            except asyncio.TimeoutError:
                pass

            if pkt is None:
                try:
                    pkt = await asyncio.wait_for(proto._resp_queue.get(), timeout=0.05)
                except asyncio.TimeoutError:
                    continue

            if not pkt:
                continue

            parsed = parse_audio_frame(pkt)
            if parsed:
                pkt_no = parsed["pkt_no"]
                if pkt_no == 0xFFFFFF:
                    self.log_msg.emit(f"📦 实时流结束帧，共 {len(raw_chunks)} 包", "info")
                    break
                audio = parsed["audio_data"]
                raw_chunks[pkt_no] = audio
                cnt = len(raw_chunks)
                if cnt == 1:
                    kind = "FE/505" if parsed["is_new_format"] else "FF/328"
                    self.log_msg.emit(f"  📡 实时流包规格: {kind}，载荷 {len(audio)}B", "info")
                if cnt % 50 == 0:
                    total_bytes = sum(len(d) for d in raw_chunks.values())
                    self.log_msg.emit(f"  📡 已收 {cnt} 包 ({total_bytes // 1024} KB)", "info")
                self.ota_progress.emit(cnt, 0, f"实时流 {cnt} 包")
                continue

            if resolve_audio_packet_profile(pkt):
                continue

            elif len(pkt) >= 7 and pkt[0] == 0x5A and pkt[4] == 0x90:
                packet_length = struct.unpack_from("<I", pkt[1:4] + b"\x00")[0]
                min_length = 1 + data_size + 2
                if packet_length < min_length or len(pkt) < (4 + packet_length):
                    self.log_msg.emit(f"⚠️  0x90音频包长度异常: {packet_length}", "warn")
                    continue
                audio_data = pkt[5: 5 + data_size]
                if len(audio_data) == data_size:
                    pkt_no = pkt_counter
                    pkt_counter += 1
                    raw_chunks[pkt_no] = audio_data
                    cnt = len(raw_chunks)
                    if cnt % 50 == 0:
                        total_bytes = sum(len(d) for d in raw_chunks.values())
                        self.log_msg.emit(f"  📡 已收 {cnt} 包 (0x90格式, {total_bytes / 1024:.1f} KB)", "info")
                    self.ota_progress.emit(cnt, 0, f"实时流 {cnt} 包")
                continue

            if len(pkt) >= 4 and pkt[4] == 0x90 and asr_state == 0:
                asr_buf = pkt[4:]
                asr_state = 1
                continue
            if asr_state == 1:
                if len(pkt) < data_size:
                    asr_buf += pkt[:-2] if len(pkt) >= 2 else pkt
                    asr_state = 0
                    try:
                        text = asr_buf.decode("utf-8", errors="replace").strip("\x00").strip()
                        if text:
                            self.transcription_text.emit(text)
                    except Exception:
                        pass
                    asr_buf = b""
                else:
                    asr_buf += pkt
                continue

        if raw_chunks:
            audio_bytes = b"".join(raw_chunks[k] for k in sorted(raw_chunks))
            save_dir = self._save_dir if hasattr(self, "_save_dir") else os.path.expanduser("~")
            os.makedirs(save_dir, exist_ok=True)
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            ext = FILE_FORMAT.get(fmt_code, "opus").lower().replace("v1", "").replace("v2", "")
            fname = f"realtime_{ts}.{ext}"
            path = os.path.join(save_dir, fname)
            with open(path, "wb") as f:
                f.write(audio_bytes)
            sz = len(audio_bytes) / 1024
            self.log_msg.emit(f"💾 实时音频已保存: {fname} ({sz:.1f} KB, {len(raw_chunks)} 包)", "ok")
            self.download_done.emit(path, sz)

    async def _stop_realtime_stream(self):
        self._streaming = False
        if not self._client:
            return
        result = await self._client.stop_recording()
        ok = result.get("ok", False)
        self.log_msg.emit(f"{'✅' if ok else '❌'} 录音{'已停止' if ok else '停止失败'}", "ok" if ok else "err")
        await self._client.set_realtime_asr(False)
        self.log_msg.emit("✅ 实时转录已关闭", "ok")
        self.recording_stopped.emit(ok)

    # ── OTA ──────────────────────────────────────────────────
    async def _query_fw_version(self):
        if not self._client:
            return
        info = await self._client.query_firmware_version()
        ver = info.get("versions", "") or "查询超时（设备不支持 0x88 命令）"
        self.log_msg.emit(f"📟 固件版本: {ver}", "warn" if ver.startswith("查询超时") else "info")
        self.transcription_status.emit({"_fw_version": ver})

    async def _query_dsp_version(self):
        if not self._client:
            return
        info = await self._client.query_dsp_version()
        ver = info.get("versions", "") or "查询失败"
        self.log_msg.emit(f"📟 DSP 固件版本: {ver}", "info")
        self.transcription_status.emit({"_dsp_version": ver})

    async def _start_ota_bluetooth(self, firmware_path: str):
        self.log_msg.emit("⚠️  当前固件版本不支持蓝牙OTA升级，请使用WiFi方式", "warn")
        self.ota_completed.emit(False, "当前固件不支持蓝牙OTA，请使用WiFi升级")

    async def _send_custom_hex(
        self,
        hex_text: str,
        *,
        raw_frame: bool = False,
        use_ffe1: bool = False,
        wait_resp: bool = True,
    ):
        if not self._client:
            self.log_msg.emit("❌ 未连接设备，无法发送指令", "err")
            return
        result = await self._client.send_custom_hex(
            hex_text, raw_frame=raw_frame, use_ffe1=use_ffe1, wait_resp=wait_resp
        )
        if not result:
            self.log_msg.emit("❌ 自定义指令发送失败", "err")
            return
        if result.get("timeout"):
            self.log_msg.emit("⚠️ 指令已发送，但未收到应答", "warn")
        elif result.get("ok"):
            self.log_msg.emit("✅ 自定义指令发送完成", "ok")

    async def _send_custom_hex_burst(
        self,
        hex_text: str,
        *,
        count: int,
        interval_ms: int,
        raw_frame: bool = False,
        use_ffe1: bool = False,
        wait_resp: bool = True,
    ):
        if not self._client:
            self.log_msg.emit("❌ 未连接设备，无法连续发送", "err")
            self.custom_cmd_burst_done.emit(False, "❌ 未连接设备，连续发送已取消")
            return
        ok_count = 0
        fail_count = 0
        abort_check = lambda: self._custom_cmd_burst_abort
        for i in range(1, count + 1):
            if self._custom_cmd_burst_abort:
                msg = f"⏹ 连续发送已停止（完成 {ok_count}/{count}，失败 {fail_count}）"
                self.log_msg.emit(msg, "warn")
                self.custom_cmd_burst_done.emit(False, msg)
                return
            self.log_msg.emit(f"🔁 连续发送 [{i}/{count}]", "info")
            result = await self._client.send_custom_hex(
                hex_text,
                raw_frame=raw_frame,
                use_ffe1=use_ffe1,
                wait_resp=wait_resp,
                abort_check=abort_check,
            )
            if self._custom_cmd_burst_abort:
                if result and (result.get("ok") or result.get("aborted") or result.get("timeout")):
                    ok_count += 1
                msg = f"⏹ 连续发送已停止（完成 {ok_count}/{count}，失败 {fail_count}）"
                self.log_msg.emit(msg, "warn")
                self.custom_cmd_burst_done.emit(False, msg)
                return
            if result and result.get("ok") and not result.get("timeout"):
                ok_count += 1
            elif result and result.get("timeout"):
                ok_count += 1
                self.log_msg.emit(f"⚠️ [{i}/{count}] 已发送但应答超时", "warn")
            else:
                fail_count += 1
                self.log_msg.emit(f"❌ [{i}/{count}] 发送失败", "err")
            if i < count and not self._custom_cmd_burst_abort and interval_ms > 0:
                # 分段 sleep，便于尽快响应停止
                remain_ms = interval_ms
                while remain_ms > 0 and not self._custom_cmd_burst_abort:
                    step = min(remain_ms, 50)
                    await asyncio.sleep(step / 1000.0)
                    remain_ms -= step
        msg = f"✅ 连续发送结束：成功 {ok_count}/{count}，失败 {fail_count}"
        self.log_msg.emit(msg, "ok" if fail_count == 0 else "warn")
        self.custom_cmd_burst_done.emit(fail_count == 0, msg)

    async def _run_system_cmd(self, *args: str) -> Tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        return proc.returncode or 0, stdout.decode(), stderr.decode()

    async def _get_macos_wifi_interface(self) -> Optional[str]:
        code, out, _ = await self._run_system_cmd("networksetup", "-listallhardwareports")
        if code != 0:
            return None
        lines = out.splitlines()
        for i, line in enumerate(lines):
            port = line.strip()
            if port in ("Hardware Port: Wi-Fi", "Hardware Port: AirPort"):
                for next_line in lines[i + 1:i + 3]:
                    if next_line.startswith("Device:"):
                        return next_line.split(":", 1)[1].strip()
        return "en0"

    async def _get_macos_current_ssid(self, iface: str) -> Optional[str]:
        # 优先用 airport -I（Intel/M 系列都可靠）
        airport = (
            "/System/Library/PrivateFrameworks/Apple80211.framework"
            "/Versions/Current/Resources/airport"
        )
        if os.path.isfile(airport):
            code, out, _ = await self._run_system_cmd(airport, "-I")
            if code == 0:
                for line in out.splitlines():
                    stripped = line.strip()
                    if stripped.startswith("SSID:"):
                        ssid = stripped.split(":", 1)[1].strip()
                        if ssid:
                            return ssid

        # 兜底：networksetup
        code, out, _ = await self._run_system_cmd("networksetup", "-getairportnetwork", iface)
        if code == 0 and out:
            if "not associated" in out.lower():
                return None
            for prefix in (
                "You are connected to Wi-Fi network: ",
                "You are connected to Wi-fi network: ",
                "Current Wi-Fi Network: ",
                "You are connected to AirPort network: ",
            ):
                if prefix in out:
                    return out.split(prefix, 1)[1].strip()
            if ": " in out:
                return out.rsplit(": ", 1)[-1].strip()
        return None

    async def _get_macos_wifi_ip(self, iface: str) -> Optional[str]:
        """通过 ifconfig 获取 WiFi 接口的 IPv4 地址"""
        import re
        code, out, _ = await self._run_system_cmd("ifconfig", iface)
        if code == 0:
            m = re.search(r'inet\s+(\d+\.\d+\.\d+\.\d+)', out)
            if m:
                return m.group(1)
        return None

    async def _is_macos_wifi_connected(self, iface: str, target_ssid: str) -> bool:
        # 优先用 SSID 检测
        current = await self._get_macos_current_ssid(iface)
        if current and current == target_ssid:
            return True
        # SSID 检测不到时，兜底检查是否拿到了设备热点网段的 IP（192.168.4.x）
        ip = await self._get_macos_wifi_ip(iface)
        if ip and ip.startswith("192.168.4."):
            return True
        return False

    async def _wait_wifi_connected(
        self, ssid: str, is_connected, *,
        notify_failure: bool = True,
        status_cb=None,
    ) -> bool:
        for i in range(45):
            await asyncio.sleep(1)
            if await is_connected(ssid):
                self.log_msg.emit("   ✅ WiFi连接成功！", "ok")
                return True
            if i > 0 and i % 5 == 0:
                extra = ""
                if status_cb:
                    detected = await status_cb()
                    if detected:
                        extra = f"，当前: {detected}"
                self.log_msg.emit(f"   ⏳ 等待连接... ({i}s{extra})", "info")
        self.log_msg.emit("   ❌ WiFi连接超时", "err")
        if notify_failure:
            self.wifi_connected.emit(False, "连接超时")
        return False

    async def _fetch_wifi_ftp_info(self, *, notify_failure: bool = True) -> bool:
        self.log_msg.emit("   ⏳ 等待设备分配IP...", "info")
        await asyncio.sleep(2)
        self.log_msg.emit("📡 步骤4/6: 获取FTP连接信息...", "info")
        if not self._client:
            return True
        ftp_info = await self._client.get_wifi_info()
        ftp_ip = ftp_info.get("ftp_ip", "--")
        if ftp_ip and ftp_ip != "--":
            self.log_msg.emit(f"✅ FTP信息获取成功: {ftp_ip}", "ok")
            self.wifi_ftp_ready.emit(ftp_info)
            return True
        self.log_msg.emit("❌ FTP信息获取失败，IP为空", "err")
        if notify_failure:
            self.wifi_connected.emit(False, "FTP信息获取失败")
        return False

    async def _auto_connect_wifi_macos(
        self, ssid: str, password: str, *, notify_failure: bool = True
    ) -> bool:
        self.log_msg.emit("   🔄 初始化WiFi模块 (macOS)...", "info")
        iface = await self._get_macos_wifi_interface()
        if not iface:
            self.log_msg.emit("   ❌ 未检测到无线网卡", "err")
            if notify_failure:
                self.wifi_connected.emit(False, "未检测到无线网卡")
            return False
        self.log_msg.emit(f"   📡 使用网卡: {iface}", "info")

        code, out, err = await self._run_system_cmd(
            "networksetup", "-setairportnetwork", iface, ssid, password
        )
        if code != 0:
            msg = (err or out or "连接失败").strip()
            self.log_msg.emit(f"   ❌ WiFi连接命令失败: {msg}", "err")
            if notify_failure:
                self.wifi_connected.emit(False, msg)
            return False

        async def is_connected(target_ssid: str) -> bool:
            return await self._is_macos_wifi_connected(iface, target_ssid)

        async def status_cb():
            return await self._get_macos_current_ssid(iface)

        if not await self._wait_wifi_connected(
            ssid, is_connected,
            notify_failure=notify_failure,
            status_cb=status_cb,
        ):
            return False
        return await self._fetch_wifi_ftp_info(notify_failure=notify_failure)

    async def _wait_manual_wifi_macos(self, ssid: str, password: str) -> bool:
        iface = await self._get_macos_wifi_interface() or "en0"
        self.log_msg.emit("⚠️  自动连接失败，请手动连接WiFi", "warn")
        self.log_msg.emit(
            f"📱 请在系统WiFi设置中手动连接：\n   SSID: {ssid}\n   密码: {password}",
            "info",
        )
        self.log_msg.emit("   💡 连接成功后程序将自动检测并继续，也可点击弹窗「确定」", "info")

        text = (
            f"请将电脑连接到以下WiFi热点：\n\n"
            f"SSID: {ssid}\n密码: {password}\n\n"
            f"连接完成后程序会自动检测；也可点击「确定」继续升级。"
        )
        self._dialog_event = asyncio.Event()
        self._dialog_result = 0
        self.wifi_dialog_requested.emit("WiFi连接确认", text)

        for i in range(600):
            if await self._is_macos_wifi_connected(iface, ssid):
                self.log_msg.emit("   ✅ 检测到WiFi已连接！", "ok")
                return True

            if self._dialog_event.is_set():
                reply = self._dialog_result
                if reply == QMessageBox.StandardButton.Ok:
                    if await self._is_macos_wifi_connected(iface, ssid):
                        self.log_msg.emit("   ✅ 用户确认，WiFi已连接", "ok")
                        return True
                    self.log_msg.emit("   ⚠️ 尚未检测到WiFi连接，继续等待...", "warn")
                    # 重新显示对话框
                    self._dialog_event.clear()
                    self._dialog_result = 0
                    self.wifi_dialog_requested.emit("WiFi连接确认", text)
                elif reply == QMessageBox.StandardButton.Cancel:
                    self.log_msg.emit("❌ 用户取消了WiFi连接", "warn")
                    return False

            if i > 0 and i % 10 == 0:
                detected = await self._get_macos_current_ssid(iface)
                hint = f"，当前: {detected}" if detected else ""
                self.log_msg.emit(f"   ⏳ 等待手动连接WiFi... ({i // 2}s{hint})", "info")
            await asyncio.sleep(0.5)

        self.log_msg.emit("❌ 等待WiFi连接超时（5分钟）", "err")
        return False

    async def _wait_manual_wifi_pywifi(self, ssid: str, password: str) -> bool:
        import pywifi
        from pywifi import const

        self.log_msg.emit("⚠️  自动连接失败，请手动连接WiFi", "warn")
        self.log_msg.emit(
            f"📱 请在系统WiFi设置中手动连接：\n   SSID: {ssid}\n   密码: {password}",
            "info",
        )

        text = (
            f"请将电脑连接到以下WiFi热点：\n\n"
            f"SSID: {ssid}\n密码: {password}\n\n"
            f"连接完成后点击「确定」继续升级流程。"
        )
        self._dialog_event = asyncio.Event()
        self._dialog_result = 0
        self.wifi_dialog_requested.emit("WiFi连接确认", text)

        # 获取网卡接口用于自动检测
        wifi = pywifi.PyWiFi()
        ifaces = wifi.interfaces()
        iface = ifaces[0] if ifaces else None

        for _ in range(600):
            # 用户手动连接后自动检测
            if iface and iface.status() == const.IFACE_CONNECTED:
                self.log_msg.emit("   ✅ 检测到WiFi已连接！", "ok")
                return True
            # 对话框已返回结果
            if self._dialog_event.is_set():
                break
            await asyncio.sleep(0.5)

        reply = self._dialog_result if self._dialog_event.is_set() else 0
        if reply != QMessageBox.StandardButton.Ok:
            # 再次确认：可能点击 Cancel 时 WiFi 实际上已连上
            if iface and iface.status() == const.IFACE_CONNECTED:
                self.log_msg.emit("   ✅ 检测到WiFi已连接！", "ok")
                return True
            self.log_msg.emit("❌ 用户取消了WiFi连接", "warn")
            return False

        # 用户点击确定，验证连接状态
        for _ in range(20):
            if iface and iface.status() == const.IFACE_CONNECTED:
                self.log_msg.emit("   ✅ WiFi已连接", "ok")
                return True
            await asyncio.sleep(0.5)

        self.log_msg.emit("   ⚠️ 未检测到WiFi连接，继续升级流程...", "warn")
        return True

    async def _auto_connect_wifi_pywifi(
        self, ssid: str, password: str, *, notify_failure: bool = True
    ) -> bool:
        import pywifi
        from pywifi import const

        self.log_msg.emit("   🔄 初始化WiFi模块...", "info")
        wifi = pywifi.PyWiFi()
        ifaces = wifi.interfaces()
        if not ifaces:
            self.log_msg.emit("   ❌ 未检测到无线网卡", "err")
            self.log_msg.emit("   💡 提示：请以管理员身份运行此程序", "warn")
            if notify_failure:
                self.wifi_connected.emit(False, "未检测到无线网卡")
            return False
        iface = ifaces[0]
        self.log_msg.emit(f"   📡 使用网卡: {iface.name()}", "info")
        iface.disconnect()
        await asyncio.sleep(1)
        profile = pywifi.Profile()
        profile.ssid = ssid
        profile.auth = const.AUTH_ALG_OPEN
        profile.akm.append(const.AKM_TYPE_WPA2PSK)
        profile.cipher = const.CIPHER_TYPE_CCMP
        profile.key = password
        iface.remove_all_network_profiles()
        tmp_profile = iface.add_network_profile(profile)
        iface.connect(tmp_profile)

        async def is_connected(_target_ssid: str) -> bool:
            return iface.status() == const.IFACE_CONNECTED

        if not await self._wait_wifi_connected(ssid, is_connected, notify_failure=notify_failure):
            return False
        return await self._fetch_wifi_ftp_info(notify_failure=notify_failure)

    async def _auto_connect_wifi(self, ssid: str, password: str, *, notify_failure: bool = True):
        try:
            if platform.system().lower() == "darwin":
                return await self._auto_connect_wifi_macos(ssid, password, notify_failure=notify_failure)
            return await self._auto_connect_wifi_pywifi(ssid, password, notify_failure=notify_failure)
        except ImportError:
            self.log_msg.emit("   ❌ pywifi 依赖缺失，请安装: pip install pywifi comtypes", "err")
            if notify_failure:
                self.wifi_connected.emit(False, "缺少pywifi库")
            return False
        except Exception as e:
            self.log_msg.emit(f"   ❌ 自动连接失败: {e}", "err")
            import traceback
            self.log_msg.emit(f"   详细错误: {traceback.format_exc()}", "err")
            if notify_failure:
                self.wifi_connected.emit(False, str(e))
            return False

    async def _start_ota_wifi(self, firmware_path: str, ftp_info: dict):
        import ftplib
        import time

        self.log_msg.emit(f"🔄 开始WiFi OTA: {os.path.basename(firmware_path)}", "info")
        self.status_msg.emit("正在进行WiFi OTA升级...")

        ssid = ftp_info.get("ssid", "")
        wifi_password = ftp_info.get("wifi_password", "")

        if not ssid or not wifi_password:
            self.log_msg.emit("❌ WiFi信息不完整", "err")
            self.ota_completed.emit(False, "WiFi信息不完整，请重新获取")
            return

        self.log_msg.emit(f"✅ 步骤1完成: 获取WiFi信息成功 (SSID: {ssid})", "ok")
        self.ota_progress.emit(5, 100, "获取WiFi信息完成")

        # 步骤2: 开启WiFi热点
        self.log_msg.emit("📡 步骤2/9: 开启设备WiFi热点...", "info")
        self.ota_progress.emit(5, 100, "正在开启设备WiFi热点...")
        try:
            if self._client:
                wifi_result = await self._client.set_wifi(True)
                if wifi_result:
                    self.log_msg.emit("✅ 步骤2完成: WiFi热点已开启", "ok")
                else:
                    self.log_msg.emit("❌ WiFi热点开启失败", "err")
                    self.ota_completed.emit(False, "WiFi热点开启失败")
                    return
            else:
                self.log_msg.emit("⚠️ 设备未连接，跳过WiFi开启步骤", "warn")
        except Exception as e:
            self.log_msg.emit(f"❌ WiFi开启异常: {e}", "err")
            self.ota_completed.emit(False, f"WiFi开启失败: {e}")
            return
        self.ota_progress.emit(18, 100, "WiFi热点已开启")

        # 步骤3: 自动连接WiFi
        self.log_msg.emit("🔗 步骤3/9: 正在尝试自动连接WiFi热点...", "info")
        self.status_msg.emit("正在自动连接WiFi...")
        self.ota_progress.emit(18, 100, "正在自动连接WiFi...")
        auto_connect_success = await self._auto_connect_wifi(ssid, wifi_password, notify_failure=False)

        if not auto_connect_success:
            if platform.system().lower() == "darwin":
                manual_ok = await self._wait_manual_wifi_macos(ssid, wifi_password)
            else:
                manual_ok = await self._wait_manual_wifi_pywifi(ssid, wifi_password)
            if not manual_ok:
                self.ota_completed.emit(False, "用户取消了WiFi连接")
                return

        self.log_msg.emit("✅ 步骤3完成: WiFi已连接", "ok")
        self.ota_progress.emit(40, 100, "WiFi连接成功")

        # 步骤4: 获取FTP信息
        self.log_msg.emit("📡 步骤4/9: 获取FTP相关信息...", "info")
        self.ota_progress.emit(40, 100, "正在获取FTP信息...")
        try:
            if not self._client:
                self.log_msg.emit("❌ 设备未连接", "err")
                self.ota_completed.emit(False, "设备连接已断开")
                return

            ftp_info_new = await self._client.get_wifi_info()
            ftp_ip = ftp_info_new.get("ftp_ip", "")
            ftp_port_str = ftp_info_new.get("ftp_port", "21")
            try:
                ftp_port = int(ftp_port_str) if ftp_port_str and ftp_port_str != "--" else 21
            except (ValueError, TypeError):
                ftp_port = 21
            ftp_user = ftp_info_new.get("ftp_user", "")
            ftp_pass = ftp_info_new.get("ftp_password", "")

            if not ftp_ip or ftp_ip == "--" or not ftp_user or ftp_user == "--":
                self.log_msg.emit(f"❌ FTP信息不完整: IP={ftp_ip}, User={ftp_user}", "err")
                self.ota_completed.emit(False, "FTP信息不完整，请重试")
                return

            self.log_msg.emit(f"✅ 步骤4完成: FTP IP={ftp_ip}:{ftp_port}, User={ftp_user}", "ok")
            self.ota_progress.emit(44, 100, f"FTP信息获取成功: {ftp_ip}")

            # 步骤5: 连接FTP
            self.log_msg.emit("🔗 步骤5/9: 连接FTP服务器...", "info")
            self.ota_progress.emit(44, 100, "正在连接FTP服务器...")
            # 等待路由表更新（DHCP 刚拿到 IP 时可能路由还没生效）
            await asyncio.sleep(2)
            ftp = ftplib.FTP()
            ftp.connect(ftp_ip, ftp_port, timeout=30)
            ftp.login(ftp_user, ftp_pass)
            self.log_msg.emit("✅ 步骤5完成: FTP连接成功", "ok")
            self.ota_progress.emit(47, 100, "FTP连接成功")

            # 步骤6: 分块上传固件并实时更新进度
            self.log_msg.emit("📤 步骤6/9: 上传固件到设备...", "info")
            file_size = os.path.getsize(firmware_path)
            uploaded = [0]
            def _upload_cb(chunk):
                uploaded[0] += len(chunk)
                # 步骤6占47%~92%区间
                pct = 47 + int(uploaded[0] * 45 / file_size)
                self.ota_progress.emit(min(pct, 92), 100, f"正在上传固件... {uploaded[0]*100//file_size}%")
            with open(firmware_path, "rb") as f:
                ftp.storbinary("STOR audio.bin", f, blocksize=32768, callback=_upload_cb)
            self.log_msg.emit("✅ 步骤6完成: 固件已上传 (audio.bin)", "ok")
            ftp.quit()
            self.ota_progress.emit(92, 100, "固件上传完成")

            # 步骤7-8: 发出0x90升级指令
            self.log_msg.emit("📡 步骤7-8/9: 发送升级指令...", "info")
            self.ota_progress.emit(92, 100, "正在发送升级指令...")
            file_size = os.path.getsize(firmware_path)
            with open(firmware_path, "rb") as f:
                fw_data = f.read()
            file_crc = crc16(fw_data)

            ota_params = (
                bytes([0xAA, 0x01])  # OTA_WIFI(0xAA) + mask=1 (AI7194T录音固件)
                + struct.pack(">I", file_size)
                + struct.pack("<H", file_crc)
            )

            if self._client:
                # 0x90响应由DSP Ota_Ack发出，其GetCRC16算法与工具crc16不同，需手动读响应绕过CRC
                frame = build_frame(0x90, ota_params)
                while not self._client._resp_queue.empty():
                    self._client._resp_queue.get_nowait()
                if not await self._client._write(frame):
                    self.log_msg.emit("❌ 0x90 发送失败", "err")
                    self.ota_completed.emit(False, "0x90发送失败")
                    return
                ok = False
                deadline = asyncio.get_event_loop().time() + 90.0
                while asyncio.get_event_loop().time() < deadline:
                    remain = deadline - asyncio.get_event_loop().time()
                    if remain <= 0:
                        break
                    try:
                        chunk = await asyncio.wait_for(
                            self._client._resp_queue.get(), timeout=min(remain, 1.0))
                    except asyncio.TimeoutError:
                        continue
                    if not chunk or len(chunk) < 5 or chunk[0] != 0x5A:
                        continue
                    p_len = chunk[1]
                    p_total = 2 + p_len
                    if len(chunk) < p_total:
                        continue
                    if chunk[2] == 0x90 and p_len >= 4:
                        ok = chunk[3] == 0x00
                        self.log_msg.emit(
                            f"{'✅' if ok else '❌'} 0x90 响应: status=0x{chunk[3]:02X}",
                            "ok" if ok else "err")
                        break
                if ok:
                    self.ota_progress.emit(96, 100, "升级指令已发送")
                    self.log_msg.emit("✅ 0x90 OTA启动命令成功！设备开始升级...", "ok")
                    self.ota_progress.emit(100, 100, "升级成功，等待设备重启...")
                    self.ota_completed.emit(True, "升级指令已发送，设备正在升级")
                else:
                    self.log_msg.emit("❌ 0x90 OTA启动失败", "err")
                    self.ota_completed.emit(False, "OTA启动命令失败")
            else:
                self.log_msg.emit("❌ 设备连接已断开", "err")
                self.ota_completed.emit(False, "设备连接已断开")

        except Exception as e:
            self.log_msg.emit(f"❌ WiFi OTA失败: {e}", "err")
            self.ota_completed.emit(False, f"WiFi OTA失败: {e}")

    # ── WiFi FTP ─────────────────────────────────────────────────
    async def _ftp_list_files(self, ftp_info: dict):
        import ftplib
        try:
            ftp = ftplib.FTP()
            ftp.connect(ftp_info["ftp_ip"], int(ftp_info.get("ftp_port", 21)), timeout=30)
            ftp.login(ftp_info["ftp_user"], ftp_info.get("ftp_password", ""))
            files = []
            ftp.dir("-t", files.append)
            ftp.quit()
            parsed = self._parse_ftp_list(files)
            self.ftp_file_list_ready.emit(parsed)
            self.log_msg.emit(f"✅ FTP获取到 {len(parsed)} 个文件", "ok")
        except Exception as e:
            self.log_msg.emit(f"❌ FTP列出文件失败: {e}", "err")

    async def _ftp_download_file(self, filename: str, ftp_info: dict, save_dir: str):
        import ftplib
        try:
            ftp = ftplib.FTP()
            ftp.connect(ftp_info["ftp_ip"], int(ftp_info.get("ftp_port", 21)), timeout=30)
            ftp.login(ftp_info["ftp_user"], ftp_info.get("ftp_password", ""))
            os.makedirs(save_dir, exist_ok=True)
            path = os.path.join(save_dir, filename)
            with open(path, "wb") as f:
                ftp.retrbinary(f"RETR {filename}", f.write)
            ftp.quit()
            self.ftp_download_done.emit(path, filename)
            self.log_msg.emit(f"✅ FTP下载成功: {filename}", "ok")
        except Exception as e:
            self.ftp_download_error.emit(str(e), filename)
            self.log_msg.emit(f"❌ FTP下载失败 {filename}: {e}", "err")

    async def _ftp_download_selected(self, files: list, ftp_info: dict, save_dir: str):
        for f in files:
            await self._ftp_download_file(f["name"], ftp_info, save_dir)

    async def _ftp_delete_file(self, filename: str, ftp_info: dict):
        import ftplib
        try:
            ftp = ftplib.FTP()
            ftp.connect(ftp_info["ftp_ip"], int(ftp_info.get("ftp_port", 21)), timeout=30)
            ftp.login(ftp_info["ftp_user"], ftp_info.get("ftp_password", ""))
            ftp.delete(filename)
            ftp.quit()
            self.ftp_delete_done.emit(filename, True)
            self.log_msg.emit(f"✅ FTP删除成功: {filename}", "ok")
        except Exception as e:
            self.ftp_delete_done.emit(filename, False)
            self.log_msg.emit(f"❌ FTP删除失败 {filename}: {e}", "err")

    async def _ftp_clear_all(self, ftp_info: dict):
        import ftplib
        try:
            ftp = ftplib.FTP()
            ftp.connect(ftp_info["ftp_ip"], int(ftp_info.get("ftp_port", 21)), timeout=30)
            ftp.login(ftp_info["ftp_user"], ftp_info.get("ftp_password", ""))
            for name in ftp.nlst():
                try:
                    ftp.delete(name)
                except:
                    pass
            ftp.quit()
            self.ftp_clear_done.emit(True)
            self.log_msg.emit("✅ FTP已清空所有文件", "ok")
        except Exception as e:
            self.ftp_clear_done.emit(False)
            self.log_msg.emit(f"❌ FTP清空失败: {e}", "err")

    def _parse_ftp_list(self, raw: list) -> List[Dict]:
        files = []
        for line in raw:
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 9:
                continue
            try:
                size = int(parts[4])
                month = parts[5]
                day = parts[6]
                time_or_year = parts[7]
                name = " ".join(parts[8:])
                files.append({"name": name, "size": size})
            except (ValueError, IndexError):
                continue
        return files
