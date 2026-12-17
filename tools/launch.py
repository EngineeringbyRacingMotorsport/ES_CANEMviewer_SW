"""
Entry point of the packaged app (see CANEMviewer.spec). Use `just run` to run
the app from the source.
"""

import os
import sys
from src.main import main

if __name__ == "__main__":
    # The app looks for the signals JSONs in the current folder; PyInstaller unpacks them here
    os.chdir(sys._MEIPASS)  # pyright: ignore[reportAttributeAccessIssue]
    main()
