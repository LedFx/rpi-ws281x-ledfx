"""The low-level functions of _rpi_ws281x, on the fake hardware."""

from collections.abc import Iterator
from typing import Any

import pytest
from conftest import Fake
from test_shim import sent

import _rpi_ws281x as ws
import rpi_ws281x


def configure(leds: Any, count: int = 3, gpio: int = 18) -> Any:
    """Set up a strip as Adafruit Blinka's neopixel driver does."""
    for number in range(2):
        channel = ws.ws2811_channel_get(leds, number)
        ws.ws2811_channel_t_count_set(channel, 0)
        ws.ws2811_channel_t_gpionum_set(channel, 0)
        ws.ws2811_channel_t_invert_set(channel, 0)
        ws.ws2811_channel_t_brightness_set(channel, 0)
    channel = ws.ws2811_channel_get(leds, 0)
    ws.ws2811_channel_t_count_set(channel, count)
    ws.ws2811_channel_t_gpionum_set(channel, gpio)
    ws.ws2811_channel_t_invert_set(channel, 0)
    ws.ws2811_channel_t_brightness_set(channel, 255)
    ws.ws2811_t_freq_set(leds, 800_000)
    ws.ws2811_t_dmanum_set(leds, 10)
    return channel


@pytest.fixture
def leds(fake: Fake) -> Iterator[Any]:
    leds = ws.new_ws2811_t()
    yield leds
    ws.ws2811_fini(leds)
    assert fake.maps == 0


def test_blinka_sequence(fake: Fake) -> None:
    leds = ws.new_ws2811_t()
    channel = configure(leds)
    assert ws.ws2811_init(leds) == ws.WS2811_SUCCESS
    for number, color in enumerate((0x102030, 0xFF0001, 0x00FE80)):
        assert ws.ws2811_led_set(channel, number, color) == 0
    assert ws.ws2811_render(leds) == ws.WS2811_SUCCESS
    assert ws.ws2811_wait(leds) == 0
    # With no strip type set, the library sends red, green, blue.
    assert sent(fake, 18, 9) == [0x10, 0x20, 0x30, 0xFF, 0, 1, 0, 0xFE, 0x80]

    ws.ws2811_fini(leds)
    ws.delete_ws2811_t(leds)
    assert fake.maps == 0
    assert fake.mailbox_blocks == 0


def test_settings_are_kept(leds: Any) -> None:
    channel = ws.ws2811_channel_get(leds, 0)
    getters = [
        ws.ws2811_channel_t_count_get,
        ws.ws2811_channel_t_gpionum_get,
        ws.ws2811_channel_t_invert_get,
        ws.ws2811_channel_t_brightness_get,
        ws.ws2811_channel_t_strip_type_get,
    ]
    assert [get(channel) for get in getters] == [0] * 5
    assert (ws.ws2811_t_freq_get(leds), ws.ws2811_t_dmanum_get(leds)) == (0, 0)

    configure(leds)
    ws.ws2811_channel_t_strip_type_set(channel, ws.SK6812_STRIP_RGBW)
    ws.ws2811_channel_t_invert_set(channel, 1)

    expected = [3, 18, 1, 255, ws.SK6812_STRIP_RGBW]
    assert [get(channel) for get in getters] == expected
    assert (ws.ws2811_t_freq_get(leds), ws.ws2811_t_dmanum_get(leds)) == (800_000, 10)
    assert ws.ws2811_init(leds) == 0
    ws.ws2811_fini(leds)
    assert [get(channel) for get in getters] == expected


def test_states(fake: Fake, leds: Any) -> None:
    channel = configure(leds)

    def refused(text: str) -> None:
        for call in (
            lambda: ws.ws2811_led_get(channel, 0),
            lambda: ws.ws2811_led_set(channel, 0, 1),
            lambda: ws.led_buffer(channel),
        ):
            with pytest.raises(RuntimeError, match=text):
                call()
        assert ws.ws2811_channel_t_leds_get(channel) is None

    assert (ws.ws2811_render(leds), ws.ws2811_wait(leds)) == (-100, -100)
    refused("begin")
    ws.ws2811_fini(leds)
    assert ws.ws2811_render(leds) == -100

    assert ws.ws2811_init(leds) == 0
    assert isinstance(ws.ws2811_channel_t_leds_get(channel), int)
    ws.ws2811_fini(leds)
    ws.ws2811_fini(leds)
    assert (ws.ws2811_render(leds), ws.ws2811_wait(leds)) == (-101, -101)
    refused("closed")

    # 5.0.0 could begin again with the same settings.
    assert ws.ws2811_init(leds) == 0
    assert ws.ws2811_render(leds) == 0


def test_failed_init(fake: Fake, leds: Any) -> None:
    channel = configure(leds)
    fake.fail("mbox_open")
    assert ws.ws2811_init(leds) == ws.WS2811_ERROR_MAILBOX_DEVICE
    with pytest.raises(RuntimeError, match="begin"):
        ws.ws2811_led_set(channel, 0, 1)
    assert (ws.ws2811_render(leds), ws.ws2811_wait(leds)) == (-100, -100)
    ws.ws2811_fini(leds)
    ws.ws2811_fini(leds)
    assert ws.ws2811_render(leds) == -100


