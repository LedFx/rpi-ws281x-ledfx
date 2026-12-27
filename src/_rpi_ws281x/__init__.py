"""The low-level functions of rpi_ws281x 5.0.0, which SWIG made there.

The names, arguments, results and error texts are the same. The settings are
kept in Python, and ws2811_init makes a NativeStrip from them (see _native).
"""

import ctypes
import numbers
import operator
import threading

from . import _native
from ._native import ChannelSettings, NativeStrip

WS2811_TARGET_FREQ = 800000

# 4 color strips: R, G, B and W, by the order they are sent in.
SK6812_STRIP_RGBW = 0x18100800
SK6812_STRIP_RBGW = 0x18100008
SK6812_STRIP_GRBW = 0x18081000
SK6812_STRIP_GBRW = 0x18080010
SK6812_STRIP_BRGW = 0x18001008
SK6812_STRIP_BGRW = 0x18000810
SK6812_SHIFT_WMASK = -0x10000000  # 0xf0000000 as a C int

# 3 color strips.
WS2811_STRIP_RGB = 0x00100800
WS2811_STRIP_RBG = 0x00100008
WS2811_STRIP_GRB = 0x00081000
WS2811_STRIP_GBR = 0x00080010
WS2811_STRIP_BRG = 0x00001008
WS2811_STRIP_BGR = 0x00000810

WS2812_STRIP = WS2811_STRIP_GRB
SK6812_STRIP = WS2811_STRIP_GRB
SK6812W_STRIP = SK6812_STRIP_GRBW

WS2811_SUCCESS = 0
WS2811_ERROR_GENERIC = -1
WS2811_ERROR_OUT_OF_MEMORY = -2
WS2811_ERROR_HW_NOT_SUPPORTED = -3
WS2811_ERROR_MEM_LOCK = -4
WS2811_ERROR_MMAP = -5
WS2811_ERROR_MAP_REGISTERS = -6
WS2811_ERROR_GPIO_INIT = -7
WS2811_ERROR_PWM_SETUP = -8
WS2811_ERROR_MAILBOX_DEVICE = -9
WS2811_ERROR_DMA = -10
WS2811_ERROR_ILLEGAL_GPIO = -11
WS2811_ERROR_PCM_SETUP = -12
WS2811_ERROR_SPI_SETUP = -13
WS2811_ERROR_SPI_TRANSFER = -14
# As in 5.0.0, where SWIG read the C enum this way.
WS2811_RETURN_STATE_COUNT = -13

_NOT_BEGUN = -100
_NOT_BEGUN_TEXT = "Call begin() first"
_CLOSED_TEXT = "The strip is closed"
_IDENTITY = bytes(range(256))

# The C types of SWIG's argument errors.
_INT_MIN = -(2**31)
_INT_MAX = 2**31 - 1
_RANGES = {
    "int": (_INT_MIN, _INT_MAX),
    "uint8_t": (0, 0xFF),
    "uint32_t": (0, 0xFFFFFFFF),
    "ws2811_return_t": (_INT_MIN, _INT_MAX),
}


def _argument_error(function: str, argument: int, ctype: str) -> str:
    return f"in method '{function}', argument {argument} of type '{ctype}'"


def _integer(value: object, function: str, argument: int, ctype: str) -> int:
    """An argument as an int that fits the C type. Anything with __index__ will do."""
    try:
        number = operator.index(value)  # type: ignore[arg-type]
    except TypeError:
        raise TypeError(_argument_error(function, argument, ctype)) from None
    low, high = _RANGES[ctype]
    if not low <= number <= high:
        raise OverflowError(_argument_error(function, argument, ctype))
    return number


def _gamma_table(values: object) -> bytes:
    """A sequence of 256 integers, as the table the library takes."""
    if isinstance(values, dict) or not hasattr(type(values), "__getitem__"):
        raise TypeError("Expecting a sequence")
    if len(values) != 256:  # type: ignore[arg-type]
        raise ValueError("Sequence size mismatch")
    try:
        # Only the low 8 bits of a value count.
        return bytes(
            operator.index(values[i]) & 0xFF  # type: ignore[index]
            for i in range(256)
        )
    except TypeError:
        raise ValueError("Expecting a sequence of floats") from None


