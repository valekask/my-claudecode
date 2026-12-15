#!/usr/bin/env python3
"""Reuse a live browser session, else log in once — the agent never sees the password.

  login.py <session> --url <page> --actor <actor> [--ready <selector>] [--json]
  login.py <session> --url <page> --manual [--ready <selector>]      # a person logs in
  login.py <session> --url <page> --actor <actor> --reset-attempts    # after a person fixed the account

--url is the page to log in through: the app's start or sign-in page (project.md says which). Its host
selects the account. Open deep links yourself after REUSED / LOGGED_IN: a deep link can show a form that
is not a login form.

Account: `.test-browser/credentials.toml` (git-ignored), found from the current dir up to the git
top-level; in a git worktree without the file, the main working tree's copy. Shape:

  [[account]]
  host = "im-uat.fnalab.com"      # the --url host (or host:port)
  actor = "admin"
  login = "…"
  password = "…"

Only this script reads the file. No output holds a login or a password.

Logged in = on the --url host AND the page settled (the URL stopped changing) AND no visible password
field AND not on a …callback page AND the --ready marker visible (when given). A visible --ready marker
counts on a page that did not settle.

Credentials are typed only on a plain login form (one visible password field and one user field in its
form, nothing else to fill) on the origin of the page that login.py itself opened from --url, after it
settled: the --url origin, or the sign-in origin the app redirected to. The origin is checked again
immediately before the fill. Any failure after the fill closes the session (a field may still hold a
value). Max 2 form submits per account without a success in between; --reset-attempts clears the count.
A login holds the account's lock from the count to the outcome, so parallel logins of one account wait.

Prints one line `<STATUS>  session=… actor=… host=… <detail>`, plus `fix: …` on a stop.
  REUSED | LOGGED_IN                                     exit 0
  REFUSED | LOGIN_FAILED | MANUAL_NEEDED | UNREACHABLE   exit 1   (browser outcome)
  NO_CREDS | BAD_CONFIG                                  exit 2   (no browser opened)
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

TB_DIR = ".test-browser"
CREDS = "credentials.toml"
MAX_ATTEMPTS = 2
PLACEHOLDER = re.compile(r"^(|CHANGE_?ME|TODO|xxx+|…|\.\.\.)$", re.I)
PC_TIMEOUT = 60
EXIT = {"REUSED": 0, "LOGGED_IN": 0,
        "REFUSED": 1, "LOGIN_FAILED": 1, "MANUAL_NEEDED": 1, "UNREACHABLE": 1}


class Stop(Exception):
    def __init__(self, code, message, fix=None):
        super().__init__(message)
        self.code, self.message, self.fix = code, message, fix


# ---------------------------------------------------------------- credentials (only this script reads them)


def _git(start, *args):
    try:
        r = subprocess.run(["git", "-C", str(start), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def find_tb_dir(start=None):
    """Walk up from `start` to the git top-level (or the filesystem root) for `.test-browser/`."""
    here = Path(start or os.getcwd()).resolve()
    top = _git(here, "rev-parse", "--show-toplevel")
    for d in [here, *here.parents]:
        if (d / TB_DIR).is_dir():
            return d / TB_DIR
        if top and d == Path(top).resolve():
            break
    return None


def credentials_file(tb):
    """The credentials file for `tb`: its own, else the main working tree's (a worktree has no copy of the
    git-ignored file). → Path or None"""
    if tb is None:
        return None
    if (tb / CREDS).is_file():
        return tb / CREDS
    top, common = _git(tb, "rev-parse", "--show-toplevel"), _git(tb, "rev-parse", "--path-format=absolute",
                                                                  "--git-common-dir")
    if top and common:
        main = Path(common).parent / Path(tb).resolve().relative_to(Path(top).resolve()) / CREDS
        if main.is_file():
            return main
    return None


def load_accounts(path):
    """[[account]] tables of credentials.toml. Raises Stop BAD_CONFIG; a message never holds a value."""
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        # The decode error names a line and column only, never a value.
        raise Stop("BAD_CONFIG", f"{CREDS} is not valid TOML ({e.args[0].split('(')[-1].rstrip(')')})",
                   f"fix the TOML syntax in {path}")
    accounts = data.get("account", [])
    if not isinstance(accounts, list) or not all(isinstance(a, dict) for a in accounts):
        raise Stop("BAD_CONFIG", f"{CREDS} must hold [[account]] tables", f"use [[account]] tables in {path}")
    for i, a in enumerate(accounts):
        if not all(isinstance(a.get(k), str) and a[k].strip() for k in ("host", "actor")):
            raise Stop("BAD_CONFIG", f"[[account]] #{i + 1} needs host and actor", f"fix [[account]] #{i + 1} in {path}")
    return accounts


def _hosts(url):
    """The names an account `host` may use for this URL: the host name, and host:port with a port."""
    p = urlsplit(url)
    out = {p.hostname or ""}
    try:
        if p.port:
            out.add(f"{p.hostname}:{p.port}")
    except ValueError:
        pass
    return out


def find_account(url, actor, start=None):
    """(login, password) of `actor` for the URL's host. Raises Stop NO_CREDS / BAD_CONFIG; never prints a value."""
    tb = find_tb_dir(start)
    path = credentials_file(tb)
    where = path or (tb / CREDS if tb else f"{TB_DIR}/{CREDS}")
    host = urlsplit(url).hostname
    fix = f'add [[account]] host = "{host}" actor = "{actor}" login = "…" password = "…" to {where}'
    if path is None:
        raise Stop("NO_CREDS", f"no {CREDS} found (here or in the main working tree)", fix)
    hosts = _hosts(url)
    hits = [a for a in load_accounts(path) if a["host"].strip().lower() in hosts and a["actor"].strip() == actor]
    if not hits:
        raise Stop("NO_CREDS", f"no account for {host} + {actor} in {path}", fix)
    if len(hits) > 1:
        raise Stop("BAD_CONFIG", f"{len(hits)} accounts for {host} + {actor} in {path}", "keep one of them")
    login, pw = hits[0].get("login"), hits[0].get("password")
    for key, val in (("login", login), ("password", pw)):
        if not isinstance(val, str) or PLACEHOLDER.match(val.strip()):
            raise Stop("NO_CREDS", f"{host} + {actor}: {key} is missing or a placeholder in {path}", fix)
    return login, pw


