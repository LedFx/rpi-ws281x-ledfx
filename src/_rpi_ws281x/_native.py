"""The C shim (src/shim/rpiws.c), loaded with ctypes.

ctypes releases the GIL while the C code runs.
"""

import ctypes
import weakref
from array import array
from collections.abc import Sequence
from ctypes import c_char_p, c_int, c_uint32, c_void_p
from dataclasses import dataclass
from pathlib import Path

# The name, result and arguments of each function in the library.
_FUNCTIONS = (
    ("rpiws_create", c_void_p, (c_uint32, c_int)),
    ("rpiws_configure", c_int, (c_void_p, *(c_int,) * 6, c_char_p)),
    ("rpiws_init", c_int, (c_void_p,)),
    ("rpiws_render", c_int, (c_void_p,)),
    ("rpiws_wait", c_int, (c_void_p,)),
    ("rpiws_set_brightness", c_int, (c_void_p, c_int, c_int)),
    ("rpiws_set_gamma", c_int, (c_void_p, c_int, c_char_p)),
    ("rpiws_fini", None, (c_void_p,)),
    ("rpiws_destroy", None, (c_void_p,)),
    ("rpiws_leds", c_void_p, (c_void_p, c_int)),
    ("rpiws_led_count", c_int, (c_void_p, c_int)),
    ("rpiws_error_text", c_char_p, (c_int,)),
)

_CHANNELS = 2
_GAMMA_SIZE = 256
_INVALID_SETTING = -102


def load(path: Path) -> ctypes.CDLL:
    """Load the library and declare its functions."""
    try:
        loaded = ctypes.CDLL(str(path))
        for name, result, arguments in _FUNCTIONS:
            function = getattr(loaded, name)
            function.restype = result
            function.argtypes = arguments
    except (OSError, AttributeError) as error:
        raise ImportError(f"cannot load {path}: {error}") from error
    return loaded


library: ctypes.CDLL = load(Path(__file__).with_name("libws281x.so"))


@dataclass(frozen=True)
class ChannelSettings:
    """What one of the two channels drives. A count of 0 leaves it unused."""

    gpio: int
    invert: bool
    count: int
    strip_type: int
    brightness: int
    gamma: bytes


def error_text(code: int) -> str:
    """The text for a result code, or "" for a code nobody knows."""
    return library.rpiws_error_text(code).decode("ascii")


class NativeStrip:
    """A strip of the C shim. It can begin once, and close any number of times."""

    def __init__(
        self, freq_hz: int, dma: int, channels: Sequence[ChannelSettings]
    ) -> None:
        self._library = library
        self._strip = self._library.rpiws_create(freq_hz, dma)
        if not self._strip:
            raise MemoryError
        # Frees the C strip when nothing uses it any more, views included. Not at
        # exit, when a thread may still be in a call.
        finalizer = weakref.finalize(self, self._library.rpiws_destroy, self._strip)
        finalizer.atexit = False
        self._refused = 0
        for number, settings in enumerate(channels):
            self._refused = self._refused or self._configure(number, settings)

    def _configure(self, number: int, settings: ChannelSettings) -> int:
        if len(settings.gamma) != _GAMMA_SIZE:
            return _INVALID_SETTING
        return self._library.rpiws_configure(
            self._strip,
            number,
            settings.gpio,
            settings.invert,
            settings.count,
            settings.strip_type,
            settings.brightness,
            settings.gamma,
        )

    def begin(self) -> int:
        """Start the hardware. A strip that failed to begin is closed."""
        if self._refused:
            self.close()
            return self._refused
        return self._library.rpiws_init(self._strip)

    def render(self) -> int:
        """Send the LED memory to the strip."""
        return self._library.rpiws_render(self._strip)

    def wait(self) -> int:
        """Wait until the last frame has gone out."""
        return self._library.rpiws_wait(self._strip)

    def set_brightness(self, channel: int, value: int) -> int:
        return self._library.rpiws_set_brightness(self._strip, channel, value)

    def set_gamma(self, channel: int, gamma: bytes) -> int:
        if len(gamma) != _GAMMA_SIZE:
            return _INVALID_SETTING
        return self._library.rpiws_set_gamma(self._strip, channel, gamma)

    def close(self) -> None:
        """Release the hardware. The LED memory stays."""
        self._library.rpiws_fini(self._strip)

    def address(self, channel: int) -> int | None:
        """Where the LED memory of a channel is."""
        return self._library.rpiws_leds(self._strip, channel)

    def leds(self, channel: int) -> memoryview:
        """The LED memory of a channel, one 0xWWRRGGBB item for each LED."""
        if not 0 <= channel < _CHANNELS:
            raise IndexError("there are two channels, 0 and 1")
        count = self._library.rpiws_led_count(self._strip, channel)
        if not count:
            return memoryview(array("I"))
        address = self._library.rpiws_leds(self._strip, channel)
        block = (c_uint32 * count).from_address(address)
        # Every view holds the block, and the block holds the C strip.
        block._owner = self
        return memoryview(block).cast("B").cast("I")
