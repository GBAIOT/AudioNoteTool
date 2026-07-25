"""
AI-PEN 录音笔蓝牙管理工具 - 协议工具函数
"""

import struct
from typing import Optional, Dict, List

from .constants import FRAME_HEADER


# ── CRC16 ────────────────────────────────────────────────────
CRC16_TABLE = [
    0x0000, 0xCC01, 0xD801, 0x1400,
    0xF001, 0x3C00, 0x2800, 0xE401,
    0xA001, 0x6C00, 0x7800, 0xB401,
    0x5000, 0x9C01, 0x8801, 0x4400,
]


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc = CRC16_TABLE[(b ^ crc) & 0x0F] ^ (crc >> 4)
        crc = CRC16_TABLE[((b >> 4) ^ crc) & 0x0F] ^ (crc >> 4)
    return crc


def build_frame(cmd: int, params: bytes = b"") -> bytes:
    length = 3 + len(params)
    payload = bytes([length, cmd]) + params
    return bytes([FRAME_HEADER]) + payload + struct.pack("<H", crc16(payload))


# ── 帧解析 ────────────────────────────────────────────────────
def parse_std_frame(data: bytes) -> Optional[Dict]:
    if len(data) < 5 or data[0] != FRAME_HEADER:
        return None
    length = data[1]
    total = 2 + length
    if len(data) < total:
        return None
    body = data[1: total - 2]
    crc_recv_le = struct.unpack_from("<H", data, total - 2)[0]
    crc_recv_be = struct.unpack_from(">H", data, total - 2)[0]
    crc_calc = crc16(body)
    if crc_calc == crc_recv_le:
        return {"cmd": data[2], "params": body[2:]}
    # DSP Ota_Ack 发送大端 CRC（高字节在前），兜底尝试
    if crc_calc == crc_recv_be:
        return {"cmd": data[2], "params": body[2:]}
    return None


# BLE 0x84 音频推流包规格（与 App bleAudioPacketProfile 对齐）
# 旧：328 = FF FF FF + 包号3 + 载荷320 + CRC2
# 新：505 = FE FE FE + 包号3 + 载荷497 + CRC2
AUDIO_FRAME_SIZE_LEGACY = 328
AUDIO_PAYLOAD_SIZE_LEGACY = 320
AUDIO_FRAME_SIZE_EXT = 505
AUDIO_PAYLOAD_SIZE_EXT = 497
AUDIO_HEADER_LEGACY = b"\xFF\xFF\xFF"
AUDIO_HEADER_EXT = b"\xFE\xFE\xFE"


def resolve_audio_packet_profile(data: bytes) -> Optional[Dict]:
    """按包头判定音频推流规格。返回 None 表示非音频帧头。"""
    if not data or len(data) < 3:
        return None
    header = data[:3]
    if header == AUDIO_HEADER_LEGACY:
        return {
            "kind": "legacy",
            "frame_size": AUDIO_FRAME_SIZE_LEGACY,
            "payload_size": AUDIO_PAYLOAD_SIZE_LEGACY,
            "is_new_format": False,
        }
    if header == AUDIO_HEADER_EXT:
        return {
            "kind": "ext",
            "frame_size": AUDIO_FRAME_SIZE_EXT,
            "payload_size": AUDIO_PAYLOAD_SIZE_EXT,
            "is_new_format": True,
        }
    return None


def parse_audio_frame(data: bytes) -> Optional[Dict]:
    """解析单个音频数据帧（FF/328 与 FE/505）"""
    if len(data) < 8:
        return None
    profile = resolve_audio_packet_profile(data)
    if not profile:
        return None
    # 完整帧按规格长度校验；末包允许短于 frame_size
    if len(data) >= profile["frame_size"]:
        data = data[: profile["frame_size"]]
    elif len(data) < 8:
        return None
    pkt_no = (data[3] << 16) | (data[4] << 8) | data[5]
    crc_payload = data[:-2]
    crc_recv = struct.unpack_from("<H", data, len(data) - 2)[0]
    crc_calc = crc16(crc_payload)
    if crc_calc != crc_recv:
        return None
    return {
        "pkt_no": pkt_no,
        "audio_data": data[6:-2],
        "is_new_format": profile["is_new_format"],
        "frame_size": len(data),
        "payload_size": len(data) - 8,
    }


def _extract_audio_frames_from_buffer(data: bytes) -> List[Dict]:
    """从可能包含粘包的数据缓冲区中提取所有有效的音频帧"""
    if len(data) < 8:
        return []
    valid_frames = []
    offset = 0
    while offset < len(data) - 7:
        header_pos = -1
        for i in range(offset, len(data) - 2):
            if data[i : i + 3] in (AUDIO_HEADER_LEGACY, AUDIO_HEADER_EXT):
                header_pos = i
                break
        if header_pos == -1:
            break
        frame_start = header_pos
        remaining = data[frame_start:]
        if len(remaining) < 8:
            break
        profile = resolve_audio_packet_profile(remaining)
        # 优先按包头规格切包，再兼容历史短包长度
        preferred = [profile["frame_size"]] if profile else []
        candidate_lengths = preferred + [n for n in (248, 296, 328, 505) if n not in preferred]
        parsed = False
        for total_len in candidate_lengths:
            if len(remaining) < total_len:
                continue
            frame = parse_audio_frame(remaining[:total_len])
            if frame:
                valid_frames.append(frame)
                offset = frame_start + total_len
                parsed = True
                break
        if not parsed:
            # 数据不足一整包时停止，留给后续粘包；否则跳过伪帧头
            if profile and len(remaining) < profile["frame_size"]:
                break
            offset = frame_start + 3
    return valid_frames


# ── 格式化 ────────────────────────────────────────────────────
def fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1048576:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1048576:.2f} MB"


def fmt_dur(s: int) -> str:
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
