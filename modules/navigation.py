import json
import logging
import os
import threading
import time
from typing import Any

from config import WAYPOINTS_FILE, IS_WINDOWS


logger = logging.getLogger("Navigation")


def _simulate_progress(stages: list[tuple[str, float, int, int]], cancel_event: threading.Event | None = None):
    for label, seconds, start, end in stages:
        steps = 10
        for i in range(steps + 1):
            if cancel_event is not None and cancel_event.is_set():
                return False
            pct = int(start + (end - start) * i / steps)
            print(f"{label} {pct}%", flush=True)
            time.sleep(seconds / steps)
    return True


class NavigationModule:
    def __init__(self, on_navigation_done):
        self._on_navigation_done = on_navigation_done
        self._waypoints = self._load_waypoints()
        self._current_location_name = None
        self._current_pose = {"x": 0.0, "y": 0.0, "yaw": 0.0}
        self._nav_lock = threading.Lock()
        self._nav_thread = None
        self._cancel_event = threading.Event()

    def _load_waypoints(self) -> dict:
        if not os.path.exists(WAYPOINTS_FILE):
            return {}
        try:
            with open(WAYPOINTS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_waypoints(self):
        with open(WAYPOINTS_FILE, "w", encoding="utf-8") as f:
            json.dump(self._waypoints, f, ensure_ascii=False, indent=2)

    def get_current_location(self, args: dict | None = None) -> dict:
        name = self._current_location_name or "未知"
        return {"name": name, "pose": self._current_pose}

    def save_waypoint(self, args: dict) -> dict:
        name = (args or {}).get("location_name", "").strip()
        if not name:
            return {"success": False, "message": "地点名称不能为空"}
        self._waypoints[name] = dict(self._current_pose)
        self._save_waypoints()
        return {"success": True, "message": f"已保存地点 {name}"}

    def list_saved_locations(self, args: dict | None = None) -> dict:
        return {"locations": list(self._waypoints.keys())}

    def navigate_to_location(self, args: dict | str) -> dict:
        if isinstance(args, dict):
            target_name = args.get("target_name", "").strip()
        else:
            target_name = str(args).strip()
        if not target_name:
            return {"success": False, "message": "目标地点不能为空"}
        if target_name not in self._waypoints:
            return {"success": False, "message": f"未找到地点 {target_name}"}

        with self._nav_lock:
            self._cancel_event.clear()
            if self._nav_thread and self._nav_thread.is_alive():
                self._cancel_event.set()

            def _worker():
                total = 4.0 if IS_WINDOWS else 1.0
                ok = _simulate_progress(
                    [
                        ("定位中", total * 0.2, 0, 20),
                        ("规划路径中", total * 0.2, 20, 40),
                        ("导航中", total * 0.5, 40, 95),
                        ("到达确认中", total * 0.1, 95, 100),
                    ],
                    self._cancel_event,
                )
                if not ok:
                    self._on_navigation_done(False, target_name, "导航已取消")
                    return
                self._current_location_name = target_name
                self._current_pose = dict(self._waypoints[target_name])
                self._on_navigation_done(True, target_name, "导航完成")

            self._nav_thread = threading.Thread(target=_worker, daemon=True)
            self._nav_thread.start()

        return {"success": True, "message": f"开始前往 {target_name}"}

    def cancel_navigation(self) -> dict:
        with self._nav_lock:
            self._cancel_event.set()
        return {"success": True, "message": "已发送取消导航指令"}

    # ROS2 Node compatibility stubs (used when IS_WINDOWS=False)
    def destroy_node(self):
        pass


class ArmModule:
    def __init__(self):
        self._lock = threading.Lock()

    def pick_item(self, item_name: str | None) -> dict:
        name = (item_name or "").strip() or "物品"
        with self._lock:
            total = 3.0 if IS_WINDOWS else 0.8
            _simulate_progress(
                [
                    ("机械臂对准中", total * 0.3, 0, 30),
                    ("机械臂抓取中", total * 0.5, 30, 85),
                    ("机械臂回收中", total * 0.2, 85, 100),
                ]
            )
        return {"success": True, "message": f"已抓取{name}"}


def create_tool_handlers(nav: NavigationModule, arm: ArmModule | None = None) -> dict[str, Any]:
    return {
        "get_current_location": lambda args: nav.get_current_location(args),
        "save_waypoint": lambda args: nav.save_waypoint(args),
        "navigate_to_location": lambda args: nav.navigate_to_location(args),
        "list_saved_locations": lambda args: nav.list_saved_locations(args),
        "fetch_item_from_location": lambda args: nav.navigate_to_location(args),
    }
