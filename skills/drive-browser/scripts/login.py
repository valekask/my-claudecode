#!/usr/bin/env python3
"""Reuse a live browser session, else log in once — the agent never sees the password.

  login.py <session> --server <name|url> --actor <actor> [--route /path] [--run <id>] [--json]
  login.py <session> --server <name|url> --actor <actor> --check      # creds present? no browser
  login.py <session> --url <url>                                       # legacy: one user per project

`--url <deep link>` with --actor opens that page (a path, a query or a hash route such as
`http://host/#/ws/x`) instead of the route, also after a login; `--route` wins over it.

Project mode (`.test-browser/project.toml` found):
  origin + login mode from  ~/.config/test-browser/<id>/servers.toml   [<server>]
  login + password from     ~/.config/test-browser/<id>/credentials.toml [<server>.<actor>]
  start route, `ready` marker, selector overrides from project.toml [login]
Legacy mode (no --actor): the user comes from TEST_BROWSER_USERNAME / _PASSWORD in the env, else from
the legacy `.env.local` chain; selector overrides from TEST_BROWSER_LOGIN_USER / _PASS / _SUBMIT.

Logged in = on the app host AND no visible password field AND not on a …callback page AND the
`ready` marker visible (when the project gives one). The URL must stop changing first (settle).
Generic form fill: the visible password field + the visible text/email field of the same form,
then Enter. Project selectors override it. The values go to the browser through a short-lived
0600 file read by `playwright-cli run-code --filename` — never argv, env of the agent, or stdout,
because `playwright-cli fill` echoes its value and writes it into `.playwright-cli/` snapshots.

Max 2 form submits per account per run (`--run`, default: today) without a success in between: a
LOGGED_IN resets the count, so the limit stops repeated wrong-password submits (account lockout) and
never blocks routine logins. `--reset-attempts` clears the count — only after a person fixed the
credentials.

Identity (D37): after REUSED / LOGGED_IN, when project.toml has [identity], the account's live
permissions (and roles, when [identity] roles is set — from roles_source, which may hold {login}) are
read through the logged-in session: a fetch inside the page, with the page's bearer token
([identity] auth/token) when the API asks for it. No credential is used; the token and the login name
stay in the page; only the two lists leave it. They are printed (`identity: …` line, or `identity` in
--json) and cached in <.test-browser>/.temp/identity/<server>.<actor>.json for smoke-test-builder.
An unreadable identity is a note (`identity.error`), never a stop.

Prints one line `<STATUS>  session=… server=… actor=… host=… <detail>`, plus `fix: …` on a stop.
  REUSED | LOGGED_IN                            exit 0
  REFUSED | LOGIN_FAILED | MANUAL_NEEDED |
  UNREACHABLE                                   exit 1   (browser outcome)
  NO_PROJECT | NO_SERVER | NO_CREDS | BAD_CONFIG exit 2   (context missing or wrong; no browser opened)
`--check`: prints OK or NO_CREDS/NO_SERVER/… only, never a value.
"""

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tbcontext as tbc  # noqa: E402

MAX_ATTEMPTS = 2
PLACEHOLDER = re.compile(r"^(|CHANGE_?ME|TODO|xxx+|…|\.\.\.)$", re.I)
PC_TIMEOUT = 60
EXIT = {"REUSED": 0, "LOGGED_IN": 0, "OK": 0,
        "REFUSED": 1, "LOGIN_FAILED": 1, "MANUAL_NEEDED": 1, "UNREACHABLE": 1}


class Stop(Exception):
    def __init__(self, code, message, fix=None):
        super().__init__(message)
        self.code, self.message, self.fix = code, message, fix


# ---------------------------------------------------------------- credentials (only this script reads them)


def read_credentials(project_id, server, actor):
    """(login, password) from credentials.toml [server.actor]. Raises Stop NO_CREDS. Never prints values."""
    path = tbc.user_dir(project_id) / "credentials.toml"
    fix = f"add [{server}.{actor}] with login and password to {path} (chmod 600)"
    if not path.is_file():
        raise Stop("NO_CREDS", f"no credentials file: {path}", fix)
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        # The decode error names a line and column only, never a value.
        raise Stop("BAD_CONFIG", f"credentials.toml is not valid TOML ({e.args[0].split('(')[-1].rstrip(')')})",
                   f"fix the TOML syntax in {path}")
    sec = (data.get(server) or {}).get(actor)
    if not isinstance(sec, dict):
        raise Stop("NO_CREDS", f"no [{server}.{actor}] section in {path}", fix)
    login, pw = sec.get("login"), sec.get("password")
    for key, val in (("login", login), ("password", pw)):
        if not isinstance(val, str) or PLACEHOLDER.match(val.strip()):
            raise Stop("NO_CREDS", f"[{server}.{actor}] {key} is missing or a placeholder in {path}", fix)
    return login, pw


