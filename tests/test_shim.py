"""The C shim, through NativeStrip, on the fake hardware."""

import gc
import os
import signal
import subprocess
import sys
import sysconfig
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import Fake

from _rpi_ws281x import _native
from _rpi_ws281x._native import ChannelSettings, NativeStrip, error_text

IDENTITY = bytes(range(256))
RGB = 0x00100800
GRB = 0x00081000
GRBW = 0x18081000

OUT_OF_MEMORY = -2
NOT_SUPPORTED = -3
MEM_LOCK = -4
MMAP = -5
MAP_REGISTERS = -6
GPIO_INIT = -7
MAILBOX_DEVICE = -9
DMA = -10
ILLEGAL_GPIO = -11
SPI_SETUP = -13
SPI_TRANSFER = -14
NOT_BEGUN = -100
CLOSED = -101
INVALID = -102

PWM0, PWM1, PCM, SPI = 18, 13, 21, 10


def channel(
    gpio: int = PWM0,
    count: int = 3,
    strip_type: int = GRB,
    brightness: int = 255,
    gamma: bytes = IDENTITY,
    invert: bool = False,
) -> ChannelSettings:
    return ChannelSettings(gpio, invert, count, strip_type, brightness, gamma)


UNUSED = channel(gpio=0, count=0, brightness=0)


def strip(
    *channels: ChannelSettings, freq: int = 800_000, dma: int = 10
) -> NativeStrip:
    return NativeStrip(freq, dma, channels or (channel(),))


def begun(*channels: ChannelSettings, dma: int = 10) -> NativeStrip:
    result = strip(*channels, dma=dma)
    assert result.begin() == 0
    return result


def open_files() -> dict[int, str]:
    """The file descriptors of the process, without the fake hardware's own."""
    found = {}
    for name in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{name}")
        except FileNotFoundError:
            continue
        if "memfd:fake-hardware" not in target and "/proc/" not in target:
            found[int(name)] = target
    return found


def assert_nothing_left(fake: Fake, files: dict[int, str]) -> None:
    assert (fake.maps, fake.bad_unmaps) == (0, 0)
    assert fake.mailbox_blocks == 0
    assert open_files() == files
    os.fstat(0)
    gc.collect()
    assert fake.heap_blocks == 0


def failing_mmap(nth: int) -> Callable[[Fake], None]:
    return lambda fake: fake.fail_mmap(nth)


def malloc(nth: int) -> Callable[[Fake], None]:
    # Injected once the strip exists, so 1 is the library's device struct.
    return lambda fake: fake.fail_malloc(nth)


def step(name: str) -> Callable[[Fake], None]:
    return lambda fake: fake.fail(name)


def nothing(fake: Fake) -> None:
    pass


FAILURES = {
    "not a Pi": (lambda fake: fake.board(Fake.NO_PI), (channel(),), 10, NOT_SUPPORTED),
    "no device struct": (malloc(1), (channel(),), 10, OUT_OF_MEMORY),
    "gpio": (nothing, (channel(gpio=5),), 10, ILLEGAL_GPIO),
    "mailbox": (step("mbox_open"), (channel(),), 10, MAILBOX_DEVICE),
    "mailbox memory": (step("mem_alloc"), (channel(),), 10, OUT_OF_MEMORY),
    "memory lock": (step("mem_lock"), (channel(),), 10, MEM_LOCK),
    "memory map": (failing_mmap(1), (channel(),), 10, MMAP),
    "no /dev/mem": (step("mem_open"), (channel(),), 10, MMAP),
    "no LED buffer": (malloc(2), (channel(),), 10, OUT_OF_MEMORY),
    "DMA registers": (failing_mmap(2), (channel(),), 10, MAP_REGISTERS),
    "PWM registers": (failing_mmap(3), (channel(),), 10, MAP_REGISTERS),
    "PCM registers": (failing_mmap(3), (channel(gpio=PCM),), 10, MAP_REGISTERS),
    "GPIO registers": (failing_mmap(4), (channel(),), 10, MAP_REGISTERS),
    "clock registers": (failing_mmap(5), (channel(),), 10, MAP_REGISTERS),
    "DMA number": (nothing, (channel(),), 16, MAP_REGISTERS),
    "pin setup": (
        nothing,
        (channel(gpio=5, count=0), channel(gpio=PWM1)),
        10,
        GPIO_INIT,
    ),
    "SPI device": (step("spi_open"), (channel(gpio=SPI),), 10, SPI_SETUP),
    "SPI settings": (step("spi_ioctl"), (channel(gpio=SPI),), 10, SPI_SETUP),
    "SPI pins": (failing_mmap(1), (channel(gpio=SPI),), 10, SPI_SETUP),
    "no /dev/gpiomem": (step("gpiomem_open"), (channel(gpio=SPI),), 10, SPI_SETUP),
    "no SPI buffer": (malloc(4), (channel(gpio=SPI),), 10, OUT_OF_MEMORY),
}


