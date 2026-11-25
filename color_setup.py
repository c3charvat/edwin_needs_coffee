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

RST_PIN = 12
DC_PIN = 8
CS_PIN = 9
BUSY_PIN = 13

prst: machine.Pin = machine.Pin(RST_PIN, machine.Pin.OUT)
pbusy: machine.Pin = machine.Pin(BUSY_PIN, machine.Pin.IN, machine.Pin.PULL_DOWN)
pcs: machine.Pin = machine.Pin(CS_PIN, machine.Pin.OUT)
pdc: machine.Pin = machine.Pin(DC_PIN, machine.Pin.OUT)
spi: machine.SPI = machine.SPI(
    1, baudrate=4_000_000
)  # Default SPI1 pins: SCK=GP10, MOSI=GP11
gc.collect()  # Precaution before instantiating framebuf
ssd: SSD = SSD(spi, pcs, pdc, prst, pbusy, landscape=True, asyn=True)
