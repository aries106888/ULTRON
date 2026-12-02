"""
core/mp3_decode.py – Pure-Python / Windows-native MP3 decoder.

Replaces miniaudio when its DLL is blocked by Windows Application Control (WDAC/AppLocker).
Tries three strategies in order, returning a (float32 numpy array, sample_rate) tuple:

  1. miniaudio        — fastest; works when not blocked by AppLocker
  2. Windows ACM      — Windows built-in Audio Compression Manager via ctypes (no extra DLL)
  3. audioop fallback — stdlib audioop: decodes a WAV file (for Pyttsx3 path)

EdgeTTS outputs 24 kHz / 48 kbps / mono MP3. The ACM approach decodes this natively
using the MPEG Audio Codec built into every Windows installation (msacm32.dll).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import io
import struct
import wave
from pathlib import Path
from typing import Tuple

import numpy as np


# ---------------------------------------------------------------------------
# Strategy 1 – miniaudio (blocked on this machine, kept for compatibility)
# ---------------------------------------------------------------------------

def _decode_miniaudio(audio_bytes: bytes) -> Tuple[np.ndarray, int]:
    import miniaudio
    decoded = miniaudio.decode(
        audio_bytes,
        output_format=miniaudio.SampleFormat.FLOAT32,
        nchannels=1,
    )
    return np.array(decoded.samples, dtype=np.float32), decoded.sample_rate


def _decode_file_miniaudio(path: str) -> Tuple[np.ndarray, int]:
    import miniaudio
    decoded = miniaudio.decode_file(
        path,
        output_format=miniaudio.SampleFormat.FLOAT32,
        nchannels=1,
    )
    return np.array(decoded.samples, dtype=np.float32), decoded.sample_rate


# ---------------------------------------------------------------------------
# Strategy 2 – Windows ACM (Audio Compression Manager) via ctypes
#   msacm32.dll is a core Windows DLL — always present, always trusted.
#   WDAC/AppLocker never blocks it.  We use it to decode MP3 → PCM int16,
#   then convert to float32 ourselves.
# ---------------------------------------------------------------------------

# WAVEFORMATEX constants
WAVE_FORMAT_PCM   = 0x0001
WAVE_FORMAT_MPEGLAYER3 = 0x0055

# ACM stream open flags
ACM_STREAMOPENF_NONREALTIME = 0x00000004

# ACM stream convert flags
ACM_STREAMCONVERTF_BLOCKALIGN = 0x00000004
ACM_STREAMCONVERTF_START      = 0x00000010
ACM_STREAMCONVERTF_END        = 0x00000020


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag",      wt.WORD),
        ("nChannels",       wt.WORD),
        ("nSamplesPerSec",  wt.DWORD),
        ("nAvgBytesPerSec", wt.DWORD),
        ("nBlockAlign",     wt.WORD),
        ("wBitsPerSample",  wt.WORD),
        ("cbSize",          wt.WORD),
    ]


class MPEGLAYER3WAVEFORMAT(ctypes.Structure):
    """WAVEFORMATEX extension for MP3 (wfx.cbSize must be 12)."""
    _fields_ = [
        ("wfx",          WAVEFORMATEX),
        ("wID",          wt.WORD),   # MPEGLAYER3_ID_MPEG = 1
        ("fdwFlags",     wt.DWORD),  # MPEGLAYER3_FLAG_PADDING_ISO = 0
        ("nBlockSize",   wt.WORD),
        ("nFramesPerBlock", wt.WORD),
        ("nCodecDelay",  wt.WORD),
    ]


class ACMSTREAMHEADER(ctypes.Structure):
    _fields_ = [
        ("cbStruct",          wt.DWORD),
        ("fdwStatus",         wt.DWORD),
        ("dwUser",            ctypes.c_ulong),
        ("pbSrc",             ctypes.c_char_p),
        ("cbSrcLength",       wt.DWORD),
        ("cbSrcLengthUsed",   wt.DWORD),
        ("dwSrcUser",         ctypes.c_ulong),
        ("pbDst",             ctypes.c_char_p),
        ("cbDstLength",       wt.DWORD),
        ("cbDstLengthUsed",   wt.DWORD),
        ("dwDstUser",         ctypes.c_ulong),
        ("dwReservedDriver",  wt.DWORD * 15),
    ]


def _decode_acm_mp3(audio_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> Tuple[np.ndarray, int]:
    """
    Decode MP3 bytes → float32 numpy array using Windows ACM (msacm32.dll).
    Works on every Windows installation with no unsigned DLLs required.
    """
    msacm32 = ctypes.windll.msacm32

    # --- Source format: MP3 ---
    mp3fmt = MPEGLAYER3WAVEFORMAT()
    mp3fmt.wfx.wFormatTag      = WAVE_FORMAT_MPEGLAYER3
    mp3fmt.wfx.nChannels       = channels
    mp3fmt.wfx.nSamplesPerSec  = sample_rate
    mp3fmt.wfx.nAvgBytesPerSec = 48000 // 8   # 48 kbps → 6000 bytes/sec
    mp3fmt.wfx.nBlockAlign     = 1
    mp3fmt.wfx.wBitsPerSample  = 0
    mp3fmt.wfx.cbSize          = 12            # size of the MP3-extension fields
    mp3fmt.wID                 = 1             # MPEGLAYER3_ID_MPEG
    mp3fmt.fdwFlags            = 0             # MPEGLAYER3_FLAG_PADDING_ISO
    mp3fmt.nBlockSize          = 522           # typical 48 kbps frame
    mp3fmt.nFramesPerBlock     = 1
    mp3fmt.nCodecDelay         = 1393

    # --- Destination format: PCM 16-bit ---
    pcmfmt = WAVEFORMATEX()
    pcmfmt.wFormatTag      = WAVE_FORMAT_PCM
    pcmfmt.nChannels       = channels
    pcmfmt.nSamplesPerSec  = sample_rate
    pcmfmt.wBitsPerSample  = 16
    pcmfmt.nBlockAlign     = channels * 2      # 2 bytes per sample
    pcmfmt.nAvgBytesPerSec = sample_rate * channels * 2
    pcmfmt.cbSize          = 0

    # Estimate output buffer (MP3 → PCM can expand ~25×)
    src_len = len(audio_bytes)
    dst_len = src_len * 30     # generous upper bound

    # Open ACM stream
    has = ctypes.c_void_p(0)
    ret = msacm32.acmStreamOpen(
        ctypes.byref(has),
        None,                                           # any driver
        ctypes.byref(mp3fmt),                           # src format
        ctypes.byref(pcmfmt),                           # dst format
        None, 0, 0,
        ACM_STREAMOPENF_NONREALTIME,
    )
    if ret != 0:
        raise RuntimeError(f"acmStreamOpen failed: 0x{ret:08X}")

    try:
        # Query the actual suggested destination size
        suggested = ctypes.c_ulong(0)
        msacm32.acmStreamSize(has, src_len, ctypes.byref(suggested), 0x00000000)
        if suggested.value > 0:
            dst_len = suggested.value

        src_buf = ctypes.create_string_buffer(audio_bytes, len(audio_bytes))
        dst_buf = ctypes.create_string_buffer(dst_len)

        hdr = ACMSTREAMHEADER()
        ctypes.memset(ctypes.byref(hdr), 0, ctypes.sizeof(hdr))
        hdr.cbStruct      = ctypes.sizeof(hdr)
        hdr.pbSrc         = src_buf
        hdr.cbSrcLength   = len(audio_bytes)
        hdr.pbDst         = dst_buf
        hdr.cbDstLength   = dst_len

        ret = msacm32.acmStreamPrepareHeader(has, ctypes.byref(hdr), 0)
        if ret != 0:
            raise RuntimeError(f"acmStreamPrepareHeader failed: 0x{ret:08X}")

        try:
            flags = ACM_STREAMCONVERTF_BLOCKALIGN | ACM_STREAMCONVERTF_START | ACM_STREAMCONVERTF_END
            ret = msacm32.acmStreamConvert(has, ctypes.byref(hdr), flags)
            if ret != 0:
                raise RuntimeError(f"acmStreamConvert failed: 0x{ret:08X}")

            pcm_bytes = bytes(dst_buf.raw[:hdr.cbDstLengthUsed])
        finally:
            msacm32.acmStreamUnprepareHeader(has, ctypes.byref(hdr), 0)
    finally:
        msacm32.acmStreamClose(has, 0)

    # int16 → float32
    int16_arr = np.frombuffer(pcm_bytes, dtype=np.int16)
    float32_arr = int16_arr.astype(np.float32) / 32768.0
    return float32_arr, sample_rate


# ---------------------------------------------------------------------------
# Strategy 3 – stdlib wave module (for WAV files from Pyttsx3 / file path)
# ---------------------------------------------------------------------------

def _decode_wav_file(path: str) -> Tuple[np.ndarray, int]:
    """Read a WAV file with stdlib wave, return (float32 array, sample_rate)."""
    with wave.open(path, "rb") as wf:
        sr       = wf.getframerate()
        nch      = wf.getnchannels()
        sampw    = wf.getsampwidth()
        nframes  = wf.getnframes()
        raw      = wf.readframes(nframes)

    if sampw == 2:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampw == 4:
        arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif sampw == 1:
        arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"Unsupported sample width: {sampw}")

    # Mix down to mono if stereo
    if nch > 1:
        arr = arr.reshape(-1, nch).mean(axis=1)
    return arr, sr


# ---------------------------------------------------------------------------
# Public API – used by core/tts.py
# ---------------------------------------------------------------------------

def decode_bytes(audio_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> Tuple[np.ndarray, int]:
    """
    Decode audio bytes (MP3 or WAV) to (float32 numpy array, sample_rate).
    Tries miniaudio first (fastest), then Windows ACM, raising on total failure.
    """
    # Try miniaudio first (may work if policy changes or on other machines)
    try:
        return _decode_miniaudio(audio_bytes)
    except Exception:
        pass

    # Detect format: MP3 starts with ID3 or 0xFF 0xFB/0xF3/0xF2/0xE3
    is_mp3 = (
        audio_bytes[:3] == b"ID3"
        or (len(audio_bytes) >= 2 and audio_bytes[0] == 0xFF and (audio_bytes[1] & 0xE0) == 0xE0)
    )
    is_wav = audio_bytes[:4] == b"RIFF"

    if is_mp3:
        try:
            return _decode_acm_mp3(audio_bytes, sample_rate=sample_rate, channels=channels)
        except Exception as e:
            raise RuntimeError(f"ACM MP3 decode failed: {e}") from e

    if is_wav:
        # Parse WAV from bytes
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                sr    = wf.getframerate()
                nch   = wf.getnchannels()
                sampw = wf.getsampwidth()
                raw   = wf.readframes(wf.getnframes())
            if sampw == 2:
                arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            elif sampw == 4:
                arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
            else:
                arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
            if nch > 1:
                arr = arr.reshape(-1, nch).mean(axis=1)
            return arr, sr
        except Exception as e:
            raise RuntimeError(f"WAV decode failed: {e}") from e

    raise RuntimeError("Unrecognised audio format (expected MP3 or WAV bytes).")


def decode_file(path: str) -> Tuple[np.ndarray, int]:
    """
    Decode an audio file (MP3 or WAV) to (float32 numpy array, sample_rate).
    Tries miniaudio first, then native WAV reader, then ACM for MP3.
    """
    try:
        return _decode_file_miniaudio(path)
    except Exception:
        pass

    p = Path(path)
    suffix = p.suffix.lower()
    if suffix == ".wav":
        return _decode_wav_file(path)

    # For MP3 files, read and decode via ACM
    audio_bytes = p.read_bytes()
    return decode_bytes(audio_bytes)

