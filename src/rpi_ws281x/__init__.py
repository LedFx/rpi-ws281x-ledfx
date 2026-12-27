# New canonical package, to support `import rpi_ws281x`
from importlib.metadata import PackageNotFoundError as _PackageNotFoundError
from importlib.metadata import version as _version

from _rpi_ws281x import *  # noqa: F403

from .rpi_ws281x import RGBW, Adafruit_NeoPixel, Color, PixelStrip, ws  # noqa: F401

try:
    __version__ = _version("rpi-ws281x-ledfx")
except _PackageNotFoundError:
    __version__ = "unknown"