@pytest.mark.parametrize("failure", FAILURES)
def test_failed_begin_leaves_nothing(fake: Fake, failure: str) -> None:
    inject, channels, dma, code = FAILURES[failure]
    files = open_files()
    native = strip(*channels, dma=dma)
    inject(fake)

    assert native.begin() == code

    assert native.render() == CLOSED
    assert native.begin() == CLOSED
    native.close()
    native.close()
    del native
    assert_nothing_left(fake, files)


@pytest.mark.parametrize("gpio", [PWM0, PCM, SPI])
def test_close_leaves_nothing(fake: Fake, gpio: int) -> None:
    files = open_files()
    native = begun(channel(gpio=gpio))
    assert native.render() == 0

    native.close()
    native.close()
    del native

    assert_nothing_left(fake, files)
    assert fake.torn_frames == 0


@pytest.mark.parametrize("gpio", [PWM0, PCM, SPI])
def test_begin_and_close_give_everything_back(fake: Fake, gpio: int) -> None:
    files = open_files()
    for _ in range(5):
        native = begun(channel(gpio=gpio))
        assert native.render() == 0
        native.close()
        assert (fake.maps, fake.bad_unmaps, open_files()) == (0, 0, files)


@pytest.mark.parametrize("begin", [True, False])
def test_dropped_strip_is_cleaned_up(fake: Fake, begin: bool) -> None:
    files = open_files()
    native = strip()
    if begin:
        assert native.begin() == 0

    del native

    assert_nothing_left(fake, files)


def calls(native: NativeStrip) -> list[int]:
    return [
        native.render(),
        native.wait(),
        native.set_brightness(0, 1),
        native.set_gamma(0, IDENTITY),
    ]


def test_calls_before_begin_and_after_close(fake: Fake) -> None:
    native = strip()
    assert calls(native) == [NOT_BEGUN] * 4

    assert native.begin() == 0
    assert calls(native) == [0] * 4

    native.close()
    assert calls(native) == [CLOSED] * 4
    assert native.begin() == CLOSED


def test_close_before_begin(fake: Fake) -> None:
    native = strip()
    native.close()
    assert native.begin() == CLOSED
    assert fake.maps == 0


def test_begin_twice(fake: Fake) -> None:
    native = begun()
    assert native.begin() == INVALID
    assert native.render() == 0
    native.close()
    assert fake.maps == 0


@pytest.mark.parametrize(
    ("channels", "freq", "dma"),
    [
        ((channel(),), 0, 10),
        ((channel(),), 800_000, -1),
        ((channel(count=-1),), 800_000, 10),
        ((channel(count=1_000_001),), 800_000, 10),
        ((channel(brightness=256),), 800_000, 10),
        ((channel(gamma=bytes(255)),), 800_000, 10),
        ((channel(), UNUSED, UNUSED), 800_000, 10),
    ],
    ids=["freq 0", "dma -1", "count -1", "count", "brightness", "gamma", "channel 2"],
)
def test_invalid_settings_are_refused(
    fake: Fake, channels: tuple[ChannelSettings, ...], freq: int, dma: int
) -> None:
    native = NativeStrip(freq, dma, channels)
    assert native.begin() == INVALID
    assert native.render() == CLOSED
    assert fake.maps == 0


def test_invalid_setter_arguments(fake: Fake) -> None:
    native = begun()
    assert native.set_brightness(2, 1) == INVALID
    assert native.set_brightness(-1, 1) == INVALID
    assert native.set_brightness(0, 256) == INVALID
    assert native.set_gamma(2, IDENTITY) == INVALID
    assert native.set_gamma(0, bytes(255)) == INVALID
    with pytest.raises(IndexError):
        native.leds(2)
    native.close()


def decode(wire: bytes, count: int) -> list[int]:
    """Turn the signal back into color bytes: 110 is a one, 100 a zero."""
    bits = "".join(f"{byte:08b}" for byte in wire)
    symbols = [bits[i * 3 : i * 3 + 3] for i in range(count * 8)]
    assert set(symbols) <= {"110", "100"}
    ones = "".join("1" if symbol == "110" else "0" for symbol in symbols)
    return [int(ones[i : i + 8], 2) for i in range(0, len(ones), 8)]


