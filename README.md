# rpi-ws281x-ledfx

> **Note:** This is a fork of the original [rpi-ws281x-python](https://github.com/rpi-ws281x/rpi-ws281x-python) maintained by the [LedFx](https://github.com/LedFx) team.
>
> **Why this fork exists:**
> - The original has no wheels, so every Pi compiles it
> - Its extension keeps Python's GIL while a frame goes out (9 ms for 300 LEDs), and turns the GIL on again on free-threaded Python
> - Its last commit is from 2024 and it carries a C library from 2023
> - LedFx needs a maintained release on every Raspberry Pi
>
> All credit for the [C library](https://github.com/jgarff/rpi_ws281x) goes to Jeremy Garff, and for the Python wrapper to Tony DiCola, Phil Howard and [Pimoroni](https://shop.pimoroni.com).
>
> **Original project:** https://github.com/rpi-ws281x/rpi-ws281x-python\
> **This fork:** https://github.com/LedFx/rpi-ws281x-ledfx

[![PyPI](https://img.shields.io/pypi/v/rpi-ws281x-ledfx.svg)](https://pypi.org/p/rpi-ws281x-ledfx)
[![License](https://img.shields.io/pypi/l/rpi-ws281x-ledfx.svg)](https://pypi.org/p/rpi-ws281x-ledfx)
[![Wheel](https://img.shields.io/pypi/wheel/rpi-ws281x-ledfx.svg)](https://pypi.org/p/rpi-ws281x-ledfx)
[![Python versions](https://img.shields.io/pypi/pyversions/rpi-ws281x-ledfx.svg)](https://pypi.org/p/rpi-ws281x-ledfx)
[![CI](https://github.com/LedFx/rpi-ws281x-ledfx/actions/workflows/build.yml/badge.svg)](https://github.com/LedFx/rpi-ws281x-ledfx/actions/workflows/build.yml)

Drive WS281x and SK6812 LEDs from a Raspberry Pi with Python.

## Install

```sh
pip install rpi-ws281x-ledfx
```

The import name is still `rpi_ws281x`. Run `pip uninstall rpi_ws281x` first, and don't install both: they provide the same module.

- There are wheels for 64-bit and 32-bit Raspberry Pi OS on a Pi 2 or newer. One wheel covers every Python from 3.11, free-threaded Python too.
- The Pi Zero and Pi 1 are ARMv6. They build from source, which needs gcc and a few seconds.
- The PWM and PCM pins need root. SPI needs the `gpio` and `spi` groups.
- The C library does not support the Pi 5.

## Usage

```python
from rpi_ws281x import Color, PixelStrip

strip = PixelStrip(300, 18)  # 300 LEDs on GPIO 18
strip.begin()
strip.setPixelColor(0, Color(255, 0, 0))  # the first LED red
strip.show()
strip.close()
```

## What is new against rpi_ws281x 5.0.0

- `strip.buffer` is a writable memoryview of unsigned 32-bit `0xWWRRGGBB` values, one for each LED. `numpy.asarray(strip.buffer)` shares the memory, so you can set a whole frame at once.
- `show()` lets other Python threads run while it waits.
- A frame is no longer changed while it goes out.
- `close()` is safe to call before `begin()`, after a failed `begin()`, twice, or from another thread. `closed` tells you if it was called.
- Using a strip before `begin()` or after `close()` raises `RuntimeError` instead of crashing.
- You can use several strips from several threads.
- The C library is newer and knows newer boards.

```python
import numpy
from rpi_ws281x import PixelStrip

strip = PixelStrip(300, 18)
strip.begin()
pixels = numpy.asarray(strip.buffer)  # no copy
pixels[:] = 0x000020  # every LED dim blue
pixels[::10] = 0xFF0000  # every tenth LED red
strip.show()
strip.close()
```

## What is gone

The SWIG internals of `_rpi_ws281x`:

- the accessors for the struct's `device`, `rpi_hw`, `render_wait_time` and the channels' shift values
- `new_ws2811_channel_t` and `delete_ws2811_channel_t`, which made a channel on its own
- `ws2811_channel_t_leds_set`, `ws2811_t_channel_get` and `ws2811_t_channel_set`

Its other functions work as before. `ws2811_channel_t_leds_get` gives the address of the LED memory as an `int`.

## Hardware

The LEDs can be driven by the PWM (2 independent channels), by PCM (1 channel) or by SPI (1 channel).

### GPIO usage

The hardware of the Pi limits which GPIOs work, and they depend on the method. GPIO numbers are not the pin numbers on the header. On a board with a 40-pin header:

| Method | GPIOs (header pin) |
| --- | --- |
| PWM channel 0 | 12 (pin 32), 18 (pin 12) |
| PWM channel 1 | 13 (pin 33), 19 (pin 35) |
| PCM | 21 (pin 40) |
| SPI0 MOSI | 10 (pin 19) |

The first boards, with 26 pins, take GPIO 10, 18 and 21 (Model B revision 1), or 10, 18 and 31 (Model B revision 2 and Model A).

### Several strips

PWM strips on two pins share one PWM, so they send one after the other, not at the same time, and the one that began last sets the frequency and the inversion for both. PCM strips take turns too. A strip on SPI holds up the others while it sends.

### Power and voltage

WS281x LEDs usually run at 5 V. Depending on the LED model and the length of the data line, 3.3 V on the data input may work, but in general use a level shifter from the Pi's 3.3 V to 5 V. You can also power the LEDs from 3.3 V to 3.6 V and connect the GPIO directly. They are dimmer then, and this is not recommended.

Know what you're doing with the hardware and electricity. Nobody here takes responsibility for damage, harm or mistakes.

### DMA channel

**Make sure the DMA channel you choose is not [already in use](https://forums.raspberrypi.com/viewtopic.php?p=609380#p609380) by the operating system.** For example, DMA channel 5 [corrupts the filesystem](https://github.com/jgarff/rpi_ws281x/issues/224) on the Pi 3 Model B. The default, channel 10, should be safe on the Pi 3 Model B, but this may change in future releases.

### Limitations of PWM

The library and the onboard audio both use the PWM, so you can't use them together. Blacklist the Broadcom audio module in `/etc/modprobe.d/snd-blacklist.conf`:

```
blacklist snd_bcm2835
```

If the audio device still loads, you may also need to comment it out in `/etc/modules`.

On a headless system you may also need to force audio through HDMI. Add this to `config.txt` (in `/boot`, or `/boot/firmware` on newer Raspberry Pi OS) and reboot:

```
hdmi_force_hotplug=1
hdmi_force_edid_audio=1
```

Some distributions use audio by default, even when nothing plays. If you need audio, use a USB audio device.

### Limitations of PCM

PCM rules out digital audio devices that use I2S. Analog audio works.

### SPI settings

With SPI the LED strip must be the only device on the SPI bus. Both digital (I2S, PCM) and analog (PWM) audio work.

- Many distributions limit an SPI transfer to 4096 bytes. Raise it in `cmdline.txt` with `spidev.bufsiz=32768`.
- On a Pi 3, set the GPU core frequency to 250 MHz, or the SPI clock is wrong: add `core_freq=250` to `config.txt` and reboot.
- On a Pi 4, turn off dynamic frequency clocking: add `core_freq_min=500` to `config.txt`. `core_freq` can stay, since the default 500 MHz suits SPI.
- To drive the LEDs without root, be in the `gpio` and `spi` groups.

### PWM, PCM or SPI

PWM and PCM send the signal by DMA. One DMA transfer is at most 65536 bytes, and each LED needs 12 bytes (4 colors, 8 symbols for each color, 3 bits for each symbol). That is about 5400 LEDs on one string with PCM, and 2700 on each string with PWM. Only PWM drives 2 strings at the same time, as the two channels of one strip object in the low-level API. SPI uses the kernel's SPI driver, which also uses DMA for transfers over 96 bytes. In practice, power and signal quality limit you first.

With a string of 240 LEDs, the CPU load on a Pi 2 is about 5% with PWM, 5% with PCM and 1% with SPI.

## License

The Python wrapper is under the [BSD 2-Clause license](https://github.com/LedFx/rpi-ws281x-ledfx/blob/main/LICENSE) (Pimoroni). The C library is BSD licensed too, and its source files carry [3-clause notices](https://github.com/LedFx/rpi-ws281x-ledfx/blob/main/LICENSES/rpi_ws281x-notices.txt) from Jeremy Garff, Ton van Overbeek and Broadcom.

## Development

You need [uv](https://docs.astral.sh/uv/) and a C compiler. The tests run the real C code on fake hardware, so any Linux PC will do.

With uv alone:

```sh
git submodule update --init
uv sync --group test --group dev           # builds the library
uv run pytest                              # run the tests
uv run --only-group dev ruff check --fix   # lint
uv run --only-group dev ruff format        # format
```

CI runs the other checks (actionlint, zizmor, ...), and autofix.ci commits what
it can repair to your pull request.

To run all of them yourself, install [mise](https://mise.jdx.dev). It provides
uv and the other tools, in the versions that CI uses:

```sh
git submodule update --init
mise install
mise run setup                      # the same uv sync as above
mise run check                      # ruff, actionlint, zizmor, ...
mise run fix                        # repairs what can be repaired
mise run test                       # the same pytest as above
mise exec -- hk install --mise      # optional: git checks each commit
```

The checks run in [hk](https://hk.jdx.dev), which has no build for Intel Macs.
There, `check` and `fix` don't work: leave those checks to CI.

See [MAINTAINING.md](https://github.com/LedFx/rpi-ws281x-ledfx/blob/main/MAINTAINING.md) for releases and updates.
