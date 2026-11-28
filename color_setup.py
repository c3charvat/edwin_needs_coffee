# Display setup: Waveshare Pico-ePaper-2.9, black and white, portrait (128 x 296).
# Imported before the fonts so the framebuffer is allocated while the heap is unfragmented.

import gc
import sys
import machine

if "/lib/pythonNanoGui" not in sys.path:
    sys.path.append("/lib/pythonNanoGui")  # nanogui uses absolute imports (gui.*)

from config import DISPLAY_FULL_REFRESH_EVERY
from lib.epaper2in9 import EPD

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
gc.collect()  # Precaution before allocating the framebuffer
ssd: EPD = EPD(spi, pcs, pdc, prst, pbusy, full_every=DISPLAY_FULL_REFRESH_EVERY)
