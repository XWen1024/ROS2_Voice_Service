import logging
from config import IS_WINDOWS, SERIAL_PORT, BAUD_RATE


logger = logging.getLogger("Wakeup")


class WakeupModule:
    def __init__(self):
        self._use_keyboard = IS_WINDOWS
        self._serial = None
        if not self._use_keyboard:
            try:
                import serial
                self._serial = serial.Serial(SERIAL_PORT, BAUD_RATE, timeout=0.1)
            except Exception as e:
                logger.warning(f"串口唤醒初始化失败: {e}，切换为键盘唤醒")
                self._use_keyboard = True

    def wait_for_wakeword(self) -> str:
        if self._use_keyboard or self._serial is None:
            input("按 Enter 唤醒: ")
            return "keyboard"

        while True:
            data = self._serial.readline().decode(errors="ignore").strip()
            if data:
                return data

    def shutdown(self):
        if self._serial:
            try:
                self._serial.close()
            except Exception:
                pass