def read_env_file(path):
    """KEY=VALUE lines of a dotenv file (`export`, quotes and comments allowed)."""
    out = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"^export\s+", "", line)
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def legacy_credentials(tb_dir):
    env_u, env_p = os.environ.get("TEST_BROWSER_USERNAME"), os.environ.get("TEST_BROWSER_PASSWORD")
    if env_u and env_p:
        return env_u, env_p
    env_file = tbc.legacy_env_file(tb_dir) if tb_dir else None
    if env_file:
        vals = read_env_file(env_file)
        u, p = vals.get("TEST_BROWSER_USERNAME"), vals.get("TEST_BROWSER_PASSWORD")
        if u and p:
            return u, p
    where = (tb_dir / ".env.local") if tb_dir else ".test-browser/.env.local"
    raise Stop("NO_CREDS", "no TEST_BROWSER_USERNAME / TEST_BROWSER_PASSWORD (env or legacy .env.local)",
               f"put TEST_BROWSER_USERNAME and TEST_BROWSER_PASSWORD in {where}")


# ---------------------------------------------------------------- attempt counter


def attempts_file(tb_dir):
    base = os.environ.get("TEST_BROWSER_STATE_DIR")
    if base:
        return Path(base) / "login-attempts.json"
    if tb_dir:
        return tb_dir / ".temp" / "login-attempts.json"
    return Path(tempfile.gettempdir()) / "test-browser-login-attempts.json"


def _load_attempts(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def attempts_used(path, run, account):
    return int(_load_attempts(path).get(run, {}).get(account, 0))


def count_attempt(path, run, account, reset=False):
    data = _load_attempts(path)
    runs = data.setdefault(run, {})
    runs[account] = 0 if reset else int(runs.get(account, 0)) + 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1))
    return runs[account]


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
        if self.exists():
            self.pc("goto", url)
        else:
            self.pc("open", *(["--headed"] if self.headed else []), url)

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

# The only code that ever holds the secret. %(cfg)s is a JSON object literal.
FILL_JS = r"""async page => {
  const C = %(cfg)s;
  const vis = async l => { try { return await l.isVisible(); } catch (e) { return false; } };
  const pw = C.sel.pass ? page.locator(C.sel.pass).first() : page.locator('input[type=password]:visible').first();
  if (!(await vis(pw))) return JSON.stringify({ ok: false, why: 'no-password-field' });
  let user = null;
  if (C.sel.user) {
    user = page.locator(C.sel.user).first();
  } else {
    const found = await pw.evaluate(p => {
      document.querySelectorAll('[data-tb-login-user]').forEach(e => e.removeAttribute('data-tb-login-user'));
      const root = p.form || p.closest('form') || document;
      const shown = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const cands = Array.from(root.querySelectorAll('input')).filter(el =>
        ['text', 'email', 'tel', ''].includes((el.getAttribute('type') || '').toLowerCase())
        && shown(el) && !el.disabled && !el.readOnly);
      const before = cands.filter(el => el.compareDocumentPosition(p) & Node.DOCUMENT_POSITION_FOLLOWING);
      const pick = before.length ? before[before.length - 1] : cands[0];
      if (!pick) return false;
      pick.setAttribute('data-tb-login-user', '1');
      return true;
    });
    if (found) user = page.locator('[data-tb-login-user]').first();
  }
  if (!user || !(await vis(user))) return JSON.stringify({ ok: false, why: 'no-user-field' });
  const before = page.url();
  await user.fill(C.user);
  await pw.fill(C.pass);
  if (C.sel.submit) await page.locator(C.sel.submit).first().click();
  else await pw.press('Enter');
  const end = Date.now() + C.wait;
  let still = true;
  while (Date.now() < end) {
    await page.waitForTimeout(250);
    still = await vis(page.locator('input[type=password]:visible').first());
    if (!still || page.url() !== before) break;
  }
  let error = '';
  if (still) {
    // Clear the field: a later snapshot must never show the value.
    try { for (const l of await page.locator('input[type=password]').all()) await l.fill(''); } catch (e) {}
    try {
      const sel = '[role=alert]:visible, .alert:visible, .error:visible, [class*="error" i]:visible, '
                + '[id*="error" i]:visible, [class*="feedback" i]:visible';
      const t = (await page.locator(sel).allInnerTexts()).map(s => s.trim()).filter(Boolean);
      error = Array.from(new Set(t)).join(' | ').split(C.pass).join('***').slice(0, 200);
    } catch (e) {}
  }
  return JSON.stringify({ ok: true, still, error });
}"""


