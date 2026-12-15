#!/usr/bin/env python3
"""Render a smoke result json (format 1) as one self-contained HTML report — on demand (D30).

  render-report.py <result.json | dir> [--out <file.html>] [--link <url>]

A pure view: no model, no network, no re-run. Reads
  <base>-smoke-result.json        verdict, scenarios, failure details, evidence (+ regions), videos
  the scenarios file it names     the steps of each scenario (`scenarios_file`, relative to the result)
and writes <base>-smoke-report.html next to the result (or --out). A dir argument renders every
*-smoke-result.json in it. Screenshots stay untouched: each region is a CSS box over the image,
with the caption on top; click a screenshot for full size. Only evidence files that exist are shown
(the evidence level decides what a run kept). --link adds a link to the header (a ticket, a PR);
without it, `source` of the scenario file is linked when it is a URL. With --out in another dir, the
evidence links point back to the files next to the result. The steps are shown only while the scenario
file still has the fingerprint the run recorded (`scenarios_sha256`); failure details are shown without
query strings or secret-like values (result.py's scrub).
"""

import argparse
import hashlib
import html
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

_spec = importlib.util.spec_from_file_location("smoke_result", Path(__file__).resolve().with_name("result.py"))
result = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(result)

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
VIDEO_EXT = {".webm", ".mp4", ".mov", ".m4v"}
STATUS = {
    "pass": ("pass", "Pass"),
    "fail": ("fail", "Fail"),
    "known": ("known", "Known"),
    "skipped": ("skip", "Skipped"),
    "blocked": ("blocked", "Blocked"),
}
LINK_ON_TOP = {"fail", "blocked"}

warnings = []


def esc(s):
    return html.escape(str(s), quote=True)


def md_inline(s):
    """Escape, then render `code` and **bold**."""
    out = []
    for i, part in enumerate(re.split(r"(`[^`]*`)", str(s))):
        if i % 2:
            out.append(f"<code>{esc(part[1:-1])}</code>")
        else:
            out.append(re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc(part)))
    return "".join(out)


def img_size(path):
    """(w, h) of a PNG or JPEG, or None."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker, seg = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
            if marker in (0xC0, 0xC1, 0xC2):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
            i += 2 + seg
    return None


def origin(url):
    m = re.match(r"^[a-z][a-z0-9+.-]*://[^/#?]+", url or "")
    return m.group(0) if m else ""


def is_local(url):
    return bool(re.match(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?(/|$|#)", url or ""))


def badge(status):
    cls, label = STATUS.get(status, ("skip", str(status).title()))
    return f'<span class="badge b-{cls}">{esc(label)}</span>'


def href_for(prefix, rel):
    """The link to an evidence file (relative to the result) from the report's dir."""
    path = rel if prefix in ("", ".") else f"{prefix}/{rel}"
    return quote(path, safe="/")


def actor_key(s, main_target):
    """`<server>.<actor>` for a scenario with its own target, else `<actor>` (result.py's rule)."""
    actor, t = s.get("actor"), s.get("target")
    if not isinstance(actor, str):
        return None
    return f"{t}.{actor}" if isinstance(t, str) and t and t != main_target else actor


