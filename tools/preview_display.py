"""!
@brief Render main.py's e-paper screens to PNG files on the PC, without a Pico.

Stubs out the MicroPython-only modules (framebuf, machine, uasyncio, color_setup, ...),
imports main.py so its real drawing code runs, then draws each screen in a range of
states (including worst-case long values) and saves them as PNGs plus a contact sheet.

Usage (from the repo root):
    .venv\\Scripts\\python tools\\preview_display.py [--out DIR] [--scale N]

Output goes to preview_out/ by default (gitignored). Requires Pillow.
"""

import argparse
import asyncio as _asyncio
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIDTH, HEIGHT = 128, 296  # Portrait Pico-ePaper-2.9, as configured in color_setup.py
sys.dont_write_bytecode = True  # Don't leave __pycache__ folders in the project

# ---------------------------------------------------------------------------
# framebuf / uctypes stubs (pure Python, monochrome formats only)
# ---------------------------------------------------------------------------
framebuf = types.ModuleType("framebuf")
framebuf.MONO_VLSB, framebuf.MONO_HLSB, framebuf.MONO_HMSB = 0, 3, 4


class FrameBuffer:
    """!
    @brief Minimal pure-Python stand-in for MicroPython's framebuf.FrameBuffer.
    """

    def __init__(self, buf, width, height, fmt, stride=None):
        self._fb_buf, self._fb_w, self._fb_h, self._fb_fmt = buf, width, height, fmt
        self._fb_stride = stride or width

    def _idx(self, x, y):
        if self._fb_fmt == framebuf.MONO_VLSB:
            return (y >> 3) * self._fb_stride + x, y & 7
        i = y * ((self._fb_stride + 7) // 8) + (x >> 3)
        return i, (7 - (x & 7)) if self._fb_fmt == framebuf.MONO_HLSB else (x & 7)

    def pixel(self, x, y, c=None):
        if not (0 <= x < self._fb_w and 0 <= y < self._fb_h):
            return None
        i, b = self._idx(x, y)
        if c is None:
            return (self._fb_buf[i] >> b) & 1
        if c:
            self._fb_buf[i] |= 1 << b
        else:
            self._fb_buf[i] &= ~(1 << b) & 0xFF

    def fill(self, c):
        for i in range(len(self._fb_buf)):
            self._fb_buf[i] = 0xFF if c else 0

    def fill_rect(self, x, y, w, h, c):
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                self.pixel(xx, yy, c)

    def rect(self, x, y, w, h, c):
        self.fill_rect(x, y, w, 1, c)
        self.fill_rect(x, y + h - 1, w, 1, c)
        self.fill_rect(x, y, 1, h, c)
        self.fill_rect(x + w - 1, y, 1, h, c)

    def blit(self, src, x, y, key=-1, palette=None):
        for sy in range(src._fb_h):
            for sx in range(src._fb_w):
                v = src.pixel(sx, sy)
                if v != key:
                    self.pixel(x + sx, y + sy, v)


framebuf.FrameBuffer = FrameBuffer
uctypes = types.ModuleType("uctypes")
uctypes.bytearray_at = lambda addr, n: bytearray(n)
uctypes.addressof = lambda obj: 0

# ---------------------------------------------------------------------------
# machine / uasyncio stubs
# ---------------------------------------------------------------------------
machine = types.ModuleType("machine")


class Pin:
    """!
    @brief Dummy GPIO pin; reads 1 (buttons released, as they use pull-ups).
    """

    OUT, IN, PULL_UP, PULL_DOWN = 1, 0, 1, 2

    def __init__(self, *args, **kwargs):
        self._v = 1

    def __call__(self, v=None):
        return self.value(v)

    def value(self, v=None):
        if v is None:
            return self._v
        self._v = v


class SPI:
    """!
    @brief Dummy SPI bus that discards writes.
    """

    def __init__(self, *args, **kwargs):
        pass

    def write(self, buf):
        pass

    def readinto(self, buf, write=0):
        pass

    def write_readinto(self, out_buf, in_buf):
        pass


machine.Pin, machine.SPI, machine.SoftSPI = Pin, SPI, SPI

uasyncio = types.ModuleType("uasyncio")
uasyncio.__dict__.update(
    {k: getattr(_asyncio, k) for k in dir(_asyncio) if not k.startswith("_")}
)
uasyncio.run = lambda coro: coro.close()  # Don't start main.py's tasks
uasyncio.new_event_loop = lambda: None
uasyncio.sleep_ms = lambda ms: _asyncio.sleep(ms / 1000)


# ---------------------------------------------------------------------------
# Display stub, replacing color_setup.py (same geometry and buffer format as the driver)
# ---------------------------------------------------------------------------
class SSD(FrameBuffer):
    """!
    @brief Stand-in for the ePaper2in9 driver in portrait mode.
    """

    def __init__(self, width, height):
        self.width, self.height = width, height
        super().__init__(bytearray(width * height // 8), width, height, framebuf.MONO_HLSB)

    def show(self):
        pass

    @staticmethod
    def rgb(r, g, b):
        return int((r > 127) or (g > 127) or (b > 127))


color_setup = types.ModuleType("color_setup")
color_setup.SSD = SSD
color_setup.ssd = SSD(WIDTH, HEIGHT)

sys.modules.update(
    {
        "framebuf": framebuf,
        "uctypes": uctypes,
        "machine": machine,
        "uasyncio": uasyncio,
        "color_setup": color_setup,
    }
)


class FakeTuner:
    """!
    @brief Autotune stand-in exposing only what the autotune screen reads.
    """

    def __init__(self, state, running, message, gains=(5.12, 0.0612, 12.3)):
        self.state, self.running, self.message = state, running, message
        self.kp, self.ki, self.kd = gains


def main() -> None:
    """!
    @brief Render every screen state to PNGs in the output folder.
    """
    parser = argparse.ArgumentParser(
        description="Render main.py's e-paper screens to PNG files without a Pico."
    )
    parser.add_argument(
        "--out", default=os.path.join(ROOT, "preview_out"), help="output folder"
    )
    parser.add_argument("--scale", type=int, default=3, help="pixel scale factor")
    args = parser.parse_args()
    out = os.path.abspath(args.out)

    try:
        from PIL import Image
    except ImportError:
        sys.exit("Pillow is required: .venv\\Scripts\\pip install -r requirements.txt")

    os.makedirs(out, exist_ok=True)
    sys.path[:0] = [ROOT, os.path.join(ROOT, "lib", "pythonNanoGui")]
    import main as app  # noqa: E402  Runs main.py's setup; asyncio.run is stubbed out
    from lib.autotune import DONE, FAILED

    ssd, state = app.ssd, app.state
    screens = [app.draw_main_screen, app.draw_setpoint_screen, app.draw_autotune_screen]

    def render(name):
        ssd.fill(0)
        screens[state.screen]()
        img = Image.new("L", (ssd.width, ssd.height), 255)
        for y in range(ssd.height):
            for x in range(ssd.width):
                if ssd.pixel(x, y):  # 1 = black on the panel
                    img.putpixel((x, y), 0)
        img = img.resize((ssd.width * args.scale, ssd.height * args.scale), Image.NEAREST)
        img.save(os.path.join(out, name + ".png"))
        print("saved", name + ".png")
        return img

    shots = []
    state.screen = app.SCREEN_MAIN
    state.temp, state.duty, state.message = 93.4, 45, "Heating"
    shots.append(render("1_main"))
    state.temp, state.duty, state.message = 120.5, 100, "Autotune: Heating to setpoint"
    shots.append(render("1_main_long"))
    state.temp, state.duty, state.message = None, 0, "TEMP OUT OF RANGE - heater off"
    shots.append(render("1_main_fault"))

    state.screen = app.SCREEN_SETPOINT
    state.temp, state.duty = 93.4, 45
    state.pending_setpoint, state.notice = 120.0, "Setpoint saved"
    shots.append(render("2_setpoint"))

    state.screen = app.SCREEN_AUTOTUNE
    state.notice, state.tuner = "", None
    shots.append(render("3_autotune_ready"))
    state.tuner = FakeTuner("running", True, "Heating to setpoint")
    shots.append(render("3_autotune_running"))
    state.tuner = FakeTuner(DONE, False, "Done", (123.45, 1.2345, 100.0))
    state.temp, state.duty, state.notice = 120.5, 100, "New gains discarded"
    shots.append(render("3_autotune_done"))
    state.tuner = FakeTuner(FAILED, False, "Stopped: temp out of range")
    shots.append(render("3_autotune_failed"))

    gap = 10
    sheet = Image.new(
        "L", (sum(s.width for s in shots) + gap * (len(shots) - 1), shots[0].height), 128
    )
    x = 0
    for shot in shots:
        sheet.paste(shot, (x, 0))
        x += shot.width + gap
    sheet.save(os.path.join(out, "all.png"))
    print("saved all.png ->", out)


if __name__ == "__main__":
    main()
