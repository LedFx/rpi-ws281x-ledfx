"""What the installed package declares to other tools."""

from importlib.metadata import entry_points
from pathlib import Path


def test_pyinstaller_finds_the_hook() -> None:
    (entry,) = (
        entry
        for entry in entry_points(group="pyinstaller40", name="hook-dirs")
        if entry.value.startswith("_rpi_ws281x")
    )
    folders = entry.load()()

    assert [(Path(f) / "hook-_rpi_ws281x.py").is_file() for f in folders] == [True]
