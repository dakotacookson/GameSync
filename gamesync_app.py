"""Entry point for the packaged SaveFerry.exe (no console window).

Double-clicking runs the app; command-line use (SaveFerry.exe scan) still works."""
import os
import sys

if sys.stdout is None:                     # windowed build: give print() somewhere to go
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from gamesync.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main(sys.argv[1:] or ["run"])
