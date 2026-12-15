#!/usr/bin/env bash
# Kill leaked Playwright browser daemons and their Chrome processes.
#
# The drive-browser skill keeps a PERSISTENT Playwright daemon per named session
# (that's how it reuses an authenticated login). Each daemon owns a Chrome that
# registers with macOS as its own "Google Chrome" app instance — so leaked ones
# show up as extra Chrome entries in the Dock / app switcher, sometimes with an
# unresponsive window you can't close.
#
# Safety: only processes matching a Playwright marker are ever touched —
#   daemon: playwright-core/lib/entry/cliDaemon.js
#   chrome: --user-data-dir=.../playwright_chromiumdev_profile-*
# Your real Chrome has neither, so it can never be selected.
#
# Usage:
#   kill-playwright-browsers.sh --list         # show sessions, kill nothing
#   kill-playwright-browsers.sh                # kill ALL playwright sessions
#   kill-playwright-browsers.sh smoke tooltip  # kill only these sessions and their own
#                                              # Chrome; exits 0 when none matched
set -uo pipefail

DAEMON_PAT='playwright-core/lib/entry/cliDaemon\.js'
CHROME_PAT='user-data-dir=.*playwright_chromiumdev_profile'

list_sessions() {
    pgrep -f "$DAEMON_PAT" 2>/dev/null | while read -r p; do
        printf '  %-7s %-12s %s\n' "$p" \
            "$(ps -p "$p" -o etime= 2>/dev/null | tr -d ' ')" \
            "$(ps -p "$p" -o command= 2>/dev/null | sed -E 's/.*cliDaemon\.js *//')"
    done
}

if [[ "${1:-}" == "--list" ]]; then
    echo "Playwright browser sessions (pid / age / session):"
    out=$(list_sessions); [[ -n "$out" ]] && echo "$out" || echo "  (none)"
    exit 0
fi

# Resolve which daemons to kill.
daemons=()
if [[ $# -gt 0 ]]; then
    for want in "$@"; do
        while read -r p; do
            name=$(ps -p "$p" -o command= 2>/dev/null | sed -E 's/.*cliDaemon\.js *//')
            [[ "$name" == "$want" ]] && daemons+=("$p")
        done < <(pgrep -f "$DAEMON_PAT" 2>/dev/null)
    done
    # Already gone is the goal state (an abort path reaping twice), not an error.
    [[ ${#daemons[@]} -eq 0 ]] && { echo "No playwright session matched: $* — nothing to kill."; exit 0; }
else
    while read -r p; do daemons+=("$p"); done < <(pgrep -f "$DAEMON_PAT" 2>/dev/null)
fi

chromes=()
if [[ $# -gt 0 ]]; then
    # Named sessions: only the Chrome each daemon launched (its direct child), so a
    # parallel session's browser (another smoke run, a demo recording) is never hit.
    # Chrome's helper processes are its children and exit with it.
    for d in "${daemons[@]}"; do
        while read -r p; do chromes+=("$p"); done < <(pgrep -P "$d" 2>/dev/null)
    done
else
    while read -r p; do chromes+=("$p"); done < <(pgrep -f "$CHROME_PAT" 2>/dev/null)
fi

if [[ ${#daemons[@]} -eq 0 && ${#chromes[@]} -eq 0 ]]; then
    echo "Nothing to kill — no leaked Playwright browsers."
    exit 0
fi

# Belt-and-braces: never signal a Chrome that lacks the playwright profile flag.
safe_chromes=()
for p in "${chromes[@]:-}"; do
    [[ -z "$p" ]] && continue
    if ps -p "$p" -o command= 2>/dev/null | grep -q 'playwright_chromiumdev_profile'; then
        safe_chromes+=("$p")
    else
        echo "REFUSING $p — no playwright profile flag (not ours)"
    fi
done

echo "Killing ${#daemons[@]} daemon(s) and ${#safe_chromes[@]} chrome process(es):"
for p in "${daemons[@]:-}"; do
    [[ -z "$p" ]] && continue
    echo "  daemon $p  $(ps -p "$p" -o command= 2>/dev/null | sed -E 's/.*cliDaemon\.js *//')"
done

kill -TERM "${daemons[@]:-}" "${safe_chromes[@]:-}" 2>/dev/null
sleep 2
# Anything still standing gets SIGKILL (orphaned Chromes ignore TERM sometimes).
still=()
for p in "${daemons[@]:-}" "${safe_chromes[@]:-}"; do
    [[ -z "$p" ]] && continue
    kill -0 "$p" 2>/dev/null && still+=("$p")
done
if [[ ${#still[@]} -gt 0 ]]; then
    echo "SIGKILL for ${#still[@]} stubborn process(es)"
    kill -9 "${still[@]}" 2>/dev/null
fi

sleep 1
echo
echo "Remaining playwright sessions:"
out=$(list_sessions); [[ -n "$out" ]] && echo "$out" || echo "  (none — clean)"
echo
echo "Note: killing a session drops its saved login, so the next smoke run logs in again."