def sent(fake: Fake, gpio: int, count: int) -> list[int]:
    """The color bytes of the last frame on a pin."""
    frame = fake.frame()
    if gpio == SPI:
        return decode(frame, count)
    words = [frame[i : i + 4] for i in range(0, len(frame), 4)]
    if gpio in (PWM0, PWM1):
        words = words[gpio == PWM1 :: 2]
    # The hardware shifts a word out from its highest bit.
    return decode(b"".join(word[::-1] for word in words), count)


def channels_for(gpio: int, settings: ChannelSettings) -> tuple[ChannelSettings, ...]:
    return (UNUSED, settings) if gpio == PWM1 else (settings,)


@pytest.mark.parametrize("board", [1, 2, Fake.PI4])
@pytest.mark.parametrize("gpio", [PWM0, PWM1, PCM, SPI])
def test_frame(fake: Fake, gpio: int, board: int) -> None:
    fake.board(board)
    native = begun(*channels_for(gpio, channel(gpio=gpio)))
    index = 1 if gpio == PWM1 else 0
    native.leds(index)[:] = memoryview(
        b"".join(c.to_bytes(4, "little") for c in (0x102030, 0xFF0001, 0x00FE80))
    ).cast("I")

    assert native.render() == 0
    assert native.wait() == 0

    # Green, red, blue.
    assert sent(fake, gpio, 9) == [0x20, 0x10, 0x30, 0, 0xFF, 1, 0xFE, 0, 0x80]
    native.close()


@pytest.mark.parametrize("gpio", [PWM0, PCM, SPI])
def test_brightness_gamma_and_white(fake: Fake, gpio: int) -> None:
    inverse = bytes(255 - value for value in range(256))
    native = begun(
        channel(gpio=gpio, count=1, strip_type=GRBW, brightness=127, gamma=inverse)
    )
    native.leds(0)[0] = 0x80402010

    assert native.render() == 0
    assert native.wait() == 0

    # (value * (brightness + 1)) >> 8, then the gamma table. Green, red, blue, white.
    assert sent(fake, gpio, 4) == [255 - 0x10, 255 - 0x20, 255 - 0x08, 255 - 0x40]

    assert native.set_brightness(0, 255) == 0
    assert native.set_gamma(0, IDENTITY) == 0
    assert native.render() == 0
    assert native.wait() == 0
    assert sent(fake, gpio, 4) == [0x20, 0x40, 0x10, 0x80]
    native.close()


@pytest.mark.parametrize("gpio", [PCM, SPI])
def test_inverted_signal(fake: Fake, gpio: int) -> None:
    native = begun(channel(gpio=gpio, count=1, invert=True))
    native.leds(0)[0] = 0x123456

    assert native.render() == 0
    assert native.wait() == 0

    wire = bytes(byte ^ 0xFF for byte in fake.frame()[:12])
    if gpio == PCM:
        wire = b"".join(wire[i : i + 4][::-1] for i in range(0, 12, 4))
    assert decode(wire, 3) == [0x34, 0x12, 0x56]
    native.close()


def test_library_errors(fake: Fake) -> None:
    native = begun()
    fake.dma_error()
    native.render()
    assert native.wait() == DMA
    assert native.render() == DMA
    native.close()
    assert fake.maps == 0

    fake.reset()
    native = begun(channel(gpio=SPI))
    fake.fail("spi_message")
    assert native.render() == SPI_TRANSFER
    native.close()


def test_error_texts(fake: Fake) -> None:
    assert error_text(0) == "Success"
    assert error_text(NOT_SUPPORTED) == "Hardware revision is not supported"
    assert error_text(-14) == "SPI transfer error"
    assert error_text(NOT_BEGUN) == "The strip has not begun"
    assert error_text(CLOSED) == "The strip is closed"
    assert error_text(INVALID) == "Invalid setting"
    assert [error_text(code) for code in (1, -15, -99, -103)] == [""] * 4


