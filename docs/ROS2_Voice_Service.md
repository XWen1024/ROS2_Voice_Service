# ROS2_Voice_Service 项目文档

## 1. 项目概述
ROS2_Voice_Service 是一个面向 ROS2 移动机器人（如助老小车、AGV底盘等）的端到端实时语音交互系统。系统实现了“唤醒 -> 语音识别(ASR) -> 大语言模型(LLM)处理与工具调用 -> 语音合成(TTS)播报”的全链路闭环，并深度集成了 ROS2 的导航（Nav2）功能，使机器人能够理解自然语言指令并执行物理位置的移动。

## 2. 系统架构与模块说明

项目基于模块化设计，主调度器 `main.py` 负责统筹各个子模块的运行：

* **配置模块 (`config.py`)**：全局统一配置中心，包含大模型 API Key（硅基流动）、TTS 鉴权（火山引擎）、本地 ASR 模型参数、录音阈值及 ROS2 导航的动作名 (`/navigate_to_pose`) 等。
* **录音与校准模块 (`ASRTest.py`)**：用于独立测试麦克风环境背景噪音，计算 RMS 值以辅助设定 `config.py` 中的 `VOLUME_THRESHOLD`。
* **唤醒模块 (`module1_wakeup`)**：负责监听特定唤醒词或硬件串口信号，触发新一轮语音交互。
* **语音识别模块 (`module2_asr.py`)**：基于 `faster-whisper` 的本地离线 ASR。集成了 VAD（静音检测）逻辑，能够动态判断用户说话是否结束或超时。
* **大语言模型模块 (`module4_llm.py`)**：系统的“大脑”。兼容 OpenAI SDK，接入硅基流动 (Qwen3)。支持 Function Calling（工具调用），并内置了对 `<think>` 标签的流式过滤拦截机制。
* **导航与 ROS2 接口模块 (`module5_navigation`)**：负责与 ROS2 导航栈进行动作通信，处理坐标转换与目标点导航。
* **语音合成模块 (`module6_tts.py` & `tts_protocols.py`)**：基于火山引擎的双向 WebSocket 流式 TTS。接收 LLM 输出的文本流，边生成边使用 `pygame` 播放音频，并支持高频短句的内存级 PCM 缓存优化。

## 3. ROS2 对接机制深度解析

该系统与 ROS2 的对接不是简单的阻塞式单线程调用，而是通过**多线程 Executor** 和**异步回调**机制，保证了语音交互与底盘运动的并行。

### 3.1 节点初始化与自旋 (Spin)
在 `main.py` 中，主程序首先调用 `rclpy.init()` 初始化 ROS2 环境，然后创建一个多线程执行器 (`MultiThreadedExecutor`)。
```python
self._executor = MultiThreadedExecutor()
self._executor.add_node(self.nav) # 将导航节点加入执行器
self._spin_thread = threading.Thread(target=self._executor.spin, daemon=True)
self._spin_thread.start()
```
**对接原理**：通过在后台线程中运行 `executor.spin()`，ROS2 节点 (`NavigationModule`) 可以持续接收 /tf、odom 等话题数据，并处理 Action Client 的反馈，而不会阻塞主线程的语音监听和 LLM 处理逻辑。

### 3.2 大模型到 ROS2 动作的映射 (Function Calling)
LLM 模块定义了严格的 JSON Schema 工具（如 `Maps_to_location`）。当用户发出指令（如“带我去客厅”），大模型会生成包含参数（目标点名称、即时回复语、到达回复语）的工具调用请求。
1.  LLM 解析意图，触发 `Maps_to_location` 工具。
2.  调用 `module5_navigation` 封装好的工具句柄，向 ROS2 Nav2 的 `/navigate_to_pose` Action Server 发送目标点（从 `waypoints.json` 中读取对应坐标）。
3.  大模型流式打断，TTS 模块立即播报即时回复（例如：“好的，马上出发”）。

### 3.3 异步回调与事件闭环
系统设计了导航到达的异步回调机制。在下发导航指令时，`main.py` 将 LLM 生成的 `arrival_reply` 存入待办字典 `_pending_arrivals`，并加锁保护。
```python
def _on_nav_done(self, success: bool, target: str, message: str):
    # 接收来自 ROS2 导航完成的 Action Result
    with self._arrival_lock:
        arrival = self._pending_arrivals.pop(target, None)
    
    if success and arrival:
        self.tts.speak(arrival) # 物理到达后，触发 TTS 播报
```
**对接原理**：当 ROS2 底盘实际到达目标点或发生错误导致导航终止时，Action Client 触发 `on_navigation_done` 回调。该回调回到主程序的逻辑中，调起 TTS 模块播报到达提示语（例如：“客厅到了，还需要什么帮助吗？”），实现了从物理空间状态到数字语音反馈的完整闭环。