import sys
import types
import time
import threading


_shutdown_event = threading.Event()


def init(*args, **kwargs):
    _shutdown_event.clear()


def shutdown(*args, **kwargs):
    _shutdown_event.set()


class MultiThreadedExecutor:
    def __init__(self):
        self._nodes = []

    def add_node(self, node):
        self._nodes.append(node)

    def spin(self):
        while not _shutdown_event.is_set():
            time.sleep(0.1)


rclpy_mod = types.ModuleType("rclpy")
rclpy_mod.init = init
rclpy_mod.shutdown = shutdown

executors_mod = types.ModuleType("rclpy.executors")
executors_mod.MultiThreadedExecutor = MultiThreadedExecutor

sys.modules.setdefault("rclpy", rclpy_mod)
sys.modules.setdefault("rclpy.executors", executors_mod)