class ws2811_channel_t:
    """One of the two channels of a ws2811_t."""

    def __init__(self, number: int) -> None:
        self._number = number
        self._count = 0
        self._gpionum = 0
        self._invert = 0
        self._brightness = 0
        self._strip_type = 0
        self._gamma = _IDENTITY
        # ws2811_set_custom_gamma_factor only changes a table that exists.
        self._has_gamma = False
        # The ws2811_t's NativeStrip, for brightness and gamma.
        self._native: NativeStrip | None = None
        # The LED memory and its address, from ws2811_init to ws2811_fini.
        self._leds: memoryview | None = None
        self._address: int | None = None
        # Why there is no LED memory.
        self._why = _NOT_BEGUN_TEXT

    def _settings(self) -> ChannelSettings:
        return ChannelSettings(
            gpio=self._gpionum,
            invert=bool(self._invert),
            count=self._count,
            strip_type=self._strip_type,
            brightness=self._brightness,
            gamma=self._gamma,
        )

    def _set_gamma(self, table: bytes) -> None:
        self._gamma = table
        self._has_gamma = True
        native = self._native
        if native is not None:
            native.set_gamma(self._number, table)


class ws2811_t:
    """The settings of a strip, and the NativeStrip made from them."""

    def __init__(self) -> None:
        self._freq = 0
        self._dmanum = 0
        # A channel holds no reference back, so that no cycle keeps a strip.
        self._channels = (ws2811_channel_t(0), ws2811_channel_t(1))
        self._native: NativeStrip | None = None
        # For ws2811_init and ws2811_fini. Not held during a render. Reentrant,
        # for a signal handler that closes the strip.
        self._lock = threading.RLock()


def _strip(value: object, function: str) -> ws2811_t:
    if not isinstance(value, ws2811_t):
        raise TypeError(_argument_error(function, 1, "ws2811_t *"))
    return value


def _channel(value: object, function: str) -> ws2811_channel_t:
    if not isinstance(value, ws2811_channel_t):
        raise TypeError(_argument_error(function, 1, "ws2811_channel_t *"))
    return value


def new_ws2811_t() -> ws2811_t:
    return ws2811_t()


def delete_ws2811_t(ws: ws2811_t) -> None:
    _strip(ws, "delete_ws2811_t")
    ws2811_fini(ws)


def ws2811_channel_get(ws: ws2811_t, channelnum: int) -> ws2811_channel_t:
    _strip(ws, "ws2811_channel_get")
    number = _integer(channelnum, "ws2811_channel_get", 2, "int")
    if number not in (0, 1):
        raise IndexError("there are two channels, 0 and 1")
    return ws._channels[number]


def ws2811_t_freq_get(ws: ws2811_t) -> int:
    return _strip(ws, "ws2811_t_freq_get")._freq


def ws2811_t_freq_set(ws: ws2811_t, freq: int) -> None:
    _strip(ws, "ws2811_t_freq_set")
    ws._freq = _integer(freq, "ws2811_t_freq_set", 2, "uint32_t")


def ws2811_t_dmanum_get(ws: ws2811_t) -> int:
    return _strip(ws, "ws2811_t_dmanum_get")._dmanum


def ws2811_t_dmanum_set(ws: ws2811_t, dmanum: int) -> None:
    _strip(ws, "ws2811_t_dmanum_set")
    ws._dmanum = _integer(dmanum, "ws2811_t_dmanum_set", 2, "int")


def ws2811_channel_t_count_get(channel: ws2811_channel_t) -> int:
    return _channel(channel, "ws2811_channel_t_count_get")._count


def ws2811_channel_t_count_set(channel: ws2811_channel_t, count: int) -> None:
    name = "ws2811_channel_t_count_set"
    _channel(channel, name)._count = _integer(count, name, 2, "int")


def ws2811_channel_t_gpionum_get(channel: ws2811_channel_t) -> int:
    return _channel(channel, "ws2811_channel_t_gpionum_get")._gpionum


def ws2811_channel_t_gpionum_set(channel: ws2811_channel_t, gpionum: int) -> None:
    name = "ws2811_channel_t_gpionum_set"
    _channel(channel, name)._gpionum = _integer(gpionum, name, 2, "int")


def ws2811_channel_t_invert_get(channel: ws2811_channel_t) -> int:
    return _channel(channel, "ws2811_channel_t_invert_get")._invert


