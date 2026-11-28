# max31865.py
#
# MicroPython port of the Analog Devices no-OS MAX31865 driver
# Original driver: Analog Devices, BSD-3-Clause

import math
import time
import uasyncio as asyncio
from machine import Pin, SPI, SoftSPI

# Callendar-Van Dusen coefficients (IEC 60751)
_CVD_A = 3.9083e-3
_CVD_B = -5.775e-7


def pt100_to_celsius(r: float, r0: float = 100.0) -> float | None:
    """!
    @brief Convert platinum RTD resistance to temperature.

    Solves the Callendar-Van Dusen equation (IEC 60751) for T >= 0 C. Below 0 C the
    result is a close approximation, which is fine for fault detection.

    @param r RTD resistance in ohms.
    @param r0 RTD resistance at 0 C (100 for PT100, 1000 for PT1000).
    @return Temperature in degrees Celsius, or None if @p r is outside the equation's domain.
    """
    disc = _CVD_A * _CVD_A - 4 * _CVD_B * (1 - r / r0)
    if disc < 0:
        return None
    return (-_CVD_A + math.sqrt(disc)) / (2 * _CVD_B)


class MAX31865:

    # Register addresses
    CONFIG_REG = 0x00
    RTD_MSB_REG = 0x01
    RTD_LSB_REG = 0x02
    HFAULT_MSB_REG = 0x03
    HFAULT_LSB_REG = 0x04
    LFAULT_MSB_REG = 0x05
    LFAULT_LSB_REG = 0x06
    FAULTSTAT_REG = 0x07

    # Configuration bits
    BIAS = 0x80
    MODE_AUTO = 0x40
    MODE_OFF = 0xBF
    ONE_SHOT = 0x20
    THREE_WIRE = 0x10
    TWO_FOUR_WIRE = 0xEF
    CLEAR_FAULT = 0xD3
    FAULT_STATUS = 0x02
    FILTER_50HZ = 0x01
    FILTER_60HZ = 0xFE

    def __init__(
        self,
        spi: SPI | SoftSPI,
        cs: Pin | int,
        wires: int = 2,
        filter_frequency: int = 60,
        rtd_rc: float = 0,
    ) -> None:

        self.spi = spi
        self.is_filt_50 = filter_frequency == 50
        self.is_odd_wire = wires == 3

        if isinstance(cs, Pin):
            self.cs = cs
        else:
            self.cs = Pin(cs, Pin.OUT)

        self.cs.value(1)

        if rtd_rc > 0:
            self.t_rc_delay = int(rtd_rc * 10.5 * 1000000) + 1000
        else:
            self.t_rc_delay = 2000

        # Configure wire count
        self.set_wires(self.is_odd_wire)

        # Configure mains frequency filter
        self.enable_50hz(self.is_filt_50)

    # -------------------------
    # SPI register operations
    # -------------------------

    def read_reg(self, reg: int) -> int:

        tx = bytearray([reg & 0x7F, reg & 0x7F])
        rx = bytearray(2)

        self.cs.value(0)
        try:
            self.spi.write_readinto(tx, rx)
        finally:
            self.cs.value(1)

        return rx[1]

    def write_reg(self, reg: int, value: int) -> None:

        tx = bytearray([reg | 0x80, value & 0xFF])

        self.cs.value(0)
        try:
            self.spi.write(tx)
        finally:
            self.cs.value(1)

    def update_reg(self, reg: int, mask: int, set_bits: bool = True) -> None:

        value = self.read_reg(reg)

        if set_bits:
            value |= mask
        else:
            value &= mask

        self.write_reg(reg, value)

    # -------------------------
    # Configuration
    # -------------------------

    def clear_fault(self) -> None:

        self.update_reg(self.CONFIG_REG, self.CLEAR_FAULT, False)

        self.update_reg(self.CONFIG_REG, self.FAULT_STATUS, True)

    def enable_bias(self, enable: bool = True) -> None:

        self.update_reg(self.CONFIG_REG, self.BIAS if enable else 0x7F, enable)

    def auto_convert(self, enable: bool = True) -> None:

        self.update_reg(
            self.CONFIG_REG, self.MODE_AUTO if enable else self.MODE_OFF, enable
        )

    def enable_50hz(self, enable: bool = True) -> None:

        self.update_reg(
            self.CONFIG_REG, self.FILTER_50HZ if enable else self.FILTER_60HZ, enable
        )

    def set_wires(self, three_wire: bool = True) -> None:

        self.update_reg(
            self.CONFIG_REG,
            self.THREE_WIRE if three_wire else self.TWO_FOUR_WIRE,
            three_wire,
        )

    # -------------------------
    # Fault register
    # -------------------------

    def read_fault(self) -> int:
        return self.read_reg(self.FAULTSTAT_REG)

    # -------------------------
    # RTD measurement
    # -------------------------

    def _conversion_us(self) -> int:
        # One-shot conversion time for the mains filter, plus the bias settling time
        return (62500 if self.is_filt_50 else 52000) + self.t_rc_delay

    def _read_rtd_result(self) -> int:
        msb = self.read_reg(self.RTD_MSB_REG)
        lsb = self.read_reg(self.RTD_LSB_REG)

        raw = (msb << 8) | lsb

        # MAX31865 RTD data occupies bits 15:1
        return raw >> 1

    def read_rtd(self) -> int:

        self.clear_fault()
        self.enable_bias(True)

        try:
            self.update_reg(self.CONFIG_REG, self.ONE_SHOT, True)

            time.sleep_us(self._conversion_us())

            return self._read_rtd_result()

        finally:
            self.enable_bias(False)

    async def read_rtd_async(self) -> int:
        """!
        @brief As read_rtd(), but yields to other uasyncio tasks during the conversion.
        @return Raw 15-bit RTD value.
        """
        self.clear_fault()
        self.enable_bias(True)

        try:
            self.update_reg(self.CONFIG_REG, self.ONE_SHOT, True)

            await asyncio.sleep_ms((self._conversion_us() + 999) // 1000)

            return self._read_rtd_result()

        finally:
            self.enable_bias(False)

    def read_resistance(self, rref: float = 430.0) -> float:

        raw = self.read_rtd()

        return (raw / 32768.0) * rref

    async def read_resistance_async(self, rref: float = 430.0) -> float:
        """!
        @brief As read_resistance(), but yields to other uasyncio tasks during the conversion.
        @param rref Reference resistor in ohms.
        @return RTD resistance in ohms.
        """
        raw = await self.read_rtd_async()

        return (raw / 32768.0) * rref