class Figures:
    def __init__(self, base, prefix=""):
        self.base, self.prefix, self.count, self.boxes = base, prefix, 0, 0

    def evidence(self, ev, fallback_caption=""):
        """One evidence entry (object or bare path) → HTML; a missing file renders nothing."""
        if isinstance(ev, str):
            ev = {"file": ev}
        rel = ev.get("file", "")
        if not (self.base / rel).is_file():
            warnings.append("missing evidence file (not shown): %s" % rel)
            return ""
        ext = Path(rel).suffix.lower()
        if ext in VIDEO_EXT:
            return video({"file": rel, "caption": ev.get("caption", "")}, self.prefix)
        if ext not in IMAGE_EXT:
            return f'<p class="filelink">File: <a href="{esc(href_for(self.prefix, rel))}">{esc(rel)}</a></p>'
        return self.figure(rel, ev.get("region") or {}, ev.get("caption") or fallback_caption)

    def figure(self, rel, region, cap):
        self.count += 1
        url = href_for(self.prefix, rel)
        size = img_size(self.base / rel)
        box = region.get("box")
        sel = region.get("selector", "")
        overlay, cap_cls = "", "cap-top"
        if box and size:
            w, h = size
            x, y, bw, bh = [max(0, int(v)) for v in box]
            if x + bw > w or y + bh > h:
                warnings.append("box %s outside %s (%dx%d): clamped" % (box, rel, w, h))
                bw, bh = max(1, min(bw, w - x)), max(1, min(bh, h - y))
            style = (f"left:{x / w * 100:.3f}%;top:{y / h * 100:.3f}%;"
                     f"width:{bw / w * 100:.3f}%;height:{bh / h * 100:.3f}%")
            overlay = f'<span class="box" style="{style}" data-box="{x},{y},{bw},{bh}"></span>'
            self.boxes += 1
            if y / h < 0.08:
                cap_cls += " cap-bottom"
        dims = f' width="{size[0]}" height="{size[1]}"' if size else ""
        cap_on = f'<span class="{cap_cls}">{esc(cap)}</span>' if cap else ""
        under = f'<span class="cap-under">{esc(cap)}</span>' if cap and not overlay else ""
        sel_note = ""
        if sel or box:
            sel_note = ('<span class="sel">region: ' + (f"<code>{esc(sel)}</code>" if sel else "—")
                        + (" · box " + ",".join(map(str, box)) if box else " · no box (selector only)")
                        + "</span>")
        return f"""
<figure class="shot">
  <button class="zoom" type="button" aria-label="View full size: {esc(cap or rel)}">
    <span class="frame" data-w="{size[0] if size else 0}">
      <img src="{esc(url)}"{dims} loading="lazy" alt="{esc(cap or rel)}">
      {overlay}{cap_on}
    </span>
  </button>
  <figcaption>{under}{sel_note}<a class="file" href="{esc(url)}">{esc(rel.split('/')[-1])}</a></figcaption>
</figure>"""


def video(v, prefix=""):
    if isinstance(v, str):
        v = {"file": v}
    rel = v.get("file", "")
    url = href_for(prefix, rel)
    cap = v.get("caption", "")
    sid = v.get("scenario", "")
    label = " · ".join(x for x in (f'<a href="#{esc(sid)}">{esc(sid)}</a>' if sid else "", esc(cap)) if x)
    return (f'<figure class="vid"><video controls preload="metadata" src="{esc(url)}"></video>'
            f'<figcaption>{label}<a class="file" href="{esc(url)}">{esc(rel.split("/")[-1])}</a></figcaption></figure>')


def url_links(urls, top):
    if not urls:
        return ""
    links = []
    for url in urls:
        name = url[len(origin(url)):] or url
        links.append(f'<a class="dash-a" href="{esc(url)}" target="_blank" rel="noopener">{esc(name)} ↗</a>')
    note = ""
    if any(is_local(u) for u in urls):
        note = '<span class="dash-n">Local build: start the app on this origin first.</span>'
    cls = "dash dash-top" if top else "dash"
    word = "Open page" if len(urls) == 1 else "Open pages"
    return f'<div class="{cls}"><span class="dash-l">{word}</span>{"".join(links)}{note}</div>'