# Runs inside the page. Only the permission / role lists leave it: the token, the login name and the
# rest of the answers (e-mail, ids) stay in the page. %(cfg)s is the [identity] config as a JSON literal.
IDENTITY_JS = r"""async page => {
  const C = %(cfg)s;
  const r = await page.evaluate(async C => {
    const get = (o, path) => path.split('.').reduce((a, k) => (a && typeof a === 'object') ? a[k] : undefined, o);
    const norm = v => {
      if (typeof v === 'string') v = v.split(/[,\s]+/);
      if (!Array.isArray(v)) return null;
      return v.map(x => typeof x === 'string' ? x
        : (x && typeof x === 'object' ? (x.authority || x.name || x.code || x.id) : null))
        .filter(x => typeof x === 'string' && x);
    };
    let token = null;
    const readToken = () => {
      const dot = C.token.indexOf('.');
      const area = C.token.slice(0, dot) === 'sessionStorage' ? sessionStorage : localStorage;
      let v = area.getItem(C.token.slice(dot + 1)) || '';
      try { const j = JSON.parse(v); if (typeof j === 'string') v = j; } catch (e) {}
      return v;
    };
    const call = async (url, bearer) => {
      const h = { Accept: 'application/json' };
      if (bearer) h.Authorization = 'Bearer ' + bearer;
      const res = await fetch(url, { credentials: 'include', headers: h });
      let body = null;
      try { body = await res.json(); } catch (e) {}
      return { status: res.status, body };
    };
    const fetchJson = async url => {
      if (C.auth !== 'bearer') {
        const a = await call(url, null);
        if (C.auth === 'cookie' || (a.status !== 401 && a.status !== 403)) return a;
      }
      if (token === null) token = readToken();
      if (!token) return { status: 'no token at ' + C.token, body: null };
      return call(url, token);
    };
    const why = (src, a) => `${src}: ${typeof a.status === 'number' ? 'HTTP ' + a.status : a.status}`;
    let a;
    try { a = await fetchJson(C.source); } catch (e) { return { ok: false, why: `${C.source}: ${String(e).slice(0, 120)}` }; }
    if (a.status !== 200 || !a.body) return { ok: false, why: why(C.source, a) };
    const out = { ok: true, permissions: norm(get(a.body, C.permissions)) };
    if (!out.permissions) return { ok: false, why: `${C.source}: no list at '${C.permissions}'` };
    if (!C.roles) return out;
    let body = a.body;
    if (C.roles_source) {
      let src = C.roles_source;
      if (src.includes('{login}')) {
        const login = C.login ? get(a.body, C.login) : null;
        if (typeof login !== 'string' || !login) { out.roles_error = `${C.source}: no login at '${C.login}'`; return out; }
        src = src.split('{login}').join(encodeURIComponent(login));
      }
      let b;
      try { b = await fetchJson(src); } catch (e) { b = { status: String(e).slice(0, 120), body: null }; }
      if (b.status !== 200 || !b.body) { out.roles_error = why(C.roles_source, b); return out; }
      body = b.body;
    }
    out.roles = norm(get(body, C.roles));
    if (!out.roles) out.roles_error = `${C.roles_source || C.source}: no list at '${C.roles}'`;
    return out;
  }, C);
  return JSON.stringify(r);
}"""


def read_identity(browser, cfg):
    """Live permissions (+ roles) of the logged-in account, read in the page (D37). Not a gate.
    → {"permissions": [...], "roles"?: [...], "error"?: "roles not read: …"}
      or {"permissions": None, "error": "…"}"""
    keys = ("source", "permissions", "login", "roles_source", "roles", "auth", "token")
    r = browser.run_code(IDENTITY_JS % {"cfg": json.dumps({k: cfg.get(k) for k in keys})})
    if not r.get("ok"):
        why = r.get("why") or r.get("error") or "no answer"
        return {"permissions": None, "error": f"live permissions not read: {why}"[:300]}
    out = {"permissions": sorted(set(r.get("permissions") or []))}
    if cfg.get("roles"):
        if isinstance(r.get("roles"), list):
            out["roles"] = sorted(set(r["roles"]))
        else:
            out["error"] = f"roles not read: {r.get('roles_error') or 'no answer'}"[:300]
    return out


