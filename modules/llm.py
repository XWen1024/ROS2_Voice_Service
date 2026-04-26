"""
llm.py - 硅基流动 LLM 与工具调用模块 (核心大脑)

核心逻辑：
- 使用 OpenAI SDK 格式请求硅基流动 API
- 定义 Function Calling 工具集
- 管理对话历史
- 异步回复机制（导航场景）
"""

import json
import time
import logging
import re
from datetime import datetime
from typing import Optional, Callable
from openai import OpenAI

from config import (
    SILICONFLOW_API_KEY,
    SILICONFLOW_BASE_URL,
    SILICONFLOW_MODEL,
    SYSTEM_PROMPT,
)

logger = logging.getLogger("LLM")

class ThinkFilter:
    """实时流式处理 Qwen3 <think> 标签的清洗过滤器"""
    def __init__(self):
        self.in_think = False
        self.buffer = ""

    def process(self, chunk: str) -> str:
        self.buffer += chunk
        output = ""
        while True:
            if not self.in_think:
                idx = self.buffer.find("<think>")
                if idx != -1:
                    output += self.buffer[:idx]
                    self.in_think = True
                    self.buffer = self.buffer[idx + 7:]
                else:
                    partial_idx = self.buffer.rfind("<")
                    if partial_idx != -1 and "<think>".startswith(self.buffer[partial_idx:]):
                        output += self.buffer[:partial_idx]
                        self.buffer = self.buffer[partial_idx:]
                        break
                    else:
                        output += self.buffer
                        self.buffer = ""
                        break
            else:
                idx = self.buffer.find("</think>")
                if idx != -1:
                    self.in_think = False
                    self.buffer = self.buffer[idx + 8:]
                else:
                    partial_idx = self.buffer.rfind("</")
                    if partial_idx != -1 and "</think>".startswith(self.buffer[partial_idx:]):
                        self.buffer = self.buffer[partial_idx:]
                        break
                    else:
                        self.buffer = ""
                        break
        return output

    def flush(self) -> str:
        if not self.in_think:
            res = self.buffer
            self.buffer = ""
            return res
        return ""

# ============================================================
# 工具定义 (Function Calling JSON Schema)
# ============================================================

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询指定城市的当前天气信息。当用户询问天气时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city_name": {
                        "type": "string",
                        "description": "要查询天气的城市名称，如'北京'、'上海'、'深圳'"
                    }
                },
                "required": ["city_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_current_location",
            "description": "查询机器人当前所在的位置名称和坐标。当用户问'我在哪'、'当前位置'时调用。",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "save_waypoint",
            "description": "将机器人当前位置保存为一个命名的途径点。当用户说'记住这里'、'保存当前位置为xxx'时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "location_name": {
                        "type": "string",
                        "description": "要保存的地点名称，如'客厅'、'卧室'、'大门口'"
                    }
                },
                "required": ["location_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "navigate_to_location",
            "description": "让机器人导航前往指定的已保存地点。当用户说'去客厅'、'带我去大门口'、'前往xxx'时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_name": {
                        "type": "string",
                        "description": "目标地点的名称，必须是已保存的途径点名称"
                    },
                    "immediate_reply": {
                        "type": "string",
                        "description": "发送导航指令后立刻播报给用户的语音内容，例如'好的，马上出发去客厅'、'收到，正在前往大门口'"
                    },
                    "arrival_reply": {
                        "type": "string",
                        "description": "机器人物理到达目的地后播报给用户的语音内容，例如'客厅到了，请问还需要什么帮助吗'、'我们已经到达大门口了'"
                    }
                },
                "required": ["target_name", "immediate_reply", "arrival_reply"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_item_from_location",
            "description": "去指定地点帮用户拿指定物品。当用户说'去xxx帮我拿xxx'、'到xxx取回xxx'时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_name": {
                        "type": "string",
                        "description": "目标地点的名称，必须是已保存的途径点名称"
                    },
                    "item_name": {
                        "type": "string",
                        "description": "需要取回的物品名称"
                    },
                    "immediate_reply": {
                        "type": "string",
                        "description": "发送导航指令后立刻播报给用户的语音内容，例如'好的，去客厅帮你拿水杯'"
                    },
                    "arrival_reply": {
                        "type": "string",
                        "description": "到达目标地点后播报的内容，例如'到了，机械臂正在抓取中'"
                    },
                    "return_reply": {
                        "type": "string",
                        "description": "机械臂抓取完成后播报的内容，例如'我回来了'"
                    }
                },
                "required": ["target_name", "item_name", "immediate_reply", "arrival_reply", "return_reply"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_saved_locations",
            "description": "列出所有已保存的地点名称。当用户问'有哪些保存的地点'、'你知道哪些地方'时调用。",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
]