def failure_html(f):
    if not isinstance(f, dict):
        return ""
    f = json.loads(json.dumps(f))
    result.scrub_failure(f)
    rows = []
    if f.get("step") is not None or f.get("step_text"):
        rows.append(("Step", f"{esc(f.get('step') or '?')}. {md_inline(f.get('step_text') or '')}"))
    if f.get("selector"):
        rows.append(("Selector", f"<code>{esc(f['selector'])}</code>"))
    if f.get("url"):
        rows.append(("URL", f'<a href="{esc(f["url"])}">{esc(f["url"])}</a>'))
    if f.get("console"):
        rows.append(("Console", "<pre>" + esc("\n".join(map(str, f["console"]))) + "</pre>"))
    if f.get("requests"):
        reqs = "".join(f"<li><code>{esc(r.get('method', ''))} {esc(r.get('path', ''))}</code> → "
                       f"{esc(r.get('status'))}{' ×' + esc(r['count']) if r.get('count', 1) != 1 else ''}</li>"
                       for r in f["requests"] if isinstance(r, dict))
        rows.append(("Failed requests", f"<ul class='reqs'>{reqs}</ul>"))
    if not rows:
        return ""
    body = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows)
    return f'<section class="failure"><h4>Failure detail</h4><dl class="facts">{body}</dl></section>'


def identity_html(actor, rec):
    """One actor's observed permissions (and roles): a summary line, the permissions on demand."""
    if not isinstance(rec, dict):
        return ""
    perms = rec.get("permissions")
    if perms is None:
        return f'<div><span class="mono">{esc(actor)}</span>: not read — {esc(rec.get("error") or "")}</div>'
    head = f'<span class="mono">{esc(actor)}</span>: {len(perms)} permissions'
    if isinstance(rec.get("roles"), list):
        head += f'; roles <code>{esc(", ".join(rec["roles"]) or "—")}</code>'
    if rec.get("error"):
        head += f" ({esc(rec['error'])})"
    return (f'<details class="ident"><summary>{head}</summary>'
            f'<code>{esc(", ".join(perms) or "—")}</code></details>')


def permissions_html(perms, live):
    """A scenario's permissions (role: has / has not), marked where the actor's live set differs."""
    if not isinstance(perms, dict) or not perms:
        return ""
    items = []
    for name, want in sorted(perms.items()):
        txt = f'<code>{esc(name)}</code> {"yes" if want else "no"}'
        if isinstance(live, list) and (name in live) != bool(want):
            txt = f'<span class="perm-diff">{txt} — live {"yes" if name in live else "no"}</span>'
        items.append(txt)
    return f'<p class="reason"><strong>Permissions (role):</strong> {", ".join(items)}</p>'


def simple_list(items, fmt):
    lis = "".join(f"<li>{fmt(x)}</li>" for x in items)
    return f'<ul class="qs">{lis}</ul>'


