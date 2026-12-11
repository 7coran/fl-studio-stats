#!/bin/sh
# Linux/macOS launcher (FL Studio under Wine). Needs python3 + tkinter (e.g. apt install python3-tk).
cd "$(dirname "$0")" && exec python3 flkit.py "$@"