def add_identity(p, browser):
    """Read the identity after a success (project mode with [identity]); cache it for the builder."""
    if p["mode"] != "project" or not p.get("identity"):
        return
    ident = read_identity(browser, p["identity"])
    p["identity_live"] = ident
    if ident.get("permissions") is not None:
        read_at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        try:
            tbc.write_cached_identity(p["tb"], p["server"], p["actor"], ident, read_at)
        except OSError:
            pass


class Login:
    def __init__(self, browser, start_url, ready=None, sel=None, settle_s=10, ready_s=8):
        self.b, self.start, self.ready = browser, start_url, ready
        self.sel = sel or {}
        self.app_host = urlsplit(start_url).hostname or ""
        self.settle_s, self.ready_s = settle_s, ready_s

    def probe(self, ready_wait_ms=0):
        js = PROBE_JS % {"ready": json.dumps(self.ready if ready_wait_ms else None), "wait": ready_wait_ms}
        return self.b.run_code(js)

    def settle(self, max_s=None):
        """Wait until the full URL stops changing (two equal reads, page loaded); → last probe."""
        prev, st = None, {}
        for _ in range(int(max_s or self.settle_s)):
            time.sleep(1)
            st = self.probe()
            href = st.get("href")
            if href and href == prev and st.get("state") in ("complete", "interactive"):
                return st
            prev = href
        return st

    def classify(self, st):
        """in | callback | form | unreachable | out"""
        href = st.get("href") or ""
        p = urlsplit(href)
        if href.startswith("chrome-error:") or "error" in st and not href:
            return "unreachable"
        if (st.get("pw") or 0) > 0:
            return "form"
        if p.hostname == self.app_host and "callback" in (p.path or ""):
            return "callback"
        if p.hostname == self.app_host:
            if self.ready:
                return "in" if self.probe(self.ready_s * 1000).get("ready") else "out"
            return "in"
        return "out"

    def where(self, st):
        p = urlsplit(st.get("href") or "")
        return f"{p.hostname or 'unknown'}{p.path or ''}"

    def check_session(self):
        """Open or reuse the session; recover a stranded callback once; wait out a silent refresh.
        → ('in'|'form'|'out'|'unreachable', probe)"""
        self.b.go(self.start)
        st = self.settle()
        kind = self.classify(st)
        if kind == "callback":
            self.b.run_code(CLEAR_STORAGE_JS)
            self.b.pc("goto", self.start)
            st = self.settle()
            kind = self.classify(st)
            if kind == "callback":
                kind = "out"
        if kind == "out":
            st = self.settle(self.settle_s)  # a silent refresh may still be in flight
            kind = self.classify(st)
            if kind == "callback":
                kind = "out"
        return kind, st

    def open_start(self, st):
        """After a login the app may land on its default page (a form post or an IdP redirect drops
        a hash route). Open the start URL once more when the page is not on it. → last probe."""
        if (st or {}).get("href") == self.start:
            return st
        self.b.pc("goto", self.start)
        return self.settle()

    def submit(self, user, password, wait_ms=8000):
        cfg = {"user": user, "pass": password, "wait": wait_ms,
               "sel": {"user": self.sel.get("user"), "pass": self.sel.get("pass"), "submit": self.sel.get("submit")}}
        return self.b.run_code_file(FILL_JS % {"cfg": json.dumps(cfg)})


# ---------------------------------------------------------------- flow


def is_deep_link(url):
    """True when the URL names a page, not only the origin: a path, a query, or a hash route
    (`http://host/#/x` has the path `/`, but it is a deep link)."""
    p = urlsplit(url)
    return p.path not in ("", "/") or bool(p.query) or p.fragment not in ("", "/")