def render(result_path, out=None, link=None):
    result_path = Path(result_path)
    base = result_path.parent
    J = json.loads(result_path.read_text())
    sc_doc, stale = {}, False
    if J.get("scenarios_file") and (base / J["scenarios_file"]).is_file():
        raw = (base / J["scenarios_file"]).read_bytes()
        try:
            sc_doc = json.loads(raw)
        except ValueError:
            warnings.append("scenario file is not valid JSON: %s" % J["scenarios_file"])
        if sc_doc and hashlib.sha256(raw).hexdigest() != J.get("scenarios_sha256"):
            warnings.append("scenario file changed after the run (steps not shown): %s" % J["scenarios_file"])
            sc_doc, stale = {}, True
    elif J.get("scenarios_file"):
        warnings.append("scenario file not found (steps not shown): %s" % J["scenarios_file"])
    steps = {s.get("id"): s.get("steps") or [] for s in sc_doc.get("scenarios") or [] if isinstance(s, dict)}
    if out is None:
        out = base / (re.sub(r"-smoke-result$|-result$", "", result_path.stem) + "-smoke-report.html")
    prefix = Path(os.path.relpath(base.resolve(), Path(out).resolve().parent)).as_posix()
    figs = Figures(base, prefix)
    rid = J.get("id") or result_path.stem

    scenarios = []
    for s in J.get("scenarios") or []:
        s = dict(s)
        s["id"] = str(s.get("id", ""))
        s["title"] = s.get("title") or s.get("name") or ""
        s["status"] = str(s.get("status") or "—").lower()
        u = s.get("url") or s.get("dashboard")
        s["_urls"] = [u] if isinstance(u, str) else list(u or [])
        scenarios.append(s)
    videos = J.get("videos") or []
    vid_by_sc = {}
    for v in videos:
        if isinstance(v, dict) and v.get("scenario"):
            vid_by_sc.setdefault(v["scenario"], []).append(v)

    # ---- header facts
    facts = []
    src = sc_doc.get("source")
    link = link or (src if src and re.match(r"^https?://", src) else None)
    if src:
        facts.append(("Source", f'<a href="{esc(src)}">{esc(src)}</a>' if src == link else md_inline(src)))
    if link and link != src:
        facts.append(("Link", f'<a href="{esc(link)}">{esc(link)}</a>'))
    t = J.get("target") or {}
    if t:
        org = t.get("origin")
        facts.append(("Target", esc(t.get("name") or "—") + (f' — <a href="{esc(org)}">{esc(org)}</a>' if org else "")))
    env = J.get("environment") or {}
    profiles = env.get("profiles") if isinstance(env.get("profiles"), dict) else {}
    if profiles:
        facts.append(("Profiles", "<br>".join(f"{esc(k)}: <code>{esc(', '.join(map(str, v or [])) or '—')}</code>"
                                              for k, v in profiles.items())))
    if env.get("build"):
        facts.append(("Build", f"<code>{esc(env['build'])}</code>"))
    ident = env.get("identity") if isinstance(env.get("identity"), dict) else {}
    if ident:
        facts.append(("Identity", "".join(identity_html(a, r) for a, r in ident.items())))
    for k in ("tree", "stamp", "commit"):
        if isinstance(J.get(k), str):
            facts.append((k.title(), f"<code>{esc(J[k])}</code>"))
    auth = J.get("auth") or {}
    if auth:
        facts.append(("Login", ", ".join(f"{esc(a)}: {esc(v)}" for a, v in auth.items())))
    facts.append(("Evidence level", esc(J.get("evidence_level", "—"))))
    started, finished = str(J.get("started") or ""), str(J.get("finished") or "")
    if started:
        span = started[11:16] + ("–" + finished[11:16] if finished else "")
        facts.append(("Date", f"{esc(started[:10])}, {esc(span)} ({esc(started[19:] or 'local')})"))
    facts_html = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)

    verdict = str(J.get("verdict", "—"))
    counts = J.get("counts") or {}
    count_html = "".join(
        f'<span class="count b-{STATUS.get(k, ("skip",))[0]}">{esc(v)} {esc(k)}</span>'
        for k, v in counts.items() if v)
    pf = J.get("preflight") or {}
    pf_html = ""
    if pf.get("status") and pf["status"] != "OK":
        pf_html = (f'<div class="stop"><strong>Preflight stopped: {esc(pf["status"])}</strong> — '
                   f'{esc(pf.get("message") or "")}<br>Fix: {md_inline(pf.get("fix") or "—")}</div>')
    if stale:
        pf_html += ('<div class="stop"><strong>The scenario file changed after this run.</strong> Its steps are '
                    'not shown; this result describes the scenarios as they were then.</div>')

    # ---- summary table
    rows = "".join(
        f'<tr><td class="mono"><a href="#{esc(s["id"])}">{esc(s["id"])}</a></td>'
        f'<td><a href="#{esc(s["id"])}">{esc(s["title"])}</a></td>'
        f'<td class="mono">{esc(s.get("actor") or "")}</td>'
        f'<td class="mono">{esc(", ".join(s.get("covers") or []))}</td>'
        f'<td>{badge(s["status"])}</td></tr>' for s in scenarios)

    # ---- also noticed
    noticed = []
    for n in J.get("also_noticed") or []:
        nid, note = n.get("id", ""), n.get("note", "")
        cap = (f"{nid} — " if nid else "") + note.split(". ")[0]
        imgs = "".join(figs.evidence(e, cap) for e in n.get("evidence") or [])
        where = f' <span class="where">({esc(n["where"])})</span>' if n.get("where") else ""
        noticed.append(f"""
<div class="note-item" id="{esc(nid)}">
  <p><span class="tag">{esc(nid)}</span> {md_inline(note)}{where}</p>
  <div class="shots one">{imgs}</div>
</div>""")

    # ---- scenario cards
    cards = []
    for s in scenarios:
        st = steps.get(s["id"], [])
        st_html = "<ol>" + "".join(f"<li>{md_inline(x)}</li>" for x in st) + "</ol>" if st else "<p>—</p>"
        ev = s.get("evidence") or []
        shots = "".join(figs.evidence(e) for e in ev)
        vids = "".join(video(v, prefix) for v in vid_by_sc.get(s["id"], []))
        cls = STATUS.get(s["status"], ("skip",))[0]
        top = s["status"] in LINK_ON_TOP
        links = url_links(s["_urls"], top)
        covers = f'<span class="covers">covers {esc(", ".join(s.get("covers") or []))}</span>' if s.get("covers") else ""
        actor = f'<span class="covers">as {esc(s["actor"])}</span>' if s.get("actor") else ""
        reason = f'<p class="reason"><strong>Reason:</strong> {md_inline(s["reason"])}</p>' if s.get("reason") else ""
        role = f'<span class="covers">role {esc(s["role"])}</span>' if s.get("role") else ""
        if s.get("target"):
            role += f'<span class="covers">on {esc(s["target"])}</span>'
        live = (ident.get(actor_key(s, t.get("name"))) or {}).get("permissions")
        reason += permissions_html(s.get("permissions"), live)
        if s.get("role_note"):
            reason += f'<p class="reason"><strong>Role note:</strong> {md_inline(s["role_note"])}</p>'
        fail = failure_html(s.get("failure")) if s["status"] in LINK_ON_TOP else ""
        cards.append(f"""
<article class="card c-{cls}" id="{esc(s['id'])}">
  <header class="card-h">
    <h3><span class="sid">{esc(s['id'])}</span> {esc(s['title'])}</h3>
    <div class="meta">{badge(s['status'])}{actor}{role}{covers}<a class="top" href="#summary">↑ summary</a></div>
  </header>
  {links if top else ""}{reason}
  <div class="card-b">
    <section><h4>Steps</h4>{st_html}</section>
    <section><h4>Expected</h4><p>{md_inline(s.get('expected') or '—')}</p></section>
    <section><h4>Actual</h4><p>{md_inline(s.get('actual') or '—')}</p></section>
  </div>
  {fail}
  <div class="shots {'two' if len(ev) > 1 else 'one'}">{shots}</div>
  {vids}
  {"" if top else links}
</article>""")

    sections = [f'<h2 id="summary">Scenarios</h2><div class="tablewrap"><table>'
                f'<thead><tr><th>ID</th><th>Scenario</th><th>Actor</th><th>Covers</th><th>Status</th></tr></thead>'
                f'<tbody>{rows}</tbody></table></div>']
    if J.get("declined_ac"):
        sections.append('<h2 id="declined">Declined acceptance criteria</h2>' + simple_list(
            J["declined_ac"], lambda d: f'<span class="tag">{esc(d.get("id", ""))}</span> {md_inline(d.get("reason", ""))}'))
    if noticed:
        sections.append('<h2 id="noticed">Also noticed</h2>' + "".join(noticed))
    sections.append('<h2 id="cards">Scenario details</h2>' + "".join(cards))
    if J.get("created"):
        sections.append('<h2 id="created">Created by this run</h2>' + simple_list(
            J["created"], lambda c: f'{esc(c.get("what", ""))} <code>{esc(c.get("name", ""))}</code>'
                                    + (f' — <a href="{esc(c["url"])}">{esc(c["url"])}</a>' if c.get("url") else "")))
    if J.get("live_fallbacks"):
        sections.append('<h2 id="fallbacks">Live fallbacks (not in the app-map)</h2>'
                        + simple_list(J["live_fallbacks"], md_inline))
    if videos:
        sections.append('<h2 id="videos">Videos</h2>' + "".join(video(v, prefix) for v in videos))

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(rid)} Smoke Report</title>
<style>{CSS}</style>
</head>
<body>
<main>
<header class="head">
  <h1>{esc(rid)} — smoke report</h1>
  <p class="sub">{esc(J.get("summary") or "")}</p>
  <dl class="facts">{facts_html}</dl>
  <div class="verdict">
    <span class="big v-{'pass' if verdict == 'pass' else 'fail'}">Verdict: {esc(verdict.upper())}</span>
    {count_html}
  </div>
  {pf_html}
