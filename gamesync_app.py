"""Entry point for the packaged SaveFerry.exe (no console window).

Double-clicking runs the app; command-line use (SaveFerry.exe scan) still works."""
import os
import sys

if sys.stdout is None:                     # windowed build: give print() somewhere to go
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from gamesync import selfupdate  # noqa: E402

if __name__ == "__main__":
    # A restart or update hands over here: wait for the old copy, or put this one in its place.
    if not selfupdate.on_start(sys.argv[1:] or ["run"]):
        sys.exit(0)
    from gamesync.__main__ import main
    main(sys.argv[1:] or ["run"])
