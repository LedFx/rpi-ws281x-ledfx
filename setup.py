"""Builds libws281x.so, which ctypes loads. It is not a Python extension."""

from setuptools import Extension, setup
from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.command.build_ext import build_ext

C_LIBRARY = "ext/rpi_ws281x"


class BuildLibrary(build_ext):
    def get_ext_filename(self, fullname: str) -> str:
        # A plain name, without the tag of the Python that built it.
        return fullname.replace(".", "/") + ".so"

    def get_export_symbols(self, ext: Extension) -> list[str]:
        # There is no PyInit function to export.
        return []


class PlatformWheel(bdist_wheel):
    """One wheel for each platform, for every Python 3."""

    def finalize_options(self) -> None:
        super().finalize_options()
        self.root_is_pure = False

    def get_tag(self) -> tuple[str, str, str]:
        return "py3", "none", super().get_tag()[2]


setup(
    ext_modules=[
        Extension(
            "_rpi_ws281x.libws281x",
            sources=[
                "src/shim/rpiws.c",
                *(
                    f"{C_LIBRARY}/{name}.c"
                    for name in ("mailbox", "pwm", "pcm", "dma", "rpihw")
                ),
            ],
            # The shim includes ws2811.c.
            depends=[f"{C_LIBRARY}/ws2811.c"],
            include_dirs=[C_LIBRARY],
            extra_compile_args=[
                "-std=gnu99",
                "-O2",
                "-g0",
                "-fvisibility=hidden",
                "-pthread",
            ],
            extra_link_args=["-pthread"],
            libraries=["m"],
        )
    ],
    cmdclass={"build_ext": BuildLibrary, "bdist_wheel": PlatformWheel},
)
