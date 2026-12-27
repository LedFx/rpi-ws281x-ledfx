from PyInstaller.utils.hooks import collect_dynamic_libs, copy_metadata

# ctypes loads libws281x.so, which PyInstaller doesn't see as an import.
binaries = collect_dynamic_libs("_rpi_ws281x")
# rpi_ws281x.__version__ is read from it.
datas = copy_metadata("rpi-ws281x-ledfx")
