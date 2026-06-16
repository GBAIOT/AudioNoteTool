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


def parse_audio_frame(data: bytes) -> Optional[Dict]:
    """解析单个音频数据帧（支持 0xFF 和 0xFE 两种帧头格式）"""
    if len(data) < 8:
        return None
    header = data[:3]
    if header not in (b'\xFF\xFF\xFF', b'\xFE\xFE\xFE'):
        return None
    pkt_no = (data[3] << 16) | (data[4] << 8) | data[5]
    crc_payload = data[:-2]
    crc_recv = struct.unpack_from("<H", data, len(data) - 2)[0]
    crc_calc = crc16(crc_payload)
    if crc_calc != crc_recv:
        return None
    audio_data = data[6:-2]
    return {
        "pkt_no": pkt_no,
        "audio_data": audio_data,
        "is_new_format": header == b'\xFE\xFE\xFE',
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
            if data[i:i + 3] in (b'\xFF\xFF\xFF', b'\xFE\xFE\xFE'):
                header_pos = i
                break
        if header_pos == -1:
            break
        frame_start = header_pos
        remaining = data[frame_start:]
        if len(remaining) < 8:
            break
        header = remaining[:3]
        pkt_no = (remaining[3] << 16) | (remaining[4] << 8) | remaining[5]
        candidate_lengths = [248, 296, 328, 505]
        parsed = False
        for total_len in candidate_lengths:
            if len(remaining) < total_len:
                continue
            candidate_frame = remaining[:total_len]
            crc_payload = candidate_frame[:-2]
            crc_recv = struct.unpack_from("<H", candidate_frame, total_len - 2)[0]
            crc_calc = crc16(crc_payload)
            if crc_calc == crc_recv:
                audio_data = candidate_frame[6:-2]
                valid_frames.append({
                    "pkt_no": pkt_no,
                    "audio_data": audio_data,
                    "is_new_format": header == b'\xFE\xFE\xFE',
                })
                offset = frame_start + total_len
                parsed = True
                break
        if not parsed:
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