def plan(args):
    """Resolve everything that needs no browser. → dict; raises Stop / tbc.ContextError."""
    tb = tbc.find_tb_dir(args.dir)
    if args.actor:
        ctx = tbc.context(args.dir, target=args.server or args.url)
        if ctx["mode"] != "project":
            raise Stop("NO_PROJECT", "--actor needs .test-browser/project.toml (this project is legacy)",
                       "add .test-browser/project.toml, or call without --actor (legacy) and pass --url")
        t = ctx["target"]
        login_cfg = ctx["login"]
        route = args.route or login_cfg.get("start") or "/"
        start = args.url if (args.url and not args.route and is_deep_link(args.url)) \
            else t["origin"] + (route if route.startswith("/") else "/" + route)
        return {"mode": "project", "tb": Path(ctx["dir"]), "id": ctx["id"], "server": t["name"],
                "actor": args.actor, "manual": t["login"] == "manual", "start": start,
                "ready": login_cfg.get("ready"),
                "sel": {k: login_cfg.get(k) for k in ("user", "pass", "submit")},
                "identity": ctx.get("identity"),
                "account": f"{t['name']}.{args.actor}"}
    url = args.url or os.environ.get("TEST_BROWSER_BASE_URL")
    if not url:
        raise Stop("BAD_CONFIG", "legacy mode needs --url (or TEST_BROWSER_BASE_URL)",
                   "pass --server <name> --actor <actor>, or --url <app url>")
    ready = None
    sel = {"user": os.environ.get("TEST_BROWSER_LOGIN_USER"), "pass": os.environ.get("TEST_BROWSER_LOGIN_PASS"),
           "submit": os.environ.get("TEST_BROWSER_LOGIN_SUBMIT")}
    if tb and (tb / "project.toml").is_file():
        lg = tbc.load_project(tb)["login"]
        ready = lg.get("ready")
        sel = {k: sel[k] or lg.get(k) for k in sel}
    return {"mode": "legacy", "tb": tb, "id": None, "server": urlsplit(url).hostname, "actor": "legacy",
            "manual": False, "start": url, "ready": ready, "sel": sel,
            "account": f"legacy.{urlsplit(url).hostname}"}


def creds_for(p):
    if p["manual"]:
        return None, None
    if p["mode"] == "project":
        return read_credentials(p["id"], p["server"], p["actor"])
    return legacy_credentials(p["tb"])


def manual_login(p, browser, login, wait_s):
    """A person logs in in a headed window; poll until logged in."""
    kind, st = login.check_session()
    if kind == "in":
        return "REUSED", st, ""
    browser.close()
    browser.headed = True
    browser.go(p["start"])
    print(f"MANUAL: log in to {p['server']} as '{p['actor']}' in the browser window that opened "
          f"(waiting up to {wait_s} s)", file=sys.stderr, flush=True)
    end = time.time() + wait_s
    while time.time() < end:
        time.sleep(3)
        st = login.probe()
        if login.classify(st) == "in":
            return "LOGGED_IN", login.open_start(st), "(manual)"
    raise Stop("MANUAL_NEEDED", f"nobody logged in within {wait_s} s",
               f"log in to {p['server']} in the open window, then run login.py again")


def run(args):
    p = plan(args)
    state = attempts_file(p["tb"])
    run_id = args.run or os.environ.get("TEST_BROWSER_RUN") or "day-" + dt.date.today().strftime("%Y%m%d")
    if args.reset_attempts:
        count_attempt(state, run_id, p["account"], reset=True)
    user, password = creds_for(p)  # NO_CREDS before any browser
    if args.check:
        return "OK", p, None, "credentials present" if not p["manual"] else "manual login (no credentials needed)"

    browser = Browser(args.session, headed=p["manual"])
    login = Login(browser, p["start"], ready=p["ready"], sel=p["sel"])
    if p["manual"]:
        status, st, note = manual_login(p, browser, login, args.manual_wait)
        add_identity(p, browser)
        return status, p, st, note

    kind, st = login.check_session()
    if kind == "in":
        add_identity(p, browser)
        return "REUSED", p, st, ""
    if kind == "unreachable":
        raise Stop("UNREACHABLE", f"the browser could not open {p['start']}",
                   "check the server is up and reachable (VPN?), or start the local app")
    if kind != "form":
        why = f"not logged in and no login form at {login.where(st)}"
        if p["ready"]:
            why += f" (ready marker not visible: {p['ready']})"
        raise Stop("LOGIN_FAILED", why,
                   "set project.toml [login] start to a protected route (and `ready`); a two-step login "
                   "needs [login] user/pass/submit selectors or servers.toml login = \"manual\"")

    used = attempts_used(state, run_id, p["account"])
    if used >= MAX_ATTEMPTS:
        raise Stop("LOGIN_FAILED", f"attempt limit reached ({used}/{MAX_ATTEMPTS} for {p['account']} in run {run_id})",
                   f"check [{p['account']}] in credentials.toml, then run again with --reset-attempts")
    n = count_attempt(state, run_id, p["account"])
    r = login.submit(user, password)
    del password
    if not r.get("ok"):
        why = {"no-password-field": "the password field went away before the fill",
               "no-user-field": "found a password field but no user field next to it (two-step login?)"}.get(
            r.get("why"), r.get("error") or "the form fill failed")
        raise Stop("LOGIN_FAILED", why, "set project.toml [login] user / pass / submit selectors, "
                                        "or servers.toml login = \"manual\"")
    st = login.settle()
    kind = login.classify(st)
    if kind == "callback":
        browser.run_code(CLEAR_STORAGE_JS)
        browser.pc("goto", p["start"])
        st = login.settle()
        kind = login.classify(st)
    if kind == "in":
        count_attempt(state, run_id, p["account"], reset=True)
        st = login.open_start(st)
        add_identity(p, browser)
        return "LOGGED_IN", p, st, f"(attempt {n}/{MAX_ATTEMPTS})"
    if kind == "form":
        err = r.get("error") or "the password field is still shown"
        raise Stop("REFUSED", f"login refused: {err} (attempt {n}/{MAX_ATTEMPTS})",
                   f"check [{p['account']}] login and password in credentials.toml"
                   if p["mode"] == "project" else "check TEST_BROWSER_USERNAME / _PASSWORD")
    raise Stop("LOGIN_FAILED", f"after submit: not logged in at {login.where(st)} (attempt {n}/{MAX_ATTEMPTS})",
               "check project.toml [login] start / ready; run with a headed browser to watch")


