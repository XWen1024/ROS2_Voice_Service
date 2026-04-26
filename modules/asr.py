"""
asr.py - 本地 ASR 语音识别 / 键盘文本输入
"""

import io
import os
import re
import string
import wave
import logging
from typing import Optional

import numpy as np

from config import (
    ASR_MODEL_PATH, ASR_DEVICE, ASR_COMPUTE_TYPE,
    ASR_FALLBACK_COMPUTE_TYPE, AUDIO_RATE, AUDIO_CHANNELS,
    CHUNK_SIZE, SILENCE_LIMIT, VOLUME_THRESHOLD,
)

logger = logging.getLogger("ASR")

_MIN_SPEECH_CHUNKS = 3
_LEAD_IN_DISCARD = 5

try:
    import pyaudio
    _HAS_PYAUDIO = True
except ImportError:
    pyaudio = None
    _HAS_PYAUDIO = False
    logger.warning("pyaudio 未安装，录音功能不可用")

try:
    from faster_whisper import WhisperModel
    _HAS_WHISPER = True
except ImportError:
    WhisperModel = None
    _HAS_WHISPER = False
    logger.warning("faster-whisper 未安装，ASR 功能不可用")


def _resolve_device_and_compute() -> tuple[str, str]:
    if ASR_DEVICE != "auto":
        return ASR_DEVICE, ASR_COMPUTE_TYPE
    try:
        import torch
        if torch.cuda.is_available(): return "cuda", "float16"
    except ImportError: pass
    return "cpu", "int8"


class LocalASRProcessor:
    def __init__(self):
        if not _HAS_WHISPER: raise RuntimeError("faster-whisper 未安装")
        device, compute = _resolve_device_and_compute()
        try:
            self.model = WhisperModel(ASR_MODEL_PATH, device=device, compute_type=compute)
        except Exception:
            self.model = WhisperModel(ASR_MODEL_PATH, device="cpu", compute_type=ASR_FALLBACK_COMPUTE_TYPE)

    def transcribe(self, audio_data) -> str:
        if isinstance(audio_data, (io.BytesIO, bytes)):
            if isinstance(audio_data, bytes): audio_data = io.BytesIO(audio_data)
            audio_data.seek(0)
            with wave.open(audio_data, "rb") as wf:
                frames = wf.readframes(wf.getnframes())
                channels = wf.getnchannels()
            audio = np.frombuffer(frames, dtype=np.int16)
            if channels > 1: audio = audio.reshape(-1, channels).mean(axis=1).astype(np.int16)
            audio = audio.astype(np.float32) / 32768.0
        else:
            audio = np.asarray(audio_data, dtype=np.float32)

        segments, _ = self.model.transcribe(audio, language="zh")
        text = "".join(seg.text for seg in segments)
        punct = string.punctuation + "，。！？；：""''、（）【】《》—…·"
        return re.sub(r"\s+", "", text).translate(str.maketrans("", "", punct))


def record_audio_with_vad(timeout_sec: float = None) -> Optional[io.BytesIO]:
    """麦克风录音，包含初始无声绝对超时退出机制"""
    if not _HAS_PYAUDIO: raise RuntimeError("pyaudio 不可用")

    pa = pyaudio.PyAudio()
    sample_size = pa.get_sample_size(pyaudio.paInt16)
    stream = pa.open(format=pyaudio.paInt16, channels=AUDIO_CHANNELS, rate=AUDIO_RATE, input=True, frames_per_buffer=CHUNK_SIZE)

    for _ in range(_LEAD_IN_DISCARD):
        stream.read(CHUNK_SIZE, exception_on_overflow=False)

    logger.info("正在聆听...")
    frames = []
    chunks_per_sec = AUDIO_RATE / CHUNK_SIZE
    max_silent = int(SILENCE_LIMIT * chunks_per_sec)
    max_initial_silent_chunks = int(timeout_sec * chunks_per_sec) if timeout_sec else None

    total_chunks = 0
    silent_count = 0
    speech_chunks = 0

    try:
        while True:
            data = stream.read(CHUNK_SIZE, exception_on_overflow=False)
            frames.append(data)
            total_chunks += 1

            if max_initial_silent_chunks and speech_chunks == 0 and total_chunks > max_initial_silent_chunks:
                logger.info(f"超过 {timeout_sec} 秒无声，触发自动退出。")
                return None

            rms = np.sqrt(np.mean(np.square(np.frombuffer(data, dtype=np.int16).astype(np.float32))))
            if rms < VOLUME_THRESHOLD:
                silent_count += 1
            else:
                silent_count = 0
                speech_chunks += 1

            if silent_count > max_silent and speech_chunks >= _MIN_SPEECH_CHUNKS:
                break
    finally:
        stream.stop_stream()
        stream.close()
        pa.terminate()

    if speech_chunks < _MIN_SPEECH_CHUNKS:
        wav_io = io.BytesIO()
        wf = wave.open(wav_io, "wb")
        wf.setnchannels(AUDIO_CHANNELS)
        wf.setsampwidth(sample_size)
        wf.setframerate(AUDIO_RATE)
        wf.close()
        wav_io.seek(0)
        return wav_io

    wav_io = io.BytesIO()
    wf = wave.open(wav_io, "wb")
    wf.setnchannels(AUDIO_CHANNELS)
    wf.setsampwidth(sample_size)
    wf.setframerate(AUDIO_RATE)
    wf.writeframes(b"".join(frames))
    wf.close()
    wav_io.seek(0)
    return wav_io


class ASRModule:
    def __init__(self):
        self._asr = None
        self._use_keyboard = False
        if not _HAS_PYAUDIO or not _HAS_WHISPER:
            self._use_keyboard = True
            return
        try:
            self._asr = LocalASRProcessor()
        except Exception as e:
            logger.warning(f"ASR 初始化失败: {e}，切换键盘模式")
            self._use_keyboard = True

    def listen_and_transcribe(self, timeout_sec: float = None) -> Optional[str]:
        if self._use_keyboard:
            try:
                text = input("请输入: ").strip()
                if text.lower() in ("quit", "exit", "q"): raise KeyboardInterrupt
                return text if text else None
            except EOFError: raise KeyboardInterrupt

        try:
            audio_buf = record_audio_with_vad(timeout_sec)
            if audio_buf is None:
                return None

            text = self._asr.transcribe(audio_buf)
            logger.info(f"识别结果: {text}")
            return text
        except Exception as e:
            logger.error(f"录音失败: {e}")
            return ""