def in_threads(*targets: Callable[[], None]) -> None:
    errors: list[Exception] = []

    def run(target: Callable[[], None]) -> None:
        try:
            target()
        except Exception as error:  # noqa: BLE001, raised below
            errors.append(error)

    threads = [threading.Thread(target=run, args=(t,), daemon=True) for t in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
        assert not thread.is_alive()
    assert errors == []


def render_many(
    native: NativeStrip, times: int, channel: int = 0
) -> Callable[[], None]:
    def run() -> None:
        leds = native.leds(channel)
        for number in range(times):
            leds[0] = number
            assert native.render() == 0

    return run


def test_two_threads_render_one_strip(fake: Fake) -> None:
    native = begun()

    in_threads(render_many(native, 50), render_many(native, 50))

    assert native.wait() == 0
    assert (fake.frames, fake.torn_frames) == (100, 0)
    native.close()


def test_two_strips_render_at_once(fake: Fake) -> None:
    first = begun(channel(gpio=PWM0), dma=10)
    second = begun(channel(gpio=PCM), dma=5)

    in_threads(render_many(first, 50), render_many(second, 50))

    assert first.wait() == 0
    assert second.wait() == 0
    assert (fake.frames, fake.torn_frames) == (100, 0)
    first.close()
    second.close()
    assert fake.maps == 0


def shared_pair(first: int, second: int) -> tuple[NativeStrip, NativeStrip]:
    """Two strips on one peripheral, with their own DMA channels and lengths."""
    return (
        begun(*channels_for(first, channel(gpio=first, count=3)), dma=10),
        begun(*channels_for(second, channel(gpio=second, count=7)), dma=11),
    )


def fill(native: NativeStrip, gpio: int, value: int) -> None:
    leds = native.leds(1 if gpio == PWM1 else 0)
    for i in range(len(leds)):
        leds[i] = value


SHARED = [(PWM0, PWM1), (PCM, PCM)]


@pytest.mark.parametrize("pins", SHARED, ids=["PWM", "PCM"])
def test_strips_on_one_peripheral_take_turns(fake: Fake, pins: tuple[int, int]) -> None:
    first, second = shared_pair(*pins)

    for number in range(20):
        for native, gpio, count in ((first, pins[0], 3), (second, pins[1], 7)):
            fill(native, gpio, number * 0x010101 + count)
            assert native.render() == 0
    # The first strip's frames all ended before the second's began, and so on.
    assert second.wait() == 0

    assert sent(fake, pins[1], 21) == [19, 19, 19 + 7] * 7
    assert first.render() == 0
    assert first.wait() == 0
    assert sent(fake, pins[0], 9) == [19, 19, 19 + 3] * 3
    assert (fake.frames, fake.torn_frames, fake.mixed_frames) == (41, 0, 0)
    first.close()
    second.close()
    assert fake.maps == 0


@pytest.mark.parametrize("pins", SHARED, ids=["PWM", "PCM"])
def test_strips_on_one_peripheral_from_two_threads(
    fake: Fake, pins: tuple[int, int]
) -> None:
    first, second = shared_pair(*pins)

    number = 1 if pins[1] == PWM1 else 0
    in_threads(render_many(first, 50), render_many(second, 50, number))

    assert first.wait() == 0
    assert second.wait() == 0
    assert (fake.frames, fake.torn_frames, fake.mixed_frames) == (100, 0, 0)
    first.close()
    second.close()
    assert fake.maps == 0


@pytest.mark.parametrize("pins", SHARED, ids=["PWM", "PCM"])
def test_begin_does_not_stop_the_frame_of_another(
    fake: Fake, pins: tuple[int, int]
) -> None:
    first = begun(channel(gpio=pins[0]), dma=10)
    fake.frame_time(100_000)
    assert first.render() == 0

    second = begun(*channels_for(pins[1], channel(gpio=pins[1])), dma=11)

    assert first.wait() == 0
    assert (fake.frames, fake.torn_frames) == (1, 0)
    first.close()
    second.close()


def test_begin_does_not_stop_a_frame_on_the_same_dma_channel(fake: Fake) -> None:
    first = begun(channel(gpio=PWM0), dma=10)
    fake.frame_time(100_000)
    assert first.render() == 0

    second = begun(channel(gpio=PCM), dma=10)

    assert first.wait() == 0
    assert (fake.frames, fake.torn_frames) == (1, 0)
    first.close()
    second.close()


def test_another_strips_dma_error_is_not_this_ones(fake: Fake) -> None:
    broken, fine = shared_pair(PWM0, PWM1)
    fake.dma_error(10)
    assert broken.render() == 0
    assert broken.wait() == DMA

    assert fine.render() == 0
    assert fine.wait() == 0

    broken.close()
    fine.close()
    assert fake.maps == 0


def close_during_renders(native: NativeStrip) -> int:
    """Close a strip while a thread renders it. The code that stopped the thread."""
    rendering = threading.Event()
    codes = []

    def render() -> None:
        while (code := native.render()) == 0:
            rendering.set()
        codes.append(code)

    def close() -> None:
        assert rendering.wait(timeout=30)
        native.close()

    in_threads(render, close)
    return codes[0]


@pytest.mark.parametrize("gpio", [PWM0, PCM, SPI])
def test_close_while_another_thread_renders(fake: Fake, gpio: int) -> None:
    for _ in range(10):
        native = begun(channel(gpio=gpio))

        assert close_during_renders(native) == CLOSED

        assert fake.maps == 0
    assert fake.torn_frames == 0


def timed(call: Callable[[], int]) -> float:
    start = time.monotonic()
    assert call() == 0
    return time.monotonic() - start


def test_render_waits_for_the_strips_own_pause(fake: Fake) -> None:
    # 2000 LEDs: 60 ms on the wire, then 300 us of rest.
    long = begun(channel(count=2000), dma=10)
    short = begun(channel(gpio=PCM, count=1), dma=5)
    fake.frame_time(0)

    assert long.render() == 0
    assert timed(short.render) < 0.03
    assert timed(long.render) > 0.05
    long.close()
    short.close()


def test_pause_survives_a_signal(fake: Fake) -> None:
    native = begun(channel(count=2000))
    fake.frame_time(0)
    signals = []
    previous = signal.signal(signal.SIGALRM, lambda *_: signals.append(1))
    try:
        assert native.render() == 0
        signal.setitimer(signal.ITIMER_REAL, 0.01, 0.01)
        assert timed(native.render) > 0.05
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert signals
    native.close()


def test_closing_a_busy_strip_does_not_stop_another(fake: Fake) -> None:
    busy = begun(dma=10)
    other = begun(channel(gpio=PCM), dma=5)
    fake.frame_time(300_000)
    assert busy.render() == 0
    closer = threading.Thread(target=busy.close)
    closer.start()
    time.sleep(0.05)

    assert timed(other.render) < 0.15

    closer.join(timeout=30)
    other.close()
    assert fake.maps == 0


def test_other_threads_run_while_render_waits(fake: Fake) -> None:
    native = begun()
    fake.frame_time(200_000)
    assert native.render() == 0
    counted = 0
    stop = threading.Event()

    def count() -> None:
        nonlocal counted
        while not stop.is_set():
            counted += 1

    thread = threading.Thread(target=count, daemon=True)
    thread.start()
    before = counted
    assert timed(native.render) > 0.15
    during = counted - before
    stop.set()
    thread.join()

    # Holding the GIL through the call would leave this near zero.
    assert during > 10_000
    native.close()


def test_view_is_good_after_the_strip_is_gone(fake: Fake) -> None:
    native = begun()
    view = native.leds(0)
    assert (view.format, view.itemsize, len(view)) == ("I", 4, 3)

    native.close()
    del native
    gc.collect()

    view[2] = 0xFFFFFFFF
    assert view.tolist() == [0, 0, 0xFFFFFFFF]
    assert fake.heap_blocks > 0
    del view
    gc.collect()
    assert fake.heap_blocks == 0


def test_view_of_an_unused_channel_is_empty(fake: Fake) -> None:
    view = strip().leds(1)
    assert (view.format, len(view)) == ("I", 0)


def test_missing_library_is_an_import_error(tmp_path: Path) -> None:
    with pytest.raises(ImportError):
        _native.load(tmp_path / "libws281x.so")
    broken = tmp_path / "broken.so"
    broken.write_bytes(b"not a library")
    with pytest.raises(ImportError):
        _native.load(broken)


def is_raspberry_pi() -> bool:
    model = Path("/proc/device-tree/model")
    return model.exists() and b"Raspberry" in model.read_bytes()


@pytest.mark.skipif(is_raspberry_pi(), reason="needs a computer that is not a Pi")
def test_the_real_library_refuses_this_computer() -> None:
    native = strip()
    assert native.begin() == NOT_SUPPORTED


@pytest.mark.skipif(
    not sysconfig.get_config_var("Py_GIL_DISABLED"), reason="needs free threading"
)
def test_the_gil_stays_off() -> None:
    code = (
        "import sys, rpi_ws281x, _rpi_ws281x._native\nsys.exit(sys._is_gil_enabled())"
    )
    environment = {k: v for k, v in os.environ.items() if k != "PYTHON_GIL"}
    subprocess.run([sys.executable, "-c", code], env=environment, check=True)
