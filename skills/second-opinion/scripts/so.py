#!/usr/bin/env python3
"""Second-opinion runner: call a model from another provider for a role, check its budget first.

Commands (each prints one JSON object on stdout):
  so.py check  <role>                                   is any provider of the role usable now?
  so.py run    <role> --cwd DIR --out F --var K=V ...    fill the role's template, run it (role's schema);
                                                          a "panel" role runs all its providers in parallel
  so.py reply  <run-file> --out F --var DISPUTES=@file   fill roles/<role>-reply.md, same session
  (--prompt-file F replaces the template; a value of @path reads the value from that file)

Config: defaults.json next to this skill, then ~/.claude/second-opinion.json, then
<cwd>/.claude/second-opinion.json (later files override earlier ones, key by key).
State (quota cache, spend): $XDG_STATE_HOME/second-opinion (default ~/.local/state/...).
Stdlib only. The model is read-only on the reviewed repo; the runner writes only --out (the
caller's choice: keep it outside the repo or git-ignored) and its own state dir.
"""
import argparse
import concurrent.futures
import contextlib
import fcntl
import datetime as dt
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_DIR = os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "second-opinion"
)
EFFORTS = ["low", "medium", "high", "xhigh", "max"]

# Error classes. "model" -> try the next model of the same provider; "quota" -> skip the provider;
# "timeout" -> skip the provider at once (a retry would double a long wait and, for a capped
# provider, book a second allowance); "error" -> retry once, then skip the provider.
QUOTA_WORDS = ("rate limit", "rate_limit", "usage limit", "quota", "429", "insufficient",
               "credit", "limit reached", "max_budget", "budget")
MODEL_WORDS = ("not supported", "model metadata", "does not exist", "may not exist",
               "not have access", "unknown model", "model_not_found", "invalid model")


# ---------------------------------------------------------------- config / state

def deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(cwd):
    cfg = {}
    for path in (os.path.join(SKILL_DIR, "defaults.json"),
                 os.path.expanduser("~/.claude/second-opinion.json"),
                 os.path.join(cwd or os.getcwd(), ".claude", "second-opinion.json")):
        if os.path.isfile(path):
            with open(path) as f:
                cfg = deep_merge(cfg, json.load(f))
    return cfg


def state_path(name):
    os.makedirs(STATE_DIR, exist_ok=True)
    return os.path.join(STATE_DIR, name)


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