def ws2811_channel_t_invert_set(channel: ws2811_channel_t, invert: int) -> None:
    name = "ws2811_channel_t_invert_set"
    _channel(channel, name)._invert = _integer(invert, name, 2, "int")


def ws2811_channel_t_brightness_get(channel: ws2811_channel_t) -> int:
    return _channel(channel, "ws2811_channel_t_brightness_get")._brightness


def ws2811_channel_t_brightness_set(channel: ws2811_channel_t, brightness: int) -> None:
    name = "ws2811_channel_t_brightness_set"
    _channel(channel, name)
    channel._brightness = _integer(brightness, name, 2, "uint8_t")
    native = channel._native
    if native is not None:
        native.set_brightness(channel._number, channel._brightness)


def ws2811_channel_t_strip_type_get(channel: ws2811_channel_t) -> int:
    return _channel(channel, "ws2811_channel_t_strip_type_get")._strip_type


def ws2811_channel_t_strip_type_set(channel: ws2811_channel_t, strip_type: int) -> None:
    name = "ws2811_channel_t_strip_type_set"
    _channel(channel, name)._strip_type = _integer(strip_type, name, 2, "int")


def ws2811_channel_t_gamma_get(channel: ws2811_channel_t) -> list[int]:
    return list(_channel(channel, "ws2811_channel_t_gamma_get")._gamma)


def ws2811_channel_t_gamma_set(channel: ws2811_channel_t, gamma: object) -> None:
    _channel(channel, "ws2811_channel_t_gamma_set")._set_gamma(_gamma_table(gamma))


def ws2811_channel_t_leds_get(channel: ws2811_channel_t) -> int | None:
    """The address of the LED memory."""
    return _channel(channel, "ws2811_channel_t_leds_get")._address


def led_buffer(channel: ws2811_channel_t) -> memoryview:
    """The LED memory, one 0xWWRRGGBB item for each LED. New here."""
    leds = _channel(channel, "led_buffer")._leds
    if leds is None:
        raise RuntimeError(channel._why)
    # A view of its own, so that releasing it leaves ours.
    return memoryview(leds)


def ws2811_led_get(channel: ws2811_channel_t, lednum: int) -> int:
    # Short, as it may be called for every LED of every frame.
    try:
        if lednum >= 0:
            return channel._leds[lednum]  # type: ignore[index]
    except (AttributeError, TypeError, ValueError, IndexError, OverflowError):
        pass
    name = "ws2811_led_get"
    _channel(channel, name)
    number = _integer(lednum, name, 2, "int")
    leds = channel._leds
    if leds is None:
        raise RuntimeError(channel._why)
    return leds[number] if 0 <= number < len(leds) else 0xFFFFFFFF


def ws2811_led_set(channel: ws2811_channel_t, lednum: int, color: int) -> int:
    # Short, as it may be called for every LED of every frame. The memoryview
    # refuses what isn't a 32-bit unsigned integer.
    try:
        if lednum >= 0:
            channel._leds[lednum] = color  # type: ignore[index]
            return 0
    except (AttributeError, TypeError, ValueError, IndexError, OverflowError):
        pass
    name = "ws2811_led_set"
    _channel(channel, name)
    number = _integer(lednum, name, 2, "int")
    value = _integer(color, name, 3, "uint32_t")
    leds = channel._leds
    if leds is None:
        raise RuntimeError(channel._why)
    if not 0 <= number < len(leds):
        return -1
    leds[number] = value
    return 0


def _end(ws: ws2811_t, why: str) -> None:
    """Close the NativeStrip, if there is one. Takes ws._lock as held."""
    native = ws._native
    if native is None:
        return
    for channel in ws._channels:
        if channel._leds is not None:
            channel._leds = None
            channel._address = None
            channel._why = why
    native.close()


def ws2811_init(ws: ws2811_t) -> int:
    _strip(ws, "ws2811_init")
    with ws._lock:
        # 5.0.0 could begin again. Release what the last time took.
        _end(ws, _NOT_BEGUN_TEXT)
        native = NativeStrip(
            ws._freq, ws._dmanum, [c._settings() for c in ws._channels]
        )
        code = native.begin()
        ws._native = native if code == WS2811_SUCCESS else None
        for channel in ws._channels:
            channel._native = ws._native
            if code == WS2811_SUCCESS:
                channel._leds = native.leds(channel._number)
                channel._address = native.address(channel._number)
                # What the library fills in.
                channel._strip_type = channel._strip_type or WS2811_STRIP_RGB
                channel._has_gamma = True
            else:
                channel._why = _NOT_BEGUN_TEXT
        return code


