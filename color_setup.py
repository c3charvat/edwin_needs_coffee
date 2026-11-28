# Display setup for nanogui (Waveshare Pico-ePaper-2.9).
# nanogui modules do `from color_setup import SSD`; this file lives in the project root so it
# shadows lib/pythonNanoGui/color_setup.py, which is configured for a different panel.

import gc
import sys
import machine

if "/lib/pythonNanoGui" not in sys.path:
    sys.path.append(
        "/lib/pythonNanoGui"
    )  # nanogui uses absolute imports (drivers.*, gui.*)

from drivers.ePaper2in9 import EPD as SSD

# Pico-ePaper-2.9 header wiring (https://www.waveshare.com/wiki/Pico-ePaper-2.9)
SCK_PIN = 10
MOSI_PIN = 11
DC_PIN = 8
CS_PIN = 9
RST_PIN = 12
BUSY_PIN = 13

prst: machine.Pin = machine.Pin(RST_PIN, machine.Pin.OUT)
pbusy: machine.Pin = machine.Pin(BUSY_PIN, machine.Pin.IN, machine.Pin.PULL_DOWN)
pcs: machine.Pin = machine.Pin(CS_PIN, machine.Pin.OUT, value=1)
# SPI1's default MISO is GP8 (the DC pin), so don't claim a MISO pin, and create DC only
# after the SPI bus so GP8 is a GPIO output even on firmware that ignores miso=None.
spi: machine.SPI = machine.SPI(
    1,
    baudrate=4_000_000,
    polarity=0,
    phase=0,
    sck=machine.Pin(SCK_PIN),
    mosi=machine.Pin(MOSI_PIN),
    miso=None,
)
pdc: machine.Pin = machine.Pin(DC_PIN, machine.Pin.OUT)
gc.collect()  # Precaution before instantiating framebuf
ssd: SSD = SSD(spi, pcs, pdc, prst, pbusy, landscape=False, asyn=True)  # Portrait: 128 x 296