def emit(status, p, st, note, fix, as_json, session):
    host = urlsplit((st or {}).get("href") or "").hostname if st else None
    rec = {"status": status, "session": session,
           "server": p.get("server") if p else None, "actor": p.get("actor") if p else None,
           "host": host, "message": note or None, "fix": fix}
    ident = (p or {}).get("identity_live")
    if ident is not None:
        rec["identity"] = ident
    if as_json:
        print(json.dumps(rec))
    else:
        parts = [status, f"session={session}"]
        if rec["server"]:
            parts.append(f"server={rec['server']}")
        if rec["actor"]:
            parts.append(f"actor={rec['actor']}")
        if host:
            parts.append(f"host={host}")
        if note:
            parts.append(note)
        print("  ".join(parts))
        if ident is not None:
            if ident.get("permissions") is None:
                print(f"identity: not read — {ident.get('error')}")
            else:
                line = "identity: permissions=" + (",".join(ident["permissions"]) or "(none)")
                if "roles" in ident:
                    line += " roles=" + (",".join(ident["roles"]) or "(none)")
                print(line)
        if fix:
            print(f"fix: {fix}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session", help="playwright-cli session name (reused across calls)")
    ap.add_argument("--server", help="server name from servers.toml, or a URL with a known origin")
    ap.add_argument("--actor", help="account key: [<server>.<actor>] in credentials.toml")
    ap.add_argument("--route", help="route to open (default: project.toml [login] start, else /)")
    ap.add_argument("--url", help="full start URL (legacy mode, or a deep link on --server)")
    ap.add_argument("--run", help="run id for the attempt limit (default: $TEST_BROWSER_RUN, else today)")
    ap.add_argument("--reset-attempts", action="store_true", help="clear the attempt count (after a creds fix)")
    ap.add_argument("--check", action="store_true", help="only check that the credentials exist; no browser")
    ap.add_argument("--manual-wait", type=int, default=300, help="seconds to wait for a manual login")
    ap.add_argument("--json", action="store_true", help="print one JSON object")
    ap.add_argument("--dir", help="find .test-browser/ from here (default: the current dir)")
    a = ap.parse_args(argv)
    if a.actor and not (a.server or a.url):
        ap.error("--actor needs --server (or --url)")
    p = None
    try:
        status, p, st, note = run(a)
        emit(status, p, st, note, None, a.json, a.session)
        return EXIT.get(status, 1)
    except Stop as e:
        emit(e.code, p or {"server": a.server, "actor": a.actor}, None, e.message, e.fix, a.json, a.session)
        return EXIT.get(e.code, 2)
    except tbc.ContextError as e:
        emit(e.code, {"server": a.server, "actor": a.actor}, None, e.message, e.fix, a.json, a.session)
        return 2


if __name__ == "__main__":
    sys.exit(main())
