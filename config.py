"""
config.py - 全局统一配置
所有需要填写的参数都在这里
"""
import platform

# ============================================================
# 平台检测
# ============================================================
IS_WINDOWS = platform.system() == "Windows"

# ============================================================
# 硅基流动 LLM
# ============================================================
SILICONFLOW_API_KEY = "your_key_here"       # ← 必填
SILICONFLOW_BASE_URL = "https://api.siliconflow.cn/v1"
SILICONFLOW_MODEL = "Qwen/Qwen3-8B"

# ============================================================
# 火山引擎 TTS
# ============================================================
VOLCANO_APP_ID = "your_key_here"                            # ← 必填
VOLCANO_ACCESS_TOKEN = "your_key_here"                # ← 必填
VOLCANO_RESOURCE_ID = "seed-tts-2.0"
VOLCANO_SPEAKER = "zh_male_m191_uranus_bigtts"
VOLCANO_TTS_URL = "https://openspeech.bytedance.com/api/v3/tts/unidirectional"
TTS_AUDIO_FORMAT = "mp3"
TTS_SAMPLE_RATE = 24000

# ============================================================
# 天气 API (和风天气，可选)
# ============================================================
QWEATHER_API_KEY = "your_key_here"                    # ← 可选

# ============================================================
# 串口唤醒模块
# ============================================================
SERIAL_PORT = "COM9" if IS_WINDOWS else "/dev/ttyUSB0"
BAUD_RATE = 115200

# ============================================================
# 本地 ASR
# ============================================================
ASR_MODEL_PATH = "small"  # Model name for auto-download, or absolute path to local model
ASR_DEVICE = "auto"
ASR_COMPUTE_TYPE = "float16"
ASR_FALLBACK_COMPUTE_TYPE = "int8"

# ============================================================
# 录音参数
# ============================================================
AUDIO_RATE = 16000
AUDIO_CHANNELS = 1
CHUNK_SIZE = 1024
SILENCE_LIMIT = 1.5
VOLUME_THRESHOLD = 666

# ============================================================
# 导航
# ============================================================
WAYPOINTS_FILE = "waypoints.json"
LOCATION_MATCH_THRESHOLD = 1.0   # 米
NAV_ACTION_NAME = "/navigate_to_pose"

# ============================================================
# TTS 缓存
# ============================================================
TTS_CACHE_DIR = "tts_cache"
TTS_MAX_CACHE_FILES = 200

# ============================================================
# 系统 Prompt
# ============================================================
SYSTEM_PROMPT = """你是一个名叫"小灵"的智能机器人助手，运行在一台搭载ROS2的移动机器人上。
当前时间：{current_time}

你的能力：
1. 日常闲聊
2. 查询天气（需要城市名）
3. 查询当前位置
4. 保存当前位置为途径点
5. 导航前往已保存的地点
6. 列出所有已保存地点
7. 去指定地点帮用户拿指定物品

规则：
- 回复简洁自然，适合语音播报，禁止markdown格式
- 导航时提供友好的即时回复和到达后回复
- 遇到取物需求时，优先调用取物工具
- 数字尽量用中文，保持口语化"""
