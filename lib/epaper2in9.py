# epaper2in9.py
#
# Driver for the Waveshare Pico-ePaper-2.9 (SSD1680, the "2.9 inch V2" panel), black and
# white, portrait 128 x 296, with full and partial refresh.
#
# The refresh sequences follow GxEPD2's driver for this board (GxEPD2_290_T94_V2,
# https://github.com/ZinggJM/GxEPD2):
#   - Full refresh (about 4 s, flashing) uses the panel's built-in waveform and voltages.
#   - This panel has no built-in partial waveform, so partial refresh (under 1 s, no
#     flashing) loads Waveshare's partial waveform (LUT only), keeping the voltages the
#     built-in waveform set.
#   - After every refresh the image is written to both RAMs, so the "previous image" RAM
#     (0x26) always matches the panel, as partial refresh compares against it.
#   - The driving voltages are switched off at the end of every refresh; leaving them on
#     makes the panel fade.
#
# The framebuffer is MONO_HLSB with 1 = black, so fill(0) clears to white and the nanogui
# Writer draws black text.

import framebuf
import uasyncio as asyncio

WIDTH = 128
HEIGHT = 296
PLANE_BYTES = WIDTH * HEIGHT // 8
_CHUNK = PLANE_BYTES // 8  # Bytes converted between yields to the scheduler

# Partial refresh waveform (Waveshare WF_PARTIAL_2IN9 / GxEPD2 lut_partial): the 153 LUT
# bytes only, for command 0x32
_LUT_PARTIAL = bytes(
    (
        0x00,
        0x40,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x80,
        0x80,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x40,
        0x40,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x80,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x0A,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x01,
        0x01,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x01,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        0x22,
        0x22,
        0x22,
        0x22,
        0x22,
        0x22,
        0x00,
        0x00,
        0x00,
    )
)

# Display update control 2 (0x22) sequences, run by master activation (0x20)
_UPDATE_FULL = b"\xf7"  # Power on, load temperature + built-in waveform, display, power off
_UPDATE_PARTIAL = b"\xcf"  # Power on, display mode 2 with the loaded waveform, power off