def list_accounts(start=None):
    """[(host, actor)] of credentials.toml — never a login or a password. → (path | None, list)"""
    path = credentials_file(find_tb_dir(start))
    if path is None:
        return None, []
    return path, [(a["host"].strip(), a["actor"].strip()) for a in load_accounts(path)]


# ---------------------------------------------------------------- attempt counter


def attempts_file(url, actor, start=None):
    tb = find_tb_dir(start)
    base = tb / ".temp" if tb else Path(tempfile.gettempdir())
    name = re.sub(r"[^\w.-]", "_", f"{urlsplit(url).hostname}.{actor}")
    return base / "login-attempts" / f"{name}.json"


@contextmanager
def account_lock(path):
    """An exclusive lock on the account's counter, held from the count to the outcome of one login."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def attempts_used(path):
    """Failed submits since the last success. A file that cannot be read is a stop (fail closed: a lost
    count could allow more wrong-password submits)."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return 0
    except (OSError, ValueError):
        data = None
    n = data.get("failed") if isinstance(data, dict) else None
    if type(n) is int and n >= 0:
        return n
    raise Stop("LOGIN_FAILED", f"the login attempt counter is unreadable: {path}",
               "run again with --reset-attempts (the file only counts login attempts)")


def set_attempts(path, n):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"failed": n}))
    os.replace(tmp, path)


def redact(text, *values):
    """`text` with every credential value replaced by *** (case-insensitive: a page may change the case)."""
    if not isinstance(text, str):
        return text
    for v in values:
        if isinstance(v, str) and v:
            text = re.sub(re.escape(v), "***", text, flags=re.I)
    return text


def origin(url):
    """scheme://host[:port] as a browser writes it (lower case, default port dropped); '' when none."""
    p = urlsplit(url or "")
    try:
        port = p.port
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.hostname:
        return ""
    default = {"http": 80, "https": 443}[p.scheme]
    return f"{p.scheme}://{p.hostname.lower()}" + (f":{port}" if port and port != default else "")


# ---------------------------------------------------------------- browser


