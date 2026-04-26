# ROS2 Voice Service

端到端实时语音交互系统，运行在搭载 ROS2 的移动机器人上。

**完整流程**：唤醒 → 语音识别(ASR) → 大语言模型(LLM) + 工具调用 → 语音合成(TTS) 播报

---

## 功能特性

- **本地离线 ASR**：faster-whisper，支持 CPU/CUDA 自动检测，含 VAD 静音检测和超时退出
- **大语言模型**：硅基流动 API（兼容 OpenAI 格式），支持 Qwen3 思考标签过滤
- **Function Calling 工具集**：天气查询、导航、取物、地点管理
- **流式 TTS**：火山引擎双向 WebSocket，LLM 逐字输出立即推送播报，延迟极低
- **内存缓存**：短句（≤25字）自动缓存为 PCM，消除重复播报的网络延迟
- **异步导航回调**：导航执行与语音交互并行，到达后自动播报
- **Windows 开发模式**：ROS2 模拟桩 + 键盘输入，无需真实机器人环境

---

## 项目结构

```
ROS2_Voice_Service/
├── main.py              # 入口：流程编排，RobotAssistant 主调度器
├── config.py            # 全局配置（API Key、模型参数、硬件参数）
├── waypoints.json       # 地点坐标数据库
├── requirements.txt     # Python 依赖
│
├── modules/             # 核心功能模块
│   ├── wakeup.py        # 唤醒模块（串口 / 键盘）
│   ├── asr.py           # 语音识别（faster-whisper + VAD + 录音）
│   ├── llm.py           # LLM（对话历史、Function Calling、流式回调）
│   ├── navigation.py    # 导航与机械臂（ROS2 接口 + 进度模拟）
│   ├── tts.py           # TTS（火山引擎 WebSocket + Pygame 播放）
│   ├── tts_protocols.py # 火山引擎 TTS WebSocket 二进制协议编解码
│   └── ros2_stubs.py    # Windows 测试用 ROS2 模拟桩
│
├── tools/               # 工具脚本
│   └── asr_calibrate.py # 麦克风背景噪音校准工具
│
└── docs/                # 文档
    ├── ROS2_Voice_Service.md
    └── WebSocket双向流式-V3.md
```

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

> Windows 上安装 `pyaudio` 可能需要先安装 [Microsoft C++ Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/)，或使用预编译包：
> ```bash
> pip install pipwin && pipwin install pyaudio
> ```

### 2. 配置 API Key

编辑 `config.py`，填入以下必填项：

