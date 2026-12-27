"""Threads and the end of the process, each in a Python of its own."""

import os
import subprocess
import sys
import sysconfig
import textwrap

import pytest

CLEAN = "maps 0 torn 0 mixed 0 bad unmaps 0"

# Every script starts like this. The first atexit function runs last, after the
# strips were closed.
PRELUDE = """
import atexit, os, sys, threading, time
import _rpi_ws281x
from _rpi_ws281x import _native

fake = _native.load(os.environ["RPIWS_FAKE_LIBRARY"])
_native.library = fake
fake.fake_reset()

def at_the_end():
    os.fstat(0)
    print(
        "maps", fake.fake_maps(), "torn", fake.fake_torn_frames(),
        "mixed", fake.fake_mixed_frames(), "bad unmaps", fake.fake_bad_unmaps(),
        flush=True,
    )

atexit.register(at_the_end)

from rpi_ws281x import PixelStrip

def begun(count=10, pin=18, **kwargs):
    strip = PixelStrip(count, pin, **kwargs)
    strip.begin()
    return strip

def run(*targets):
    errors = []
    def call(target):
        try:
            target()
        except BaseException as error:
            errors.append(error)
    threads = [threading.Thread(target=call, args=(t,)) for t in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
        assert not thread.is_alive()
    assert not errors, errors
"""

SCRIPTS = {
    "exit without begin": """
        strip = PixelStrip(10, 18)
    """,
    "exit after a failed begin": """
        fake.fake_fail(b"mem_alloc")
        strip = PixelStrip(10, 18)
        try:
            strip.begin()
        except RuntimeError:
            pass
        else:
            raise AssertionError("it began")
        os.fstat(0)
    """,
    "exit after begin": """
        strip = begun()
        strip.show()
        assert fake.fake_maps() > 0
    """,
    "exit while a daemon thread shows frames": """
        strip = begun(300)
        frames = []
        def show():
            try:
                while True:
                    strip.setPixelColor(0, len(frames))
                    strip.show()
                    frames.append(1)
            except RuntimeError as error:
                # The exit closed the strip.
                assert "The strip is closed" in str(error)
                assert strip.closed
        threading.Thread(target=show, daemon=True).start()
        while len(frames) < 3:
            time.sleep(0.001)
    """,
    "strip dropped without close": """
        import gc
        strip = begun()
        view = strip.buffer
        strip.show()
        del strip
        gc.collect()
        view[0] = 1
        # As in 5.0.0, the hardware stays on until the exit.
        assert fake.fake_maps() > 0
    """,
    "closed strips are forgotten": """
        import weakref
        strip = begun()
        native = weakref.ref(strip._leds._native)
        strip.begin()
        assert native() is None
        native = weakref.ref(strip._leds._native)
        strip.close()
        del strip
        assert native() is None
    """,
    "begin twice": """
        strip = begun()
        strip.begin()
        strip.show()
    """,
    "close from two threads": """
        for _ in range(20):
            strip = begun()
            strip.show()
            def close():
                strip.close()
                assert fake.fake_maps() == 0
            run(close, close)
    """,
    "close while another thread shows": """
        for _ in range(20):
            strip = begun()
            started = threading.Event()
            def show():
                try:
                    while True:
                        strip.show()
                        strip.setPixelColor(0, 1)
                        started.set()
                except RuntimeError:
                    assert strip.closed
            def close():
                assert started.wait(30)
                strip.close()
            run(show, close)
            assert fake.fake_maps() == 0
    """,
    "close while another thread begins": """
        for _ in range(50):
            strip = PixelStrip(10, 18)
            def begin():
                try:
                    strip.begin()
                except RuntimeError:
                    assert strip.closed
            run(begin, strip.close)
            assert fake.fake_maps() == 0
    """,
    "four threads": """
        strip = begun(100)
        buffer = strip.buffer
        def show():
            for _ in range(20):
                strip.show()
        def brightness():
            for number in range(200):
                strip.setBrightness(number)
                strip.setGamma(list(range(256)))
        def write():
            for number in range(200):
                buffer[number % 100] = number
                strip[number % 100] = number
        run(show, show, brightness, write)
        assert _rpi_ws281x.ws2811_wait(strip._leds) == 0
        assert fake.fake_frames() == 40
    """,
    "the application's own exit function": """
        strip = PixelStrip(10, 18)
        atexit.unregister(strip._cleanup)
        strip.begin()
        atexit.register(strip._cleanup)
    """,
    "an exit function registered after begin can still show": """
        strip = begun()
        def blank():
            strip[:] = 0
            strip.show()
            print("blanked")
        atexit.register(blank)
    """,
    "an exit function registered before begin can still show": """
        strip = PixelStrip(10, 18)
        def blank():
            strip[:] = 0
            strip.show()
            print("blanked")
        atexit.register(blank)
        strip.begin()
    """,
    "a closed strip is freed": """
        import weakref
        strip = begun()
        gone = weakref.ref(strip)
        strip.close()
        del strip
        assert gone() is None
    """,
}