class LLMModule:
    """硅基流动 LLM 核心模块"""

    def __init__(self, max_history: int = 20):
        self.client = OpenAI(
            api_key=SILICONFLOW_API_KEY,
            base_url=SILICONFLOW_BASE_URL,
        )
        self.model = SILICONFLOW_MODEL
        self.max_history = max_history
        self.conversation_history: list[dict] = []

        self._tool_handlers: dict[str, Callable] = {}

        logger.info(f"LLM 模块初始化完成, 模型: {self.model}")

    # ----------------------------------------------------------
    # 工具注册
    # ----------------------------------------------------------
    def register_tool(self, tool_name: str, handler: Callable):
        """注册工具执行函数"""
        self._tool_handlers[tool_name] = handler
        logger.info(f"已注册工具: {tool_name}")

    # ----------------------------------------------------------
    # 对话管理
    # ----------------------------------------------------------
    def _build_system_message(self) -> dict:
        current_time = datetime.now().strftime("%Y年%m月%d日 %H:%M:%S %A")
        return {
            "role": "system",
            "content": SYSTEM_PROMPT.format(current_time=current_time)
        }

    def _trim_history(self):
        if len(self.conversation_history) > self.max_history * 2:
            self.conversation_history = self.conversation_history[-(self.max_history * 2):]

    def clear_history(self):
        self.conversation_history.clear()
        logger.info("对话历史已清空")

    # ----------------------------------------------------------
    # 核心对话方法
    # ----------------------------------------------------------
    def chat(self, user_input: str, text_callback: Optional[Callable[[Optional[str]], None]] = None) -> dict:
        self.conversation_history.append({"role": "user", "content": user_input})
        self._trim_history()

        messages = [self._build_system_message()] + self.conversation_history

        result = {
            "type": "text",
            "reply": "",
            "pre_reply": None,
            "arrival_reply": None,
            "target_name": None,
            "tool_calls_made": [],
            "is_streamed": False,
        }

        try:
            max_iterations = 5
            for iteration in range(max_iterations):
                logger.info(f"LLM 请求 (第 {iteration + 1} 轮)...")

                stream = self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    tools=TOOLS,
                    tool_choice="auto",
                    temperature=0.7,
                    max_tokens=1024,
                    stream=True,
                )

                content_parts = []
                tool_calls_map: dict[int, dict] = {}
                think_filter = ThinkFilter()
                has_tool_calls = False

                for chunk in stream:
                    delta = chunk.choices[0].delta if chunk.choices else None
                    if delta is None:
                        continue

                    if delta.tool_calls:
                        if not has_tool_calls:
                            has_tool_calls = True
                            if text_callback:
                                filtered = think_filter.flush()
                                if filtered:
                                    text_callback(filtered)
                                text_callback(None)

                        for tc_delta in delta.tool_calls:
                            idx = tc_delta.index
                            if idx not in tool_calls_map:
                                tool_calls_map[idx] = {"id": tc_delta.id or "", "name": "", "arguments": ""}
                            entry = tool_calls_map[idx]
                            if tc_delta.id: entry["id"] = tc_delta.id
                            if tc_delta.function:
                                if tc_delta.function.name: entry["name"] = tc_delta.function.name
                                if tc_delta.function.arguments: entry["arguments"] += tc_delta.function.arguments

                    if delta.content:
                        content_parts.append(delta.content)
                        if text_callback and not has_tool_calls:
                            filtered = think_filter.process(delta.content)
                            if filtered:
                                text_callback(filtered)

                if text_callback and not has_tool_calls:
                    filtered = think_filter.flush()
                    if filtered:
                        text_callback(filtered)
                    text_callback(None)

                full_content = "".join(content_parts)
                assembled_tool_calls = [
                    tool_calls_map[i] for i in sorted(tool_calls_map)
                ] if tool_calls_map else []

                if not assembled_tool_calls:
                    reply_text = self._filter_thinking_tags(full_content)
                    self.conversation_history.append({"role": "assistant", "content": reply_text})
                    result["reply"] = reply_text
                    result["is_streamed"] = True
                    logger.info(f"LLM 回复: {reply_text[:80]}...")
                    return result

                if iteration == 0 and full_content.strip():
                    pre_text = self._filter_thinking_tags(full_content)
                    if pre_text:
                        result["pre_reply"] = pre_text
                        logger.info(f"LLM pre_reply: {pre_text[:60]}")

                tool_calls_msg = {
                    "role": "assistant",
                    "content": full_content,
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": tc["arguments"]}
                        }
                        for tc in assembled_tool_calls
                    ]
                }
                self.conversation_history.append(tool_calls_msg)
                messages.append(tool_calls_msg)

                for tc in assembled_tool_calls:
                    func_name = tc["name"]
                    func_args_str = tc["arguments"]

                    logger.info(f"工具调用: {func_name}({func_args_str})")
                    result["tool_calls_made"].append(func_name)

                    try:
                        func_args = json.loads(func_args_str)
                    except json.JSONDecodeError:
                        func_args = {}

                    if func_name == "navigate_to_location":
                        tool_result = self._handle_navigation(func_args, result)
                    elif func_name == "fetch_item_from_location":
                        tool_result = self._handle_fetch(func_args, result)
                    else:
                        tool_result = self._execute_tool(func_name, func_args)

                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": tool_result,
                    }
                    self.conversation_history.append(tool_msg)
                    messages.append(tool_msg)

                if (
                    "navigate_to_location" in result["tool_calls_made"] and result["type"] == "navigation"
                ) or (
                    "fetch_item_from_location" in result["tool_calls_made"] and result["type"] == "fetch"
                ):
                    return result

            result["reply"] = "抱歉，我处理这个请求时遇到了一些困难，请再试一次。"
            result["is_streamed"] = False
            return result

        except Exception as e:
            logger.error(f"LLM 调用异常: {e}", exc_info=True)
            result["reply"] = "抱歉，我的大脑暂时出了点问题，请稍后再试。"
            result["is_streamed"] = False
            return result

    # ----------------------------------------------------------
    # 工具执行
    # ----------------------------------------------------------
    def _execute_tool(self, tool_name: str, args: dict) -> str:
        handler = self._tool_handlers.get(tool_name)
        if handler is None:
            logger.warning(f"工具未注册: {tool_name}")
            return json.dumps({"error": f"工具 {tool_name} 未注册"}, ensure_ascii=False)

        try:
            logger.info(f"开始执行工具 [{tool_name}], 参数: {args}")
            res = handler(args)
            res_str = json.dumps(res, ensure_ascii=False) if isinstance(res, dict) else str(res)
            logger.info(f"工具 [{tool_name}] 执行结果: {res_str}")
            return res_str
        except Exception as e:
            logger.error(f"工具 [{tool_name}] 内部执行抛出异常: {e}", exc_info=True)
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    def _handle_navigation(self, args: dict, result: dict) -> str:
        target_name = args.get("target_name", "")
        immediate_reply = args.get("immediate_reply", "好的，马上出发")
        arrival_reply = args.get("arrival_reply", "已经到达目的地")

        tool_result_str = self._execute_tool("navigate_to_location", args)

        try:
            tool_res = json.loads(tool_result_str)
            success = tool_res.get("success", False)
            msg = tool_res.get("message", "导航执行异常")
        except Exception:
            success = False
            msg = tool_result_str

        if success:
            result["type"] = "navigation"
            result["reply"] = immediate_reply
            result["arrival_reply"] = arrival_reply
            result["target_name"] = target_name
        else:
            result["type"] = "text"
            result["reply"] = msg
            result["arrival_reply"] = None
            result["target_name"] = None

        result["is_streamed"] = False
        return tool_result_str

    def _handle_fetch(self, args: dict, result: dict) -> str:
        target_name = args.get("target_name", "")
        item_name = args.get("item_name", "")
        immediate_reply = args.get("immediate_reply", "好的，马上出发")
        arrival_reply = args.get("arrival_reply", "已经到达目的地")
        return_reply = args.get("return_reply", "我回来了")

        tool_result_str = self._execute_tool("fetch_item_from_location", args)

        try:
            tool_res = json.loads(tool_result_str)
            success = tool_res.get("success", False)
            msg = tool_res.get("message", "导航执行异常")
        except Exception:
            success = False
            msg = tool_result_str

        if success:
            result["type"] = "fetch"
            result["reply"] = immediate_reply
            result["arrival_reply"] = arrival_reply
            result["return_reply"] = return_reply
            result["target_name"] = target_name
            result["item_name"] = item_name
        else:
            result["type"] = "text"
            result["reply"] = msg
            result["arrival_reply"] = None
            result["return_reply"] = None
            result["target_name"] = None
            result["item_name"] = None

        result["is_streamed"] = False
        return tool_result_str

    # ----------------------------------------------------------
    # 文本后处理
    # ----------------------------------------------------------
    @staticmethod
    def _filter_thinking_tags(text: str) -> str:
        cleaned = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
        return cleaned.strip()
