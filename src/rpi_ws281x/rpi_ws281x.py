# Adafruit NeoPixel library port to the rpi_ws281x library.
# Author: Tony DiCola (tony@tonydicola.com), Jeremy Garff (jer@jers.net)
import atexit
from collections.abc import Sequence
from operator import index
from typing import Self, overload

import _rpi_ws281x as ws

_CLOSED = "The strip is closed"


class RGBW(int):
    def __new__(
        cls, r: int, g: int | None = None, b: int | None = None, w: int | None = None
    ) -> Self:
        if (g, b, w) == (None, None, None):
            return int.__new__(cls, r)
        else:
            if w is None:
                w = 0
            # A missing part is a TypeError, as in 5.0.0.
            return int.__new__(cls, (w << 24) | (r << 16) | (g << 8) | b)  # type: ignore[operator]

    @property
    def r(self) -> int:
        return (self >> 16) & 0xFF

    @property
    def g(self) -> int:
        return (self >> 8) & 0xFF

    @property
    def b(self) -> int:
        return (self) & 0xFF

    @property
    def w(self) -> int:
        return (self >> 24) & 0xFF


def Color(red: int, green: int, blue: int, white: int = 0) -> RGBW:
    """Convert the provided red, green, blue color to a 24-bit color value.
    Each color component should be a value 0-255 where 0 is the lowest intensity
    and 255 is the highest intensity.
    """
    return RGBW(red, green, blue, white)


