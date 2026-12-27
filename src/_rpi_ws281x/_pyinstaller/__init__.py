"""Tells PyInstaller where the hook is that collects libws281x.so."""

import os


def get_hook_dirs() -> list[str]:
    return [os.path.dirname(__file__)]
