"""
tts.py - 火山引擎双向流式 WebSocket TTS + pygame 播放
"""

import asyncio
import io
import wave
import json
import logging
import threading
import time
import uuid
from queue import Queue, Empty
from typing import Optional

from config import (
    VOLCANO_APP_ID, VOLCANO_ACCESS_TOKEN, VOLCANO_RESOURCE_ID,
    VOLCANO_SPEAKER, TTS_SAMPLE_RATE,
)

from .tts_protocols import (
    EventType, MsgType, Message,
    start_connection, finish_connection,
    start_session, finish_session, task_request,
    receive_message, wait_for_event
)

try:
    import pygame
    _HAS_PYGAME = True
except ImportError:
    pygame = None
    _HAS_PYGAME = False

try:
    import websockets
    _HAS_WS = True
except ImportError:
    websockets = None
    _HAS_WS = False

logger = logging.getLogger("TTS")

_WS_ENDPOINT = "wss://openspeech.bytedance.com/api/v3/tts/bidirection"


def pcm_to_wav(pcm_data: bytes, sample_rate: int) -> bytes:
    """为裸 PCM 加上 WAV 头，强迫声卡按指定采样率播放"""
    with io.BytesIO() as wav_io:
        with wave.open(wav_io, 'wb') as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(pcm_data)
        return wav_io.getvalue()


