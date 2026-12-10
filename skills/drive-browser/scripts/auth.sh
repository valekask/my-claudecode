#!/usr/bin/env bash
#
# LEGACY SHIM — use login.py. Kept only until the ILO setup moves to project.toml and
# ~/.config/test-browser/ (FNA-15478); then this file is removed (D29).
#
# Same contract as the old auth.sh, so current callers keep working:
#   auth.sh [session] [base_url]      prints REUSED | LOGGED_IN | FAILED …, exit 0 / 1
# Inputs (unchanged): TEST_BROWSER_BASE_URL (or arg 2), TEST_BROWSER_USERNAME / _PASSWORD
# (env, else the legacy .test-browser/.env.local chain), optional selector overrides
# TEST_BROWSER_LOGIN_USER / _PASS / _SUBMIT. No overrides → login.py's generic form fill.
# Any login.py outcome other than REUSED / LOGGED_IN is printed as "FAILED <outcome>".

SESSION="${1:-smoke}"
BASE_URL="${2:-${TEST_BROWSER_BASE_URL:?TEST_BROWSER_BASE_URL not set (or pass the base URL as arg 2)}}"

out="$(python3 "$(dirname "$0")/login.py" "$SESSION" --url "$BASE_URL" 2>&1)"
case "$out" in
  REUSED*|LOGGED_IN*) printf '%s\n' "$out"; exit 0 ;;
esac
printf 'FAILED  %s\n' "$out"
exit 1
