# buttons.py
#
# Debounced push buttons (wired GPIO -> button -> GND, using internal pull-ups) with
# optional auto-repeat while held. Presses are queued and read with ButtonPad.get().

import time
import uasyncio as asyncio
from machine import Pin


class ButtonPad:
    """!
    @brief Polls a set of buttons and queues debounced presses by name.
    """

    def __init__(
        self,
        pins: dict[str, int],
        repeat: tuple[str, ...] = (),
        debounce_ms: int = 30,
        repeat_delay_ms: int = 600,
        repeat_ms: int = 200,
        poll_ms: int = 10,
    ) -> None:
        """!
        @brief Configure the button pins.
        @param pins Button name to GPIO number.
        @param repeat Names of buttons that auto-repeat while held.
        @param debounce_ms How long a level must be stable to count as a change.
        @param repeat_delay_ms Hold time before auto-repeat starts.
        @param repeat_ms Interval between auto-repeated presses.
        @param poll_ms Polling interval.
        """
        self._names: list[str] = list(pins)
        self._pins: list[Pin] = [Pin(pins[name], Pin.IN, Pin.PULL_UP) for name in self._names]
        self._repeat: tuple[str, ...] = repeat
        self._debounce_ms: int = debounce_ms
        self._repeat_delay_ms: int = repeat_delay_ms
        self._repeat_ms: int = repeat_ms
        self._poll_ms: int = poll_ms

        count = len(self._names)
        self._pressed: list[bool] = [False] * count
        self._changing_since: list[int | None] = [None] * count
        self._next_repeat: list[int] = [0] * count
        self._queue: list[str] = []
        self._event: asyncio.Event = asyncio.Event()

    def _push(self, name: str) -> None:
        """!
        @brief Queue a press and wake any waiting get().
        @param name Button name.
        """
        self._queue.append(name)
        self._event.set()

    async def run(self) -> None:
        """!
        @brief Polling task; run it with asyncio.create_task().
        """
        while True:
            now = time.ticks_ms()
            for i, pin in enumerate(self._pins):
                name = self._names[i]
                down = pin.value() == 0  # Pulled up, so pressed reads low
                if down != self._pressed[i]:
                    since = self._changing_since[i]
                    if since is None:
                        self._changing_since[i] = now
                    elif time.ticks_diff(now, since) >= self._debounce_ms:
                        self._pressed[i] = down
                        self._changing_since[i] = None
                        if down:
                            self._push(name)
                            self._next_repeat[i] = time.ticks_add(now, self._repeat_delay_ms)
                else:
                    self._changing_since[i] = None
                    if down and name in self._repeat and time.ticks_diff(now, self._next_repeat[i]) >= 0:
                        self._push(name)
                        self._next_repeat[i] = time.ticks_add(now, self._repeat_ms)
            await asyncio.sleep_ms(self._poll_ms)

    async def get(self) -> str:
        """!
        @brief Wait for the next button press.
        @return Name of the pressed button.
        """
        while not self._queue:
            self._event.clear()
            await self._event.wait()
        return self._queue.pop(0)
