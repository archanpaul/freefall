"""Binary media frames: `[1 byte kind][8 bytes float64 ts][4 bytes uint32 seq][payload]`,
header big endian (struct `>BdI`, 13 bytes)."""

from __future__ import annotations

import math
import struct

HEADER = struct.Struct(">BdI")
HEADER_BYTES = HEADER.size  # 13

SCREEN_FRAME = 1  # client -> brain JPEG screen frame
AUDIO_IN = 2  # client -> brain PCM16 24 kHz mono audio
VOICE_OUT = 3  # brain -> client PCM16 24 kHz mono agent voice
KINDS = (SCREEN_FRAME, AUDIO_IN, VOICE_OUT)


def encode(kind: int, ts: float, seq: int, payload: bytes) -> bytes:
    return HEADER.pack(kind, ts, seq) + payload


def decode(frame: bytes) -> tuple[int, float, int, bytes]:
    if len(frame) < HEADER_BYTES:
        raise ValueError("short media frame")
    kind, ts, seq = HEADER.unpack_from(frame)
    if kind not in KINDS:
        raise ValueError("unknown media kind")
    if not math.isfinite(ts) or ts < 0:
        raise ValueError("invalid media timestamp")
    return kind, ts, seq, frame[HEADER_BYTES:]