class Browser:
    """Thin playwright-cli wrapper. Every call is --raw (no snapshot section, no echoed code)."""

    def __init__(self, session, headed=False):
        self.session, self.headed = session, headed

    def pc(self, *args, timeout=PC_TIMEOUT):
        try:
            r = subprocess.run(["playwright-cli", f"-s={self.session}", "--raw", *args],
                               capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            raise Stop("LOGIN_FAILED", "playwright-cli is not installed", "npm install -g @playwright/cli")
        except subprocess.TimeoutExpired:
            raise Stop("LOGIN_FAILED", f"the browser did not answer in {timeout} s ({args[0]})",
                       f"close the session (kill-playwright-browsers.sh {self.session}) and run again")
        return r.returncode, r.stdout.strip()

    def exists(self):
        try:
            r = subprocess.run(["playwright-cli", "list"], capture_output=True, text=True, timeout=PC_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return re.search(r"(^|\s)-?\s*" + re.escape(self.session) + r"[:\s]", r.stdout, re.M) is not None

    def go(self, url):
        """Open the URL (a new or the existing session). A failed navigation is a stop: the page would
        still show the one before."""
        if self.exists():
            rc, out = self.pc("goto", url)
        else:
            rc, out = self.pc("open", *(["--headed"] if self.headed else []), url)
        if rc != 0:
            last = (out.splitlines() or ["no output"])[-1][:200]
            raise Stop("UNREACHABLE", f"the browser could not open {url}: {last}",
                       "check that the server is up and reachable (VPN?), or start the local app")

    def close(self):
        self.pc("close")

    def run_code(self, code):
        """Run a JS function `async page => …` that returns a JSON string; → dict."""
        _, out = self.pc("run-code", code)
        return _parse_result(out)

    def run_code_file(self, code):
        """Same as run_code, but the code goes through a 0600 file that is removed at once."""
        d = tempfile.mkdtemp(prefix="tb-login-")
        try:
            os.chmod(d, 0o700)
            f = Path(d) / "step.js"
            fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(code)
            _, out = self.pc("run-code", "--filename", str(f))
        finally:
            shutil.rmtree(d, ignore_errors=True)
        return _parse_result(out)


def _parse_result(out):
    """--raw run-code prints the returned value as JSON; ours is a JSON string → parse twice."""
    for line in reversed(out.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            v = json.loads(line)
            if isinstance(v, str):
                v = json.loads(v)
            if isinstance(v, dict):
                return v
        except ValueError:
            continue
    return {"error": (out.splitlines() or ["no output"])[-1][:200]}


PROBE_JS = """async page => {
  const ready = %(ready)s, wait = %(wait)d;
  const out = { href: page.url() };
  try { out.pw = await page.locator('input[type=password]:visible').count(); } catch (e) { out.pw = -1; }
  try { out.state = await page.evaluate(() => document.readyState); } catch (e) { out.state = 'unknown'; }
  if (ready) {
    try { await page.locator(ready).first().waitFor({ state: 'visible', timeout: wait }); out.ready = true; }
    catch (e) { out.ready = false; }
  }
  return JSON.stringify(out);
}"""

CLEAR_STORAGE_JS = """async page => {
  try { await page.evaluate(() => { localStorage.clear(); sessionStorage.clear(); }); } catch (e) {}
  return JSON.stringify({ ok: true });
}"""

# The only code that ever holds the secret. %(cfg)s is a JSON object literal {user, pass, wait, origin}.
# It types only on a plain login form (one password field, one user field, nothing else to fill) on C.origin.
FILL_JS = r"""async page => {
  const C = %(cfg)s;
  const here = () => { try { return new URL(page.url()).origin; } catch (e) { return ''; } };
  const out = o => JSON.stringify(o);
  if (here() !== C.origin) return out({ ok: false, why: 'origin-changed' });
  const pws = page.locator('input[type=password]:visible');
  const n = await pws.count();
  if (n === 0) return out({ ok: false, why: 'no-password-field' });
  if (n > 1) return out({ ok: false, why: 'not-a-login-form' });
  const pw = pws.first();
  const kind = await pw.evaluate(p => {
    document.querySelectorAll('[data-tb-login-user]').forEach(e => e.removeAttribute('data-tb-login-user'));
    const root = p.form || p.closest('form') || document;
    const shown = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
    const skip = ['hidden', 'checkbox', 'radio', 'submit', 'button', 'reset', 'image'];
    const fields = Array.from(root.querySelectorAll('input, select, textarea')).filter(el => el !== p
      && shown(el) && !el.disabled && !el.readOnly && !skip.includes((el.getAttribute('type') || '').toLowerCase()));
    if (fields.length === 0) return 'no-user-field';
    const u = fields[0];
    if (fields.length > 1 || u.tagName !== 'INPUT'
        || !['text', 'email', 'tel', ''].includes((u.getAttribute('type') || '').toLowerCase())) return 'not-a-login-form';
    u.setAttribute('data-tb-login-user', '1');
    return 'ok';
  });
  if (kind !== 'ok') return out({ ok: false, why: kind });
  const user = page.locator('[data-tb-login-user]').first();
  // Neither value may leave the page in a message.
  const hide = s => [C.pass, C.user].reduce((t, v) => v ? t.split(v).join('***') : t, String(s));
  if (here() !== C.origin) return out({ ok: false, why: 'origin-changed' });
  const before = page.url();
  try {
    await user.fill(C.user, { timeout: C.wait });
    await pw.fill(C.pass, { timeout: C.wait });
    await pw.press('Enter', { timeout: C.wait });
  } catch (e) {
    return out({ ok: false, why: 'submit-error', typed: true, error: hide((e && e.message) || e).slice(0, 200) });
  }
  const end = Date.now() + C.wait;
  let still = true;
  while (Date.now() < end) {
    await page.waitForTimeout(250);
    try { still = await page.locator('input[type=password]:visible').first().isVisible(); } catch (e) { still = false; }
    if (!still || page.url() !== before) break;
  }
  let error = '';
  if (still) {
    try {
      const sel = '[role=alert]:visible, .alert:visible, .error:visible, [class*="error" i]:visible, '
                + '[id*="error" i]:visible, [class*="feedback" i]:visible';
      const t = (await page.locator(sel).allInnerTexts()).map(s => s.trim()).filter(Boolean);
      error = hide(Array.from(new Set(t)).join(' | ')).slice(0, 200);
    } catch (e) {}
  }
  return out({ ok: true, typed: true, still, error });
}"""


class Login:
    def __init__(self, browser, url, ready=None, settle_s=10, ready_s=8):
        self.b, self.url, self.ready = browser, url, ready
        self.app_host = urlsplit(url).hostname or ""
        self.settle_s, self.ready_s = settle_s, ready_s

    def probe(self, ready_wait_ms=0):
        js = PROBE_JS % {"ready": json.dumps(self.ready if ready_wait_ms else None), "wait": ready_wait_ms}
        return self.b.run_code(js)

    def settle(self, max_s=None):
        """Wait until the full URL stops changing (two equal reads, page loaded); → last probe + settled."""
        prev, st = None, {}
        for _ in range(int(max_s or self.settle_s)):
            time.sleep(1)
            st = self.probe()
            href = st.get("href")
            if href and href == prev and st.get("state") in ("complete", "interactive"):
                return {**st, "settled": True}
            prev = href
        return {**st, "settled": False}

    def classify(self, st):
        """in | callback | form | unreachable | unsettled | out

        Only a settled probe (`settled` True, a password-field count) decides; anything else is
        `unsettled` — unless the --ready marker is visible on the app host (an app may keep changing
        its URL)."""
        href = st.get("href") or ""
        p = urlsplit(href)
        if href.startswith("chrome-error:") or "error" in st and not href:
            return "unreachable"
        pw = st.get("pw")
        on_app = p.hostname == self.app_host
        if st.get("settled") is not True or not (isinstance(pw, int) and pw >= 0):
            if on_app and self.ready and pw == 0 and self.probe(self.ready_s * 1000).get("ready"):
                return "in"
            return "unsettled"
        if pw > 0:  # a logged-in page with a password field (a new-user form) is not a login form
            return "in" if on_app and self.ready and self.probe(1000).get("ready") else "form"
        if on_app and "callback" in (p.path or ""):
            return "callback"
        if on_app:
            if self.ready:
                return "in" if self.probe(self.ready_s * 1000).get("ready") else "out"
            return "in"
        return "out"

    def where(self, st):
        p = urlsplit(st.get("href") or "")
        return f"{p.hostname or 'unknown'}{p.path or ''}"

    def check_session(self):
        """Open --url in the session; recover a stranded callback once; wait out a silent refresh.
        → ('in'|'form'|'out'|'unsettled'|'unreachable', probe)"""
        self.b.go(self.url)
        st = self.settle()
        kind = self.classify(st)
        if kind == "callback":
            self.b.run_code(CLEAR_STORAGE_JS)
            self.b.go(self.url)
            st = self.settle()
            kind = self.classify(st)
        if kind in ("out", "unsettled", "callback"):
            st = self.settle(self.settle_s)  # a silent refresh or a slow redirect may still be in flight
            kind = self.classify(st)
            if kind == "callback":
                kind = "out"
        return kind, st

    def submit(self, user, password, form_origin, wait_ms=8000):
        cfg = {"user": user, "pass": password, "wait": wait_ms, "origin": form_origin}
        return self.b.run_code_file(FILL_JS % {"cfg": json.dumps(cfg)})


# ---------------------------------------------------------------- flow


def plan(args):
    """Everything that needs no browser. → dict; raises Stop."""
    if not origin(args.url):
        raise Stop("BAD_CONFIG", f"--url must be a full http(s) URL: {args.url!r}",
                   "pass the app's start or sign-in page, for example --url https://host/")
    host = urlsplit(args.url).hostname
    return {"url": args.url, "host": host, "actor": args.actor, "manual": args.manual, "ready": args.ready,
            "attempts": attempts_file(args.url, args.actor or "manual")}


def manual_login(p, browser, login, wait_s):
    """A person logs in in a headed window; poll until logged in (settled probes only)."""
    kind, st = login.check_session()
    if kind == "in":
        return "REUSED", st, ""
    browser.close()
    browser.headed = True
    browser.go(p["url"])
    print(f"MANUAL: log in to {p['host']} in the browser window that opened (waiting up to {wait_s} s)",
          file=sys.stderr, flush=True)
    end = time.time() + wait_s
    while time.time() < end:
        st = login.settle(3)
        if login.classify(st) == "in":
            return "LOGGED_IN", st, "(manual)"
    raise Stop("MANUAL_NEEDED", f"nobody logged in within {wait_s} s",
               f"log in to {p['host']} in the open window, then run login.py again")


def run(args):
    p = plan(args)
    if args.reset_attempts:
        with account_lock(p["attempts"]):
            set_attempts(p["attempts"], 0)
    if p["manual"]:
        browser = Browser(args.session, headed=True)
        status, st, note = manual_login(p, browser, Login(browser, p["url"], ready=p["ready"]), args.manual_wait)
        return status, p, st, note
    user, password = find_account(p["url"], p["actor"])  # NO_CREDS before any browser
    try:
        return browser_login(args, p, user, password)
    except Stop as e:  # a browser-derived message may hold a value the app echoed (a path, an error text)
        e.message, e.fix = redact(e.message, user, password), redact(e.fix, user, password)
        raise


def browser_login(args, p, user, password):
    browser = Browser(args.session)
    login = Login(browser, p["url"], ready=p["ready"])
    kind, st = login.check_session()
    if kind == "in":
        return "REUSED", p, st, ""
    if kind == "unreachable":
        raise Stop("UNREACHABLE", f"the browser could not open {p['url']}",
                   "check the server is up and reachable (VPN?), or start the local app")
    if kind != "form":
        why = (f"the page did not settle at {login.where(st)} (the URL kept changing, or the page could not "
               "be probed)") if kind == "unsettled" else f"not logged in and no login form at {login.where(st)}"
        if p["ready"]:
            why += f" (ready marker not visible: {p['ready']})"
        raise Stop("LOGIN_FAILED", why, "pass the app's start or sign-in page as --url (project.md), and "
                                        "--ready when project.md names a logged-in marker; a two-step login "
                                        "needs --manual")
    form_origin = origin(st.get("href"))
    path = p["attempts"]
    with account_lock(path):
        n = attempts_used(path)
        if n >= MAX_ATTEMPTS:
            raise Stop("LOGIN_FAILED", f"attempt limit reached ({n}/{MAX_ATTEMPTS} failed submits for "
                                       f"{p['host']} + {p['actor']})",
                       f"check the {p['host']} + {p['actor']} account in credentials.toml, then run again "
                       "with --reset-attempts")
        set_attempts(path, n + 1)
        n += 1
        try:
            r = login.submit(user, password, form_origin)
        except Stop:
            discard(browser)  # the browser did not answer: the fields may still hold the values
            raise
        r = {k: redact(v, user, password) for k, v in r.items()}
        if not r.get("ok"):
            if r.get("typed"):
                discard(browser)
            else:
                set_attempts(path, n - 1)  # nothing typed: not an attempt
            why = {"no-password-field": "the password field went away before the fill",
                   "no-user-field": "found a password field but no user field next to it (two-step login?)",
                   "not-a-login-form": f"the form at {login.where(st)} is not a plain login form (user + "
                                       "password); nothing was typed",
                   "origin-changed": f"the page left {form_origin} before the fill; nothing was typed",
                   "submit-error": f"the form fill or submit failed: {r.get('error') or 'no detail'}"}.get(
                r.get("why"), r.get("error") or "the form fill failed")
            raise Stop("LOGIN_FAILED", why, "pass the app's start or sign-in page as --url (project.md), "
                                            "or use --manual")
        st = login.settle()
        kind = login.classify(st)
        if kind == "callback":
            browser.run_code(CLEAR_STORAGE_JS)
            browser.go(p["url"])
            st = login.settle()
            kind = login.classify(st)
        if kind == "in":
            set_attempts(path, 0)
            note = f"(attempt {n}/{MAX_ATTEMPTS}"
            note += f", signed in on {urlsplit(form_origin).hostname})" if urlsplit(form_origin).hostname != p["host"] \
                else ")"
            return "LOGGED_IN", p, st, note
        discard(browser)  # not logged in after a submit: a field may still hold a value
        if kind == "form":
            err = r.get("error") or "the password field is still shown"
            raise Stop("REFUSED", f"login refused: {err} (attempt {n}/{MAX_ATTEMPTS})",
                       f"check the {p['host']} + {p['actor']} account (login and password) in credentials.toml")
        where = login.where(st) + (" (the page did not settle)" if kind == "unsettled" else "")
        raise Stop("LOGIN_FAILED", f"after submit: not logged in at {where} (attempt {n}/{MAX_ATTEMPTS})",
                   "check --url and --ready against project.md; watch it with --manual")


def discard(browser):
    """Close the session: a field may still hold a credential, and a later snapshot would show it."""
    try:
        browser.close()
    except Stop:
        pass


def emit(status, p, note, fix, as_json, session):
    rec = {"status": status, "session": session, "actor": p.get("actor"), "host": p.get("host"),
           "message": note or None, "fix": fix}
    if as_json:
        print(json.dumps(rec))
        return
    parts = [status, f"session={session}"] + [f"{k}={rec[k]}" for k in ("actor", "host") if rec[k]]
    print("  ".join(parts + ([note] if note else [])))
    if fix:
        print(f"fix: {fix}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session", help="playwright-cli session name (reused across calls)")
    ap.add_argument("--url", required=True, help="the page to log in through; its host selects the account")
    ap.add_argument("--actor", help="the account's actor in credentials.toml")
    ap.add_argument("--ready", help="a selector visible only when logged in (project.md)")
    ap.add_argument("--manual", action="store_true", help="a person logs in in a headed window")
    ap.add_argument("--reset-attempts", action="store_true", help="clear the attempt count (after an account fix)")
    ap.add_argument("--manual-wait", type=int, default=300, help="seconds to wait for a manual login")
    ap.add_argument("--json", action="store_true", help="print one JSON object")
    a = ap.parse_args(argv)
    if not a.actor and not a.manual:
        ap.error("--actor is required (or --manual)")
    fallback = {"actor": a.actor, "host": urlsplit(a.url).hostname}
    try:
        status, p, _, note = run(a)
        emit(status, p, note, None, a.json, a.session)
        return EXIT.get(status, 1)
    except Stop as e:
        emit(e.code, fallback, e.message, e.fix, a.json, a.session)
        return EXIT.get(e.code, 2)


if __name__ == "__main__":
    sys.exit(main())
