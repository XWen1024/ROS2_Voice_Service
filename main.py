"""
main.py - 主调度器

流程: 唤醒 → 录音/ASR → LLM(工具调用) → TTS播报
      导航到达回调 → TTS播报 arrival_reply
"""

import logging
import threading
import sys

from config import IS_WINDOWS, QWEATHER_API_KEY

# Windows 测试：在所有 ROS 相关 import 之前安装模拟桩
if IS_WINDOWS:
    import modules.ros2_stubs  # noqa: F401 (自动注册模拟模块)

import rclpy
from rclpy.executors import MultiThreadedExecutor

from modules.wakeup import WakeupModule
from modules.asr import ASRModule
from modules.llm import LLMModule
from modules.navigation import NavigationModule, ArmModule, create_tool_handlers
from modules.tts import TTSModule

logger = logging.getLogger("Main")


class RobotAssistant:
    """机器人语音助手主调度器"""

    def __init__(self):
        self._pending_arrivals: dict = {}
        self._arrival_lock = threading.Lock()

        # --- ROS2 初始化 ---
        rclpy.init()

        # --- 各模块初始化 ---
        self.wakeup = WakeupModule()
        self.asr = ASRModule()
        self.tts = TTSModule()
        self.nav = NavigationModule(on_navigation_done=self._on_nav_done)
        self.arm = ArmModule()
        self.llm = LLMModule()

        # --- 注册工具 ---
        for name, handler in create_tool_handlers(self.nav).items():
            self.llm.register_tool(name, handler)
        self.llm.register_tool("get_weather", self._tool_weather)

        # --- ROS2 Executor ---
        self._executor = MultiThreadedExecutor()
        self._executor.add_node(self.nav)
        self._spin_thread = threading.Thread(
            target=self._executor.spin, daemon=True)
        self._spin_thread.start()

        logger.info("机器人助手就绪！")

    # ==============================================================
    # 主循环
    # ==============================================================
    def run(self):
        print("=" * 60)
        print("小灵机器人助手")
        print("=" * 60)
        if IS_WINDOWS:
            print("Windows 测试模式 (ROS2 模拟 + 键盘输入)")
        print("按 Enter 或通过串口唤醒 → 语音输入 → 获得回复")
        print("输入 'quit' 退出, 'cancel' 取消导航, 'clear' 清空对话")
        print("=" * 60)

        try:
            while True:
                # Step 1: 等待唤醒
                try:
                    wakeword = self.wakeup.wait_for_wakeword()
                except KeyboardInterrupt:
                    break

                # 播报唤醒确认
                self.tts.speak("我在，请说", blocking=True)

                # Step 2: 连续对话核心循环
                while True:
                    try:
                        # 10 秒听不到声音就超时断开
                        user_text = self.asr.listen_and_transcribe(timeout_sec=10.0)
                    except KeyboardInterrupt:
                        return 

                    if user_text is None:
                        self.tts.speak("我先休息了，有事随时叫我。", blocking=True)
                        break

                    if not user_text:
                        continue

                    # 快捷指令
                    cmd = user_text.strip().lower()
                    if cmd in ("quit", "exit", "q", "退出", "退下", "休息", "闭嘴", "再见", "没事了"):
                        self.tts.speak("好的，我先休息了。", blocking=True)
                        break
                    if cmd in ("cancel", "取消导航"):
                        r = self.nav.cancel_navigation()
                        self.tts.speak(r["message"], blocking=True)
                        continue
                    if cmd in ("clear", "清空对话"):
                        self.llm.clear_history()
                        self.tts.speak("对话已清空", blocking=True)
                        continue

                    logger.info(f"用户: {user_text}")

                    # Step 3: LLM 处理
                    is_stream_started = False

                    # 回调桥接：大模型吐出任何一个字，都立马丢给 TTS 播放
                    def text_callback(chunk):
                        nonlocal is_stream_started
                        if chunk is None:
                            if is_stream_started:
                                self.tts.speak_stream_end()
                                is_stream_started = False
                        else:
                            if not is_stream_started:
                                self.tts.speak_stream_start()
                                is_stream_started = True
                            self.tts.speak_stream_feed(chunk)
                            print(chunk, end="", flush=True)

                    print("小灵: ", end="", flush=True)
                    
                    # 运行大模型！
                    result = self.llm.chat(user_text, text_callback=text_callback)
                    print()

                    reply = result["reply"]
                    is_streamed = result.get("is_streamed", False)
                    logger.info(f"回复结束，类型: ({result['type']})")

                    # Step 4: 根据类型兜底处理与导航拦截
                    if result["type"] == "navigation":
                        target = result.get("target_name", "")
                        arrival = result.get("arrival_reply", "")
                        if target and arrival:
                            with self._arrival_lock:
                                self._pending_arrivals[target] = {
                                    "mode": "navigation",
                                    "arrival_reply": arrival,
                                }
                                
                        if reply and not is_streamed:
                            self.tts.speak(reply, blocking=True)
                    elif result["type"] == "fetch":
                        target = result.get("target_name", "")
                        arrival = result.get("arrival_reply", "")
                        return_reply = result.get("return_reply", "")
                        item_name = result.get("item_name", "")
                        if target and arrival:
                            with self._arrival_lock:
                                self._pending_arrivals[target] = {
                                    "mode": "fetch",
                                    "arrival_reply": arrival,
                                    "return_reply": return_reply,
                                    "item_name": item_name,
                                }

                        if reply and not is_streamed:
                            self.tts.speak(reply, blocking=True)
                    else:
                        if reply and not is_streamed:
                            self.tts.speak(reply, blocking=True)
                        
                    self.tts.wait_playback()

        except KeyboardInterrupt:
            print("\n中断信号")
        finally:
            self.shutdown()

    # ==============================================================
    # 导航到达回调
    # ==============================================================
    def _on_nav_done(self, success: bool, target: str, message: str):
        logger.info(f"导航回调: {success=}, {target=}, {message=}")

        with self._arrival_lock:
            payload = self._pending_arrivals.pop(target, None)
            logger.info(f"arrival_reply='{payload}', pending keys={list(self._pending_arrivals.keys())}")

        if success and payload:
            import time
            time.sleep(0.5)
            if payload.get("mode") == "fetch":
                arrival = payload.get("arrival_reply", "")
                return_reply = payload.get("return_reply", "")
                item_name = payload.get("item_name", "")
                if arrival:
                    self.tts.speak(arrival)
                self.arm.pick_item(item_name)
                if return_reply:
                    self.tts.speak(return_reply)
            else:
                arrival = payload.get("arrival_reply", "")
                if arrival:
                    self.tts.speak(arrival)
        elif not success:
            import time
            time.sleep(0.5)
            self.tts.speak(f"抱歉，前往{target}失败了。{message}")

    # ==============================================================
    # 天气工具 (全面容错增强版)
    # ==============================================================
    @staticmethod
    def _tool_weather(args: dict) -> dict:
        """和风天气 API 查询（加入严格的 JSON 容错与防崩保护机制）"""
        city = args.get("city_name", "北京")
        
        # 过滤掉城市名字前后可能导致 URL 失效的特殊字符（如换行符）
        if isinstance(city, str):
            city = city.strip()
            
        logger.info(f"开始查询天气，目标城市: [{city}]")

        if not QWEATHER_API_KEY or QWEATHER_API_KEY.startswith("your"):
            logger.warning("天气 API Key 未配置，返回模拟数据")
            return {
                "city": city, "weather": "晴", "temperature": "25度",
                "humidity": "45%", "note": "未配置真实的天气API"
            }

        try:
            import requests as req
            headers = {
                # 移除了手动设置的 Accept-Encoding: gzip，完全交由 requests 库自动安全处理
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ROS2_Voice_Assistant"
            }
            
            # === 第一步：获取城市 Location ID ===
            geo_url = "https://ng2k5p4xur.re.qweatherapi.com/geo/v2/city/lookup"
            logger.info(f"1. 请求城市 Location ID: {geo_url} (city={city})")
            
            geo_resp = req.get(
                geo_url,
                params={"location": city, "key": QWEATHER_API_KEY},
                headers=headers, timeout=5)
            
            logger.info(f"城市查询返回 HTTP 状态码: {geo_resp.status_code}")
            
            # 核心防崩拦截：判断能不能成功解析出 JSON。如果解析失败直接拦截，绝不闪退！
            try:
                geo = geo_resp.json()
            except Exception as e:
                err_msg = f"解析城市数据失败，接口返回了非 JSON 内容。HTTP状态码: {geo_resp.status_code}, 内容: {geo_resp.text}"
                logger.error(err_msg)
                
                if geo_resp.status_code == 401:
                    return {"error": "API Key 不正确或未生效，请核对和风天气密钥！"}
                elif geo_resp.status_code == 404:
                    return {"error": "免费订阅不支持该域名，请检查你的订阅版本！"}
                return {"error": err_msg}

            logger.info(f"城市查询完整数据: {geo}")
                
            code = str(geo.get("code", geo_resp.status_code))
            if code != "200" or not geo.get("location"):
                err_msg = f"抱歉，未找到城市【{city}】。API响应码: {code}"
                logger.error(err_msg)
                return {"error": err_msg}

            loc_id = geo["location"][0]["id"]
            city_name = geo["location"][0]["name"]
            logger.info(f"解析到城市 ID: {loc_id}, 标准名称: {city_name}")
            
            # === 第二步：获取实况天气 ===
            weather_url = "https://ng2k5p4xur.re.qweatherapi.com/v7/weather/now"
            logger.info(f"2. 请求实时天气: {weather_url} (loc_id={loc_id})")
            
            w_resp = req.get(
                weather_url,
                params={"location": loc_id, "key": QWEATHER_API_KEY},
                headers=headers, timeout=5)
            
            logger.info(f"天气查询返回 HTTP 状态码: {w_resp.status_code}")
            
            try:
                w = w_resp.json()
            except Exception as e:
                err_msg = f"解析天气数据失败，接口返回了非 JSON 内容。HTTP状态码: {w_resp.status_code}, 内容: {w_resp.text}"
                logger.error(err_msg)
                return {"error": err_msg}

            logger.info(f"天气查询完整数据: {w}")
                
            w_code = str(w.get("code", w_resp.status_code))
            if w_code != "200":
                err_msg = f"天气实况查询失败，返回码：{w_code}"
                logger.error(err_msg)
                return {"error": err_msg}

            n = w.get("now", {})
            result = {
                "city": city_name,
                "weather": n.get("text", "未知"),
                "temperature": f"{n.get('temp')}度",
                "feels_like": f"{n.get('feelsLike')}度",
                "humidity": f"{n.get('humidity')}%",
                "wind": f"{n.get('windDir')}{n.get('windScale')}级"
            }
            logger.info(f"天气工具执行成功: {result}")
            return result
            
        except Exception as e:
            logger.error(f"天气查询发生网络级异常：{str(e)}", exc_info=True)
            return {"error": f"系统查询发生网络异常：{str(e)}"}

    # ==============================================================
    # 清理
    # ==============================================================
    def shutdown(self):
        logger.info("正在关闭...")
        self.wakeup.shutdown()
        self.tts.shutdown()
        try:
            self._executor.shutdown()
            self.nav.destroy_node()
            rclpy.shutdown()
        except Exception:
            pass
        print("再见！")


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")

    assistant = RobotAssistant()
    assistant.run()


if __name__ == "__main__":
    main()
