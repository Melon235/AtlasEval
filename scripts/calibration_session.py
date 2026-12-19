#!/usr/bin/env python3
"""Repository shortcut to the same calibration commands shipped in the wheel."""

from atlaseval.calibration.cli import commands
from atlaseval.cli import errors

if __name__ == "__main__":
    commands(errors)()
