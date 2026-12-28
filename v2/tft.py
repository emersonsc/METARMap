"""Experimental ST7796(S) SPI backend for the 320×480, write-only TFT.

Uses documented ST7796S/MIPI-DCS commands and the controller's reset defaults.
Panel-specific inversion and color order are configurable; verify on hardware.
No GPIO/SPI imports or pin claims occur until the device is opened.
"""
import logging
import sys
import time
from array import array

LOG = logging.getLogger(__name__)
NATIVE_SIZE = (320, 480)


def rgb565(image):
    """Convert an RGB image to big-endian RGB565 bytes (wire order)."""
    channels = iter(image.convert("RGB").tobytes())
    pixels = array("H", ((r >> 3) << 11 | (g >> 2) << 5 | (b >> 3)
                         for r, g, b in zip(channels, channels, channels)))
    if sys.byteorder == "little":
        pixels.byteswap()
    return pixels.tobytes()


class TFTDisplay:
    mode = "RGB"

    def __init__(self, settings, spi=None, gpio=None, sleep=time.sleep):
        from PIL import Image
        if spi is None:
            import spidev
            spi = spidev.SpiDev()
        if gpio is None:
            import RPi.GPIO as gpio
        self.spi, self.gpio, self.sleep = spi, gpio, sleep
        self.settings = settings
        self.rotation = settings["rotation"]
        self.size = NATIVE_SIZE[::-1] if self.rotation in (90, 270) else NATIVE_SIZE
        self.dc, self.reset = settings["dc"], settings["reset"]
        self.bl = settings["backlight_gpio"] if settings["backlight_control"] else None
        self.active_high = settings["backlight_active_high"]
        self.pins = []
        self.pwm = None
        self.closed = False
        try:
            gpio.setmode(gpio.BCM)
            for pin, initial in ((self.dc, gpio.LOW), (self.reset, gpio.HIGH)):
                gpio.setup(pin, gpio.OUT, initial=initial)
                self.pins.append(pin)
            if self.bl is not None:
                gpio.setup(self.bl, gpio.OUT, initial=gpio.LOW if self.active_high else gpio.HIGH)
                self.pins.append(self.bl)
                # Software PWM: never claim the WS281x hardware PWM channel.
                self.pwm = gpio.PWM(self.bl, settings["backlight_pwm_hz"])
                self.pwm.start(0 if self.active_high else 100)
            self.spi.open(0, settings["spi_cs"])
            self.spi.mode = 0
            self.spi.max_speed_hz = settings["spi_hz"]
            self.spi.bits_per_word = 8
            self._initialize()
            self.display(Image.new("RGB", self.size))
        except Exception:
            try:
                self.cleanup()
            except Exception:
                LOG.exception("Failed to release TFT resources after initialization error")
            raise

    def _write(self, data):
        # A bytes buffer allows spidev to split large frames efficiently.
        self.spi.writebytes2(data)

    def command(self, number, data=b""):
        self.gpio.output(self.dc, self.gpio.LOW)
        self._write(bytes((number,)))
        if data:
            self.gpio.output(self.dc, self.gpio.HIGH)
            self._write(data)

    def _initialize(self):
        self.gpio.output(self.reset, self.gpio.HIGH)
        self.sleep(.02)
        self.gpio.output(self.reset, self.gpio.LOW)
        self.sleep(.02)
        self.gpio.output(self.reset, self.gpio.HIGH)
        self.sleep(.15)
        self.command(0x01)  # software reset
        self.sleep(.15)
        self.command(0x11)  # sleep out
        self.sleep(.15)
        self.command(0x3A, b"\x55")  # RGB565
        self.command(0x36, bytes((0x40 | (0x08 if self.settings["tft_bgr"] else 0),)))
        self.command(0x21 if self.settings["tft_invert"] else 0x20)
        self.command(0x13)  # normal display mode
        self.command(0x29)  # display on
        self.sleep(.10)

    def display(self, image):
        from PIL import Image
        if image.size != self.size:
            raise ValueError(f"Expected TFT frame of size {self.size}")
        rotation = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180,
                    270: Image.Transpose.ROTATE_270}.get(self.rotation)
        if rotation is not None:
            image = image.transpose(rotation)
        w, h = NATIVE_SIZE
        self.command(0x2A, bytes((0, 0, (w - 1) >> 8, (w - 1) & 255)))
        self.command(0x2B, bytes((0, 0, (h - 1) >> 8, (h - 1) & 255)))
        self.command(0x2C, rgb565(image))

    def set_brightness(self, level):
        """Only drive BL when the installer explicitly enables a verified interface."""
        if self.pwm is not None:
            duty = max(0.0, min(1.0, level)) * 100
            self.pwm.ChangeDutyCycle(duty if self.active_high else 100 - duty)

    def cleanup(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.pwm is not None:
                try:
                    self.set_brightness(0)
                finally:
                    self.pwm.stop()
            if self.bl in self.pins:
                self.gpio.output(self.bl, self.gpio.LOW if self.active_high else self.gpio.HIGH)
        finally:
            try:
                self.spi.close()
            finally:
                if self.pins:
                    # Do not globally clear GPIO: the LED driver owns other pins.
                    self.gpio.cleanup(self.pins)
