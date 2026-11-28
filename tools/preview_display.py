"""!
@brief Render main.py's e-paper screens to PNG files on the PC, without a Pico.

Stubs out the MicroPython-only modules (framebuf, uctypes, machine, uasyncio) with
pure-Python stand-ins, then imports the real color_setup.py, display driver, nanogui fonts
and main.py, so the actual drawing code runs. Each screen is drawn in a range of states
(including worst-case long values) and sent through the driver's show(), as on the board
(full refresh first, then partial ones). The commands the driver sends to the panel are
captured and the RAM image decoded, so the PNGs show what the panel would display. The
tool fails if that decoded image differs from the framebuffer or a refresh is malformed.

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
sys.dont_write_bytecode = True  # Don't leave __pycache__ folders in the project

# ---------------------------------------------------------------------------
# framebuf stub: pure Python, with MicroPython's pixel layouts
# ---------------------------------------------------------------------------
framebuf = types.ModuleType("framebuf")
framebuf.MONO_VLSB, framebuf.MONO_HLSB, framebuf.MONO_HMSB, framebuf.GS2_HMSB = 0, 3, 4, 5


class FrameBuffer:
    """!
    @brief Minimal pure-Python stand-in for MicroPython's framebuf.FrameBuffer.
    """

    def __init__(self, buf, width, height, fmt, stride=None):
        self._fb_buf, self._fb_w, self._fb_h, self._fb_fmt = buf, width, height, fmt
        self._fb_stride = width if stride is None else stride

    def _locate(self, x, y):
        """Return (byte index, bit shift, mask) of a pixel."""
        fmt, stride = self._fb_fmt, self._fb_stride
        if fmt == framebuf.GS2_HMSB:
            return (x + y * stride) >> 2, (x & 3) << 1, 0x03
        if fmt == framebuf.MONO_VLSB:
            return (y >> 3) * stride + x, y & 7, 0x01
        index = ((stride + 7) & ~7) * y + x >> 3  # Rows padded to whole bytes, as MicroPython
        return index, (7 - (x & 7)) if fmt == framebuf.MONO_HLSB else (x & 7), 0x01

    def pixel(self, x, y, c=None):
        if not (0 <= x < self._fb_w and 0 <= y < self._fb_h):
            return None
        i, shift, mask = self._locate(x, y)
        if c is None:
            return (self._fb_buf[i] >> shift) & mask
        self._fb_buf[i] = (self._fb_buf[i] & ~(mask << shift) & 0xFF) | ((c & mask) << shift)

    def fill(self, c):
        self.fill_rect(0, 0, self._fb_w, self._fb_h, c)

    def fill_rect(self, x, y, w, h, c):
        for yy in range(max(0, y), min(self._fb_h, y + h)):
            for xx in range(max(0, x), min(self._fb_w, x + w)):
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

# ---------------------------------------------------------------------------
# machine / uasyncio / time stubs
# ---------------------------------------------------------------------------
machine = types.ModuleType("machine")


class Pin:
    """!
    @brief Dummy GPIO pin; reads 0 (so the display's BUSY line is never busy).
    """

    OUT, IN, PULL_UP, PULL_DOWN = 1, 0, 1, 2

    def __init__(self, *args, value=0, **kwargs):
        self._v = value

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
uasyncio.__dict__.update({k: getattr(_asyncio, k) for k in dir(_asyncio) if not k.startswith("_")})
uasyncio.run = lambda coro: coro.close()  # Don't start main.py's tasks
uasyncio.new_event_loop = lambda: None
uasyncio.sleep_ms = lambda ms: _asyncio.sleep(ms / 1000)

uctypes = types.ModuleType("uctypes")  # Imported by nanogui's writer.py
uctypes.bytearray_at = lambda addr, n: bytearray(n)
uctypes.addressof = lambda obj: 0

sys.modules.update({"framebuf": framebuf, "machine": machine, "uasyncio": uasyncio, "uctypes": uctypes})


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
    parser = argparse.ArgumentParser(description="Render main.py's e-paper screens to PNG files without a Pico.")
    parser.add_argument("--out", default=os.path.join(ROOT, "preview_out"), help="output folder")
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
    from config import MODE_COFFEE, MODE_STEAM

    ssd, state = app.ssd, app.state
    sent = []
    real_command = ssd._command

    def capture(command, data=None):
        sent.append((command, None if data is None else bytes(data)))
        real_command(command, data)

    ssd._command = capture
    screens = [app.draw_main_screen, app.draw_setpoint_screen, app.draw_autotune_screen]

    def panel_image():
        """Check the refresh just sent and decode the panel's RAM image (bit 0 = black)."""
        commands = [c for c, _ in sent]
        activate = commands.index(0x20)
        update = [d for c, d in sent[:activate] if c == 0x22]
        assert [c for c in commands[activate:] if c in (0x24, 0x26)] == [0x26, 0x24], "RAMs not rewritten after the refresh"
        images = {d for c, d in sent if c in (0x24, 0x26)}
        assert len(images) == 1, "RAM writes differ"
        if update == [b"\xf7"]:
            mode = "full"
        else:
            assert update == [b"\xcf"], "unexpected update mode {}".format(update)
            mode = "partial"
        ram = images.pop()
        stride = ssd.width // 8
        img = Image.new("L", (ssd.width, ssd.height))
        mismatches = 0
        for y in range(ssd.height):
            for x in range(ssd.width):
                white = (ram[y * stride + (x >> 3)] >> (7 - (x & 7))) & 1
                mismatches += white == ssd.pixel(x, y)  # Framebuffer 1 = black
                img.putpixel((x, y), 255 if white else 0)
        if mismatches:
            sys.exit("Driver output differs from the framebuffer at {} pixels".format(mismatches))
        return img, mode

    async def render(name):
        ssd.fill(0)
        screens[state.screen]()
        await ssd.wait()
        sent.clear()
        ssd.show()
        await ssd.updated()
        await ssd.wait()
        img, mode = panel_image()
        img = img.resize((ssd.width * args.scale, ssd.height * args.scale), Image.NEAREST)
        img.save(os.path.join(out, name + ".png"))
        print("saved {}.png ({} refresh)".format(name, mode))
        return img

    async def render_all():
        shots = []
        app.set_mode(MODE_COFFEE)
        state.screen = app.SCREEN_MAIN
        state.temp, state.duty, state.message = 93.4, 45, "Heating"
        shots.append(await render("1_main"))
        state.temp, state.duty, state.message = 120.5, 100, "Autotune: Heating to setpoint"
        shots.append(await render("1_main_long"))
        state.temp, state.duty, state.message = None, 0, "TEMP OUT OF RANGE - heater off"
        shots.append(await render("1_main_fault"))

        state.screen = app.SCREEN_SETPOINT
        state.temp, state.duty = 93.4, 45
        state.pending_setpoint, state.notice = 120.0, "Setpoint saved"
        shots.append(await render("2_setpoint"))

        state.screen = app.SCREEN_AUTOTUNE
        state.notice, state.tuner = "", None
        shots.append(await render("3_autotune_ready"))
        state.tuner = FakeTuner("running", True, "Heating to setpoint")
        shots.append(await render("3_autotune_running"))
        state.tuner = FakeTuner(DONE, False, "Done", (123.45, 1.2345, 100.0))
        state.temp, state.duty, state.notice = 120.5, 100, "New gains discarded"
        shots.append(await render("3_autotune_done"))
        state.tuner = FakeTuner(FAILED, False, "Stopped: temp out of range")
        shots.append(await render("3_autotune_failed"))

        state.tuner, state.notice = None, ""
        app.set_mode(MODE_STEAM)
        state.screen = app.SCREEN_MAIN
        state.temp, state.duty, state.message = 124.5, 60, "Heating"
        shots.append(await render("4_steam_main"))
        state.screen = app.SCREEN_SETPOINT
        state.pending_setpoint = 130.0
        shots.append(await render("4_steam_setpoint"))
        return shots

    shots = _asyncio.run(render_all())

    gap = 10
    sheet = Image.new("L", (sum(s.width for s in shots) + gap * (len(shots) - 1), shots[0].height), 128)
    x = 0
    for shot in shots:
        sheet.paste(shot, (x, 0))
        x += shot.width + gap
    sheet.save(os.path.join(out, "all.png"))
    print("saved all.png ->", out)


if __name__ == "__main__":
    main()