def ws2811_fini(ws: ws2811_t) -> None:
    _strip(ws, "ws2811_fini")
    with ws._lock:
        _end(ws, _CLOSED_TEXT)


def ws2811_render(ws: ws2811_t) -> int:
    native = _strip(ws, "ws2811_render")._native
    return _NOT_BEGUN if native is None else native.render()


def ws2811_wait(ws: ws2811_t) -> int:
    native = _strip(ws, "ws2811_wait")._native
    return _NOT_BEGUN if native is None else native.wait()


def ws2811_get_return_t_str(state: int) -> str:
    return _native.error_text(
        _integer(state, "ws2811_get_return_t_str", 1, "ws2811_return_t")
    )


def ws2811_set_custom_gamma_factor(ws: ws2811_t, gamma_factor: float) -> None:
    name = "ws2811_set_custom_gamma_factor"
    _strip(ws, name)
    if not isinstance(gamma_factor, numbers.Real):
        raise TypeError(_argument_error(name, 2, "double"))
    factor = float(gamma_factor)
    if factor > 0:
        # The library's arithmetic, which divides in single precision.
        table = bytes(
            int(ctypes.c_float(value / 255).value ** factor * 255 + 0.5) & 0xFF
            for value in range(256)
        )
    else:
        table = _IDENTITY
    for channel in ws._channels:
        if channel._has_gamma:
            channel._set_gamma(table)


__all__ = [
    "SK6812W_STRIP",
    "SK6812_SHIFT_WMASK",
    "SK6812_STRIP",
    "SK6812_STRIP_BGRW",
    "SK6812_STRIP_BRGW",
    "SK6812_STRIP_GBRW",
    "SK6812_STRIP_GRBW",
    "SK6812_STRIP_RBGW",
    "SK6812_STRIP_RGBW",
    "WS2811_ERROR_DMA",
    "WS2811_ERROR_GENERIC",
    "WS2811_ERROR_GPIO_INIT",
    "WS2811_ERROR_HW_NOT_SUPPORTED",
    "WS2811_ERROR_ILLEGAL_GPIO",
    "WS2811_ERROR_MAILBOX_DEVICE",
    "WS2811_ERROR_MAP_REGISTERS",
    "WS2811_ERROR_MEM_LOCK",
    "WS2811_ERROR_MMAP",
    "WS2811_ERROR_OUT_OF_MEMORY",
    "WS2811_ERROR_PCM_SETUP",
    "WS2811_ERROR_PWM_SETUP",
    "WS2811_ERROR_SPI_SETUP",
    "WS2811_ERROR_SPI_TRANSFER",
    "WS2811_RETURN_STATE_COUNT",
    "WS2811_STRIP_BGR",
    "WS2811_STRIP_BRG",
    "WS2811_STRIP_GBR",
    "WS2811_STRIP_GRB",
    "WS2811_STRIP_RBG",
    "WS2811_STRIP_RGB",
    "WS2811_SUCCESS",
    "WS2811_TARGET_FREQ",
    "WS2812_STRIP",
    "delete_ws2811_t",
    "led_buffer",
    "new_ws2811_t",
    "ws2811_channel_get",
    "ws2811_channel_t_brightness_get",
    "ws2811_channel_t_brightness_set",
    "ws2811_channel_t_count_get",
    "ws2811_channel_t_count_set",
    "ws2811_channel_t_gamma_get",
    "ws2811_channel_t_gamma_set",
    "ws2811_channel_t_gpionum_get",
    "ws2811_channel_t_gpionum_set",
    "ws2811_channel_t_invert_get",
    "ws2811_channel_t_invert_set",
    "ws2811_channel_t_leds_get",
    "ws2811_channel_t_strip_type_get",
    "ws2811_channel_t_strip_type_set",
    "ws2811_fini",
    "ws2811_get_return_t_str",
    "ws2811_init",
    "ws2811_led_get",
    "ws2811_led_set",
    "ws2811_render",
    "ws2811_set_custom_gamma_factor",
    "ws2811_t_dmanum_get",
    "ws2811_t_dmanum_set",
    "ws2811_t_freq_get",
    "ws2811_t_freq_set",
    "ws2811_wait",
]