class PixelStrip:
    def __init__(
        self,
        num: int,
        pin: int,
        freq_hz: int = 800000,
        dma: int = 10,
        invert: bool = False,
        brightness: int = 255,
        channel: int = 0,
        strip_type: int | list[int] | None = None,
        gamma: Sequence[int] | None = None,
    ) -> None:
        """Class to represent a SK6812/WS281x LED display.  Num should be the
        number of pixels in the display, and pin should be the GPIO pin connected
        to the display signal line (must be a PWM pin like 18!).  Optional
        parameters are freq, the frequency of the display signal in hertz (default
        800khz), dma, the DMA channel to use (default 10), invert, a boolean
        specifying if the signal line should be inverted (default False), and
        channel, the PWM channel to use (defaults to 0).
        """

        if gamma is None:
            # Support gamma in place of strip_type for back-compat with
            # previous version of forked library
            if type(strip_type) is list and len(strip_type) == 256:
                gamma = strip_type
                strip_type = None
            else:
                gamma = list(range(256))

        if strip_type is None:
            strip_type = ws.WS2811_STRIP_GRB

        # Create ws2811_t structure and fill in parameters. close() keeps it in
        # _struct, and takes it from _leds.
        self._closed = False
        self._struct = ws.new_ws2811_t()
        self._leds: ws.ws2811_t | None = self._struct

        # Initialize the channels to zero
        for channum in range(2):
            chan = ws.ws2811_channel_get(self._struct, channum)
            ws.ws2811_channel_t_count_set(chan, 0)
            ws.ws2811_channel_t_gpionum_set(chan, 0)
            ws.ws2811_channel_t_invert_set(chan, 0)
            ws.ws2811_channel_t_brightness_set(chan, 0)

        # Initialize the channel in use
        used = ws.ws2811_channel_get(self._struct, channel)
        self._channel: ws.ws2811_channel_t | None = used

        ws.ws2811_channel_t_gamma_set(used, gamma)
        ws.ws2811_channel_t_count_set(used, num)
        ws.ws2811_channel_t_gpionum_set(used, pin)
        ws.ws2811_channel_t_invert_set(used, 0 if not invert else 1)
        ws.ws2811_channel_t_brightness_set(used, brightness)
        ws.ws2811_channel_t_strip_type_set(used, strip_type)  # type: ignore[arg-type]

        # Initialize the controller
        ws.ws2811_t_freq_set(self._struct, freq_hz)
        ws.ws2811_t_dmanum_set(self._struct, dma)

        self.size = num

        # Substitute for __del__, traps an exit condition and cleans up properly
        atexit.register(self._cleanup)

    def _open_channel(self) -> ws.ws2811_channel_t:
        channel = self._channel
        if channel is None:
            raise RuntimeError(_CLOSED)
        return channel

    @overload
    def __getitem__(self, pos: int) -> int: ...

    @overload
    def __getitem__(self, pos: slice) -> list[int]: ...

    def __getitem__(self, pos: int | slice) -> int | list[int]:
        """Return the 24-bit RGB color value at the provided position or slice
        of positions.
        """
        # Handle if a slice of positions are passed in by grabbing all the values
        # and returning them in a list.
        channel = self._channel
        if channel is None:
            raise RuntimeError(_CLOSED)
        if isinstance(pos, slice):
            return [
                ws.ws2811_led_get(channel, n) for n in range(*pos.indices(self.size))
            ]
        # Else assume the passed in value is a number to the position.
        else:
            return ws.ws2811_led_get(channel, pos)

    def __setitem__(self, pos: int | slice, value: int) -> int | None:
        """Set the 24-bit RGB color value at the provided position or slice of
        positions.
        """
        # Handle if a slice of positions are passed in by setting the appropriate
        # LED data values to the provided value.
        channel = self._channel
        if channel is None:
            raise RuntimeError(_CLOSED)
        if isinstance(pos, slice):
            for n in range(*pos.indices(self.size)):
                ws.ws2811_led_set(channel, n, value)
        # Else assume the passed in value is a number to the position.
        else:
            return ws.ws2811_led_set(channel, pos, value)

    def __len__(self) -> int:
        channel = self._channel
        if channel is None:
            return index(self.size)
        return ws.ws2811_channel_t_count_get(channel)

    @property
    def buffer(self) -> memoryview:
        """The LED memory: a writable memoryview with one unsigned 32-bit item
        for each LED, 0xWWRRGGBB. numpy.asarray(strip.buffer) shares the memory.
        Call show() to send it. begin() a second time makes a new buffer.
        """
        return ws.led_buffer(self._open_channel())

    @property
    def closed(self) -> bool:
        """True once close() has been called."""
        return self._closed

    def close(self) -> None:
        """Turn the hardware off and release it. Safe to call at any time, and
        more than once. A strip that is still open at exit is closed then.
        """
        self._closed = True
        # No new call starts from here on.
        self._leds = None
        self._channel = None
        # Waits for a frame that is going out, also in a second caller.
        ws.ws2811_fini(self._struct)
        atexit.unregister(self._cleanup)

    def _cleanup(self) -> None:
        # The name 5.0.0 had for close().
        self.close()

    def setGamma(self, gamma: list[int]) -> None:
        channel = self._open_channel()
        if type(gamma) is list and len(gamma) == 256:
            ws.ws2811_channel_t_gamma_set(channel, gamma)

    def begin(self) -> None:
        """Initialize library, must be called once before other functions are
        called.
        """

        leds = self._leds
        if leds is None:
            raise RuntimeError(_CLOSED)
        resp = ws.ws2811_init(leds)
        if self._closed:
            # Another thread closed the strip while it began.
            ws.ws2811_fini(leds)
            raise RuntimeError(_CLOSED)
        if resp != 0:
            str_resp = ws.ws2811_get_return_t_str(resp)
            raise RuntimeError(f"ws2811_init failed with code {resp} ({str_resp})")

    def show(self) -> None:
        """Update the display with the data from the LED buffer."""
        # Read once: another thread may close the strip.
        leds = self._leds
        if leds is None:
            raise RuntimeError(_CLOSED)
        resp = ws.ws2811_render(leds)
        if resp != 0:
            str_resp = ws.ws2811_get_return_t_str(resp)
            raise RuntimeError(f"ws2811_render failed with code {resp} ({str_resp})")

    def setPixelColor(self, n: int, color: int) -> None:
        """Set LED at position n to the provided 24-bit color value (in RGB order)."""
        self[n] = color

    def setPixelColorRGB(
        self, n: int, red: int, green: int, blue: int, white: int = 0
    ) -> None:
        """Set LED at position n to the provided red, green, and blue color.
        Each color component should be a value from 0 to 255 (where 0 is the
        lowest intensity and 255 is the highest intensity).
        """
        self.setPixelColor(n, Color(red, green, blue, white))

    def getBrightness(self) -> int:
        return ws.ws2811_channel_t_brightness_get(self._open_channel())

    def setBrightness(self, brightness: int) -> None:
        """Scale each LED in the buffer by the provided brightness.  A brightness
        of 0 is the darkest and 255 is the brightest.
        """
        ws.ws2811_channel_t_brightness_set(self._open_channel(), brightness)

    def getPixels(self) -> list[int]:
        """Return an object which allows access to the LED display data as if
        it were a sequence of 24-bit RGB values.
        """
        return self[:]

    def numPixels(self) -> int:
        """Return the number of pixels in the display."""
        return len(self)

    def getPixelColor(self, n: int) -> int:
        """Get the 24-bit RGB color value for the LED at position n."""
        return self[n]

    def getPixelColorRGB(self, n: int) -> RGBW:
        return RGBW(self[n])

    def getPixelColorRGBW(self, n: int) -> RGBW:
        return RGBW(self[n])


# Shim for back-compatibility
class Adafruit_NeoPixel(PixelStrip):
    pass
