# autotune.py
#
# Relay (Astrom-Hagglund) PID autotuner. The heater is switched fully on/off around the
# setpoint to force a steady oscillation; its amplitude and period give the ultimate gain
# Ku and ultimate period Tu, from which PID gains are calculated with a tuning rule.

import math

RUNNING = "running"
DONE = "done"
FAILED = "failed"

# Tuning rules: (Kp / Ku, Ti / Tu, Td / Tu)
RULES = {
    "tyreus_luyben": (1 / 2.2, 2.2, 1 / 6.3),
    "ziegler_nichols": (0.6, 0.5, 0.125),
    "no_overshoot": (0.2, 0.5, 1 / 3),
}


def _mean(values: list[float]) -> float:
    """!
    @brief Arithmetic mean of a non-empty list.
    @param values Values to average.
    @return The mean value.
    """
    return sum(values) / len(values)


class RelayAutotune:
    """!
    @brief Relay-feedback autotuner for a heater driven by duty-cycle output.

    Call update() once per control period with the measured temperature; use its return
    value as the heater duty. When @c state becomes DONE, the tuned gains are in
    @c kp, @c ki and @c kd. The first heat-up from cold is ignored in the calculation.
    """

    def __init__(
        self,
        setpoint: float,
        high: float = 100.0,
        low: float = 0.0,
        hysteresis: float = 0.3,
        cycles: int = 4,
        timeout_s: float = 3600.0,
        rule: str = "tyreus_luyben",
    ) -> None:
        """!
        @brief Start a new autotune run.
        @param setpoint Temperature to oscillate around, in degrees C.
        @param high Duty (%) while the relay is on.
        @param low Duty (%) while the relay is off.
        @param hysteresis Switching band either side of the setpoint, in degrees C.
                Should exceed the sensor noise.
        @param cycles Number of full oscillation cycles to measure after the warm-up.
        @param timeout_s Abort if the test has not finished after this many seconds.
        @param rule Tuning rule name, one of the keys of RULES.
        """
        if rule not in RULES:
            raise ValueError("unknown tuning rule: {}".format(rule))
        self.setpoint: float = setpoint
        self.high: float = high
        self.low: float = low
        self.hysteresis: float = hysteresis
        self.cycles: int = cycles
        self.timeout_s: float = timeout_s
        self.rule: str = rule

        self.state: str = RUNNING
        self.message: str = "Heating to setpoint"
        self.kp: float = 0.0
        self.ki: float = 0.0
        self.kd: float = 0.0
        self.ku: float = 0.0
        self.tu: float = 0.0

        self._t: float = 0.0
        self._on: bool = True
        self._off_switches: int = 0
        self._min: float = float("inf")
        self._max: float = float("-inf")
        self._highs: list[float] = []
        self._lows: list[float] = []
        self._on_times: list[float] = []

    @property
    def cycles_done(self) -> int:
        """!
        @brief Number of complete oscillation cycles measured so far.
        """
        return max(0, len(self._on_times) - 1)

    @property
    def running(self) -> bool:
        """!
        @brief True while the relay test is in progress.
        """
        return self.state == RUNNING

    def abort(self, reason: str) -> None:
        """!
        @brief Stop the test and mark it failed.
        @param reason Short explanation shown to the user.
        """
        if self.state == RUNNING:
            self.state = FAILED
            self.message = reason

    def update(self, temp: float, dt_s: float) -> float:
        """!
        @brief Advance the relay test by one control period.
        @param temp Measured temperature in degrees C.
        @param dt_s Seconds since the previous call.
        @return Heater duty in percent for the next period (0 once the test has ended).
        """
        if self.state != RUNNING:
            return 0.0

        self._t += dt_s
        if self._t > self.timeout_s:
            self.abort("Timed out")
            return 0.0

        if self._on:
            self._min = min(self._min, temp)
            if temp > self.setpoint + self.hysteresis:
                self._on = False
                if self._off_switches > 0:  # The first on-phase is the cold heat-up
                    self._lows.append(self._min)
                self._off_switches += 1
                self._max = temp
        else:
            self._max = max(self._max, temp)
            if temp < self.setpoint - self.hysteresis:
                self._on = True
                self._highs.append(self._max)
                self._on_times.append(self._t)
                self._min = temp
                if len(self._on_times) > self.cycles:
                    self._finish()
                    return 0.0

        if self._off_switches > 0:
            self.message = "Cycle {}/{}".format(self.cycles_done + 1, self.cycles)
        return self.high if self._on else self.low

    def _finish(self) -> None:
        """!
        @brief Compute Ku, Tu and the PID gains from the recorded oscillation.
        """
        highs = self._highs[1:]  # First peak includes the warm-up overshoot
        amplitude = (_mean(highs) - _mean(self._lows)) / 2
        if amplitude <= self.hysteresis:
            self.abort("Oscillation too small")
            return

        periods = [b - a for a, b in zip(self._on_times, self._on_times[1:])]
        relay_amp = (self.high - self.low) / 2
        self.ku = 4 * relay_amp / (math.pi * math.sqrt(amplitude**2 - self.hysteresis**2))
        self.tu = _mean(periods)

        kp_ratio, ti_ratio, td_ratio = RULES[self.rule]
        self.kp = kp_ratio * self.ku
        self.ki = self.kp / (ti_ratio * self.tu)
        self.kd = self.kp * td_ratio * self.tu
        self.state = DONE
        self.message = "Done"
