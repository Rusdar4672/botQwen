import ctypes
import logging
import sys

logger = logging.getLogger(__name__)

# Флаги Windows API для SetThreadExecutionState
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_AWAYMODE_REQUIRED = 0x00000040


class SystemKeeper:
    """Предотвращает переход Windows в спящий режим во время работы бота."""

    def __init__(self):
        self._is_windows = sys.platform == "win32"
        self._active = False

    def prevent_sleep(self) -> bool:
        if not self._is_windows:
            logger.info("Non-Windows OS detected; sleep prevention skipped.")
            return False

        try:
            # Запрещаем засыпание системы и фоновый переход в сон
            result = ctypes.windll.kernel32.SetThreadExecutionState(
                ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
            )
            if result != 0:
                self._active = True
                logger.info("🛡️ Windows sleep prevention ACTIVATED (SetThreadExecutionState)")
                return True
            else:
                logger.warning("Failed to set thread execution state.")
                return False
        except Exception as e:
            logger.error("Error setting thread execution state: %s", e)
            return False

    def allow_sleep(self) -> None:
        if not self._is_windows or not self._active:
            return

        try:
            # Возвращаем стандартный режим сна
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
            self._active = False
            logger.info("🛡️ Windows sleep prevention DEACTIVATED (normal sleep restored)")
        except Exception as e:
            logger.error("Error restoring thread execution state: %s", e)


system_keeper = SystemKeeper()
