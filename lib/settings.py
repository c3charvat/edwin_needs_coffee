# settings.py
#
# Persist user settings (setpoint and PID gains) as JSON on the board's flash.

import json
import os


def snap_and_clamp(value: float, low: float, high: float, step: float) -> float:
    """!
    @brief Round a value to the nearest multiple of @p step, then limit it to a range.
    @param value Value to adjust.
    @param low Minimum allowed value.
    @param high Maximum allowed value.
    @param step Step size to snap to.
    @return The snapped value within @p low..@p high.
    """
    value = round(value / step) * step
    return min(high, max(low, value))


class Settings:
    """!
    @brief User-adjustable settings, saved to a JSON file so they survive power cycles.
    """

    def __init__(self, path: str, setpoint: float, kp: float, ki: float, kd: float) -> None:
        """!
        @brief Create settings with defaults; call load() to replace them with saved values.
        @param path File to load from and save to.
        @param setpoint Default temperature setpoint in degrees C.
        @param kp Default proportional gain.
        @param ki Default integral gain.
        @param kd Default derivative gain.
        """
        self.path: str = path
        self.setpoint: float = setpoint
        self.kp: float = kp
        self.ki: float = ki
        self.kd: float = kd

    def load(self) -> bool:
        """!
        @brief Load saved values, keeping defaults for anything missing or invalid.
        @return True if a settings file was read, False if none exists or it is unreadable.
        """
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        for key in ("setpoint", "kp", "ki", "kd"):
            value = data.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                setattr(self, key, float(value))
        return True

    def save(self) -> None:
        """!
        @brief Write the settings to flash.

        Writes a temporary file first and renames it, so a power cut mid-write cannot
        corrupt the existing settings.

        @exception OSError If the file cannot be written.
        """
        data = {"setpoint": self.setpoint, "kp": self.kp, "ki": self.ki, "kd": self.kd}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.rename(tmp, self.path)