# Two strips on one PWM. One is closed while the other's frame goes out, and
# the other has to go on. A stopped clock would leave it waiting for ever.
for _closed, _open in (("second", "first"), ("first", "second")):
    SCRIPTS[f"close the {_closed} strip on a shared PWM"] = f"""
        first = begun(10, 18)
        second = begun(20, 13, channel=1, dma=11)
        fake.fake_frame_time(300_000)
        {_open}.show()
        {_closed}.close()
        {_open}.show()
        {_open}.close()
    """

SCRIPTS["fork while another thread shows"] = """
    import warnings
    warnings.filterwarnings("ignore", category=DeprecationWarning)
    strip = begun()
    fake.fake_frame_time(2_000_000)
    strip.show()
    thread = threading.Thread(target=strip.show)
    thread.start()
    time.sleep(0.2)
    child = os.fork()
    if not child:
        atexit.unregister(at_the_end)
        sys.exit(0)
    deadline = time.monotonic() + 10
    while (ended := os.waitpid(child, os.WNOHANG)) == (0, 0):
        if time.monotonic() > deadline:
            os.kill(child, 9)
            raise AssertionError("the child did not exit")
        time.sleep(0.01)
    assert ended[1] == 0, ended
    thread.join(30)
    fake.fake_frame_time(1000)
    strip.show()
    strip.close()
"""

SCRIPTS["the child of a fork goes on showing"] = """
    strip = begun()
    strip.show()
    if os.fork():
        os._exit(0)
    strip.show()
    strip.close()
"""

# A daemon closes a strip that one of its own threads is showing. That thread
# holds the locks most of the time, but it does give them back.
SCRIPTS["the child of a fork closes a strip while it shows"] = """
    fake.fake_frame_time(9000)
    strip = begun(300)
    strip.show()
    if os.fork():
        os._exit(0)
    def show():
        while True:
            try:
                strip.show()
            except RuntimeError:
                return
    def close():
        time.sleep(0.2)
        strip.close()
        assert fake.fake_maps() == 0
    run(show, close)
"""

SCRIPTS["SPI with standard input closed"] = """
    os.close(0)
    strip = begun(pin=10)
    strip.show()
    strip.close()
    try:
        os.fstat(0)
    except OSError:
        pass
    else:
        raise AssertionError("the SPI device is still open")
    assert os.open(os.devnull, os.O_RDONLY) == 0
"""


def run_script(script: str, **environment: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", PRELUDE + textwrap.dedent(script)],
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
        env={**os.environ, **environment},
    )
    assert (result.returncode, result.stderr) == (0, ""), result.stdout + result.stderr
    return result.stdout


@pytest.mark.usefixtures("fake_library_path")
@pytest.mark.parametrize("script", SCRIPTS)
def test_script(script: str) -> None:
    output = run_script(SCRIPTS[script])

    assert output.splitlines()[-1] == CLEAN
    assert ("blanked" in output) == ("can still show" in script)


@pytest.mark.usefixtures("fake_library_path")
@pytest.mark.skipif(
    not sysconfig.get_config_var("Py_GIL_DISABLED"), reason="needs free threading"
)
def test_the_gil_stays_off_after_a_show() -> None:
    script = """
        begun().show()
        assert not sys._is_gil_enabled()
    """
    environment = {k: v for k, v in os.environ.items() if k != "PYTHON_GIL"}
    subprocess.run(
        [sys.executable, "-c", PRELUDE + textwrap.dedent(script)],
        check=True,
        env=environment,
        timeout=120,
    )
