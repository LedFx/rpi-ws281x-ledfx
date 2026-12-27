"""PixelStrip on the fake hardware.

The first six tests are rpi_ws281x 5.0.0's. They use pin 18 here, as pin 20
drives nothing on the real library.
"""

import atexit
import gc
import importlib
import importlib.metadata
import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from conftest import Fake
from test_shim import sent

import rpi_ws281x
from rpi_ws281x import RGBW, Adafruit_NeoPixel, Color, PixelStrip, ws

CLOSED_TEXT = "The strip is closed"
NOT_BEGUN_TEXT = r"^Call begin\(\) first$"


@pytest.fixture
def make(fake: Fake) -> Iterator[Callable[..., PixelStrip]]:
    """Make strips, and close them when the test ends."""
    strips: list[PixelStrip] = []

    def make(num: int = 10, pin: int = 18, *args: Any, **kwargs: Any) -> PixelStrip:
        strips.append(PixelStrip(num, pin, *args, **kwargs))
        return strips[-1]

    yield make
    for strip in strips:
        strip.close()
    assert fake.maps == 0
    assert fake.torn_frames == 0


@pytest.fixture
def begun(make: Callable[..., PixelStrip]) -> PixelStrip:
    strip = make()
    strip.begin()
    return strip


def shown(fake: Fake, strip: PixelStrip, gpio: int = 18) -> list[int]:
    """Show a frame. Its color bytes, as sent."""
    strip.show()
    assert ws.ws2811_wait(strip._leds) == 0
    return sent(fake, gpio, 3 * len(strip))


def test_setup(make: Callable[..., PixelStrip]) -> None:
    make().begin()


def test_setup_init_fail(fake: Fake, make: Callable[..., PixelStrip]) -> None:
    fake.fail("mbox_open")
    strip = make()
    with pytest.raises(RuntimeError) as error:
        strip.begin()
    assert str(error.value) == (
        "ws2811_init failed with code -9 (Failed to create mailbox device)"
    )


def test_num_pixels(begun: PixelStrip) -> None:
    assert len(begun[:]) == 10
    assert len(begun) == 10
    assert begun.numPixels() == 10
    assert begun.getPixels() == [0] * 10


def test_set_pixel(begun: PixelStrip) -> None:
    begun[0] = RGBW(255, 0, 0)
    assert begun[0] == begun.getPixelColor(0)
    assert begun[0] == RGBW(255, 0, 0)
    assert begun.getPixelColorRGB(0) == RGBW(255, 0, 0)
    assert begun.getPixelColorRGBW(0) == RGBW(255, 0, 0)
    assert begun.getPixelColorRGBW(0).r == 255


def test_set_multiple(begun: PixelStrip) -> None:
    begun[:] = RGBW(255, 0, 0)
    assert begun[:] == [RGBW(255, 0, 0)] * 10


def test_set_odd(begun: PixelStrip) -> None:
    begun[::2] = RGBW(255, 0, 0)
    assert begun[:] == [RGBW(255, 0, 0), RGBW(0, 0, 0)] * 5


def test_show_sends_the_pixels(fake: Fake, make: Callable[..., PixelStrip]) -> None:
    strip = make(3)
    strip.begin()
    strip.setPixelColor(0, Color(0x10, 0x20, 0x30))
    strip.setPixelColorRGB(1, 1, 2, 3)
    strip[2] = 0x00FF00

    assert shown(fake, strip) == [0x20, 0x10, 0x30, 2, 1, 3, 0xFF, 0, 0]


def test_second_channel(fake: Fake) -> None:
    strip = Adafruit_NeoPixel(1, 13, channel=1)
    strip.begin()
    strip[0] = 0x102030
    assert shown(fake, strip, gpio=13) == [0x20, 0x10, 0x30]
    strip.close()


def test_brightness_and_gamma(fake: Fake, make: Callable[..., PixelStrip]) -> None:
    inverse = [255 - value for value in range(256)]
    strip = make(1, brightness=127, strip_type=inverse)  # a gamma, as in 5.0.0
    assert strip.getBrightness() == 127
    strip.begin()
    strip[0] = 0x402010
    assert shown(fake, strip) == [255 - 0x10, 255 - 0x20, 255 - 0x08]

    strip.setBrightness(255)
    strip.setGamma(list(range(256)))
    assert strip.getBrightness() == 255
    assert shown(fake, strip) == [0x20, 0x40, 0x10]

    strip.setGamma(tuple(inverse))  # ignored: not a list
    strip.setGamma(inverse[:5])
    assert shown(fake, strip) == [0x20, 0x40, 0x10]


