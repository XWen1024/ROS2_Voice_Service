"""
asr_calibrate.py - 麦克风背景噪音校准工具

Usage:
    python tools/asr_calibrate.py

采集 5 秒背景噪音并输出建议的 VOLUME_THRESHOLD 值，
将结果填入 config.py 的 VOLUME_THRESHOLD 即可。
"""

import os
import sys

# 确保能找到根目录的 config.py
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from config import AUDIO_RATE, AUDIO_CHANNELS, CHUNK_SIZE

try:
    import pyaudio
except ImportError:
    print("ERROR: pyaudio 未安装，请运行: pip install pyaudio")
    raise SystemExit(1)

DURATION = 5  # seconds


def main():
    pa = pyaudio.PyAudio()
    stream = pa.open(
        format=pyaudio.paInt16,
        channels=AUDIO_CHANNELS,
        rate=AUDIO_RATE,
        input=True,
        frames_per_buffer=CHUNK_SIZE,
    )

    chunks_per_sec = AUDIO_RATE / CHUNK_SIZE
    total_chunks = int(DURATION * chunks_per_sec)
    rms_values = []

    print(f"开始采集背景噪音 ({DURATION}s)，请保持安静...")
    print(f"   采样率={AUDIO_RATE}, chunk={CHUNK_SIZE}, 通道={AUDIO_CHANNELS}")
    print("-" * 50)

    try:
        for i in range(total_chunks):
            data = stream.read(CHUNK_SIZE, exception_on_overflow=False)
            samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
            rms = np.sqrt(np.mean(np.square(samples)))
            rms_values.append(rms)

            if i % max(1, int(chunks_per_sec * 0.25)) == 0:
                bar = "█" * int(rms / 20)
                print(f"  RMS: {rms:7.1f}  {bar}")
    finally:
        stream.stop_stream()
        stream.close()
        pa.terminate()

    arr = np.array(rms_values)
    print("-" * 50)
    print(f"统计结果 ({len(rms_values)} 个采样):")
    print(f"   最小 RMS: {arr.min():.1f}")
    print(f"   最大 RMS: {arr.max():.1f}")
    print(f"   平均 RMS: {arr.mean():.1f}")
    print(f"   标准差:   {arr.std():.1f}")
    print()
    suggested = arr.mean() + 2 * arr.std()
    print(f"建议 VOLUME_THRESHOLD = {suggested:.0f}")
    print(f"   (当前值: {__import__('config').VOLUME_THRESHOLD})")
    print(f"   将此值填入 config.py 的 VOLUME_THRESHOLD 即可")


if __name__ == "__main__":
    main()
