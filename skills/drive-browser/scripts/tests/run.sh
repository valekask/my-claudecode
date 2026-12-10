#!/usr/bin/env bash
# Run the drive-browser script self-tests (Python stdlib unittest).
# The live login tests need playwright-cli; set TB_SKIP_LIVE=1 to skip them (~70 s).
cd "$(dirname "$0")" && exec python3 -m unittest discover -s . -p 'test_*.py' "$@"
