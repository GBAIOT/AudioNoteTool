"""
AINote 录音笔蓝牙管理工具 - MCU OTA 升级线程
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


def _mcu_build_ota_frame(pkt_type: int, params: bytes = b"") -> bytes:
    """构建 0x89 OTA 数据帧（pkt_type 在 data[1] 位置，非长度）
    
    与标准帧不同，0x89 命令的 data[1] 是数据包类型（0x08/0xF5/0x03），
    AI7194T func_ota_task 以此识别包类型。CRC 覆盖 pkt_type+cmd+params。
    """
    body = bytes([pkt_type, 0x89]) + params
    return bytes([0x5A]) + body + struct.pack("<H", _mcu_crc16(body))


_MCU_PACKET_SIZE = 240


class McuOtaThread(QThread):
    """
    在独立 QThread 中执行 PY32F032 BLE OTA 全流程：
      ① 0x15 查询版本（type=1 PY32）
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
        NOTIFY_UUID = "0000fff2-0000-1000-8000-00805f9b34fb"

        _notify_event = asyncio.Event()
        _last_notify  = bytearray()

        def _on_notify(_, data: bytearray):
            nonlocal _last_notify
            _last_notify = data
            _notify_event.set()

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

        # macOS CoreBluetooth 禁止跨线程重复 start_notify，
        # 先停止 protocol.py 注册的旧 FFF2 回调
        try:
            await client.stop_notify(NOTIFY_UUID)
        except Exception:
            pass
        try:
            await client.start_notify(NOTIFY_UUID, _on_notify)
        except Exception as e:
            self._log("warn", f"[MCU OTA] 启动通知失败（{e}），继续尝试...")

        # ① 查询固件版本 (0x15 type=1: PY32)
        if self._abort:
            self._finish_abort()
            return
        self.phase_changed.emit(0)
        self.progress.emit(2, "① 查询设备固件版本...")
        self._log("tx", "[MCU OTA] → 0x15 查询 PY32 版本 (type=1)")
        frame_15 = _mcu_build_frame(0x15, bytes([0x01]))  # type=1: PY32
        await _write(frame_15, desc="0x15 查询PY32版本")
        resp = await _wait_resp(6.0)
        if resp:
            if len(resp) >= 7:
                ver_type = resp[3]              # 1=PY32, 2=DSP
                major, minor, patch = resp[4], resp[5], resp[6]
                self._log("rx", f"[MCU OTA] ← 0x15 版本: v{major}.{minor:02d}.{patch:02d} (type={ver_type})")
            else:
                self._log("rx", f"[MCU OTA] ← 0x15 应答: {resp.hex().upper()}")

        # ② 文件头包 (pkt_type=0x08)
        if self._abort:
            self._finish_abort()
            return
        self.phase_changed.emit(1)
        self.progress.emit(5, "② 发送文件头包...")
        params_hdr = bytes([2]) + struct.pack("<I", fw_size)  # component_type=2(PY32), size LE
        frame_hdr  = _mcu_build_ota_frame(0x08, params_hdr)
        self._log("tx", f"[MCU OTA] → 0x89 文件头包 (pkt=0x08, type=2, size={fw_size})")
        await _write(frame_hdr, desc="0x89 文件头")
        resp = await _wait_resp(6.0)
        if resp:
            self._log("rx", f"[MCU OTA] ← 0x89 文件头应答: {resp.hex().upper()}")
            # 简洁 ACK 格式: 5A 04 89 status CRC, status=0x00=成功, 0x01=失败
            if len(resp) >= 4 and resp[3] != 0x00:
                self.finished.emit(False, f"文件头包被拒绝（status={resp[3]}）")
                return
        else:
            self._log("warn", "[MCU OTA] 文件头包无应答，继续...")

        # ③ 数据包 (pkt_type=0xF5)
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
            frame_pkt  = _mcu_build_ota_frame(0xF5, params_pkt)
            await _write(frame_pkt, desc=f"0x89 数据包 #{idx+1}/{total_pkts}", hex=False)
            resp = await _wait_resp(5.0)
            if not resp:
                self.finished.emit(False, f"数据包 #{idx} 无应答（超时）")
                return
            # 简洁 ACK: 5A 04 89 status CRC, status=0x00=成功, 0x01=失败
            if len(resp) >= 4 and resp[3] != 0x00:
                self.finished.emit(False, f"数据包 #{idx} 应答失败 (status={resp[3]})")
                return

            pct = 5 + int((idx + 1) / total_pkts * 80)
            msg = f"③ 传输中  [{idx+1}/{total_pkts}]  {pct}%"
            self.progress.emit(pct, msg)
            if (idx + 1) % 20 == 0 or idx == total_pkts - 1:
                self._log("info", f"[MCU OTA]   {msg}")

        # ④ 文件尾包 (pkt_type=0x03)
        if self._abort:
            self._finish_abort()
            return
        self.phase_changed.emit(3)
        self.progress.emit(87, "④ 发送文件尾包...")
        frame_tail = _mcu_build_ota_frame(0x03)  # 无参数
        self._log("tx", "[MCU OTA] → 0x89 文件尾包 (pkt=0x03)")
        await _write(frame_tail, desc="0x89 文件尾")
        resp = await _wait_resp(6.0)
        if resp:
            self._log("rx", f"[MCU OTA] ← 0x89 文件尾应答: {resp.hex().upper()}")

        # ⑤ 启动 OTA (0x90, 标准帧格式)
        if self._abort:
            self._finish_abort()
            return
        self.phase_changed.emit(4)
        self.progress.emit(92, "⑤ 启动 OTA 升级...")
        # 组件掩码: bit0=AI7194T, bit1=PY32
        params_90 = bytes([0x03])  # 升级 AI7194T + PY32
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

    def _log(self, level: str, msg: str):
        self.log_msg.emit(msg, level)

    def _finish_abort(self):
        self.finished.emit(False, "用户中断升级")