def test_settings_before_begin(fake: Fake, make: Callable[..., PixelStrip]) -> None:
    strip = make(1)
    strip.setBrightness(127)
    strip.setGamma([value // 2 for value in range(256)])
    strip.begin()
    strip[0] = 0x808080
    assert shown(fake, strip) == [0x20, 0x20, 0x20]


def test_gamma_keeps_the_low_bits(fake: Fake, make: Callable[..., PixelStrip]) -> None:
    strip = make(1, gamma=[0x300 + value for value in range(256)])
    strip.begin()
    strip[0] = 0x102030
    assert shown(fake, strip) == [0x20, 0x10, 0x30]


BEFORE_BEGIN: dict[str, Callable[[PixelStrip], object]] = {
    "get": lambda s: s[0],
    "slice": lambda s: s[:],
    "set": lambda s: s.__setitem__(0, 1),
    "set slice": lambda s: s.__setitem__(slice(None), 1),
    "setPixelColor": lambda s: s.setPixelColor(0, 1),
    "buffer": lambda s: s.buffer,
}


@pytest.mark.parametrize("call", BEFORE_BEGIN)
def test_before_begin(make: Callable[..., PixelStrip], call: str) -> None:
    with pytest.raises(RuntimeError, match=NOT_BEGUN_TEXT):
        BEFORE_BEGIN[call](make())


def test_show_before_begin(make: Callable[..., PixelStrip]) -> None:
    with pytest.raises(RuntimeError) as error:
        make().show()
    assert str(error.value) == (
        "ws2811_render failed with code -100 (The strip has not begun)"
    )


AFTER_CLOSE: dict[str, Callable[[PixelStrip], object]] = {
    **BEFORE_BEGIN,
    "show": lambda s: s.show(),
    "begin": lambda s: s.begin(),
    "getPixels": lambda s: s.getPixels(),
    "getPixelColor": lambda s: s.getPixelColor(0),
    "getPixelColorRGB": lambda s: s.getPixelColorRGB(0),
    "getPixelColorRGBW": lambda s: s.getPixelColorRGBW(0),
    "setPixelColorRGB": lambda s: s.setPixelColorRGB(0, 1, 2, 3),
    "getBrightness": lambda s: s.getBrightness(),
    "setBrightness": lambda s: s.setBrightness(1),
    "setGamma": lambda s: s.setGamma([1]),
}


@pytest.mark.parametrize("call", AFTER_CLOSE)
@pytest.mark.parametrize("begin", [True, False])
def test_after_close(make: Callable[..., PixelStrip], begin: bool, call: str) -> None:
    strip = make()
    if begin:
        strip.begin()
    assert not strip.closed

    strip.close()
    strip.close()
    strip._cleanup()

    assert strip.closed
    assert (len(strip), strip.numPixels(), strip.size) == (10, 10, 10)
    with pytest.raises(RuntimeError, match=f"^{CLOSED_TEXT}$"):
        AFTER_CLOSE[call](strip)


def test_cleanup_closes(fake: Fake, begun: PixelStrip) -> None:
    begun._cleanup()
    assert begun.closed
    assert fake.maps == 0


def test_an_application_may_handle_exit_itself(begun: PixelStrip) -> None:
    atexit.unregister(begun._cleanup)
    atexit.register(begun._cleanup)
    atexit.unregister(begun._cleanup)
    assert not begun.closed


def test_closed_at_once(fake: Fake, begun: PixelStrip) -> None:
    fake.frame_time(300_000)
    begun.show()
    closer = threading.Thread(target=begun.close)
    closer.start()
    for _ in range(1000):
        if begun.closed:
            break
        closer.join(0.001)

    # The frame is still going out.
    assert begun.closed
    assert closer.is_alive()
    with pytest.raises(RuntimeError, match=CLOSED_TEXT):
        begun.show()
    begun.close()  # this one waits for the hardware too
    assert fake.maps == 0
    closer.join(30)


def test_begin_again(fake: Fake, begun: PixelStrip) -> None:
    maps = fake.maps
    first = begun.buffer
    first[0] = 5

    begun.begin()

    assert fake.maps == maps
    assert begun[0] == 0
    begun[0] = 7
    assert (first[0], begun.buffer[0]) == (5, 7)
    begun.show()


def test_buffer(fake: Fake, make: Callable[..., PixelStrip]) -> None:
    strip = make(3)
    strip.begin()
    buffer = strip.buffer
    assert (buffer.format, buffer.itemsize, len(buffer)) == ("I", 4, 3)
    assert not buffer.readonly

    strip[1] = 0x010203
    buffer[2] = 0x00FF00
    assert buffer[1] == 0x010203
    assert strip[2] == 0x00FF00
    assert shown(fake, strip)[3:] == [2, 1, 3, 0xFF, 0, 0]

    with strip.buffer as released:
        released[0] = 1
    assert strip[0] == 1


def test_buffer_outlives_the_strip(fake: Fake) -> None:
    strip = PixelStrip(3, 18)
    strip.begin()
    buffer = strip.buffer
    strip.close()
    del strip
    gc.collect()

    buffer[2] = 0xFFFFFFFF
    assert buffer.tolist() == [0, 0, 0xFFFFFFFF]


def test_numpy_shares_the_buffer(fake: Fake, make: Callable[..., PixelStrip]) -> None:
    numpy = pytest.importorskip("numpy")
    strip = make(3)
    strip.begin()
    array = numpy.asarray(strip.buffer)
    assert array.dtype == numpy.uint32

    array[:] = [1, 2, 3]
    strip[0] = 9
    assert strip[:] == [9, 2, 3]
    assert array.tolist() == [9, 2, 3]

    strip.close()
    del strip
    gc.collect()
    array[:] = 4
    assert array.tolist() == [4, 4, 4]


class Index:
    """An integer that is no int, like numpy's."""

    def __init__(self, value: int) -> None:
        self.value = value

    def __index__(self) -> int:
        return self.value


def check_integers(
    make: Callable[..., PixelStrip], number: Callable[[int], Any]
) -> None:
    strip = make(
        number(4),
        number(18),
        number(800_000),
        number(10),
        brightness=number(200),
        strip_type=number(ws.WS2811_STRIP_GRB),
        gamma=[number(value) for value in range(256)],
    )
    strip.begin()
    strip[number(1)] = number(7)
    strip.setPixelColor(number(2), number(8))
    strip.setBrightness(number(100))
    strip.show()
    assert strip[number(1)] == 7
    assert strip[:] == [0, 7, 8, 0]
    assert (len(strip), strip.getBrightness()) == (4, 100)
    strip.close()
    assert len(strip) == 4


def test_anything_with_index_is_a_number(make: Callable[..., PixelStrip]) -> None:
    check_integers(make, Index)


def test_numpy_integers(make: Callable[..., PixelStrip]) -> None:
    numpy = pytest.importorskip("numpy")
    check_integers(make, numpy.int64)


def method(name: str, argument: int, ctype: str) -> str:
    return f"in method '{name}', argument {argument} of type '{ctype}'"


COUNT = method("ws2811_channel_t_count_set", 2, "int")
BRIGHTNESS = method("ws2811_channel_t_brightness_set", 2, "uint8_t")
STRIP_TYPE = method("ws2811_channel_t_strip_type_set", 2, "int")

CONSTRUCTOR_ERRORS: list[tuple[dict[str, Any], type[Exception], str]] = [
    ({"num": "4"}, TypeError, COUNT),
    ({"num": None}, TypeError, COUNT),
    ({"num": 2**31}, OverflowError, COUNT),
    ({"pin": 18.0}, TypeError, method("ws2811_channel_t_gpionum_set", 2, "int")),
    ({"brightness": 256}, OverflowError, BRIGHTNESS),
    ({"brightness": -1}, OverflowError, BRIGHTNESS),
    ({"freq_hz": -1}, OverflowError, method("ws2811_t_freq_set", 2, "uint32_t")),
    ({"dma": 2**40}, OverflowError, method("ws2811_t_dmanum_set", 2, "int")),
    ({"channel": 1.0}, TypeError, method("ws2811_channel_get", 2, "int")),
    ({"channel": 2}, IndexError, "there are two channels, 0 and 1"),
    ({"strip_type": "x"}, TypeError, STRIP_TYPE),
    ({"strip_type": [1] * 255}, TypeError, STRIP_TYPE),
    ({"gamma": [1] * 255}, ValueError, "Sequence size mismatch"),
    ({"gamma": ["a"] * 256}, ValueError, "Expecting a sequence of floats"),
    ({"gamma": [1.0] * 256}, ValueError, "Expecting a sequence of floats"),
    ({"gamma": 5}, TypeError, "Expecting a sequence"),
    ({"gamma": {}}, TypeError, "Expecting a sequence"),
]


@pytest.mark.parametrize(("arguments", "kind", "text"), CONSTRUCTOR_ERRORS)
def test_constructor_errors(
    arguments: dict[str, Any], kind: type[Exception], text: str
) -> None:
    with pytest.raises(kind) as error:
        PixelStrip(**{"num": 4, "pin": 18, **arguments})
    assert str(error.value) == text


@pytest.mark.parametrize(
    "arguments",
    [
        {"num": True},
        {"num": -3},
        {"gamma": [300] * 256},
        {"gamma": (1,) * 256},
        {"gamma": bytes(256)},
        {"strip_type": [1] * 256},
    ],
)
def test_accepted_by_the_constructor(arguments: dict[str, Any]) -> None:
    PixelStrip(**{"num": 4, "pin": 18, **arguments})


def test_a_negative_count_fails_at_begin(make: Callable[..., PixelStrip]) -> None:
    with pytest.raises(RuntimeError, match=r"code -102 \(Invalid setting\)"):
        make(-3).begin()


@pytest.mark.parametrize(
    "color",
    [lambda: RGBW(1, 2), lambda: RGBW(1, None, 1), lambda: Color(1, None, 1)],
)
def test_a_color_needs_all_its_parts(color: Callable[[], RGBW]) -> None:
    with pytest.raises(TypeError):
        color()


def test_outside_the_strip(begun: PixelStrip) -> None:
    for position in (10, 99, -1, -11):
        assert begun[position] == 0xFFFFFFFF
        assert ws.ws2811_led_set(begun._channel, position, 1) == -1
    begun.setPixelColor(10, 1)
    begun.setPixelColor(-1, 1)
    assert begun[:] == [0] * 10


GET = method("ws2811_led_get", 2, "int")
SET = method("ws2811_led_set", 2, "int")
COLOR = method("ws2811_led_set", 3, "uint32_t")

INDEXING_ERRORS: list[tuple[Callable[[PixelStrip], object], type[Exception], str]] = [
    (lambda s: s["a"], TypeError, GET),
    (lambda s: s[1.0], TypeError, GET),
    (lambda s: s[2**31], OverflowError, GET),
    (lambda s: s.__setitem__("a", 1), TypeError, SET),
    (lambda s: s.__setitem__(1.0, 1), TypeError, SET),
    (lambda s: s.__setitem__(9, -1), OverflowError, COLOR),
    (lambda s: s.__setitem__(9, 2**32), OverflowError, COLOR),
    (lambda s: s.__setitem__(9, 1.0), TypeError, COLOR),
    (lambda s: s.__setitem__(99, -1), OverflowError, COLOR),
    (lambda s: s.__setitem__(slice(None), "a"), TypeError, COLOR),
    (lambda s: s.setBrightness(256), OverflowError, BRIGHTNESS),
    (lambda s: s.setBrightness(1.5), TypeError, BRIGHTNESS),
    (lambda s: s.setGamma(["a"] * 256), ValueError, "Expecting a sequence of floats"),
]


@pytest.mark.parametrize(("call", "kind", "text"), INDEXING_ERRORS)
def test_argument_errors(
    begun: PixelStrip,
    call: Callable[[PixelStrip], object],
    kind: type[Exception],
    text: str,
) -> None:
    with pytest.raises(kind) as error:
        call(begun)
    assert str(error.value) == text
    assert begun[:] == [0] * 10


def test_version() -> None:
    assert rpi_ws281x.__version__ == importlib.metadata.version("rpi-ws281x-ledfx")


def test_version_without_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    with monkeypatch.context() as patch:
        patch.setattr(importlib.metadata, "version", missing)
        assert importlib.reload(rpi_ws281x).__version__ == "unknown"
    importlib.reload(rpi_ws281x)
