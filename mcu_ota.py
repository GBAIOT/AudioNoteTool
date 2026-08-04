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
from .utils import parse_std_frame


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
    由 QThread 调度、在 BleWorker 的 BLE 事件循环中执行 OTA 全流程：
      ① 0x15 查询版本（type=1 PY32）
      ② 0x89 文件头包（component_type=2，file_size 4B小端）
      ③ 0x89 数据包×N（index 2B小端 + 240B载荷，不足补0x00）
      ④ 0x89 文件尾包（无载荷）
      ⑤ 0x90 启动OTA（Windows实现的组件掩码 0x03）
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
        loop = getattr(self._worker, "loop", None)
        if loop is None or not loop.is_running():
            self.finished.emit(False, "蓝牙事件循环未启动")
            return

        # BleakClient 必须在创建连接的事件循环中使用。QThread 只负责等待，
        # 所有 CoreBluetooth/WinRT 操作都提交回 BleWorker.loop 执行。
        future = asyncio.run_coroutine_threadsafe(self._ota_main(), loop)
        try:
            future.result()
        except Exception as exc:
            self.finished.emit(False, str(exc))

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

        # 使用服务发现时已经解析好的特征对象，避免 Bleak 再按 UUID
        # 查找。仅保留 UUID 作为旧连接实例的兼容兜底。
        write_char = getattr(proto, "_fff1_char", None) or UUID_FFF1
        resp_queue = proto._resp_queue

        def _clear_responses():
            while not resp_queue.empty():
                try:
                    resp_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

        async def _wait_resp(expected_cmd: int, timeout=6.0) -> bytes:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    self._log("warn", f"[MCU OTA] 等待 0x{expected_cmd:02X} 应答超时")
                    return b""
                try:
                    raw = bytes(await asyncio.wait_for(resp_queue.get(), remaining))
                except asyncio.TimeoutError:
                    self._log("warn", f"[MCU OTA] 等待 0x{expected_cmd:02X} 应答超时")
                    return b""
                if len(raw) >= 3 and raw[0] == 0x5A and raw[2] == expected_cmd:
                    return raw
                cmd = raw[2] if len(raw) >= 3 and raw[0] == 0x5A else None
                desc = f"0x{cmd:02X}" if cmd is not None else raw.hex().upper()
                self._log("warn", f"[MCU OTA] 忽略非目标应答 {desc}，期望 0x{expected_cmd:02X}")

        async def _wait_write_without_response_ready(timeout: float = 5.0):
            """Wait for CoreBluetooth's Write Command queue to accept data.

            Bleak 3.x does not consume
            peripheralIsReadyToSendWriteWithoutResponse_, so its macOS backend
            returns before applying CoreBluetooth backpressure. Polling the
            corresponding CBPeripheral property prevents the final OTA command
            from being silently dropped after the firmware stream.
            """
            if not without_resp:
                return
            backend = getattr(client, "_backend", None)
            peripheral = getattr(backend, "_peripheral", None)
            can_send = getattr(peripheral, "canSendWriteWithoutResponse", None)
            if not callable(can_send):
                return

            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            waited = False
            while not bool(can_send()):
                waited = True
                if loop.time() >= deadline:
                    raise TimeoutError("macOS CoreBluetooth 无响应写队列持续忙")
                await asyncio.sleep(0.01)
            if waited:
                self._log("info", "[MCU OTA] CoreBluetooth 写队列已就绪")

        async def _write(frame: bytes, desc: str = "", hex: bool = True):
            if hex:
                self._log("tx", f"[MCU OTA] raw TX → {desc}: {frame.hex().upper()}")
            else:
                self._log("tx", f"[MCU OTA] → {desc} ({len(frame)}B)")
            await _wait_write_without_response_ready()
            await client.write_gatt_char(write_char, frame, response=not without_resp)
            # 让 CoreBluetooth run loop 有机会提交 Write Command。
            if without_resp:
                await asyncio.sleep(0)

        async def _exchange(frame: bytes, expected_cmd: int, timeout: float,
                            desc: str = "", hex: bool = True) -> bytes:
            # 必须在写入前清队列，避免快速通知到达后又被误清除。
            _clear_responses()
            await _write(frame, desc=desc, hex=hex)
            return await _wait_resp(expected_cmd, timeout)

        def _ota_ack_result(resp: bytes, expected_pkt_type: int):
            """返回 0x89 ACK 的 (是否成功, 状态码)。"""
            parsed = parse_std_frame(resp)
            params = parsed.get("params", b"") if parsed else b""
            if (
                len(params) >= 3
                and params[0] == expected_pkt_type
                and params[1] == 0xFF
            ):
                # 完整 ACK：[包类型, FF, 结果, ...]，结果 0=成功。
                return params[2] == 0x00, params[2]
            if len(params) == 1:
                # 当前设备对文件头、数据包和文件尾统一返回简化 ACK，
                # 参数只有状态字节：0=成功、1=失败。
                return params[0] == 0x00, params[0]

            # 部分固件的 0x89 ACK 会把 CRC 低字节写成 0x00，
            # 因此普通帧校验失败；仍然严格校验包类型和结果字段。
            if (
                len(resp) >= 8
                and resp[0] == 0x5A
                and resp[2] == 0x89
                and resp[3] == expected_pkt_type
                and resp[4] == 0xFF
            ):
                return resp[5] == 0x00, resp[5]
            return False, None

        def _ota_start_result(resp: bytes):
            """返回 0x90 的 (是否接受, 状态码)，兼容 OTA 固件的缺损 CRC。"""
            parsed = parse_std_frame(resp)
            params = parsed.get("params", b"") if parsed else b""
            if params:
                # 协议标准应答：0=成功。
                return params[0] == 0x00, params[0]
            if (
                len(resp) == 6
                and resp[0] == 0x5A
                and resp[1] == 0x04
                and resp[2] == 0x90
            ):
                # OTA 固件 CRC 低字节缺损，但结果语义不变：0=成功，1=失败。
                return resp[3] == 0x00, resp[3]
            return False, None

        async def _wait_disconnected(timeout: float) -> bool:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            while client.is_connected and loop.time() < deadline:
                await asyncio.sleep(0.2)
            return not client.is_connected

        # ① 查询固件版本 (0x15 type=1: PY32)
        if self._abort:
            self._finish_abort()
            return
        self.phase_changed.emit(0)
        self.progress.emit(2, "① 查询设备固件版本...")
        self._log("tx", "[MCU OTA] → 0x15 查询 PY32 版本 (type=1)")
        frame_15 = _mcu_build_frame(0x15, bytes([0x01]))  # type=1: PY32
        resp = await _exchange(frame_15, 0x15, 6.0, desc="0x15 查询PY32版本")
        if not resp:
            self.finished.emit(False, "查询 MCU 版本无应答，请检查蓝牙连接")
            return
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
        resp = await _exchange(frame_hdr, 0x89, 6.0, desc="0x89 文件头")
        if resp:
            self._log("rx", f"[MCU OTA] ← 0x89 文件头应答: {resp.hex().upper()}")
            ok, status = _ota_ack_result(resp, 0x00)
            if not ok:
                status = status if status is not None else "无效应答"
                self.finished.emit(False, f"文件头包被拒绝（status={status}）")
                return
        else:
            self.finished.emit(False, "文件头包无应答（超时）")
            return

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
            resp = await _exchange(
                frame_pkt, 0x89, 5.0,
                desc=f"0x89 数据包 #{idx+1}/{total_pkts}", hex=False,
            )
            if not resp:
                self.finished.emit(False, f"数据包 #{idx + 1} 无应答（超时）")
                return
            ok, status = _ota_ack_result(resp, 0x01)
            if not ok:
                status = status if status is not None else "无效应答"
                self.finished.emit(False, f"数据包 #{idx + 1} 应答失败 (status={status})")
                return

            pct = 5 + int((idx + 1) / total_pkts * 80)
            msg = f"③ 传输中  [{idx+1}/{total_pkts}]  {pct}%"
            self.progress.emit(pct, msg)
            if (idx + 1) % 20 == 0 or idx == total_pkts - 1:
                self._log("info", f"[MCU OTA]   {msg}")

            # 设备会先回 ACK，再完成 FATFS 写入。Windows 协议路径
            # 原本就保留 8 ms 包间隔；macOS Write Command 返回更快，
            # 没有这个间隔可能导致下一包覆盖尚未落盘的数据。
            await asyncio.sleep(0.008)

        # ④ 文件尾包 (pkt_type=0x03)
        if self._abort:
            self._finish_abort()
            return
        self.phase_changed.emit(3)
        self.progress.emit(87, "④ 发送文件尾包...")
        frame_tail = _mcu_build_ota_frame(0x03)  # 无参数
        self._log("tx", "[MCU OTA] → 0x89 文件尾包 (pkt=0x03)")
        resp = await _exchange(frame_tail, 0x89, 6.0, desc="0x89 文件尾")
        if not resp:
            self.finished.emit(False, "文件尾包无应答（超时）")
            return
        self._log("rx", f"[MCU OTA] ← 0x89 文件尾应答: {resp.hex().upper()}")
        ok, status = _ota_ack_result(resp, 0x02)
        if not ok:
            status = status if status is not None else "无效应答"
            self.finished.emit(False, f"文件尾包被拒绝（status={status}）")
            return

        # macOS 的 Write Command 返回很快；给设备时间关闭/落盘 FATFS 文件，
        # 避免文件尾 ACK 后立即发送 0x90 时设备仍处于 OTA 文件收尾状态。
        self._log("info", "[MCU OTA] 文件已落盘，等待设备准备启动升级...")
        await asyncio.sleep(1.0)

        # ⑤ 启动 OTA (0x90, 与当前 Windows 实现保持一致)
        if self._abort:
            self._finish_abort()
            return
        self.phase_changed.emit(4)
        self.progress.emit(92, "⑤ 启动 OTA 升级...")
        # 不混用旧文档中的 method/size/crc 完整参数格式。当前
        # Windows 源码的设备固件由 0x03 掩码直接触发已缓存固件。
        params_90 = bytes([0x03])
        frame_90 = _mcu_build_frame(0x90, params_90)
        self._log(
            "tx",
            "[MCU OTA] → 0x90 启动OTA (Windows协议, mask=0x03)",
        )
        # 启动命令只发一次：设备可能在应答到达前已开始重启，
        # 重复触发反而会让结果不可判定。
        resp = await _exchange(frame_90, 0x90, 15.0, desc="0x90 启动OTA")
        if resp:
            ok, result = _ota_start_result(resp)
            if not ok:
                result = result if result is not None else "无效应答"
                self.finished.emit(False, f"启动 OTA 失败（result={result}）")
                return
            self._log("ok", "[MCU OTA] ← 0x90 已接受，等待设备断开重启...")
            self.progress.emit(96, "⑤ OTA 已接受，等待设备重启...")
            if not await _wait_disconnected(15.0):
                self.finished.emit(False, "设备已接受 OTA，但 15 秒内未断开重启")
                return
        else:
            if client.is_connected:
                self.finished.emit(False, "启动 OTA 无应答，且设备仍保持连接（未进入重启）")
                return
            self._log("info", "[MCU OTA] ← 已确认蓝牙断开，设备正在重启")

        self.progress.emit(100, "升级完成，设备正在重启…")
        self.finished.emit(True, "MCU 固件升级成功，设备正在重启")

    def _log(self, level: str, msg: str):
        self.log_msg.emit(msg, level)

    def _finish_abort(self):
        self.finished.emit(False, "用户中断升级")
