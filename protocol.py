"""
AI-PEN 录音笔蓝牙管理工具 - BLE 协议实现
"""

import os, sys, struct, time, datetime, asyncio
from typing import Optional, List, Dict, Tuple, Callable

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic

from .constants import UUID_FFF1, UUID_FFE1, UUID_FFE2, FRAME_HEADER, TIMEOUT_SEC, FILE_FORMAT
from .utils import (
    crc16,
    build_frame,
    parse_std_frame,
    parse_audio_frame,
    _extract_audio_frames_from_buffer,
    resolve_audio_packet_profile,
    fmt_size,
)


class AIPenProtocol:
    """
    录音笔 BLE 通信协议封装（AIPen BLE Protocol V1.0.3）

    命令通道：
        写  → FFF0 服务 → FFF1 特征（文件/信息类命令）
        写  → FFE0 服务 → FFE1 特征（录音控制类命令 0x80/0xA4）
    应答：
        应答← FFF2 通知  → _resp_queue
        应答← FFE2 通知  → _ffe2_queue（含录音控制应答 + 音频数据包）

    判断 FFE2 数据包类型：
        以 0x5A 开头 → 标准帧（录音控制应答）→ _resp_queue
        以 0xFF 0xFF 0xFF（328）或 0xFE 0xFE 0xFE（505）开头 → 音频数据包 → _stream_queue
        其他 → _resp_queue（兼容）
    """

    def __init__(self, worker):
        self.worker = worker
        self.client: Optional[BleakClient] = None
        self.device = None  # 保存设备引用，用于重连

        # FFF0 服务写特征（文件/信息类命令）
        self._fff1_char: Optional[BleakGATTCharacteristic] = None
        self._fff1_without_resp = True
        self._mtu_size: int = 23  # 默认 BLE MTU

        # FFE0 服务写特征（录音控制）
        self._ffe1_char: Optional[BleakGATTCharacteristic] = None
        self._ffe1_without_resp = True

        # 应答队列
        self._resp_queue: asyncio.Queue = asyncio.Queue()  # FFF2 + FFE2 控制应答
        self._stream_queue: asyncio.Queue = asyncio.Queue()  # FFE2 音频数据包
        # FFF2 通知分发器：各模块通过 register/unregister 订阅应答数据
        self._response_handlers: Dict[str, Callable[[bytes], None]] = {}

        self._connected = False

    def _log(self, msg: str, level: str = "info"):
        self.worker.log_msg.emit(msg, level)

    # ─── FFF2 通知分发器 ──────────────────────────────────────
    def register_response_handler(self, name: str, callback: Callable[[bytes], None]):
        """注册一个 FFF2 应答 handler，name 用于后续注销。"""
        self._response_handlers[name] = callback

    def unregister_response_handler(self, name: str):
        """注销指定名称的 FFF2 应答 handler。"""
        self._response_handlers.pop(name, None)

    # ─── 连接 ────────────────────────────────────────────────
    async def connect(self, device) -> bool:
        # 防止重复连接：如果已有活动连接，先断开
        if self.client and self._connected:
            self._log("⚠️  检测到已有连接，先断开...", "warn")
            try:
                await self.client.disconnect()
            except Exception:
                pass
            await asyncio.sleep(0.5)

        # 清理旧的状态
        self._fff1_char = None
        self._ffe1_char = None
        self._fff1_without_resp = True
        self._ffe1_without_resp = True
        self._mtu_size = 23
        self._connected = False

        # 清空队列
        while not self._resp_queue.empty():
            try:
                self._resp_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        while not self._stream_queue.empty():
            try:
                self._stream_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        self.client = BleakClient(device, disconnected_callback=self._on_disconnect)
        self.device = device
        try:
            await self.client.connect(timeout=15.0)
        except Exception as e:
            self._log(f"❌ 连接失败: {e}", "err")
            return False

        self._log("✅ BLE 连接建立", "ok")

        # 发起 MTU 协商
        await self._negotiate_mtu()

        # 获取连接参数
        await self._get_connection_parameters()

        await self._discover()

        if not self._fff1_char and not self._ffe1_char:
            self._log("❌ 未找到任何可写特征", "err")
            await self.client.disconnect()
            return False

        self._connected = True

        await self._sync_rtc()
        return True

    # ─── MTU 协商 ─────────────────────────────────────────────
    async def _negotiate_mtu(self):
        try:
            requested_mtu = 517
            if hasattr(self.client, "set_mtu"):
                actual_mtu = await self.client.set_mtu(requested_mtu)
                self._log(f"📡 MTU 协商: 请求 {requested_mtu}B, 实际 {actual_mtu}B", "ok")
            else:
                actual_mtu = self.client.mtu_size if hasattr(self.client, "mtu_size") else 23
                self._log(f"📡 MTU (系统默认): {actual_mtu}B", "info")
            self._mtu_size = actual_mtu
        except Exception as e:
            self._log(f"⚠️  MTU 协商失败: {e}", "warn")
            self._mtu_size = self.client.mtu_size if hasattr(self.client, "mtu_size") else 23

    async def _get_connection_parameters(self):
        try:
            import platform
            system = platform.system()
            self._connection_interval = None
            self._slave_latency = None
            self._supervision_timeout = None

            if system == "Windows":
                try:
                    from bleak.backends.winrt.client import BleakClientWinRT
                    if isinstance(self.client, BleakClientWinRT):
                        self._log("📡 Windows平台：尝试读取连接参数...", "info")
                except ImportError:
                    pass
            elif system == "Linux":
                try:
                    import subprocess
                    result = subprocess.run(
                        ["sudo", "btmgmt", "info"],
                        capture_output=True, text=True, timeout=5,
                    )
                    if result.returncode == 0 and self.device:
                        if self.device.address.lower() in result.stdout:
                            self._log("📡 Linux平台：连接参数已读取", "info")
                except Exception as e:
                    self._log(f"⚠️  Linux连接参数读取失败: {e}", "warn")
            elif system == "Darwin":
                self._log("ℹ️  macOS平台：连接参数由系统自动管理", "info")

            params_info = []
            if self._connection_interval:
                params_info.append(f"连接间隔: {self._connection_interval}ms")
            if self._slave_latency:
                params_info.append(f"从机延迟: {self._slave_latency}")
            if self._supervision_timeout:
                params_info.append(f"监督超时: {self._supervision_timeout}ms")
            if params_info:
                self._log(f"📊 连接参数: {', '.join(params_info)}", "info")
            else:
                self._log("ℹ️  连接参数由系统自动优化管理", "info")
        except Exception as e:
            self._log(f"⚠️  获取连接参数失败: {e}", "warn")

    def _on_disconnect(self, _):
        self._connected = False
        self.worker.disconnected.emit()
        self._log("⚠️  设备已断开", "warn")

    # ─── GATT 服务发现 ────────────────────────────────────────
    async def _discover(self):
        for svc in self.client.services:
            self._log(f"  服务: {svc.uuid}", "info")
            for char in svc.characteristics:
                props = char.properties
                uuid_lo = char.uuid.lower()
                prop_str = ", ".join(props)
                self._log(f"    特征: {char.uuid} [{prop_str}]", "info")

                if "notify" in props or "indicate" in props:
                    if uuid_lo == UUID_FFE2:
                        try:
                            await self.client.start_notify(char, self._on_ffe2)
                            self._log(f"    ✅ 订阅 FFE2（录音应答+音频流）", "ok")
                        except Exception as e:
                            self._log(f"    ⚠️  订阅 FFE2 失败: {e}", "warn")
                    else:
                        try:
                            await self.client.start_notify(char, self._on_response)
                            self._log(f"    ✅ 订阅命令应答: {char.uuid}", "ok")
                        except Exception as e:
                            self._log(f"    ⚠️  订阅失败: {e}", "warn")

                can_write = "write" in props or "write-without-response" in props
                if can_write:
                    wwr = "write-without-response" in props
                    if uuid_lo == UUID_FFF1:
                        self._fff1_char = char
                        self._fff1_without_resp = wwr
                        self._log(f"    📝 FFF1 写特征 ({'无响应' if wwr else '有响应'})", "ok")
                    elif uuid_lo == UUID_FFE1:
                        self._ffe1_char = char
                        self._ffe1_without_resp = wwr
                        self._log(f"    📝 FFE1 写特征 ({'无响应' if wwr else '有响应'})", "ok")

        if not self._fff1_char:
            for svc in self.client.services:
                for char in svc.characteristics:
                    if "write" in char.properties or "write-without-response" in char.properties:
                        self._fff1_char = char
                        self._fff1_without_resp = "write-without-response" in char.properties
                        self._log(
                            f"  ⚠️  未找到FFF1，使用兜底写特征: {char.uuid} "
                            f"({'无响应' if self._fff1_without_resp else '有响应'})",
                            "warn",
                        )
                        break
                if self._fff1_char:
                    break

        if not self._ffe1_char and self._fff1_char:
            self._ffe1_char = self._fff1_char
            self._ffe1_without_resp = self._fff1_without_resp
            self._log("  ⚠️  未发现独立 FFE1，录音控制将复用 FFF1", "warn")

    # ─── 通知回调 ─────────────────────────────────────────────
    def _on_response(self, _, data: bytearray):
        """FFF2（及其他控制特征）应答 → _resp_queue + 分发至所有注册 handler"""
        raw = bytes(data)
        self._log(f"← RX FFF2 [{len(raw)}B] {raw.hex().upper()}", "rx")
        self._resp_queue.put_nowait(raw)
        # 分发至已注册的响应 handler（如 mcu_ota）
        for handler in list(self._response_handlers.values()):
            try:
                handler(raw)
            except Exception:
                pass  # 单个 handler 异常不影响其他 handler 和主流程

    def _on_ffe2(self, _, data: bytearray):
        """
        FFE2 通知分发：
          - 0xFF 0xFF 0xFF（328）/ 0xFE 0xFE 0xFE（505）→ 音频数据包 → _stream_queue
          - 0x5A 且 cmd=0x90 → 旧版音频包 → _stream_queue
          - 其他（含 0x5A 标准帧）→ 控制应答 → _resp_queue
        """
        raw = bytes(data)
        profile = resolve_audio_packet_profile(raw)
        is_audio_packet = bool(profile) or (
            len(raw) >= 7 and raw[0] == 0x5A and raw[4] == 0x90
        )

        if is_audio_packet:
            kind = profile["kind"] if profile else "0x90"
            self._log(f"← RX FFE2 AUDIO [{len(raw)}B][{kind}] {raw.hex().upper()}", "rx")
            self._stream_queue.put_nowait(raw)
        else:
            self._log(f"← RX FFE2 [{len(raw)}B] {raw.hex().upper()}", "rx")
            self._resp_queue.put_nowait(raw)

    def _on_stream(self, _, data: bytearray):
        self._stream_queue.put_nowait(bytes(data))

    # ─── 底层写入 ─────────────────────────────────────────────
    async def _write_char(
        self,
        char: Optional[BleakGATTCharacteristic],
        without_resp: bool,
        data: bytes,
        char_name: str = "?",
    ) -> bool:
        if char is None:
            self._log(f"❌ {char_name} 写特征未初始化", "err")
            return False

        write_mode = "无响应写" if without_resp else "有响应写"
        self._log(f"→ TX {char_name} [{len(data)}B] {data.hex().upper()} ({write_mode})", "tx")

        try:
            await self.client.write_gatt_char(char, data, response=not without_resp)
            return True
        except Exception as e:
            self._log(f"  ⚠️ {char_name} {write_mode}失败（{e}），尝试切换模式...", "warn")

        fallback_mode = "有响应写" if without_resp else "无响应写"
        try:
            await self.client.write_gatt_char(char, data, response=without_resp)
            self._log(f"  ↩️ {char_name} 切换为 {fallback_mode} 成功", "ok")
            return True
        except Exception as e:
            self._log(f"❌ {char_name} 写入彻底失败: {e}", "err")
            return False

    async def _write_fff1(self, data: bytes) -> bool:
        return await self._write_char(self._fff1_char, self._fff1_without_resp, data, "FFF1")

    async def _write_ffe1(self, data: bytes) -> bool:
        return await self._write_char(self._ffe1_char, self._ffe1_without_resp, data, "FFE1")

    async def _write(self, data: bytes) -> bool:
        return await self._write_fff1(data)

    # ─── 命令发送（双通道）────────────────────────────────────
    async def send_command(
        self,
        cmd: int,
        params: bytes = b"",
        timeout: float = TIMEOUT_SEC,
        use_ffe1: bool = False,
    ) -> Optional[Dict]:
        frame = build_frame(cmd, params)
        while not self._resp_queue.empty():
            self._resp_queue.get_nowait()

        if use_ffe1:
            ok = await self._write_ffe1(frame)
        else:
            ok = await self._write_fff1(frame)
        if not ok:
            return None

        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            remain = deadline - asyncio.get_event_loop().time()
            if remain <= 0:
                break
            try:
                chunk = await asyncio.wait_for(self._resp_queue.get(), timeout=remain)
            except asyncio.TimeoutError:
                break

            result = parse_std_frame(chunk)
            if result:
                if result["cmd"] == cmd:
                    return result
                else:
                    self._log(
                        f"⚠️  收到非目标命令应答 0x{result['cmd']:02X}（期望 0x{cmd:02X}），继续等待...",
                        "warn",
                    )
                    continue
            else:
                if resolve_audio_packet_profile(chunk):
                    continue
                self._log(f"⚠️  收到无法解析的数据 ({len(chunk)}B): {chunk.hex().upper()}", "warn")

        self._log(f"⏱ 命令 0x{cmd:02X} 超时（{timeout:.0f}s）", "warn")
        return None

    # ─── RTC 同步 ─────────────────────────────────────────────
    async def _sync_rtc(self):
        now = datetime.datetime.now()

        def bcd(v):
            return ((v // 10) << 4) | (v % 10)

        params = bytes([
            bcd(now.year // 100),
            bcd(now.year % 100),
            bcd(now.month),
            bcd(now.day),
            bcd(now.hour),
            bcd(now.minute),
            bcd(now.second),
        ])
        r = await self.send_command(0x91, params, timeout=5.0)
        ok = r and r.get("params") and r["params"][0] == 0x01
        self._log(
            f"🕐 RTC 同步 {'✅ 成功' if ok else '⚠️ 失败'}: {now.strftime('%Y-%m-%d %H:%M:%S')}",
            "ok" if ok else "warn",
        )

    # ─── 设备信息 ─────────────────────────────────────────────
    async def get_all_info(self) -> Dict:
        info = {}
        if self.device:
            device_name = self.device.name
            if not device_name and hasattr(self.device, "advertisement_data"):
                adv = self.device.advertisement_data
                device_name = adv.local_name if adv else None
            info["device_name"] = device_name or "Unknown"
            info["address"] = self.device.address or "--"

        r = await self.send_command(0x01)
        info["battery"] = r.get("params", b"")[0] if r and r.get("params") else None

        r = await self.send_command(0x09)
        p = r.get("params", b"") if r else b""
        info["version"] = p.decode("utf-8", errors="replace").strip("\x00") if p else None

        r = await self.send_command(0x14)
        p = r.get("params", b"") if r else b""
        if len(p) >= 18:
            info["device_id"] = p[:16].hex().upper()
            info["audio_fmt"] = FILE_FORMAT.get(p[16], f"0x{p[16]:02X}")
            info["fmt_code"] = p[16]
            info["realtime_asr"] = bool(p[17]) if len(p) > 17 else False

        r = await self.send_command(0x0F)
        p = r.get("params", b"") if r else b""
        info["storage"] = p[1] if len(p) >= 2 else None

        info["mtu"] = getattr(self, "_mtu_size", self.client.mtu_size if hasattr(self.client, "mtu_size") else 23)

        if hasattr(self, "_connection_interval") and self._connection_interval is not None:
            info["conn_interval"] = self._connection_interval
        if hasattr(self, "_slave_latency") and self._slave_latency is not None:
            info["slave_latency"] = self._slave_latency
        if hasattr(self, "_supervision_timeout") and self._supervision_timeout is not None:
            info["supervision_timeout"] = self._supervision_timeout

        return info

    # ─── 文件管理 ─────────────────────────────────────────────
    async def list_files(self) -> List[Dict]:
        frame = build_frame(0x13)
        while not self._resp_queue.empty():
            self._resp_queue.get_nowait()
        if not await self._write(frame):
            return []

        raw_all, got_done = b"", False
        deadline = asyncio.get_event_loop().time() + TIMEOUT_SEC
        last_chunk_t = asyncio.get_event_loop().time()

        while asyncio.get_event_loop().time() < deadline:
            remain = deadline - asyncio.get_event_loop().time()
            try:
                chunk = await asyncio.wait_for(self._resp_queue.get(), timeout=min(remain, 3.0))
                last_chunk_t = asyncio.get_event_loop().time()
            except asyncio.TimeoutError:
                if raw_all and (asyncio.get_event_loop().time() - last_chunk_t) >= 5.0:
                    break
                if not raw_all:
                    break
                continue
            if not chunk:
                continue
            if chunk[0] == 0xFF and len(chunk) >= 4:
                flag = chunk[3]
                if flag == 0x1D:
                    raw_all += chunk[4:]
                elif flag == 0x2D:
                    raw_all += chunk[4:]
                    got_done = True
                    break
                elif flag == 0x13:
                    if not raw_all:
                        raw_all = chunk[4:]
                    else:
                        raw_all += chunk[4:]
                else:
                    self._log(f"⚠️  收到未知格式的文件列表包 (flag=0x{flag:02X})，丢弃并继续等待...", "warn")
                    continue
            elif chunk[0] == FRAME_HEADER:
                r = parse_std_frame(chunk)
                if r and r["cmd"] == 0x13:
                    raw_all = r["params"]
                    got_done = True
                    break
                else:
                    cmd_hex = f"0x{r['cmd']:02X}" if r else "未知"
                    self._log(f"⚠️  收到非文件列表命令的标准帧 (cmd={cmd_hex})，丢弃并继续等待...", "warn")
                    continue
            elif resolve_audio_packet_profile(chunk):
                # 列表等待期间偶发推流包（FF/328 或 FE/505），忽略
                continue
            else:
                self._log(f"⚠️  收到无效格式的数据包 ({len(chunk)}B)，丢弃并继续等待...", "warn")
                continue

        if not raw_all:
            return []
        return self._parse_file_list(raw_all)

    def _parse_file_list(self, data: bytes) -> List[Dict]:
        files = []
        idx = 0
        if idx < len(data) and data[idx] == 0x13:
            idx += 1
        if idx + 2 > len(data):
            return files
        file_count = struct.unpack_from(">H", data, idx)[0]
        idx += 2
        for _ in range(file_count):
            if idx >= len(data):
                break
            name_len = data[idx]
            idx += 1
            if name_len == 0 or idx + name_len > len(data):
                break
            try:
                name = data[idx: idx + name_len].decode("ascii")
            except:
                name = data[idx: idx + name_len].hex()
            idx += name_len
            if idx + 14 > len(data):
                break
            fmt_code = data[idx]
            idx += 1
            _reserved = data[idx]
            idx += 1
            timestamp = struct.unpack_from(">I", data, idx)[0]
            idx += 4
            file_size = struct.unpack_from(">I", data, idx)[0]
            idx += 4
            duration = struct.unpack_from(">I", data, idx)[0]
            idx += 4
            idx += 2
            try:
                date_str = datetime.datetime.utcfromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
            except:
                date_str = "未知"
            files.append({
                "name": name,
                "format": FILE_FORMAT.get(fmt_code, f"0x{fmt_code:02X}"),
                "fmt_code": fmt_code,
                "timestamp": timestamp,
                "date": date_str,
                "size": file_size,
                "duration": duration,
            })
        return files

    async def download_file(
        self, filename: str, fmt_code: int, save_dir: str, progress_cb=None
    ) -> Optional[Dict]:
        while not self._resp_queue.empty():
            self._resp_queue.get_nowait()
        while not self._stream_queue.empty():
            self._stream_queue.get_nowait()

        params = filename.encode("ascii") + bytes([0x00, 0x00, 0x00, 0x00])
        frame = build_frame(0x84, params)
        if not await self._write(frame):
            return None

        total_pkts, buffer = 0, b""
        deadline = asyncio.get_event_loop().time() + TIMEOUT_SEC
        while asyncio.get_event_loop().time() < deadline:
            remain = deadline - asyncio.get_event_loop().time()
            try:
                chunk = await asyncio.wait_for(self._resp_queue.get(), timeout=min(remain, 3.0))
            except asyncio.TimeoutError:
                break
            buffer += chunk
            r = parse_std_frame(buffer)
            if r and r["cmd"] == 0x84:
                p = r["params"]
                if not p or not p[0]:
                    return None
                fn_end = 1 + len(filename)
                if len(p) >= fn_end + 4:
                    total_pkts = (p[fn_end + 1] << 16) | (p[fn_end + 2] << 8) | p[fn_end + 3]
                    self._log(f"  总包数: {total_pkts}", "info")
                break
            buffer = b""

        if total_pkts == 0:
            total_pkts = 0xFFFFFF

        raw_chunks: Dict[int, bytes] = {}
        received, finished = 0, False
        last_time = time.time()
        start_t = time.time()
        is_new_format = False
        total_packets_received = 0
        invalid_packets = 0

        async def get_pkt(t):
            try:
                return await asyncio.wait_for(self._stream_queue.get(), timeout=t)
            except asyncio.TimeoutError:
                pass
            try:
                return await asyncio.wait_for(self._resp_queue.get(), timeout=0.05)
            except:
                return None

        while not finished:
            if time.time() - last_time > 60.0:
                if total_pkts not in (0, 0xFFFFFF) and received >= total_pkts:
                    finished = True
                    break
                if received > 0:
                    finished = True
                    break
                break

            pkt = await get_pkt(0.5)
            if not pkt:
                continue
            last_time = time.time()

            total_packets_received += 1

            parsed_single = parse_audio_frame(pkt)
            if parsed_single:
                frames_to_process = [parsed_single]
            else:
                frames_to_process = _extract_audio_frames_from_buffer(pkt)

            if not frames_to_process:
                invalid_packets += 1
                if invalid_packets > 10 and invalid_packets % 50 == 0:
                    self._log(f"⚠️  已跳过 {invalid_packets} 个无效包（共接收 {total_packets_received} 包）", "warn")
                continue

            for parsed in frames_to_process:
                pkt_no = parsed["pkt_no"]
                audio_data = parsed["audio_data"]
                is_new_format = parsed["is_new_format"]
                if received == 0:
                    kind = "FE/505" if is_new_format else "FF/328"
                    self._log(f"  推流包规格: {kind}，载荷 {len(audio_data)}B", "info")

                if pkt_no == 0xFFFFFF:
                    finished = True
                    break

                raw_chunks[pkt_no] = audio_data
                received += 1
                if progress_cb:
                    progress_cb(received, total_pkts if total_pkts != 0xFFFFFF else 0)
                if total_pkts not in (0, 0xFFFFFF) and received >= total_pkts:
                    finished = True
                    break

            if finished:
                break

        if not raw_chunks:
            return None

        audio_bytes = b"".join(raw_chunks[k] for k in sorted(raw_chunks))
        os.makedirs(save_dir, exist_ok=True)
        save_path = os.path.join(save_dir, filename)
        with open(save_path, "wb") as f:
            f.write(audio_bytes)

        duration = max(time.time() - start_t, 0.001)
        speed_kbs = len(audio_bytes) / 1024 / duration
        format_info = "新格式(0xFE)" if is_new_format else "旧格式(0xFF)"
        self._log(f"  下载完成: {format_info}, 共 {received} 包, {len(audio_bytes)} 字节", "info")
        return {"path": save_path, "size": len(audio_bytes), "speed_kbs": speed_kbs}

    async def delete_file(self, filename: str) -> bool:
        params = filename.encode("ascii") + bytes([0x00, 0x00, 0x00, 0x00])
        r = await self.send_command(0x85, params)
        p = r.get("params", b"") if r else b""
        return len(p) >= 1 and p[0] == 0x01

    async def clear_all_files(self) -> bool:
        r = await self.send_command(0x12)
        return bool(r and r.get("params") and r["params"][0] == 0x01)

    async def reset_device(self) -> bool:
        r = await self.send_command(0x10)
        return bool(r and r.get("params") and r["params"][0] == 0x01)

    async def power_off(self):
        await self.send_command(0x11)

    # ─── WiFi ─────────────────────────────────────────────────
    async def get_wifi_info(self) -> Dict:
        info = {}
        for cmd, key in [(0x0B, "ssid"), (0x0C, "wifi_password")]:
            r = await self.send_command(cmd)
            p = r.get("params", b"") if r else b""
            if "password" in key and p:
                try:
                    p = bytes([b ^ 0xFF for b in p])
                except:
                    pass
            try:
                decoded = None
                for encoding in ["utf-8", "ascii", "gbk"]:
                    try:
                        decoded = p.decode(encoding)
                        if all(c.isprintable() or c.isspace() for c in decoded):
                            break
                    except:
                        continue
                info[key] = decoded if decoded else p.hex()
            except:
                info[key] = p.hex()

        for cmd, key in [(0x03, "ftp_ip"), (0x04, "ftp_port"), (0x05, "ftp_user"), (0x06, "ftp_password")]:
            r = await self.send_command(cmd)
            p = r.get("params", b"") if r else b""
            if not p or len(p) == 0:
                info[key] = "--"
                continue
            if "password" in key and p:
                try:
                    p = bytes([b ^ 0xFF for b in p])
                except:
                    pass
            try:
                decoded = None
                for encoding in ["utf-8", "ascii", "gbk"]:
                    try:
                        decoded = p.decode(encoding)
                        if all(c.isprintable() or c.isspace() for c in decoded):
                            break
                    except:
                        continue
                info[key] = decoded if decoded else "--"
            except:
                info[key] = "--"

        return info

    async def get_wifi_config(self) -> Dict:
        config = {}
        for cmd, key in [(0x0B, "ssid"), (0x0C, "wifi_password")]:
            r = await self.send_command(cmd)
            p = r.get("params", b"") if r else b""
            if "password" in key and p:
                try:
                    p = bytes([b ^ 0xFF for b in p])
                except:
                    pass
            try:
                decoded = None
                for encoding in ["utf-8", "ascii", "gbk"]:
                    try:
                        decoded = p.decode(encoding)
                        if all(c.isprintable() or c.isspace() for c in decoded):
                            break
                    except:
                        continue
                config[key] = decoded if decoded else "--"
            except:
                config[key] = "--"
        return config

    async def set_wifi(self, enable: bool) -> bool:
        r = await self.send_command(0x87, bytes([0x01 if enable else 0x00]), timeout=10.0)
        return bool(r and r.get("params") and r["params"][1] == 0x01)

    # ─── 录音控制（0x80 命令，写 FFE1 特征）────────────────────
    async def _send_record_cmd(self, state: int) -> Optional[Dict]:
        params = bytes([state, 0x00])
        return await self.send_command(0x80, params, timeout=8.0, use_ffe1=True)

    async def start_recording(self) -> Dict:
        r = await self._send_record_cmd(1)
        if not r:
            return {"ok": False, "file_id": "", "result_code": 0xFF, "error": "超时无应答"}
        p = r.get("params", b"")
        if len(p) < 2:
            return {"ok": False, "file_id": "", "result_code": 0xFF, "error": f"应答过短({len(p)}B)"}
        status = p[0]
        result_code = p[1]
        ok = status == 0x01 and result_code == 0x01
        file_id = p[2:15].hex().upper() if len(p) >= 15 else ""
        err_map = {0x00: "操作失败", 0xFF: "设备内存已满，请先删除部分录音文件", 0xFE: "设备电量不足，请充电后再录音"}
        error = "" if ok else err_map.get(result_code, f"未知错误(0x{result_code:02X})")
        return {"ok": ok, "file_id": file_id, "result_code": result_code, "error": error}

    async def stop_recording(self) -> Dict:
        r = await self._send_record_cmd(0)
        if not r:
            return {"ok": False, "file_id": ""}
        p = r.get("params", b"")
        ok = len(p) >= 2 and p[0] == 0x00 and p[1] == 0x01
        file_id = p[2:15].hex().upper() if len(p) >= 15 else ""
        return {"ok": ok, "file_id": file_id}

    async def pause_recording(self) -> bool:
        r = await self._send_record_cmd(2)
        p = r.get("params", b"") if r else b""
        return len(p) >= 2 and p[1] == 0x01

    async def resume_recording(self) -> bool:
        r = await self._send_record_cmd(3)
        p = r.get("params", b"") if r else b""
        return len(p) >= 2 and p[1] == 0x01

    async def get_record_state(self) -> Dict:
        r = await self.send_command(0x02)
        p = r.get("params", b"") if r else b""
        state_map = {0: "停止", 1: "录音中", 2: "已暂停", 3: "恢复中"}
        state = p[0] if p else 0
        return {
            "state": state,
            "state_text": state_map.get(state, "未知"),
            "result": p[1] if len(p) > 1 else 0,
            "file_id": p[2:15].hex().upper() if len(p) >= 15 else "",
        }

    async def send_custom_hex(
        self,
        hex_text: str,
        *,
        raw_frame: bool = False,
        use_ffe1: bool = False,
        wait_resp: bool = True,
        timeout: float = 8.0,
        abort_check=None,
    ) -> Optional[Dict]:
        """
        发送自定义十六进制指令。
        - raw_frame=False：首字节为 cmd，后续为 params，自动 build_frame
        - raw_frame=True：按完整帧原样发送（通常以 5A 开头）
        - abort_check：可选回调，返回 True 时中断等待应答
        """
        cleaned = (
            hex_text.strip()
            .replace(" ", "")
            .replace(":", "")
            .replace("-", "")
            .replace("\n", "")
            .replace("\t", "")
        )
        if cleaned.lower().startswith("0x"):
            cleaned = cleaned[2:]
        if not cleaned:
            self._log("❌ 指令内容为空", "err")
            return None
        if len(cleaned) % 2 != 0:
            self._log("❌ 十六进制长度必须为偶数", "err")
            return None
        try:
            payload = bytes.fromhex(cleaned)
        except ValueError as e:
            self._log(f"❌ 十六进制解析失败: {e}", "err")
            return None

        if raw_frame:
            frame = payload
            expect_cmd = payload[2] if len(payload) >= 3 and payload[0] == FRAME_HEADER else None
        else:
            cmd = payload[0]
            params = payload[1:]
            frame = build_frame(cmd, params)
            expect_cmd = cmd

        channel = "FFE1" if use_ffe1 else "FFF1"
        mode = "原始帧" if raw_frame else "自动组帧"
        self._log(
            f"📤 [自定义指令] {mode} → {channel}  payload={payload.hex().upper()}  frame={frame.hex().upper()}",
            "tx",
        )

        while not self._resp_queue.empty():
            try:
                self._resp_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        if use_ffe1:
            ok = await self._write_ffe1(frame)
        else:
            ok = await self._write_fff1(frame)
        if not ok:
            return None
        if not wait_resp:
            return {"ok": True, "frame": frame, "resp": None}

        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            if abort_check and abort_check():
                self._log("⏹ [自定义指令] 等待应答已中止", "warn")
                return {"ok": True, "frame": frame, "resp": None, "aborted": True}
            remain = deadline - asyncio.get_event_loop().time()
            if remain <= 0:
                break
            try:
                chunk = await asyncio.wait_for(
                    self._resp_queue.get(), timeout=min(remain, 0.2)
                )
            except asyncio.TimeoutError:
                continue
            if resolve_audio_packet_profile(chunk):
                continue
            parsed = parse_std_frame(chunk)
            if parsed:
                if expect_cmd is None or parsed["cmd"] == expect_cmd:
                    self._log(
                        f"📥 [自定义指令] 应答 cmd=0x{parsed['cmd']:02X} params={parsed['params'].hex().upper()}",
                        "rx",
                    )
                    return {"ok": True, "frame": frame, "resp": parsed, "raw": chunk}
                self._log(
                    f"⚠️  [自定义指令] 收到非目标应答 0x{parsed['cmd']:02X}，继续等待...",
                    "warn",
                )
                continue
            self._log(f"📥 [自定义指令] 原始应答 [{len(chunk)}B] {chunk.hex().upper()}", "rx")
            return {"ok": True, "frame": frame, "resp": None, "raw": chunk}

        self._log(f"⏱ [自定义指令] 等待应答超时（{timeout:.0f}s）", "warn")
        return {"ok": False, "frame": frame, "resp": None, "timeout": True}

    # ─── 实时转录控制（0xA4 命令）───────────────────────────────
    async def set_realtime_asr(self, enable: bool) -> bool:
        params = bytes([0x01 if enable else 0x00])
        r = await self.send_command(0xA4, params, timeout=8.0, use_ffe1=True)
        p = r.get("params", b"") if r else b""
        return len(p) >= 2 and p[1] == 0x01

    async def get_transcription_status(self) -> Dict:
        r = await self.send_command(0x14)
        p = r.get("params", b"") if r else b""
        info = {"enabled": False, "audio_format": "OPUSv2"}
        if len(p) >= 18:
            info["audio_format"] = FILE_FORMAT.get(p[16], "OPUSv2")
            info["enabled"] = bool(p[17])
        return info

    # ─── OTA 升级（0x88/0x89/0x90 命令）────────────────────────
    async def query_firmware_version(self) -> Dict:
        r = await self.send_command(0x88, bytes([0x00]), timeout=8.0)
        p = r.get("params", b"") if r else b""
        info = {"success": False, "versions": ""}
        if len(p) >= 2:
            info["success"] = p[1] == 0x00
            if len(p) > 2:
                try:
                    info["versions"] = p[2:].decode("ascii", errors="replace").strip("\x00")
                except Exception:
                    info["versions"] = p[2:].hex()
        return info

    async def query_dsp_version(self) -> Dict:
        """
        查询 DSP 固件版本（旧固件使用 0x09 命令，向后兼容）
        
        协议参考：录音笔蓝牙通信协议.md §4.7 (0x09) 软件版本读取命令
        旧固件仅支持此命令，返回 3 字节 ASCII 版本如 "206" = v2.06。
        新固件应使用 0x15（双组件版本读取命令）。
        """
        r = await self.send_command(0x09, timeout=8.0)
        p = r.get("params", b"") if r else b""
        info = {"success": False, "versions": ""}
        if p:
            try:
                ver = p.decode("utf-8", errors="replace").strip("\x00")
                if len(ver) >= 3 and ver.isdigit():
                    major = ver[0]
                    minor = ver[1:]
                    info["versions"] = f"v{major}.{minor}"
                    info["success"] = True
                elif ver:
                    info["versions"] = ver
                    info["success"] = True
            except Exception:
                pass
        return info

    async def ota_upgrade_bluetooth(self, firmware_path: str, progress_cb=None) -> bool:
        CHUNK_SIZE = 240
        try:
            file_size = os.path.getsize(firmware_path)
            self._log(f"📦 固件大小: {fmt_size(file_size)}", "info")
            with open(firmware_path, "rb") as f:
                fw_data = f.read()
            file_crc = crc16(fw_data)
            self._log(f"🔒 固件 CRC16: 0x{file_crc:04X}", "info")
            total_chunks = (file_size + CHUNK_SIZE - 1) // CHUNK_SIZE
            if progress_cb:
                progress_cb(0, total_chunks + 2, "准备发送文件头包...")

            header_params = bytes([0x01]) + struct.pack("<I", file_size)
            r = await self.send_command(0x89, header_params, timeout=10.0)
            p = r.get("params", b"") if r else b""
            if not (len(p) >= 3 and p[0] == 0x00 and p[2] == 0x00):
                self._log(f"❌ 文件头包应答失败: {p.hex() if p else 'None'}", "err")
                return False
            self._log("✅ 文件头包确认", "ok")

            with open(firmware_path, "rb") as f:
                for idx in range(total_chunks):
                    chunk = f.read(CHUNK_SIZE)
                    if len(chunk) < CHUNK_SIZE:
                        chunk = chunk + bytes(CHUNK_SIZE - len(chunk))
                    data_params = struct.pack("<H", idx) + chunk
                    r = await self.send_command(0x89, data_params, timeout=10.0)
                    p = r.get("params", b"") if r else b""
                    if not (len(p) >= 3 and p[0] == 0x01 and p[2] == 0x00):
                        self._log(f"❌ 数据包 #{idx} 失败: {p.hex() if p else 'None'}", "err")
                        return False
                    if progress_cb:
                        pct = (idx + 1) * 100 // total_chunks
                        progress_cb(idx + 1, total_chunks + 2, f"发送数据 {idx+1}/{total_chunks} ({pct}%)")
                    if (idx + 1) % 20 == 0:
                        self._log(f"  进度: {idx+1}/{total_chunks} ({(idx+1)*100//total_chunks}%)", "info")
                    await asyncio.sleep(0.008)

            self._log(f"✅ 全部 {total_chunks} 包发送完毕", "ok")

            r = await self.send_command(0x89, b"", timeout=10.0)
            p = r.get("params", b"") if r else b""
            if not (len(p) >= 3 and p[0] == 0x02 and p[2] == 0x00):
                self._log(f"❌ 文件尾包应答失败: {p.hex() if p else 'None'}", "err")
                return False
            self._log("✅ 文件尾包确认", "ok")

            if progress_cb:
                progress_cb(total_chunks + 1, total_chunks + 2, "发送启动升级命令...")

            ota_params = (
                bytes([0xAA, 0x01])          # OTA_WIFI(0xAA) + component_mask bit0=AI7194T
                + struct.pack(">I", file_size)
                + struct.pack("<H", file_crc)
            )
            # 0x90响应由DSP Ota_Ack发出，其GetCRC16算法与工具crc16不同，需手动读响应绕过CRC
            frame = build_frame(0x90, ota_params)
            while not self._resp_queue.empty():
                self._resp_queue.get_nowait()
            if not await self._write(frame):
                self._log("❌ 0x90 发送失败", "err")
                return False
            ok = False
            deadline = asyncio.get_event_loop().time() + 90.0
            while asyncio.get_event_loop().time() < deadline:
                remain = deadline - asyncio.get_event_loop().time()
                if remain <= 0:
                    break
                try:
                    chunk = await asyncio.wait_for(self._resp_queue.get(), timeout=min(remain, 1.0))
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
                    self._log(f"{'✅' if ok else '❌'} 0x90 响应: status=0x{chunk[3]:02X}", "ok" if ok else "err")
                    break
            if ok:
                self._log("✅ OTA 升级命令确认，设备将重启", "ok")
                if progress_cb:
                    progress_cb(total_chunks + 2, total_chunks + 2, "升级成功，等待设备重启...")
            else:
                self._log("❌ 0x90 启动OTA失败", "err")
            return ok

        except Exception as e:
            self._log(f"❌ OTA升级异常: {e}", "err")
            return False

    async def disconnect(self):
        if self.client and self.client.is_connected:
            try:
                await self.client.disconnect()
            except:
                pass
        self._connected = False