</header>
{''.join(sections)}
<footer>Built by <code>render-report.py</code> from <code>{esc(result_path.name)}</code>
{f"and <code>{esc(J['scenarios_file'])}</code>" if sc_doc else ""}.
Pink boxes are the json regions, drawn as an overlay; the screenshots are unchanged. Click a screenshot to view it full size.</footer>
</main>
<dialog id="lb" aria-label="Screenshot, full size">
  <button class="lb-toggle" type="button">1:1</button>
  <button class="lb-close" type="button">Close ✕</button>
  <div class="lb-inner"></div>
</dialog>
<script>{JS}</script>
</body>
</html>
"""
    Path(out).write_text(page)
    return Path(out), "scenarios: %d, figures: %d, boxes: %d" % (len(scenarios), figs.count, figs.boxes)


CSS = r""":root{--bg:#f6f7f9;--surface:#fff;--surface-2:#f0f2f5;--text:#1b2230;--muted:#5b6475;--border:#dde1e8;
--accent:#1f6feb;--pass:#1a7f37;--pass-bg:#e6f4ea;--fail:#c62828;--fail-bg:#fdecea;--known:#9a6700;--known-bg:#fff4d6;
--skip:#57606a;--skip-bg:#eceef1;--box:#ff2d6f;--box-glow:rgba(255,45,111,.18);--code-bg:#eef1f5;color-scheme:light}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#0f1218;--surface:#171b23;--surface-2:#1f2430;--text:#e4e8ef;
--muted:#9aa3b2;--border:#2c3340;--accent:#6ea8fe;--pass:#4ac26b;--pass-bg:#12311d;--fail:#ff7b72;--fail-bg:#3b1414;--known:#e3b341;
--known-bg:#3a2c08;--skip:#9aa3b2;--skip-bg:#262c37;--box:#ff4f87;--box-glow:rgba(255,79,135,.2);--code-bg:#232a36;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#0f1218;--surface:#171b23;--surface-2:#1f2430;--text:#e4e8ef;--muted:#9aa3b2;--border:#2c3340;
--accent:#6ea8fe;--pass:#4ac26b;--pass-bg:#12311d;--fail:#ff7b72;--fail-bg:#3b1414;--known:#e3b341;--known-bg:#3a2c08;--skip:#9aa3b2;
--skip-bg:#262c37;--box:#ff4f87;--box-glow:rgba(255,79,135,.2);--code-bg:#232a36;color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
main{max-width:1180px;margin:0 auto;padding:24px 16px 64px}
a{color:var(--accent)} code,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.86em}
code{background:var(--code-bg);padding:1px 5px;border-radius:4px;overflow-wrap:anywhere}
h1{font-size:1.5rem;margin:0 0 4px} h2{font-size:1.15rem;margin:36px 0 12px;padding-bottom:6px;border-bottom:1px solid var(--border)}
h3{font-size:1.05rem;margin:0} h4{font-size:.78rem;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:0 0 4px}
.head{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:20px 22px}
.head .sub{color:var(--muted);margin:0 0 14px}
.facts{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:0}
.facts dt{color:var(--muted)} .facts dd{margin:0;overflow-wrap:anywhere}
.verdict{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:16px}
.verdict .big{font-size:1.1rem;font-weight:700;padding:4px 12px;border-radius:6px}
.v-pass{background:var(--pass-bg);color:var(--pass)} .v-fail{background:var(--fail-bg);color:var(--fail)}
.count{padding:3px 10px;border-radius:999px;font-size:.88rem;font-weight:600}
.badge{display:inline-block;padding:1px 9px;border-radius:999px;font-size:.8rem;font-weight:600;white-space:nowrap}
.b-pass{background:var(--pass-bg);color:var(--pass)} .b-fail,.b-blocked{background:var(--fail-bg);color:var(--fail)}
.b-known{background:var(--known-bg);color:var(--known)} .b-skip{background:var(--skip-bg);color:var(--skip)}
.tablewrap{overflow-x:auto;background:var(--surface);border:1px solid var(--border);border-radius:10px}
table{border-collapse:collapse;width:100%} th,td{text-align:left;padding:7px 12px;border-bottom:1px solid var(--border);vertical-align:top}
th{font-size:.78rem;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);background:var(--surface-2)}
tr:last-child td{border-bottom:0} td a{text-decoration:none} td a:hover{text-decoration:underline}
.where-cell{max-width:340px;font-size:.88em}
.sev{font-weight:600;font-size:.85rem;white-space:nowrap} .s-high,.s-critical{color:var(--fail)} .s-medium{color:var(--known)}
.s-low{color:var(--accent)} .s-info{color:var(--muted)}
.tag{display:inline-block;font-family:ui-monospace,Menlo,monospace;font-size:.8rem;font-weight:700;background:var(--surface-2);
border:1px solid var(--border);border-radius:5px;padding:0 6px;margin-right:4px}
.kind{color:var(--muted);font-size:.86rem} .where{color:var(--muted);font-size:.88rem}
ul.qs{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:12px 16px 12px 34px;margin:0}
ul.qs li{margin:6px 0}
.note-item{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:14px 16px;margin-bottom:14px}
.note-item p{margin:0 0 10px}
.card{background:var(--surface);border:1px solid var(--border);border-left:5px solid var(--pass);border-radius:10px;
padding:16px 18px;margin-bottom:20px;scroll-margin-top:12px}
.card.c-known{border-left-color:var(--known)} .card.c-skip{border-left-color:var(--skip)}
.card.c-fail,.card.c-blocked{border-left-color:var(--fail)}
.card:target{box-shadow:0 0 0 3px var(--accent)}
.card-h{display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px;align-items:baseline;margin-bottom:12px}
.sid{font-family:ui-monospace,Menlo,monospace;color:var(--muted);margin-right:4px}
.meta{display:flex;gap:10px;align-items:center;font-size:.86rem;color:var(--muted)} .top{font-size:.82rem}
.card-b{display:grid;grid-template-columns:1fr;gap:10px}
@media (min-width:900px){.card-b{grid-template-columns:1.1fr 1fr 1fr;gap:18px}}
.card-b p{margin:0} .card-b ol{margin:0;padding-left:20px}
.dash{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:baseline;margin-top:14px;font-size:.88rem}
.dash-top{margin:0 0 14px;padding:8px 12px;border-radius:6px;background:var(--fail-bg)}
.dash-l{color:var(--muted);font-weight:600} .dash-a{overflow-wrap:anywhere} .dash-n{flex-basis:100%;color:var(--muted);font-size:.84rem}
.shots{display:grid;gap:14px;margin-top:16px}
@media (min-width:900px){.shots.two{grid-template-columns:1fr 1fr}}
.shot{margin:0}
.zoom{display:block;width:100%;padding:0;border:1px solid var(--border);border-radius:6px;background:none;cursor:zoom-in;overflow:hidden}
.zoom:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
.frame{position:relative;display:block;line-height:0}
.frame img{display:block;width:100%;height:auto}
.box{position:absolute;border:2.5px solid var(--box);border-radius:3px;box-shadow:0 0 0 3px var(--box-glow),0 0 0 9999px rgba(0,0,0,.08);pointer-events:none}
.cap-top{position:absolute;left:0;right:0;top:0;line-height:1.35;padding:5px 10px;font-size:.82rem;font-weight:600;
color:#fff;background:linear-gradient(rgba(10,14,22,.86),rgba(10,14,22,.72));text-align:left}
.cap-bottom{top:auto;bottom:0}
figcaption{display:flex;flex-direction:column;gap:2px;padding-top:6px;font-size:.82rem;color:var(--muted)}
.cap-under{color:var(--text);font-weight:600} .sel code{font-size:.92em} .file{font-size:.8rem}
.vid{margin:16px 0 0} .vid video{width:100%;border-radius:6px;border:1px solid var(--border)}
.novideo,.missing,.filelink{color:var(--muted);font-size:.9rem}
dialog#lb{padding:0;border:0;background:transparent;max-width:none;max-height:none;width:100vw;height:100vh}
dialog#lb::backdrop{background:rgba(0,0,0,.85)}
#lb .lb-inner{width:100%;height:100%;overflow:auto;padding:44px 16px 16px;display:flex;justify-content:center;align-items:flex-start}
#lb .frame{width:min(100%,var(--nat-w));flex:none}
#lb .lb-close{position:fixed;top:8px;right:12px;font-size:1rem;padding:6px 12px;border-radius:6px;border:0;background:#fff;color:#111;cursor:pointer}
#lb .lb-toggle{position:fixed;top:8px;right:96px;font-size:.9rem;padding:6px 12px;border-radius:6px;border:0;background:#fff;color:#111;cursor:pointer}
#lb.natural .frame{width:var(--nat-w)}
footer{margin-top:40px;color:var(--muted);font-size:.85rem}
pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:0;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;
background:var(--code-bg);padding:6px 8px;border-radius:6px}
.failure{margin-top:14px;padding:10px 12px;border-radius:8px;background:var(--fail-bg)}
.failure .facts{margin-top:4px} ul.reqs{margin:0;padding-left:18px}
.stop{margin-top:14px;padding:10px 12px;border-radius:8px;background:var(--fail-bg);color:var(--text)}
.reason{margin:0 0 10px} .covers{white-space:nowrap}
.perm-diff{color:var(--known);font-weight:600} .ident summary{cursor:pointer} .ident code{display:block;margin:4px 0 6px;white-space:normal}
"""

JS = r"""
(function(){
  var lb=document.getElementById('lb'), inner=lb.querySelector('.lb-inner');
  document.querySelectorAll('.zoom').forEach(function(b){
    b.addEventListener('click',function(){
      var f=b.querySelector('.frame').cloneNode(true);
      var img=f.querySelector('img'); img.removeAttribute('loading');
      var w=+f.getAttribute('data-w')||img.naturalWidth;
      lb.style.setProperty('--nat-w', w+'px');
      inner.replaceChildren(f); lb.classList.remove('natural'); lb.showModal();
    });
  });
  lb.querySelector('.lb-close').addEventListener('click',function(){lb.close();});
  lb.querySelector('.lb-toggle').addEventListener('click',function(){lb.classList.toggle('natural');});
  lb.addEventListener('click',function(e){ if(e.target===lb||e.target===inner) lb.close(); });
})();
"""


def targets(arg):
    p = Path(arg).expanduser()
    if p.is_dir():
        return sorted(p.glob("*-smoke-result.json"))
    return [p] if p.is_file() else []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("result", help="a *-smoke-result.json, or a dir holding them")
    ap.add_argument("--out", help="output html (one result only)")
    ap.add_argument("--link", help="a URL for the header (ticket, PR)")
    a = ap.parse_args(argv)
    found = targets(a.result)
    if not found:
        print("not found: %s (no *-smoke-result.json)" % a.result, file=sys.stderr)
        return 1
    if a.out and len(found) > 1:
        print("--out needs a single result file", file=sys.stderr)
        return 1
    for r in found:
        out, summary = render(r, a.out, a.link)
        print("%s  →  %s  (%s)" % (r.name, out, summary))
    for w in dict.fromkeys(warnings):
        print("warning: " + w, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