| 配置项 | 说明 | 获取方式 |
|--------|------|----------|
| `SILICONFLOW_API_KEY` | 硅基流动 LLM 密钥 | [siliconflow.cn](https://siliconflow.cn) |
| `VOLCANO_APP_ID` | 火山引擎 TTS App ID | [volcengine.com](https://www.volcengine.com) |
| `VOLCANO_ACCESS_TOKEN` | 火山引擎 TTS Token | 同上 |
| `QWEATHER_API_KEY` | 和风天气 API Key（可选） | [dev.qweather.com](https://dev.qweather.com) |

### 3. 校准麦克风（可选）

在安静环境下运行，获取建议的 `VOLUME_THRESHOLD` 值：

```bash
python tools/asr_calibrate.py
```

将输出的建议值填入 `config.py` 的 `VOLUME_THRESHOLD`。

### 4. 启动

```bash
python main.py
```

Windows 下自动进入键盘输入模式，按 Enter 唤醒，输入文字代替语音。

---

## 模块说明

### `main.py` — 主调度器

`RobotAssistant` 类统筹所有模块。核心流程：

```
等待唤醒
  └→ 连续对话循环
       ├→ ASR 录音/识别（10 秒超时自动休眠）
       ├→ LLM 处理（流式回调边说边播）
       └→ 按结果类型处理：
            ├─ text：直接 TTS 播报
            ├─ navigation：启动异步导航，到达后回调播报
            └─ fetch：导航 + 机械臂抓取 + 返回播报
```

支持快捷指令：

| 指令 | 效果 |
|------|------|
| `quit` / `退出` / `再见` | 结束当前对话轮次 |
| `cancel` / `取消导航` | 取消正在进行的导航 |
| `clear` / `清空对话` | 清空 LLM 对话历史 |

### `config.py` — 全局配置

所有可调参数集中管理：

```python
# LLM
SILICONFLOW_MODEL = "Qwen/Qwen3-8B"   # 可替换为其他模型

# ASR
ASR_MODEL_PATH = "small"   # whisper 模型规格：tiny/base/small/medium/large
VOLUME_THRESHOLD = 666     # 静音检测阈值，用 asr_calibrate.py 校准

# TTS
VOLCANO_SPEAKER = "zh_male_m191_uranus_bigtts"   # 音色 ID
TTS_SAMPLE_RATE = 24000

# 串口唤醒（Linux 生产环境）
SERIAL_PORT = "/dev/ttyUSB0"
BAUD_RATE = 115200
```

### `modules/wakeup.py` — 唤醒模块

- **Windows**：等待用户按 Enter
- **Linux/机器人**：监听串口数据（SERIAL_PORT），收到任意数据即唤醒

### `modules/asr.py` — 语音识别

- `LocalASRProcessor`：封装 faster-whisper，自动选择 CPU/CUDA
- `record_audio_with_vad()`：录音 + VAD，10 秒无声自动返回 `None`（触发休眠）
- `ASRModule`：统一接口，无麦克风时自动降级为键盘输入

### `modules/llm.py` — 大语言模型

- 使用 OpenAI SDK 请求硅基流动 API
- `ThinkFilter`：实时过滤 Qwen3 的 `<think>...</think>` 思考内容，防止污染 TTS
- 支持最多 5 轮工具调用迭代
- 保留最近 20 轮对话历史（可通过 `max_history` 调整）
- `text_callback`：LLM 流式输出时逐字回调，实现边生成边播报

**内置工具**：

| 工具 | 触发场景 |
|------|----------|
| `get_weather` | 询问天气 |
| `get_current_location` | 问当前位置 |
| `save_waypoint` | 保存当前位置 |
| `navigate_to_location` | 前往某地点 |
| `fetch_item_from_location` | 去某地点取物 |
| `list_saved_locations` | 查询已保存地点 |

### `modules/navigation.py` — 导航模块

- `NavigationModule`：管理 waypoints，执行异步导航，到达后触发回调
- `ArmModule`：模拟机械臂抓取（分对准/抓取/回收三段进度）
- `create_tool_handlers()`：生成供 LLM 注册的工具函数映射
- Windows 下模拟导航耗时 4 秒，Linux 下为 1 秒

地点坐标存储在 `waypoints.json`，支持运行时动态添加。

### `modules/tts.py` — 语音合成

- 维护一条与火山引擎的 WebSocket 长连接，断线自动重连
- **流式接口**：`speak_stream_start()` → `speak_stream_feed(text)` → `speak_stream_end()`
- **单句接口**：`speak(text, blocking=True/False)`
- 短句（≤25字）合成完成后写入内存缓存，下次播报跳过网络请求
- `pcm_to_wav()`：为裸 PCM 数据加 WAV 头，解决 Pygame 倍速播放问题

### `modules/tts_protocols.py` — 协议层

火山引擎 TTS WebSocket V3 协议的二进制编解码，包含连接建立、会话管理、消息收发的完整实现。

---

## 地点管理

`waypoints.json` 格式：

```json
{
  "客厅": {"x": 1.5, "y": 2.3, "yaw": 0.0},
  "卧室": {"x": 5.2, "y": 3.1, "yaw": 1.571},
  "大门口": {"x": 0.1, "y": 0.2, "yaw": -1.571}
}
```

- `x`, `y`：地图坐标（米），相对于地图原点
- `yaw`：到达时的朝向（弧度），0 = 正东，π/2 ≈ 正北

可通过语音指令"保存当前位置为 xxx"动态添加地点。

---

## ROS2 对接

在真实 ROS2 环境中：

1. 确保 ROS2 环境变量已 source（`source /opt/ros/humble/setup.bash`）
2. `config.py` 中的 `IS_WINDOWS` 自动检测为 `False`，不加载 `ros2_stubs.py`
3. `NavigationModule` 作为 ROS2 节点运行，通过 `/navigate_to_pose` Action 控制导航
4. `main.py` 的 `MultiThreadedExecutor` 在后台自旋，持续处理 ROS2 话题

---

## 依赖列表

```
openai>=1.0.0           # LLM API
requests>=2.28.0        # HTTP（天气查询）
pygame>=2.1.0           # 音频播放
pyaudio>=0.2.13         # 麦克风录音
faster-whisper>=0.10.0  # 本地 ASR
websockets>=12.0        # TTS WebSocket
numpy>=1.21.0           # 音频数值处理
```

---

## 常见问题

**Q: Windows 下 TTS 播放没有声音**  
A: 检查 `VOLCANO_APP_ID` 和 `VOLCANO_ACCESS_TOKEN` 是否填写正确，且火山引擎账号已开通 TTS 服务。

**Q: ASR 识别率低 / 误触发**  
A: 运行 `python asr_calibrate.py` 重新校准 `VOLUME_THRESHOLD`。环境噪音大时需调高该值。

**Q: 导航指令没有效果**  
A: 检查 `waypoints.json` 中是否存在目标地点名称，名称需与用户说的完全一致。

**Q: 更换 LLM 模型**  
A: 修改 `config.py` 中的 `SILICONFLOW_MODEL`，硅基流动支持的模型列表见其官方文档。
