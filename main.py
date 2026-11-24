## Coffee maker code
import gc
import machine
from lib.max.max31865 import MAX31865
from lib.pythonNanoGui.drivers.ePaper2in9 import EPD as SSD

# display pin config
RST_PIN         = 12
DC_PIN          = 8
CS_PIN          = 9
BUSY_PIN        = 13

# Max RTD Pin config
SCK_PIN = 1
MOSI_PIN = 2
MISO_PIN = 3
BAUD_RATE = 4
BIT_COUNT = 8

# Initalize the SPI instance for the MAX
spi_max = machine.SPI(0, baudrate=80_000_000, bits=BIT_COUNT, sck=machine.Pin(SCK_PIN), mosi=machine.Pin(MOSI_PIN), miso=machine.Pin(MISO_PIN))
rtc_sensor=MAX31865(spi=spi_max,cs=CS_PIN)

#Display Setup
prst = machine.Pin(RST_PIN, machine.Pin.OUT)
pbusy = machine.Pin(BUSY_PIN, machine.Pin.IN, machine.Pin.PULL_DOWN)
pcs = machine.Pin(CS_PIN, machine.Pin.OUT)
spi = machine.SPI(1, baudrate=4_000_000)
pdc = machine.Pin(DC_PIN, machine.Pin.OUT)
gc.collect()  # Precaution before instantiating framebuf
ssd = SSD(spi, pcs, pdc, prst, pbusy, landscape=False, asyn=False)  # Create a display instance

#TODO: Init Screen to boot images
#TODO: Inital readings from RTC and verify in expected range.


while True:
    # Async Update display
    # Read Temp
    # Update heater