class EPD(framebuf.FrameBuffer):
    """!
    @brief Black and white framebuffer for the Pico-ePaper-2.9, portrait 128 x 296.

    show() returns at once and refreshes in a uasyncio task: await updated() before
    drawing again and wait() before the next show().
    """

    def __init__(self, spi, cs, dc, rst, busy, full_every: int = 120) -> None:
        """!
        @brief Set up the buffers. The panel is initialised by the first (full) refresh.
        @param spi SPI bus (mode 0, MSB first).
        @param cs Chip select pin (active low).
        @param dc Data/command pin.
        @param rst Reset pin (active low).
        @param busy BUSY pin (high while the panel is busy).
        @param full_every Partial refreshes between full refreshes (0 = always full).
        """
        self._spi = spi
        self._cs = cs
        self._dc = dc
        self._rst = rst
        self._busy = busy
        self.full_every = full_every
        self._partials = -1  # Partial refreshes since the last full one; -1 = full needed
        self._initialised = False
        self._partial_lut = False  # True while the partial waveform is loaded
        self._as_busy = False  # True from show() until the refresh task finishes
        self._updated = asyncio.Event()
        self._cmd = bytearray(1)
        self.width = WIDTH
        self.height = HEIGHT
        self._buffer = bytearray(PLANE_BYTES)
        self._plane = bytearray(PLANE_BYTES)  # Last image sent to the panel (1 = white)
        super().__init__(self._buffer, WIDTH, HEIGHT, framebuf.MONO_HLSB)
        cs(1)

    def _command(self, command: int, data=None) -> None:
        self._cmd[0] = command
        self._dc(0)
        self._cs(0)
        self._spi.write(self._cmd)
        self._cs(1)
        if data is not None:
            self._dc(1)
            self._cs(0)
            self._spi.write(data)
            self._cs(1)

    async def _wait_busy(self) -> None:
        await asyncio.sleep_ms(1)
        while self._busy() == 1:
            await asyncio.sleep_ms(10)

    async def _init(self) -> None:
        self._rst(1)
        await asyncio.sleep_ms(20)
        self._rst(0)
        await asyncio.sleep_ms(10)
        self._rst(1)
        await asyncio.sleep_ms(20)
        await self._wait_busy()
        self._command(0x12)  # Software reset
        await asyncio.sleep_ms(10)
        await self._wait_busy()
        self._command(0x01, b"\x27\x01\x00")  # Driver output control: 296 gate lines
        self._command(0x11, b"\x03")  # Data entry mode: X then Y increment
        self._command(0x3C, b"\x05")  # Border waveform
        self._command(0x21, b"\x00\x80")  # Display update control 1: sources from S8
        self._command(0x18, b"\x80")  # Use the built-in temperature sensor
        self._initialised = True
        self._partial_lut = False

    def _write_ram(self, command: int) -> None:
        # Whole panel: RAM X bytes 0..15, rows 0..295, cursor at the start
        self._command(0x44, b"\x00\x0f")
        self._command(0x45, b"\x00\x00\x27\x01")
        self._command(0x4E, b"\x00")
        self._command(0x4F, b"\x00\x00")
        self._command(command, self._plane)

    def _next_is_full(self, full: bool) -> bool:
        if full or self._partials < 0 or self._partials >= self.full_every:
            self._partials = 0
            return True
        self._partials += 1
        return False

    def changed(self) -> bool:
        """!
        @brief True if the framebuffer differs from what was last sent to the panel.
        """
        if self._partials < 0:
            return True
        buf, plane = self._buffer, self._plane
        for i in range(PLANE_BYTES):
            if buf[i] ^ plane[i] != 0xFF:  # Panel RAM is the inverse of the framebuffer
                return True
        return False

    def show(self, full: bool = False) -> None:
        """!
        @brief Start sending the framebuffer to the panel and refreshing it.

        The first refresh, every one after full_every partial refreshes and any with
        @p full set are full refreshes; the rest are partial.

        @param full True to force a full refresh (clears ghosting, flashes the panel).
        @exception RuntimeError If a refresh is still in progress.
        """
        if self._as_busy:
            raise RuntimeError("Cannot refresh: display is busy.")
        self._as_busy = True
        asyncio.create_task(self._as_show(self._next_is_full(full)))

    async def _as_show(self, full: bool) -> None:
        try:
            try:
                buf, plane = self._buffer, self._plane
                for start in range(0, PLANE_BYTES, _CHUNK):
                    for i in range(start, start + _CHUNK):
                        plane[i] = buf[i] ^ 0xFF  # Framebuffer 1 = black, panel 1 = white
                    await asyncio.sleep_ms(0)
            finally:
                self._updated.set()  # Framebuffer copied out (or failed): safe to draw
                self._updated.clear()
            if not self._initialised:
                await self._init()
            if full:
                self._write_ram(0x26)
                self._write_ram(0x24)
                self._command(0x22, _UPDATE_FULL)  # Also replaces any loaded waveform
                self._partial_lut = False
            else:
                self._write_ram(0x24)
                if not self._partial_lut:
                    self._command(0x32, _LUT_PARTIAL)
                    self._partial_lut = True
                self._command(0x22, _UPDATE_PARTIAL)
            self._command(0x20)  # Master activation
            await self._wait_busy()
            # The panel now shows this image: make it the "previous" image too
            self._write_ram(0x26)
            self._write_ram(0x24)
        except Exception:
            self._partials = -1  # Panel state unknown: reset and do a full refresh next
            self._initialised = False
            raise
        finally:
            self._as_busy = False

    def ready(self) -> bool:
        """!
        @brief True when no refresh is in progress.
        """
        return not (self._as_busy or self._busy() == 1)

    async def wait(self) -> None:
        """!
        @brief Wait until no refresh is in progress.
        """
        await asyncio.sleep_ms(0)  # Let a just-started refresh task run first
        while not self.ready():
            await asyncio.sleep_ms(10)

    async def updated(self) -> None:
        """!
        @brief Wait until the framebuffer has been copied out, so it is safe to draw again.
        """
        await self._updated.wait()
