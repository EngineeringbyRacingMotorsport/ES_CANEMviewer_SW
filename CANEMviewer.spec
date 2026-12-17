# PyInstaller recipe for the packaged app: run it with `just build`. A folder, as
# a one-file app unpacks itself on every start, which takes three times as long.
import importlib.util
import shutil
from PyInstaller.utils.hooks import collect_data_files

# Only installed when Tk is older than 8.7; its data is the Tcl package and its library
has_tksvg = importlib.util.find_spec("tksvg") is not None

a = Analysis(
    ["tools/launch.py"],
    pathex=["."],
    datas=[
        ("src/icons", "src/icons"),
        ("*.json", "."),
        *(collect_data_files("tksvg", includes=["*.tcl", "*.dll", "*.so", "*.dylib"]) if has_tksvg else []),
    ],
    # python-can loads the adapters' interfaces by name, so PyInstaller can't see them
    hiddenimports=["can.interfaces.vector", "can.interfaces.pcan", "can.interfaces.socketcan"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="CANEMviewer", console=False, icon="src/icons/app.png")
COLLECT(exe, a.binaries, a.datas, name="CANEMviewer")
shutil.make_archive(f"{DISTPATH}/CANEMviewer", "zip", DISTPATH, "CANEMviewer")
