"""
AI-PEN 录音笔蓝牙管理工具 - MCU OTA 升级线程
PY32F032 BLE 升级，协议第 7.6.1 节
"""

import asyncio
import struct
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from bleak import BleakClient

from .constants import UUID_FFF1


_MCU_CRC16_TABLE = [
    0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
    0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
]


def _mcu_crc16(data: bytes) -> int:
    c = 0xFFFF
    for b in data:
        c = _MCU_CRC16_TABLE[(b ^ c) & 0x0F] ^ (c >> 4)
        c = _MCU_CRC16_TABLE[((b >> 4) ^ c) & 0x0F] ^ (c >> 4)
    return c


def _mcu_build_frame(cmd: int, params: bytes = b"") -> bytes:
    length = 3 + len(params)
    body = bytes([length, cmd]) + params
    return bytes([0x5A]) + body + struct.pack("<H", _mcu_crc16(body))


_MCU_PACKET_SIZE = 240


class McuOtaThread(QThread):
    """
    在独立 QThread 中执行 PY32F032 BLE OTA 全流程：
      ① 0x88 查询版本
      ② 0x89 文件头包（component_type=2，file_size 4B小端）
      ③ 0x89 数据包×N（index 2B小端 + 240B载荷，不足补0x00）
      ④ 0x89 文件尾包（无载荷）
      ⑤ 0x90 启动OTA（method=0x11 BLE，mask=0x01，size 4B大端，crc16 2B大端）
    """

    progress      = pyqtSignal(int, str)
    phase_changed = pyqtSignal(int)
    log_msg       = pyqtSignal(str, str)
    finished      = pyqtSignal(bool, str)

    def __init__(self, worker, firmware_path: str):
        super().__init__()
        self._worker = worker
        self._firmware_path = firmware_path
        self._abort = False

    def abort(self):
        self._abort = True

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._ota_main())
        except Exception as exc:
            self.finished.emit(False, str(exc))
        finally:
            loop.close()

    async def _ota_main(self):
        proto = getattr(self._worker, "_client", None)
        client: Optional[BleakClient] = proto.client if proto else None
        if client is None or not client.is_connected:
            self.finished.emit(False, "设备未连接，请先连接蓝牙设备")
            return

        # 从协议层获取 FFF1 特征的写模式（Write Command / Write Request）
        without_resp = getattr(proto, "_fff1_without_resp", True)
        self._log("info", f"[MCU OTA] FFF1 写模式: {'无响应写' if without_resp else '有响应写'}")

        self._log("info", f"[MCU OTA] 读取固件：{self._firmware_path}")
        with open(self._firmware_path, "rb") as f:
            fw_data = f.read()
        fw_size = len(fw_data)
        fw_crc  = _mcu_crc16(fw_data)
        self._log("info", f"[MCU OTA] 大小={fw_size} B，CRC16=0x{fw_crc:04X}")

        WRITE_UUID  = UUID_FFF1

        _notify_event = asyncio.Event()
        _last_notify  = bytearray()

        # 通过 protocol.py 的 FFF2 通知分发器订阅应答数据。
        # handler _on_ota_notify 在 _on_response 所在线程（主线程 BLE 事件循环）
        # 执行，因此需要通过 call_soon_threadsafe 将事件信号跨线程投递到 OTA 线程。
        _ota_loop = asyncio.get_running_loop()

        def _on_ota_notify(raw: bytes):
            _last_notify[:] = raw
            _ota_loop.call_soon_threadsafe(_notify_event.set)

        proto.register_response_handler("mcu_ota", _on_ota_notify)
        self._log("info", "[MCU OTA] 已注册 FFF2 应答 handler")

        async def _wait_resp(timeout=6.0) -> bytes:
            _notify_event.clear()
            try:
                await asyncio.wait_for(_notify_event.wait(), timeout)
            except asyncio.TimeoutError:
                self._log("warn", "[MCU OTA] 等待应答超时")
                return b""
            return bytes(_last_notify)

        async def _write(frame: bytes, desc: str = "", hex: bool = True):
            if hex:
                self._log("tx", f"[MCU OTA] raw TX → {desc}: {frame.hex().upper()}")
            else:
                self._log("tx", f"[MCU OTA] → {desc} ({len(frame)}B)")
            await client.write_gatt_char(WRITE_UUID, frame, response=not without_resp)

        try:
            # ① 查询固件版本
            if self._abort:
                self._finish_abort()
                return
            self.phase_changed.emit(0)
            self.progress.emit(2, "① 查询设备固件版本...")
            self._log("tx", "[MCU OTA] → 0x88 查询版本")
            frame_88 = _mcu_build_frame(0x88, bytes([0x00]))
            await _write(frame_88, desc="0x88 查询版本")
            resp = await _wait_resp(6.0)
            if resp:
                self._log("rx", f"[MCU OTA] ← 0x88 应答: {resp.hex().upper()}")

            # ② 文件头包
            if self._abort:
                self._finish_abort()
                return
            self.phase_changed.emit(1)
            self.progress.emit(5, "② 发送文件头包...")
            params_hdr = bytes([2]) + struct.pack("<I", fw_size)
            frame_hdr  = _mcu_build_frame(0x89, params_hdr)
            self._log("tx", f"[MCU OTA] → 0x89 文件头包 (type=2, size={fw_size})")
            await _write(frame_hdr, desc="0x89 文件头")
            resp = await _wait_resp(6.0)
            if resp:
                self._log("rx", f"[MCU OTA] ← 0x89 文件头应答: {resp.hex().upper()}")
                if len(resp) >= 7 and resp[6] != 0:
                    self.finished.emit(False, f"文件头包被拒绝（错误码={resp[6]}）")
                    return
            else:
                self._log("warn", "[MCU OTA] 文件头包无应答，继续...")

            # ③ 数据包
            if self._abort:
                self._finish_abort()
                return
            self.phase_changed.emit(2)
            total_pkts = (fw_size + _MCU_PACKET_SIZE - 1) // _MCU_PACKET_SIZE
            self._log("info", f"[MCU OTA] 共 {total_pkts} 个数据包（{_MCU_PACKET_SIZE} B/包）")

            for idx in range(total_pkts):
                if self._abort:
                    self._finish_abort()
                    return
                chunk = fw_data[idx * _MCU_PACKET_SIZE:(idx + 1) * _MCU_PACKET_SIZE]
                padded = chunk.ljust(_MCU_PACKET_SIZE, b"\x00")
                params_pkt = struct.pack("<H", idx) + padded
                frame_pkt  = _mcu_build_frame(0x89, params_pkt)
                await _write(frame_pkt, desc=f"0x89 数据包 #{idx+1}/{total_pkts}", hex=False)
                resp = await _wait_resp(5.0)
                if not resp:
                    self.finished.emit(False, f"数据包 #{idx} 无应答（超时）")
                    return
                if len(resp) >= 7 and resp[6] == 2:
                    self.finished.emit(False, f"数据包 #{idx} 应答失败")
                    return

                pct = 5 + int((idx + 1) / total_pkts * 80)
                msg = f"③ 传输中  [{idx+1}/{total_pkts}]  {pct}%"
                self.progress.emit(pct, msg)
                if (idx + 1) % 20 == 0 or idx == total_pkts - 1:
                    self._log("info", f"[MCU OTA]   {msg}")

            # ④ 文件尾包
            if self._abort:
                self._finish_abort()
                return
            self.phase_changed.emit(3)
            self.progress.emit(87, "④ 发送文件尾包...")
            frame_tail = _mcu_build_frame(0x89, b"")
            self._log("tx", "[MCU OTA] → 0x89 文件尾包")
            await _write(frame_tail, desc="0x89 文件尾")
            resp = await _wait_resp(6.0)
            if resp:
                self._log("rx", f"[MCU OTA] ← 0x89 文件尾应答: {resp.hex().upper()}")

            # ⑤ 启动 OTA
            if self._abort:
                self._finish_abort()
                return
            self.phase_changed.emit(4)
            self.progress.emit(92, "⑤ 启动 OTA 升级...")
            params_90 = (
                bytes([0x11, 0x01])
                + struct.pack(">I", fw_size)
                + struct.pack(">H", fw_crc)
            )
            frame_90 = _mcu_build_frame(0x90, params_90)
            self._log("tx", f"[MCU OTA] → 0x90 启动OTA (size={fw_size}, crc=0x{fw_crc:04X})")
            await _write(frame_90, desc="0x90 启动OTA")
            resp = await _wait_resp(10.0)
            if resp:
                result = resp[4] if len(resp) > 4 else 0xFF
                if result == 0:
                    self._log("ok", "[MCU OTA] ← 0x90 OTA 已启动，设备重启中...")
                else:
                    self._log("warn", f"[MCU OTA] ← 0x90 应答码={result}（设备可能已断开，属正常）")
            else:
                self._log("info", "[MCU OTA] ← 设备已断开蓝牙（重启中，属正常现象）")

            self.progress.emit(100, "升级完成，设备正在重启…")
            self.finished.emit(True, "MCU 固件升级成功，设备正在重启")

        finally:
            if proto:
                proto.unregister_response_handler("mcu_ota")
                # 排空 OTA 期间积累的残留应答，避免污染后续协议命令
                drained = 0
                while not proto._resp_queue.empty():
                    try:
                        proto._resp_queue.get_nowait()
                        drained += 1
                    except asyncio.QueueEmpty:
                        break
                if drained:
                    self._log("info", f"[MCU OTA] 已排空 {drained} 条残留应答")
                self._log("info", "[MCU OTA] FFF2 应答 handler 已注销")

    def _log(self, level: str, msg: str):
        self.log_msg.emit(msg, level)

    def _finish_abort(self):
        self.finished.emit(False, "用户中断升级")