def test_init_twice_closes_the_first(fake: Fake, leds: Any) -> None:
    channel = configure(leds)
    assert ws.ws2811_init(leds) == 0
    maps, blocks = fake.maps, fake.mailbox_blocks
    assert ws.ws2811_init(leds) == 0
    assert (fake.maps, fake.mailbox_blocks) == (maps, blocks)
    assert len(ws.led_buffer(channel)) == 3


def test_count_takes_effect_at_the_next_init(leds: Any) -> None:
    channel = configure(leds)
    assert ws.ws2811_init(leds) == 0
    ws.ws2811_channel_t_count_set(channel, 100)
    assert ws.ws2811_channel_t_count_get(channel) == 100
    assert ws.ws2811_led_set(channel, 3, 1) == -1
    assert ws.ws2811_led_get(channel, 3) == 0xFFFFFFFF
    assert len(ws.led_buffer(channel)) == 3
    ws.ws2811_fini(leds)
    assert ws.ws2811_init(leds) == 0
    assert len(ws.led_buffer(channel)) == 100


def test_gamma(fake: Fake, leds: Any) -> None:
    channel = configure(leds, count=1)
    ws.ws2811_set_custom_gamma_factor(leds, 2.0)  # no table yet: nothing to change
    assert ws.ws2811_channel_t_gamma_get(channel) == list(range(256))
    assert ws.ws2811_init(leds) == 0

    ws.ws2811_set_custom_gamma_factor(leds, 2)
    table = ws.ws2811_channel_t_gamma_get(channel)
    assert [table[0], table[128], table[255]] == [0, 64, 255]
    ws.ws2811_led_set(channel, 0, 0x808080)
    assert ws.ws2811_render(leds) == 0
    assert ws.ws2811_wait(leds) == 0
    assert sent(fake, 18, 3) == [64, 64, 64]

    ws.ws2811_set_custom_gamma_factor(leds, 0)
    assert ws.ws2811_channel_t_gamma_get(channel) == list(range(256))


NO_STRUCT = [
    ("ws2811_init", ()),
    ("ws2811_fini", ()),
    ("ws2811_render", ()),
    ("ws2811_wait", ()),
    ("delete_ws2811_t", ()),
    ("ws2811_channel_get", (0,)),
    ("ws2811_t_freq_get", ()),
    ("ws2811_t_freq_set", (1,)),
    ("ws2811_t_dmanum_get", ()),
    ("ws2811_t_dmanum_set", (1,)),
    ("ws2811_set_custom_gamma_factor", (1.0,)),
]


@pytest.mark.parametrize(("name", "rest"), NO_STRUCT)
def test_not_a_strip(name: str, rest: tuple[int, ...]) -> None:
    with pytest.raises(TypeError) as error:
        getattr(ws, name)(None, *rest)
    assert str(error.value) == f"in method '{name}', argument 1 of type 'ws2811_t *'"


@pytest.mark.parametrize(
    ("name", "rest"),
    [
        ("ws2811_channel_t_count_get", ()),
        ("ws2811_channel_t_count_set", (1,)),
        ("ws2811_channel_t_gamma_get", ()),
        ("ws2811_channel_t_leds_get", ()),
        ("ws2811_led_get", (0,)),
        ("ws2811_led_set", (0, 0)),
        ("led_buffer", ()),
    ],
)
def test_not_a_channel(name: str, rest: tuple[int, ...]) -> None:
    with pytest.raises(TypeError) as error:
        getattr(ws, name)(None, *rest)
    assert str(error.value) == (
        f"in method '{name}', argument 1 of type 'ws2811_channel_t *'"
    )


def test_result_texts() -> None:
    assert ws.ws2811_get_return_t_str(0) == "Success"
    assert ws.ws2811_get_return_t_str(-3) == "Hardware revision is not supported"
    assert ws.ws2811_get_return_t_str(-99) == ""
    for value, kind in ((2**40, OverflowError), ("a", TypeError)):
        with pytest.raises(kind, match="argument 1 of type 'ws2811_return_t'"):
            ws.ws2811_get_return_t_str(value)


def test_constants() -> None:
    assert ws.WS2811_TARGET_FREQ == 800_000
    assert ws.SK6812_SHIFT_WMASK == -268435456
    assert ws.WS2811_RETURN_STATE_COUNT == -13
    assert ws.WS2811_ERROR_SPI_TRANSFER == -14
    assert ws.WS2811_STRIP_GRB == ws.WS2812_STRIP == ws.SK6812_STRIP == 0x00081000
    assert ws.SK6812W_STRIP == ws.SK6812_STRIP_GRBW == 0x18081000


def test_exports() -> None:
    assert len(set(ws.__all__)) == len(ws.__all__)
    for name in ws.__all__:
        assert getattr(rpi_ws281x, name) is getattr(ws, name)
    assert rpi_ws281x.ws is ws
