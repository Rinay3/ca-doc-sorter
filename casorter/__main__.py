import multiprocessing
import sys

from casorter.app import main

if __name__ == "__main__":
    multiprocessing.freeze_support()  # required for PyInstaller builds on Windows
    sys.exit(main())
