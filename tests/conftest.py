"""The tests run the real C code on fake hardware (fake_hardware.c).

They use the installed package, never the one in src.
"""

import ctypes
import gc
import os
import shlex
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from _rpi_ws281x import _native

ROOT = Path(__file__).resolve().parents[1]

# A subprocess test finds the built library here, and loads it with _native.load.
FAKE_LIBRARY_VARIABLE = "RPIWS_FAKE_LIBRARY"


def build_fake_library(folder: Path) -> Path:
    """Compile the shim and the C library against the fake hardware."""
    library = ROOT / "ext" / "rpi_ws281x"
    output = folder / "libws281x-fake.so"
    redirected = (
        "usleep",
        "open",
        "ioctl",
        "mmap",
        "munmap",
        "mknod",
        "clock_gettime",
        "malloc",
        "calloc",
        "free",
    )
    command = [
        *shlex.split(os.environ.get("CC", "cc")),
        "-shared",
        "-fPIC",
        "-std=gnu99",
        "-g",
        "-O1",
        # Fortified headers define open() themselves, which the renaming breaks.
        "-U_FORTIFY_SOURCE",
        "-pthread",
        *(f"-D{name}=fake_{name}" for name in redirected),
        f"-I{library}",
        str(ROOT / "src" / "shim" / "rpiws.c"),
        *(str(library / name) for name in ("mailbox.c", "pwm.c", "pcm.c", "dma.c")),
        str(ROOT / "tests" / "fake_hardware.c"),
        "-lm",
        "-o",
        str(output),
    ]
    subprocess.run(command, check=True)
    return output


class Fake:
    """The controls of the fake hardware."""

    PI4 = 3
    NO_PI = 0

    def __init__(self, library: ctypes.CDLL) -> None:
        self.library = library

    def reset(self) -> None:
        self.library.fake_reset()

    def board(self, board: int) -> None:
        self.library.fake_board(board)

    def fail(self, step: str) -> None:
        self.library.fake_fail(step.encode())

    def fail_mmap(self, nth: int) -> None:
        self.library.fake_fail_mmap(nth)

    def fail_malloc(self, nth: int) -> None:
        self.library.fake_fail_malloc(nth)

    def frame_time(self, microseconds: int) -> None:
        self.library.fake_frame_time(microseconds)

    def dma_error(self, *channels: int) -> None:
        """Make DMA channels fail. All of them, if none is named."""
        mask = sum(1 << channel for channel in channels) or 0xFFFF
        self.library.fake_dma_error(mask)

    @property
    def maps(self) -> int:
        return self.library.fake_maps()

    @property
    def mailbox_blocks(self) -> int:
        return self.library.fake_mailbox_blocks()

    @property
    def heap_blocks(self) -> int:
        return self.library.fake_heap_blocks()

    @property
    def frames(self) -> int:
        return self.library.fake_frames()

    @property
    def torn_frames(self) -> int:
        return self.library.fake_torn_frames()

    @property
    def mixed_frames(self) -> int:
        return self.library.fake_mixed_frames()

    @property
    def bad_unmaps(self) -> int:
        return self.library.fake_bad_unmaps()

    def frame(self) -> bytes:
        """The bytes the last frame sent."""
        buffer = ctypes.create_string_buffer(1 << 20)
        length = self.library.fake_frame(buffer, len(buffer))
        return buffer.raw[:length]


@pytest.fixture(scope="session")
def fake_library_path(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    path = build_fake_library(tmp_path_factory.mktemp("fake"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(FAKE_LIBRARY_VARIABLE, str(path))
        yield path


@pytest.fixture(scope="session")
def fake_cdll(fake_library_path: Path) -> ctypes.CDLL:
    return _native.load(fake_library_path)


@pytest.fixture
def fake(fake_cdll: ctypes.CDLL, monkeypatch: pytest.MonkeyPatch) -> Iterator[Fake]:
    hardware = Fake(fake_cdll)
    gc.collect()
    hardware.reset()
    monkeypatch.setattr(_native, "library", fake_cdll)
    yield hardware
    # Strips of this test must be gone before the next reset.
    gc.collect()
    assert (hardware.bad_unmaps, hardware.mixed_frames) == (0, 0)
