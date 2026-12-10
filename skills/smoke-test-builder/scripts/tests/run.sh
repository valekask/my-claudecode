#!/usr/bin/env bash
# Run the smoke-test-builder script self-tests (Python stdlib unittest).
cd "$(dirname "$0")" && exec python3 -m unittest discover -s . -p 'test_*.py' "$@"