class TTSModule:
    """双向 WebSocket TTS 流式合成与 Pygame 播放"""

    def __init__(self):
        self._mock_mode = (
            VOLCANO_APP_ID.startswith("your") or
            VOLCANO_ACCESS_TOKEN.startswith("your")
        )

        self._mixer_ready = False
        if _HAS_PYGAME and not self._mock_mode:
            self._init_mixer()

        self._audio_queue = Queue()
        self._cmd_queue = Queue()

        self._phrase_cache = {}  # 内存短句缓存: {"文本": PCM bytes}

        self._stop_flag = threading.Event()
        self._is_playing = False
        self._play_lock = threading.Lock()

        self._loop = None
        self._loop_thread = None
        self._play_thread = None

        if not self._mock_mode and _HAS_WS:
            self._loop = asyncio.new_event_loop()
            self._loop_thread = threading.Thread(target=self._start_loop, daemon=True)
            self._loop_thread.start()

            self._play_thread = threading.Thread(target=self._play_worker, daemon=True)
            self._play_thread.start()

        logger.info("TTS 模块就绪 (流式极速播放 + 智能缓存)")

    def _init_mixer(self):
        try:
            pygame.mixer.quit()
        except Exception:
            pass
        try:
            pygame.mixer.init(frequency=TTS_SAMPLE_RATE, size=-16, channels=1, buffer=2048)
            self._mixer_ready = True
        except Exception as e:
            logger.error(f"Pygame mixer 初始化失败: {e}")

    def _start_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._ws_manager())

    async def _ws_manager(self):
        headers = {
            "X-Api-App-Key": VOLCANO_APP_ID,
            "X-Api-Access-Key": VOLCANO_ACCESS_TOKEN,
            "X-Api-Resource-Id": VOLCANO_RESOURCE_ID,
            "X-Api-Connect-Id": str(uuid.uuid4()),
        }

        while True:
            try:
                async with websockets.connect(
                    _WS_ENDPOINT, additional_headers=headers, max_size=10*1024*1024
                ) as ws:
                    await start_connection(ws)
                    await wait_for_event(ws, MsgType.FullServerResponse, EventType.ConnectionStarted)
                    logger.info("TTS WebSocket 长连接已建连")

                    while True:
                        cmd = await self._loop.run_in_executor(None, self._cmd_queue.get)
                        if cmd is None:
                            return
                        if cmd["type"] == "start":
                            await self._handle_session(ws)
                        elif cmd["type"] == "full_text":
                            await self._handle_full_text(ws, cmd["text"])

            except websockets.exceptions.ConnectionClosed:
                logger.warning("TTS WebSocket 断开，重连中...")
                await asyncio.sleep(1)
            except Exception as e:
                logger.error(f"TTS WebSocket 异常: {e}，重连中...")
                await asyncio.sleep(2)

    async def _handle_full_text(self, ws, text):
        """单句极速请求并写入缓存"""
        session_id = str(uuid.uuid4())
        req = {
            "user": {"uid": str(uuid.uuid4())},
            "namespace": "BidirectionalTTS",
            "req_params": {
                "speaker": VOLCANO_SPEAKER,
                "audio_params": {"format": "pcm", "sample_rate": TTS_SAMPLE_RATE},
                "additions": json.dumps({"disable_markdown_filter": True})
            }
        }
        await start_session(ws, json.dumps(req).encode('utf-8'), session_id)
        await wait_for_event(ws, MsgType.FullServerResponse, EventType.SessionStarted)

        req_text = {
            "user": {"uid": str(uuid.uuid4())},
            "namespace": "BidirectionalTTS",
            "req_params": {"text": text}
        }
        await task_request(ws, json.dumps(req_text).encode('utf-8'), session_id)
        await finish_session(ws, session_id)

        pcm_buffer = bytearray()
        while True:
            try:
                msg = await receive_message(ws)
                if msg.type == MsgType.FullServerResponse and msg.event in (
                    EventType.SessionFinished, EventType.SessionCanceled, EventType.SessionFailed
                ):
                    break
                elif msg.type == MsgType.AudioOnlyServer:
                    pcm_buffer.extend(msg.payload)
            except Exception:
                break

        if pcm_buffer:
            self._phrase_cache[text] = bytes(pcm_buffer)
            self._audio_queue.put(("audio", bytes(pcm_buffer)))
        self._audio_queue.put(("end", None))

    async def _handle_session(self, ws):
        session_id = str(uuid.uuid4())
        req = {
            "user": {"uid": str(uuid.uuid4())},
            "namespace": "BidirectionalTTS",
            "req_params": {
                "speaker": VOLCANO_SPEAKER,
                "audio_params": {"format": "pcm", "sample_rate": TTS_SAMPLE_RATE},
                "additions": json.dumps({"disable_markdown_filter": True})
            }
        }
        await start_session(ws, json.dumps(req).encode('utf-8'), session_id)
        await wait_for_event(ws, MsgType.FullServerResponse, EventType.SessionStarted)

        async def recv_task():
            pcm_buffer = bytearray()
            CHUNK_SIZE = int(TTS_SAMPLE_RATE * 2 * 0.3)  # 0.3s per chunk
            while True:
                try:
                    msg = await receive_message(ws)
                    if msg.type == MsgType.FullServerResponse and msg.event in (
                        EventType.SessionFinished, EventType.SessionCanceled, EventType.SessionFailed
                    ):
                        if pcm_buffer:
                            self._audio_queue.put(("audio", bytes(pcm_buffer)))
                        self._audio_queue.put(("end", None))
                        break
                    elif msg.type == MsgType.AudioOnlyServer:
                        pcm_buffer.extend(msg.payload)
                        if len(pcm_buffer) >= CHUNK_SIZE:
                            self._audio_queue.put(("audio", bytes(pcm_buffer)))
                            pcm_buffer = bytearray()
                except Exception:
                    self._audio_queue.put(("end", None))
                    break

        r_task = asyncio.create_task(recv_task())

        while True:
            cmd = await self._loop.run_in_executor(None, self._cmd_queue.get)
            if cmd is None: break
            if cmd["type"] == "text":
                if not self._stop_flag.is_set():
                    req_text = {
                        "user": {"uid": str(uuid.uuid4())},
                        "namespace": "BidirectionalTTS",
                        "req_params": {"text": cmd["text"]}
                    }
                    await task_request(ws, json.dumps(req_text).encode('utf-8'), session_id)
                    await asyncio.sleep(0.005)
            elif cmd["type"] == "end":
                if not self._stop_flag.is_set(): await finish_session(ws, session_id)
                break
            elif cmd["type"] == "stop":
                self._stop_flag.set()
                break

        await r_task

    def _play_worker(self):
        """流式音频播放线程"""
        channel = pygame.mixer.Channel(0) if self._mixer_ready else None
        while True:
            item = self._audio_queue.get()
            if item is None: break

            msg_type, data = item

            if self._stop_flag.is_set():
                if channel and channel.get_busy(): channel.stop()
                if msg_type == "end": self._is_playing = False
                continue

            if msg_type == "end":
                self._is_playing = False
                continue

            if msg_type == "audio" and self._mixer_ready and channel:
                self._is_playing = True

                if len(data) % 2 != 0: data = data[:-1]
                if not data: continue

                try:
                    wav_bytes = pcm_to_wav(data, TTS_SAMPLE_RATE)
                    sound = pygame.mixer.Sound(file=io.BytesIO(wav_bytes))

                    while channel.get_queue() is not None:
                        if self._stop_flag.is_set(): break
                        time.sleep(0.01)

                    if self._stop_flag.is_set():
                        channel.stop()
                        continue

                    if not channel.get_busy(): channel.play(sound)
                    else: channel.queue(sound)
                except Exception as e:
                    logger.error(f"Pygame 播放异常: {e}")

    # ==========================================================
    # 外部调用接口
    # ==========================================================
    def speak_stream_start(self):
        if self._mock_mode or not _HAS_WS: return
        self._stop_flag.clear()
        self._is_playing = True
        self._cmd_queue.put({"type": "start"})

    def speak_stream_feed(self, text: str):
        if self._mock_mode or not _HAS_WS or self._stop_flag.is_set() or not text:
            if self._mock_mode and text: print(text, end="", flush=True)
            return
        self._cmd_queue.put({"type": "text", "text": text})

    def speak_stream_end(self):
        if self._mock_mode or not _HAS_WS:
            if self._mock_mode: print()
            return
        self._cmd_queue.put({"type": "end"})

    def speak(self, text: str, blocking: bool = False):
        if not text: return
        if self._mock_mode or not _HAS_WS:
            logger.info(f"[TTS 模拟播报]: {text}")
            return

        with self._play_lock:
            self.stop()
            self._stop_flag.clear()

            if text in self._phrase_cache:
                self._is_playing = True
                self._audio_queue.put(("audio", self._phrase_cache[text]))
                self._audio_queue.put(("end", None))
            else:
                self._is_playing = True
                if len(text) <= 25:
                    self._cmd_queue.put({"type": "full_text", "text": text})
                else:
                    self._cmd_queue.put({"type": "start"})
                    self._cmd_queue.put({"type": "text", "text": text})
                    self._cmd_queue.put({"type": "end"})

        if blocking: self.wait_playback()

    def wait_playback(self):
        time.sleep(0.1)
        while self._is_playing:
            time.sleep(0.05)
        if self._mixer_ready:
            channel = pygame.mixer.Channel(0)
            while channel and channel.get_busy():
                time.sleep(0.05)

    def stop(self):
        self._stop_flag.set()
        self._cmd_queue.put({"type": "stop"})
        if self._mixer_ready:
            channel = pygame.mixer.Channel(0)
            if channel: channel.stop()

        while not self._audio_queue.empty():
            try: self._audio_queue.get_nowait()
            except Empty: break
        while not self._cmd_queue.empty():
            try: self._cmd_queue.get_nowait()
            except Empty: break

        self._is_playing = False

    def shutdown(self):
        self.stop()
        self._cmd_queue.put(None)
        self._audio_queue.put(None)
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
            if self._loop_thread:
                self._loop_thread.join(timeout=2)
        if self._mixer_ready:
            pygame.mixer.quit()