@contextlib.contextmanager
def locked(name):
    """Exclusive lock across runner processes (budget reservations)."""
    with open(state_path(name + ".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def today():
    return dt.date.today().isoformat()


TIMEOUT_MARK = "timeout after "  # the message sh() returns when a call runs out of time


def classify(text):
    low = (text or "").lower()
    if TIMEOUT_MARK in low:
        return "timeout"
    if any(w in low for w in MODEL_WORDS):
        return "model"
    if any(w in low for w in QUOTA_WORDS):
        return "quota"
    return "error"


def sh(cmd, cwd=None, stdin_text=None, timeout=60, env=None):
    try:
        p = subprocess.run(cmd, cwd=cwd, input=stdin_text if stdin_text is not None else "",
                           capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"{TIMEOUT_MARK}{timeout}s"
    except OSError as e:
        return 127, "", str(e)


# ---------------------------------------------------------------- adapters

class Codex:
    """OpenAI Codex CLI, ChatGPT subscription. Budget = the 5-hour and weekly quota windows."""

    def __init__(self, name, pcfg):
        self.name, self.cfg = name, pcfg
        self.limits_file = state_path(f"{name}-limits.json")

    def check(self):
        if not shutil.which("codex"):
            return "unavailable", "codex CLI not installed"
        rc, out, err = sh(["codex", "login", "status"], timeout=30)
        if rc != 0:
            return "unavailable", "codex not logged in: " + (out + err).strip()[:200]
        lim = read_json(self.limits_file, None)
        if not lim:
            return "ok", "quota unknown (no run yet)"
        caps = self.cfg.get("max_used_percent", {})
        now = time.time()
        for window in ("primary", "secondary"):
            w = lim.get(window) or {}
            used, cap, reset = w.get("used_percent"), caps.get(window), w.get("resets_at")
            if used is None or cap is None:
                continue
            if reset and reset < now:
                continue  # that window has reset since we saw it
            if used >= cap:
                when = dt.datetime.fromtimestamp(reset).strftime("%Y-%m-%d %H:%M") if reset else "?"
                label = "5-hour" if window == "primary" else "weekly"
                return "over-budget", f"{label} quota {used:.0f}% used (cap {cap}%), resets {when}"
        p = (lim.get("primary") or {}).get("used_percent")
        s = (lim.get("secondary") or {}).get("used_percent")
        return "ok", f"quota 5-hour {p}% · weekly {s}% (as of {lim.get('seen_at', '?')})"

    def _save_limits(self, thread_id):
        home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
        files = glob.glob(os.path.join(home, "sessions", "*", "*", "*", f"*{thread_id}*.jsonl"))
        if not files:
            return None
        last = None
        with open(files[0]) as f:
            for line in f:
                if '"rate_limits"' not in line:
                    continue
                try:
                    found = find_key(json.loads(line), "rate_limits")
                except ValueError:
                    continue
                if found:
                    last = found
        if last:
            last["seen_at"] = now_iso()
            write_json(self.limits_file, last)
        return last

    def _exec(self, args, prompt, cwd, schema, timeout):
        with tempfile.TemporaryDirectory() as tmp:
            out_file = os.path.join(tmp, "last.txt")
            cmd = args + ["--json", "--output-schema", schema, "-o", out_file,
                          "-c", 'approval_policy="never"', "-"]
            rc, out, err = sh(cmd, cwd=cwd, stdin_text=prompt, timeout=timeout)
            thread_id, errors, completed = None, [], False
            for line in out.splitlines():
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") == "thread.started":
                    thread_id = ev.get("thread_id")
                if ev.get("type") == "turn.completed":
                    completed = True
                if ev.get("type") in ("error", "turn.failed"):
                    msg = ev.get("message") or (ev.get("error") or {}).get("message") or json.dumps(ev)
                    if msg not in errors:
                        errors.append(msg)
            limits = self._save_limits(thread_id) if thread_id else None
            text = open(out_file).read() if os.path.isfile(out_file) else ""
        # An error event followed by a completed turn was recovered (e.g. a reconnect).
        if rc != 0 or not completed or not text.strip():
            msg = "; ".join(errors) or err.strip()[-400:] or f"exit {rc}, empty answer"
            return {"ok": False, "error": msg, "kind": classify(msg), "session": thread_id}
        try:
            output = json.loads(text)
        except ValueError:
            return {"ok": False, "error": "answer is not JSON", "kind": "error", "session": thread_id}
        return {"ok": True, "output": output, "session": thread_id, "limits": limits, "cost_usd": None}

    def run(self, model, effort, prompt, cwd, schema, timeout):
        args = ["codex", "exec", "-c", f"model_reasoning_effort={effort}",
                "--sandbox", "read-only", "-C", cwd] + (["-m", model] if model else [])
        return self._exec(args, prompt, cwd, schema, timeout)

    def reply(self, session, model, effort, prompt, cwd, schema, timeout):
        args = ["codex", "exec", "resume", session, "-c", 'sandbox_mode="read-only"']
        return self._exec(args, prompt, cwd, schema, timeout)


class ClaudeCli:
    """Claude Code headless (`claude -p`). Budget = a daily USD cap from our own spend log."""

    READ_ONLY_TOOLS = ["Read", "Grep", "Glob", "Bash(git diff:*)", "Bash(git status:*)",
                       "Bash(git log:*)", "Bash(git show:*)", "Bash(git blame:*)"]

    def __init__(self, name, pcfg):
        self.name, self.cfg = name, pcfg
        self.spend_file = state_path(f"{name}-spend.json")

    def _ledger(self):
        """{date: usd}. A damaged ledger counts as the whole budget spent (fail closed)."""
        if not os.path.exists(self.spend_file):
            return {}
        data = read_json(self.spend_file, None)
        if not isinstance(data, dict):
            return {today(): float(self.cfg.get("daily_budget_usd") or 0.0)}
        return data

    def spent_today(self):
        return float(self._ledger().get(today(), 0.0))

    def remaining(self):
        cap = self.cfg.get("daily_budget_usd")
        return None if cap is None else max(0.0, cap - self.spent_today())

    def _add_spend(self, usd):
        data = self._ledger()
        data[today()] = float(data.get(today(), 0.0)) + usd
        write_json(self.spend_file, data)

    def reserve(self):
        """Book this call's allowance before it starts, so parallel calls cannot share one balance."""
        with locked(self.name + "-spend"):
            left = self.remaining()
            if left is None:
                return None
            allowance = min(left, float(self.cfg.get("max_call_usd", left)))
            allowance = math.floor(allowance * 100) / 100  # never round up past the cap
            if allowance < float(self.cfg.get("min_call_usd", 0.5)):
                return 0.0
            self._add_spend(allowance)
            return allowance

    def settle(self, reserved, cost):
        """Replace the reservation with the real cost; an unknown cost keeps the reservation."""
        if reserved is None or cost is None:
            return
        with locked(self.name + "-spend"):
            self._add_spend(min(cost, reserved) - reserved)

    def check(self):
        if not shutil.which("claude"):
            return "unavailable", "claude CLI not installed"
        rc, out, _ = sh(["claude", "auth", "status"], timeout=30)
        try:
            if not json.loads(out).get("loggedIn"):
                return "unavailable", "claude not logged in"
        except ValueError:
            if rc != 0:
                return "unavailable", "claude auth status failed"
        left = self.remaining()
        if left is not None and left < float(self.cfg.get("min_call_usd", 0.5)):
            return "over-budget", (f"daily budget used: ${self.spent_today():.2f} of "
                                   f"${self.cfg['daily_budget_usd']:.2f}")
        cap = "" if left is None else f" · ${left:.2f} of ${self.cfg['daily_budget_usd']:.2f} left today"
        return "ok", "logged in" + cap

    def _call(self, extra, model, effort, prompt, cwd, schema, timeout):
        with open(schema) as f:
            schema_text = f.read()
        cmd = ["claude", "-p"] + (["--model", model] if model else []) + ["--effort", effort, "--output-format", "json",
               "--json-schema", schema_text, "--tools", "Read,Grep,Glob,Bash",
               "--allowedTools", ",".join(self.READ_ONLY_TOOLS), "--permission-mode", "dontAsk",
               "--disable-slash-commands", "--strict-mcp-config"] + extra
        reserved = self.reserve()
        if reserved == 0.0:
            return {"ok": False, "error": "daily budget used", "kind": "quota", "session": None}
        if reserved is not None:
            cmd += ["--max-budget-usd", f"{reserved:.2f}"]
        # GIT_OPTIONAL_LOCKS=0: `git status` must not refresh the reviewed repo's index.
        env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
        rc, out, err = sh(cmd, cwd=cwd, stdin_text=prompt, timeout=timeout, env=env)
        try:
            res = json.loads(out)
        except ValueError:
            self.settle(reserved, None)  # cost unknown (timeout, crash): the reservation stays spent
            msg = (err or out).strip()[-400:] or f"exit {rc}"
            return {"ok": False, "error": msg, "kind": classify(msg), "session": None}
        cost = res.get("total_cost_usd")
        cost = float(cost) if cost is not None else None
        self.settle(reserved, cost)
        session = res.get("session_id")
        if res.get("is_error") or res.get("structured_output") is None:
            msg = str(res.get("result") or res.get("subtype") or "no structured output")
            kind = "quota" if "budget" in str(res.get("subtype", "")) else classify(msg)
            return {"ok": False, "error": msg[:400], "kind": kind, "session": session, "cost_usd": cost}
        return {"ok": True, "output": res["structured_output"], "session": session, "cost_usd": cost,
                "limits": None}

    def run(self, model, effort, prompt, cwd, schema, timeout):
        return self._call([], model, effort, prompt, cwd, schema, timeout)

    def reply(self, session, model, effort, prompt, cwd, schema, timeout):
        return self._call(["--resume", session], model, effort, prompt, cwd, schema, timeout)


ADAPTERS = {"codex": Codex, "claude": ClaudeCli}


def find_key(obj, key):
    if isinstance(obj, dict):
        if key in obj and isinstance(obj[key], dict):
            return obj[key]
        for v in obj.values():
            r = find_key(v, key)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, key)
            if r:
                return r
    return None


def adapter_for(cfg, name):
    pcfg = cfg.get("providers", {}).get(name)
    if not pcfg:
        raise SystemExit(f"unknown provider: {name}")
    cls = ADAPTERS.get(pcfg.get("adapter"))
    if not cls:
        raise SystemExit(f"provider {name}: unknown adapter {pcfg.get('adapter')}")
    return cls(name, pcfg)


def role_cfg(cfg, role):
    r = cfg.get("roles", {}).get(role)
    if not r:
        raise SystemExit(f"unknown role: {role} (roles: {', '.join(cfg.get('roles', {}))})")
    return r


def unusable_models(name):
    return read_json(state_path(f"{name}-bad-models.json"), {})


def mark_model_bad(ad, model, why):
    data = unusable_models(ad.name)
    data[model] = {"why": why[:200], "at": now_iso(), "cli": cli_version(ad)}
    write_json(state_path(f"{ad.name}-bad-models.json"), data)


def cli_version(ad):
    rc, out, _ = sh([ad.cfg["adapter"], "--version"], timeout=15)
    return out.strip() if rc == 0 else None


def models_to_try(ad):
    """Configured order; a model that failed as 'not supported' is skipped until the CLI version changes."""
    bad = unusable_models(ad.name)
    version = cli_version(ad) if bad else None
    models = ad.cfg.get("models") or [None]  # none configured: the CLI's own default model
    return [m for m in models if m is None or m not in bad or bad[m].get("cli") != version]


# ---------------------------------------------------------------- commands

def cmd_check(args):
    cfg = load_config(args.cwd)
    r = role_cfg(cfg, args.role)
    tried = []
    for name in r["providers"]:
        ad = adapter_for(cfg, name)
        status, reason = ad.check()
        models = models_to_try(ad)
        if status == "ok" and not models:
            status, reason = "unavailable", "no configured model is supported by this CLI version"
        tried.append({"provider": name, "status": status, "reason": reason, "models": models})
        if status == "ok" and r.get("mode") != "panel":
            return {"role": args.role, "status": "ok", "provider": name, "model": models[0],
                    "effort": args.effort or r.get("effort", "high"), "reason": reason, "tried": tried}
    if r.get("mode") == "panel":
        ok = [t["provider"] for t in tried if t["status"] == "ok"]
        return {"role": args.role, "status": "ok" if ok else "unavailable", "mode": "panel",
                "effort": args.effort or r.get("effort", "high"), "panel": ok, "tried": tried}
    return {"role": args.role, "status": "unavailable", "tried": tried,
            "reason": "; ".join(f"{t['provider']}: {t['reason']}" for t in tried)}


def attempt(call, model):
    res = call(model)
    if not res["ok"] and res["kind"] == "error":
        res = call(model)  # one retry for a generic failure; never for timeout, quota or model errors
    return res


def build_prompt(args, template_name):
    if args.prompt_file:
        with open(args.prompt_file) as f:
            return f.read()
    with open(os.path.join(SKILL_DIR, "roles", template_name)) as f:
        text = f.read()
    values = {}
    for item in args.var or []:
        key, _, value = item.partition("=")
        if value.startswith("@"):
            with open(value[1:]) as f:
                value = f.read().strip()
        values[key] = value
    missing = sorted(set(re.findall(r"{{([A-Z_]+)}}", text)) - set(values))
    if missing:
        raise SystemExit(f"missing --var for: {', '.join(missing)}")
    # one pass over the template: inserted text is never scanned for placeholders
    return re.sub(r"{{([A-Z_]+)}}", lambda m: values[m.group(1)], text)


def run_provider(cfg, name, role, effort, prompt, cwd, schema, timeout):
    """Try one provider's models in order. Returns (result or None, tried entries)."""
    ad = adapter_for(cfg, name)
    started, tried = time.time(), []
    status, reason = ad.check()
    if status != "ok":
        return None, [{"provider": name, "status": status, "reason": reason}]
    models = models_to_try(ad)
    if not models:
        return None, [{"provider": name, "status": "unavailable",
                       "reason": "no configured model is supported by this CLI version"}]
    for model in models:
        res = attempt(lambda m: ad.run(m, effort, prompt, cwd, schema, timeout), model)
        if res["ok"]:
            return {"status": "ok", "provider": name, "adapter": ad.cfg["adapter"], "model": model,
                    "effort": effort, "session": res["session"], "seconds": round(time.time() - started),
                    "cost_usd": res.get("cost_usd"), "output": res["output"]}, tried
        tried.append({"provider": name, "model": model, "status": res["kind"], "reason": res["error"]})
        if res["kind"] != "model":
            break  # quota or repeated error: give up on this provider
        mark_model_bad(ad, model, res["error"])
    return None, tried


def cmd_run(args):
    cfg = load_config(args.cwd)
    r = role_cfg(cfg, args.role)
    effort = args.effort or r.get("effort", "high")
    if effort not in EFFORTS:
        raise SystemExit(f"effort must be one of {EFFORTS}")
    schema = os.path.join(SKILL_DIR, "schemas", r["schema"])
    prompt = build_prompt(args, r.get("template", f"{args.role}.md"))
    timeout = int(r.get("timeout_s", 1200))
    started, started_at = time.time(), now_iso()
    providers = [args.provider] if args.provider else r["providers"]
    base = {"role": args.role, "task": args.task, "cwd": args.cwd, "started_at": started_at}

    if r.get("mode") == "panel":
        # every provider answers, in parallel; one file holds all answers
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(providers)) as pool:
            futures = [pool.submit(run_provider, cfg, n, args.role, effort, prompt, args.cwd, schema, timeout)
                       for n in providers]
            outcomes = [f.result() for f in futures]
        answers = [res for res, _ in outcomes if res]
        missing = [t for res, tried in outcomes if not res for t in tried[-1:]]
        record = {**base, "status": "ok" if answers else "unavailable", "mode": "panel",
                  "seconds": round(time.time() - started), "answers": answers, "unavailable": missing}
        write_json(args.out, record)
        return {**base, "status": record["status"], "mode": "panel", "seconds": record["seconds"],
                "answers": [{k: a[k] for k in ("provider", "model", "effort", "seconds", "cost_usd")}
                            for a in answers],
                "unavailable": missing}

    tried = []
    for name in providers:
        res, t = run_provider(cfg, name, args.role, effort, prompt, args.cwd, schema, timeout)
        tried += t
        if res:
            record = {**base, **res, "seconds": round(time.time() - started),
                      "fallback": bool(tried), "tried": tried}
            write_json(args.out, record)
            return {k: v for k, v in record.items() if k != "output"} | {
                "findings": len(res["output"].get("findings", []))}
    record = {**base, "status": "unavailable", "tried": tried,
              "reason": "; ".join(f"{t['provider']}: {t['reason']}" for t in tried)}
    write_json(args.out, record)
    return record


def cmd_reply(args):
    run = read_json(args.run_file, None)
    if not run or run.get("status") != "ok" or not run.get("session"):  # panel runs have no reply
        raise SystemExit("run file has no usable session")
    cfg = load_config(run["cwd"])
    ad = adapter_for(cfg, run["provider"])
    r = role_cfg(cfg, run["role"])
    prompt = build_prompt(args, r.get("reply_template", f"{run['role']}-reply.md"))
    status, reason = ad.check()
    if status != "ok":
        record = {"status": "failed", "provider": run["provider"], "model": run["model"],
                  "session": run["session"], "error": f"{status}: {reason}", "output": None}
        write_json(args.out, record)
        return {k: v for k, v in record.items() if k != "output"}
    schema = os.path.join(SKILL_DIR, "schemas", r.get("reply_schema", "reply.schema.json"))
    res = attempt(lambda m: ad.reply(run["session"], m, run["effort"], prompt, run["cwd"], schema,
                                     int(r.get("timeout_s", 1200))), run["model"])
    record = {"status": "ok" if res["ok"] else "failed", "provider": run["provider"], "model": run["model"],
              "session": run["session"], "cost_usd": res.get("cost_usd"),
              "output": res.get("output"), "error": res.get("error")}
    write_json(args.out, record)
    return {k: v for k, v in record.items() if k != "output"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("role")
    c.add_argument("--cwd", default=os.getcwd())
    c.add_argument("--effort")
    c = sub.add_parser("run")
    c.add_argument("role")
    c.add_argument("--cwd", required=True)
    c.add_argument("--prompt-file")
    c.add_argument("--var", action="append", metavar="KEY=VALUE")
    c.add_argument("--out", required=True)
    c.add_argument("--effort")
    c.add_argument("--task", help="task name, kept in the result file")
    c.add_argument("--provider", help="use only this provider (tests, comparisons)")
    c = sub.add_parser("reply")
    c.add_argument("run_file")
    c.add_argument("--prompt-file")
    c.add_argument("--var", action="append", metavar="KEY=VALUE")
    c.add_argument("--out", required=True)
    args = ap.parse_args()
    if getattr(args, "cwd", None):
        args.cwd = os.path.abspath(args.cwd)
    result = {"check": cmd_check, "run": cmd_run, "reply": cmd_reply}[args.cmd](args)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
