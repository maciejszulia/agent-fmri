#!/usr/bin/env python3
"""agent-fmri: watch Claude Code sessions and their subagents light up a brain, fMRI style.

One file, standard library only. A collector reads the new lines of every session transcript
once per second, maps each assistant block to a brain region, and a local HTTP server streams
the decaying activations to a page that draws an axial brain slice in neurological convention.

    python3 agent_fmri.py [--port 8777] [--host 127.0.0.1]
    python3 agent_fmri.py --selftest

Privacy: tool input is read only to classify an event; it is never stored, logged or sent.
The page and every response carry only time, session name or subagent description, model,
block kind, tool name, region and numbers.
"""
import argparse
import collections
import fnmatch
import glob
import html
import json
import os
import re
import shlex
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLAUDE = os.path.expanduser("~/.claude")
HALF_LIFE = 15.0        # s: an activation halves every 15 s
WINDOW = 120.0          # s: events older than this are skipped
TAIL_BYTES = 4 << 20    # a transcript seen for the first time is read from 4 MiB before its end
# ponytail: a transcript that grew by more than 4 MiB in the last 120 s loses its oldest events at start;
# scan backwards by timestamp if that ever shows up
FULL_SCALE = 8.0        # activation drawn white on the hot scale
SILENCE = 0.05          # below this the headline reports silence
EVENTS_SHOWN = 15
STREAM_FRAMES = 5       # frames per /events connection, 1 per second
NAME_CHARS = 80        # session names and subagent descriptions are cut to this length
SESSION_ID = re.compile(r"[0-9a-fA-F-]{36}")

# Brain systems from SB projects/brain-systems.md, "Mapa systemów": number -> (name, kind, x, y).
# kind: paired = 1 blob per hemisphere fed by events; midline = 1 blob fed by events;
# busy and limit = 1 midline blob fed by a steady signal from 0 to 1; dark = no rule yet.
# x, y: blob centre in brain radii; x > 0 is the right hemisphere, y > 0 points to the back.
REGIONS = {
    1: ("pień mózgu", "busy", 0.0, 0.37),
    2: ("podwzgórze", "limit", 0.0, -0.09),
    3: ("wzgórze", "midline", 0.0, 0.14),
    4: ("kora czuciowa", "paired", 0.70, -0.16),
    5: ("hipokamp", "paired", 0.32, 0.30),
    6: ("sen", "dark", 0.0, 0.60),
    7: ("kora nowa", "paired", 0.66, 0.44),
    8: ("kora przedczołowa", "paired", 0.34, -0.74),
    9: ("jądra podstawy", "paired", 0.22, -0.26),
    10: ("móżdżek", "paired", 0.32, 0.80),
    11: ("ciało migdałowate", "paired", 0.40, -0.02),
    12: ("układ nagrody", "dark", 0.0, -0.56),
    13: ("ośrodki mowy", "paired", 0.78, 0.14),
    14: ("ciało modzelowate", "midline", 0.0, -0.32),
    15: ("bariera krew–mózg", "dark", 0.0, -0.86),
    16: ("neuroplastyczność", "paired", 0.52, 0.70),
    17: ("układ glimfatyczny", "dark", 0.0, 0.84),
    18: ("kora ruchowa", "paired", 0.54, -0.44),
}
LIVE = ("paired", "midline")

# First matching rule wins: (rule, block kind, tool name patterns or None for any tool,
# tool input field, substrings of that field or None, region). Rule 0 is the user prompt.
RULES = (
    (0, "prompt", None, None, None, 3),
    (1, "thinking", None, None, None, 8),
    (2, "text", None, None, None, 13),
    (3, "tool_use", ("AskUserQuestion", "ExitPlanMode", "EnterPlanMode", "*work_state*"), None, None, 8),
    (4, "tool_use", ("Agent", "SendMessage", "ListAgents"), None, None, 14),
    (5, "tool_use", ("CronCreate", "CronDelete", "CronList", "Skill", "ScheduleWakeup"), None, None, 9),
    (6, "tool_use", ("*claude-mem*",), None, None, 5),
    (7, "tool_use", ("Read", "Grep", "Glob", "WebFetch", "WebSearch", "ToolSearch", "mcp__*"), None, None, 4),
    (8, "tool_use", ("Edit", "Write"), "file_path", ("/memory/", "CLAUDE.md", "AGENTS.md"), 16),
    (9, "tool_use", ("Edit", "Write"), "file_path", ("/dziennik/",), 5),
    (10, "tool_use", ("Edit", "Write"), "file_path", ("silverbullet/space",), 7),
    (11, "tool_use", ("Edit", "Write", "NotebookEdit"), None, None, 18),
    # rules 12-14 compare whole words of the command (shlex), see command_hits: "test" no longer hits "latest"
    (12, "tool_use", ("Bash",), "command", ("git push", "gh ", "glab ", "curl", "ssh"), 14),
    (13, "tool_use", ("Bash",), "command", ("selftest", "pytest", "test", "pklint", "lint"), 10),
    (14, "tool_use", ("Bash",), "command", ("ntfy",), 11),
    (15, "tool_use", None, None, None, 18),
)

# Hemisphere outline adapted from neurophify (hemisphere_outlines, render_svg): the axial view of
# the same ellipsoids, so each hemisphere projects to an ellipse with the x and z semi-axes.
SEMI = (0.42, 0.56, 1.0)
SHIFT = 0.48


def command_hits(command, needles):
    """A one-word needle matches a word of the command or a part of a word split at / . = -;
    a needle of several words matches consecutive words. Words come from shlex."""
    try:
        words = shlex.split(command)
    except ValueError:                        # an unclosed quote: a plain split is close enough
        words = command.split()
    parts = {p for w in words for p in re.split(r"[/.=-]", w) if p}
    for needle in needles:
        n = needle.split()
        if (len(n) == 1 and n[0] in parts) or (len(n) > 1 and any(words[i:i + len(n)] == n for i in range(len(words)))):
            return True
    return False


def classify(kind, tool="", args=None):
    """Return (rule, region) of the first matching rule, or (None, None). args is read here only."""
    args = args if isinstance(args, dict) else {}
    for rule, k, names, field, needles, region in RULES:
        if k != kind or (names and not any(fnmatch.fnmatchcase(tool, n) for n in names)):
            continue
        if needles:
            value = args.get(field)
            if not isinstance(value, str):
                continue
            if not (command_hits(value, needles) if field == "command" else any(s in value for s in needles)):
                continue
        return rule, region
    return None, None


def hemisphere(model):
    """(left, right) weight of an event: Opus is the left hemisphere, Fable the right one."""
    m = (model or "").lower()
    return (0.0, 1.0) if "fable" in m else (1.0, 0.0) if "opus" in m else (0.5, 0.5)


class Activation:
    """Sum of w * 2 ** (-(now - t) / HALF_LIFE) over events (t, w); events may arrive out of order."""

    def __init__(self):
        self.value, self.t = 0.0, 0.0

    def add(self, t, w=1.0):
        if t >= self.t:
            self.value = self.value * 2 ** ((self.t - t) / HALF_LIFE) + w
            self.t = t
        else:
            self.value += w * 2 ** ((t - self.t) / HALF_LIFE)

    def at(self, now):
        return self.value * 2 ** ((self.t - now) / HALF_LIFE) if self.value else 0.0


def parse_line(line):
    """1 transcript line -> dict, or None for a broken line."""
    try:
        obj = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def parse_chunk(data):
    """Bytes -> (objects of the complete lines, bytes consumed up to the last newline)."""
    end = data.rfind(b"\n") + 1
    return [o for o in map(parse_line, data[:end].splitlines()) if o is not None], end


def read_new(path, offsets):
    """Objects from the complete lines appended to path since the last call; never raises."""
    try:
        size = os.path.getsize(path)
        off = offsets.get(path)
        fresh = off is None or size < off          # first sight, or the file was truncated
        if fresh:
            off = max(0, size - TAIL_BYTES)
        if size == off:
            offsets[path] = off
            return []
        with open(path, "rb") as f:
            f.seek(off)
            data = f.read(size - off)
    except OSError:
        return []
    start = data.find(b"\n") + 1 if fresh and off > 0 else 0    # drop the cut first line of a tail
    objs, used = parse_chunk(data[start:])
    offsets[path] = off + start + used
    return objs


def load_json(path):
    try:
        with open(path, "rb") as f:
            obj = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def parse_time(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (AttributeError, TypeError, ValueError):
        return None


def is_prompt(content):
    if isinstance(content, str):
        return bool(content.strip())
    kinds = {b.get("type") for b in content if isinstance(b, dict)} if isinstance(content, list) else set()
    return "text" in kinds and "tool_result" not in kinds


def entry_model(obj):
    msg = obj.get("message")
    model = msg.get("model") if obj.get("type") == "assistant" and isinstance(msg, dict) else None
    return model if isinstance(model, str) and not model.startswith("<") else ""


def entry_events(obj, source, now):
    """Events of 1 transcript entry. Only the allowed fields leave this function."""
    t = parse_time(obj.get("timestamp"))
    if t is None or t < now - WINDOW:
        return []
    t = min(t, now)
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    content = msg.get("content")
    out = []
    if obj.get("type") == "assistant":
        model = msg.get("model") if isinstance(msg.get("model"), str) else ""
        blocks = [{"type": "text"}] if isinstance(content, str) else content if isinstance(content, list) else []
        for b in blocks:
            if not isinstance(b, dict):
                continue
            kind = b.get("type")
            tool = b.get("name") if kind == "tool_use" and isinstance(b.get("name"), str) else ""
            _, region = classify(kind, tool, b.get("input"))
            if region:
                out.append({"t": t, "source": source, "model": model, "kind": kind, "tool": tool, "region": region})
    elif obj.get("type") == "user" and not obj.get("isMeta") and is_prompt(content):
        _, region = classify("prompt")
        out.append({"t": t, "source": source, "model": "", "kind": "prompt", "tool": "", "region": region})
    return out


def dec(value):
    return f"{value:.2f}".replace(".", ",")


class Collector:
    def __init__(self, root=CLAUDE):
        self.root = root
        self.boot = time.time()
        self.lock = threading.Lock()
        self.offsets = {}         # transcript path -> offset of the next unread byte
        self.cache = {}           # session file path -> last parsed content
        self.descriptions = {}    # subagent transcript path -> description
        self.finished = set()     # subagent transcript paths whose meta says "finished"
        self.models = {}          # session id -> newest model seen
        self.left = {r: Activation() for r in REGIONS}
        self.right = {r: Activation() for r in REGIONS}
        self.events = collections.deque(maxlen=EVENTS_SHOWN)
        self.seq = 0
        self.sessions, self.limits, self.busy = [], {}, 0.0

    def description(self, path):
        if path not in self.descriptions:
            meta = load_json(path[: -len(".jsonl")] + ".meta.json") or {}
            d = meta.get("description")
            if not (isinstance(d, str) and d.strip()):
                return "subagent"         # meta not written yet: try again next poll
            self.descriptions[path] = d.strip()[:NAME_CHARS]
        return self.descriptions[path]

    def poll(self, now=None):
        now = time.time() if now is None else now
        batch, sessions = [], []
        projects = os.path.join(self.root, "projects")
        paths = sorted(glob.glob(os.path.join(self.root, "sessions", "*.json")))   # never matches *.key
        self.cache = {p: load_json(p) or self.cache.get(p) for p in paths}
        for s in filter(None, self.cache.values()):
            sid = s.get("sessionId")
            if not (isinstance(sid, str) and SESSION_ID.fullmatch(sid)):
                continue
            name = str(s.get("name") or s.get("pid") or "?")[:NAME_CHARS]
            for path in glob.glob(os.path.join(projects, "*", sid + ".jsonl")):
                for obj in read_new(path, self.offsets):
                    self.models[sid] = entry_model(obj) or self.models.get(sid, "")
                    batch += entry_events(obj, name, now)
            subagents, active = glob.glob(os.path.join(projects, "*", sid, "subagents", "agent-*.jsonl")), 0
            for path in subagents:
                for obj in read_new(path, self.offsets):
                    batch += entry_events(obj, self.description(path), now)
                if path not in self.finished:
                    if (load_json(path[: -len(".jsonl")] + ".meta.json") or {}).get("finished"):
                        self.finished.add(path)
                    else:
                        active += 1
            status = s.get("status") if s.get("status") in ("busy", "idle") else "?"
            sessions.append(((status != "busy", -num(s.get("updatedAt"))),
                             {"name": name, "model": self.models.get(sid, ""), "status": status,
                              "subagents": active}))
        sessions = [row for _, row in sorted(sessions, key=lambda pair: pair[0])]
        rl = load_json(os.path.join(self.root, "rate_limits.json")) or {}
        limits = {}
        for key in ("five_hour", "seven_day"):
            part = rl.get(key) if isinstance(rl.get(key), dict) else {}
            limits[key] = num(part.get("used_percentage"), None)
            limits[key + "_resets_at"] = num(part.get("resets_at"), None)
        busy = sum(x["status"] == "busy" for x in sessions) / len(sessions) if sessions else 0.0
        with self.lock:
            self.add(batch)
            self.sessions, self.limits, self.busy = sessions, limits, busy

    def add(self, batch):
        """Feed events to the regions; the caller holds the lock."""
        for e in sorted(batch, key=lambda e: e["t"]):
            left, right = hemisphere(e["model"])
            if left:
                self.left[e["region"]].add(e["t"], left)
            if right:
                self.right[e["region"]].add(e["t"], right)
            self.seq += 1
            self.events.append(dict(e, seq=self.seq))

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            regions, sums = [], [0.0, 0.0]
            for rid, (name, kind, _, _) in REGIONS.items():
                left, right = self.left[rid].at(now), self.right[rid].at(now)
                value, scale = left + right, FULL_SCALE
                if kind == "busy":
                    left = right = 0.0
                    value, scale = self.busy, 1.0
                elif kind == "limit":
                    left = right = 0.0
                    value, scale = min(1.0, max(0.0, (self.limits.get("five_hour") or 0.0) / 100)), 1.0
                elif kind == "dark":
                    scale = None
                else:
                    sums[0] += left
                    sums[1] += right
                regions.append({"id": rid, "name": name, "kind": kind, "left": round(left, 3),
                                "right": round(right, 3), "value": round(value, 3), "scale": scale})
            events = [dict(e) for e in reversed(self.events)]
            sessions, limits = [dict(s) for s in self.sessions], dict(self.limits)
        top = max((r for r in regions if r["kind"] in LIVE), key=lambda r: r["value"])
        if top["value"] < SILENCE:
            headline = f"Cisza: każdy region ma aktywację mniejszą niż {dec(SILENCE)}."
        else:
            side = ("lewa (Opus)" if sums[0] > sums[1] + 1e-9 else
                    "prawa (Fable)" if sums[1] > sums[0] + 1e-9 else "obie po równo")
            headline = f"Najaktywniejszy region: {top['name']} ({dec(top['value'])}). Aktywna półkula: {side}."
        return {"now": now, "boot": self.boot, "half_life": HALF_LIFE, "headline": headline,
                "top": top["id"] if top["value"] >= SILENCE else None,
                "left": round(sums[0], 3), "right": round(sums[1], 3), "regions": regions,
                "events": events, "sessions": sessions, "limits": limits}


def num(value, default=0.0):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def collect_forever(collector):
    while True:
        try:
            collector.poll()
        except Exception as exc:  # keep collecting; log the type only, never paths or content
            print(f"agent-fmri: poll failed: {type(exc).__name__}", file=sys.stderr)
        time.sleep(1.0)


def render_svg():
    R, W, H = 215.0, 480, 680
    x0, y0 = W / 2, 292.0
    e = html.escape

    def at(x, y):
        return f'cx="{x0 + x * R:.1f}" cy="{y0 + y * R:.1f}"'

    out = [f'<svg viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-labelledby="brain-title brain-desc">',
           '<title id="brain-title">Przekrój osiowy mózgu w konwencji neurologicznej</title>',
           '<desc id="brain-desc">Lewa półkula po lewej: Opus. Prawa półkula po prawej: Fable. '
           'Numer plamy to numer regionu w tabeli aktywacji.</desc>',
           '<defs><filter id="blur" x="-50%" y="-50%" width="200%" height="200%">'
           '<feGaussianBlur stdDeviation="5"/></filter><linearGradient id="hot">'
           '<stop offset="0" stop-color="#000"/><stop offset=".333" stop-color="#f00"/>'
           '<stop offset=".667" stop-color="#ff0"/><stop offset="1" stop-color="#fff"/></linearGradient>'
           '<linearGradient id="cool"><stop offset="0" stop-color="#000"/><stop offset=".5" stop-color="#06f"/>'
           '<stop offset="1" stop-color="#0ff"/></linearGradient></defs>',
           f'<ellipse {at(0, 0)} rx="{1.04 * R:.1f}" ry="{1.22 * R:.1f}" fill="#080b12" stroke="#1c2433" stroke-width="1.5"/>']
    for sign in (-1, 1):
        out.append(f'<ellipse {at(sign * SHIFT, 0)} rx="{SEMI[0] * R:.1f}" ry="{SEMI[2] * R:.1f}" '
                   'fill="#0b111b" stroke="#2a3446" stroke-width="1.5"/>')
    r = 0.09 * R
    rings, blobs, marks = [], [], []
    for rid, (name, kind, bx, by) in REGIONS.items():
        spots = [(-bx, by, "L"), (bx, by, "R")] if kind == "paired" else [(0.0, by, "")]
        for sx, sy, side in spots:
            title = f"<title>{rid}. {e(name)}</title>"
            if kind == "dark":
                rings.append(f'<circle {at(sx, sy)} r="{r:.1f}" fill="#121823" stroke="#3a4456" '
                             f'stroke-dasharray="3 3">{title}</circle>')
            else:
                rings.append(f'<circle {at(sx, sy)} r="{r:.1f}" fill="none" stroke="#1c2433"/>')
                blobs.append(f'<circle id="b{rid}{side}" class="blob" {at(sx, sy)} r="{r:.1f}">{title}</circle>')
            marks.append(f'<text class="n{" d" if kind == "dark" else ""}" x="{x0 + sx * R:.1f}" '
                         f'y="{y0 + sy * R:.1f}">{rid}</text>')
    out += rings + ['<g filter="url(#blur)">'] + blobs + ["</g>"] + marks
    top, bottom = y0 - 1.22 * R, y0 + 1.22 * R
    out += [f'<text class="hemi" x="{x0 - SHIFT * R:.1f}" y="{top - 10:.1f}">L: Opus</text>',
            f'<text class="hemi" x="{x0 + SHIFT * R:.1f}" y="{top - 10:.1f}">R: Fable</text>',
            f'<text class="axis" x="{x0}" y="{top - 10:.1f}">przód</text>',
            f'<text class="axis" x="{x0}" y="{bottom + 16:.1f}">tył</text>']
    ly = bottom + 34
    out += [f'<rect x="24" y="{ly:.1f}" width="160" height="10" fill="url(#hot)" stroke="#2a3446"/>',
            f'<text x="24" y="{ly + 26:.1f}">0</text>',
            f'<text x="184" y="{ly + 26:.1f}" text-anchor="end">≥ {f"{FULL_SCALE:g}".replace(".", ",")}</text>',
            f'<text x="200" y="{ly + 9:.1f}">aktywacja regionu, półokres {f"{HALF_LIFE:g}".replace(".", ",")} s</text>',
            f'<rect x="24" y="{ly + 36:.1f}" width="160" height="10" fill="url(#cool)" stroke="#2a3446"/>',
            f'<text x="24" y="{ly + 62:.1f}">0</text>',
            f'<text x="184" y="{ly + 62:.1f}" text-anchor="end">1</text>',
            f'<text x="200" y="{ly + 45:.1f}">pień mózgu, podwzgórze: stan od 0 do 1</text>',
            f'<circle cx="205" cy="{ly + 75:.1f}" r="5" fill="#121823" stroke="#3a4456" stroke-dasharray="2 2"/>',
            f'<text x="216" y="{ly + 79:.1f}">brak reguły</text>', "</svg>"]
    return "\n".join(out)


def render_rows():
    rows = []
    for rid, (name, kind, _, _) in REGIONS.items():
        head = f'<td><span class="sw" id="sw{rid}"></span>{rid}</td><td>{html.escape(name)}</td>'
        if kind == "dark":
            rows.append(f'<tr class="dim">{head}<td class="num" colspan="3">brak reguły</td></tr>')
        elif kind in LIVE:
            rows.append(f'<tr id="row{rid}">{head}<td class="num" id="l{rid}">0,00</td>'
                        f'<td class="num" id="r{rid}">0,00</td><td class="num" id="v{rid}">0,00</td></tr>')
        else:
            rows.append(f'<tr id="row{rid}">{head}<td class="num">—</td><td class="num">—</td>'
                        f'<td class="num" id="v{rid}">0,00</td></tr>')
    return "\n".join(rows)


PAGE = """<!doctype html>
<html lang="pl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>agent-fmri</title>
<style>
:root { color-scheme: dark; }
* { box-sizing: border-box; border-radius: 0; }
body { margin: 0; background: #05070b; color: #e6e9ef;
       font: 13px/1.4 "JetBrains Mono", "JetBrainsMono Nerd Font Mono", monospace; }
header { display: flex; flex-wrap: wrap; gap: 10px 32px; align-items: center; justify-content: space-between;
         padding: 12px 20px; border-bottom: 1px solid #2a3446; }
h1 { font-size: 18px; margin: 0; font-weight: 600; }
h2 { font-size: 13px; margin: 0 0 6px; color: #9aa4b2; font-weight: 600; }
.sub { color: #9aa4b2; font-size: 12px; margin-top: 4px; }
.limits { display: grid; grid-template-columns: auto 200px auto; gap: 4px 10px; align-items: center; font-size: 12px;
          white-space: nowrap; }
progress { width: 200px; height: 12px; appearance: none; -webkit-appearance: none; border: 1px solid #2a3446;
           background: #0b111b; }
progress::-webkit-progress-bar { background: #0b111b; }
progress::-webkit-progress-value { background: #c9d1d9; }
progress::-moz-progress-bar { background: #c9d1d9; }
main { display: grid; grid-template-columns: 480px 330px minmax(0, 1fr); gap: 20px; padding: 14px 20px;
       align-items: start; }
table { border-collapse: collapse; width: 100%; font-size: 12px; }
th, td { border-bottom: 1px solid #161c27; padding: 2px 6px; text-align: left; white-space: nowrap; }
th { color: #9aa4b2; font-weight: 600; border-bottom-color: #2a3446; }
.num { text-align: right; font-variant-numeric: tabular-nums; }
td.cut { max-width: 28ch; overflow: hidden; text-overflow: ellipsis; }
tr.top td { color: #fff; font-weight: 700; }
tr.dim td { color: #6b7686; }
.sw { display: inline-block; width: 10px; height: 10px; margin-right: 6px; vertical-align: -1px;
      border: 1px solid #2a3446; background: #000; }
tr.dim .sw { background: #121823; border-style: dashed; border-color: #3a4456; }
.note { color: #9aa4b2; font-size: 12px; margin: 6px 0 0; }
.cols, #events li { display: grid; grid-template-columns: 8ch 20ch 9ch 13ch minmax(0, 1fr); gap: 1ch;
                    font-size: 12px; padding: 2px 0; border-bottom: 1px solid #161c27; }
.cols { color: #9aa4b2; font-weight: 600; border-bottom-color: #2a3446; }
#events { list-style: none; margin: 0 0 18px; padding: 0; min-height: 15.5em; }
#events span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
svg text { font-size: 11px; fill: #9aa4b2; }
svg .hemi { font-size: 14px; font-weight: 700; fill: #e6e9ef; text-anchor: middle; }
svg .axis { text-anchor: middle; }
svg .n { font-size: 10px; fill: #e6e9ef; stroke: #05070b; stroke-width: 3px; paint-order: stroke;
         text-anchor: middle; dominant-baseline: central; pointer-events: none; }
svg .n.d { fill: #6b7686; }
.blob { fill: #000; fill-opacity: 0; transition: fill .8s linear, fill-opacity .8s linear; }
@media (prefers-reduced-motion: reduce) { .blob { transition: none; } }
</style>
</head>
<body>
<header>
  <div>
    <h1 id="headline">Czekam na dane z kolektora.</h1>
    <div class="sub"><span id="sums">Suma aktywacji: brak danych.</span> Odświeżanie co 1 s.</div>
  </div>
  <div class="limits">
    <label for="l5">limit 5 h</label><progress id="l5" max="100" value="0"></progress><span id="l5t">brak danych</span>
    <label for="l7">limit 7 d</label><progress id="l7" max="100" value="0"></progress><span id="l7t">brak danych</span>
  </div>
</header>
<main>
  <section aria-labelledby="h-brain"><h2 id="h-brain">Przekrój osiowy</h2>__SVG__</section>
  <section aria-labelledby="h-act">
    <h2 id="h-act">Aktywacja regionów</h2>
    <table>
      <thead><tr><th>Nr</th><th>Region</th><th class="num">L</th><th class="num">R</th><th class="num">Razem</th></tr></thead>
      <tbody>__ROWS__</tbody>
    </table>
    <p class="note">L: lewa półkula (Opus). R: prawa półkula (Fable). Inny model dzieli zdarzenie po połowie.</p>
  </section>
  <section>
    <h2 id="h-ev">15 najnowszych zdarzeń</h2>
    <div class="cols" aria-hidden="true"><span>Godzina</span><span>Sesja</span><span>Model</span><span>Narzędzie</span><span>Region</span></div>
    <ol id="events" aria-labelledby="h-ev" aria-live="polite" aria-relevant="additions"></ol>
    <h2 id="h-ses">Sesje</h2>
    <table aria-labelledby="h-ses">
      <thead><tr><th>Nazwa</th><th>Model</th><th>Stan</th><th class="num">Subagenci</th></tr></thead>
      <tbody id="sessions"></tbody>
    </table>
  </section>
</main>
<script>
const FULL = __FULL__;
const $ = id => document.getElementById(id);
const dec = v => v.toFixed(2).replace('.', ',');
const clock = t => new Date(t * 1000).toLocaleTimeString('pl-PL', {hour12: false});
const stamp = t => new Date(t * 1000).toLocaleString('pl-PL', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'});
const short = m => (m || '').replace(/^claude-/, '') || '—';
function hot(t) {
  t = Math.max(0, Math.min(1, t));
  const c = x => Math.round(255 * Math.max(0, Math.min(1, x)));
  return `rgb(${c(3 * t)},${c(3 * t - 1)},${c(3 * t - 2)})`;
}
function cool(t) {
  const c = x => Math.round(255 * Math.max(0, Math.min(1, x)));
  return `rgb(0,${c(2 * t - 0.6)},${c(2 * t)})`;
}
function paint(id, t, pal = hot) {
  const el = $(id);
  el.style.fill = pal(t);
  el.style.fillOpacity = Math.min(1, 3 * Math.max(0, t)).toFixed(3);
}
function text(tag, value, cls) {
  const el = document.createElement(tag);
  el.textContent = value;
  el.title = value;
  if (cls) el.className = cls;
  return el;
}
function limit(id, pct, reset) {
  $(id).value = pct == null ? 0 : pct;
  $(id + 't').textContent = pct == null ? 'brak danych' : `${Math.round(pct)} %` + (reset ? `, reset ${stamp(reset)}` : '');
}
let boot = null, lastSeq = 0;
function render(s) {
  $('headline').textContent = s.headline;
  $('sums').textContent = `Suma aktywacji: L ${dec(s.left)}; R ${dec(s.right)}.`;
  const names = {};
  for (const r of s.regions) {
    names[r.id] = r.name;
    if (!r.scale) continue;
    const pal = r.kind === 'busy' || r.kind === 'limit' ? cool : hot;   // state, not event activation
    let swatch = r.value / r.scale;
    if (r.kind === 'paired') {
      paint(`b${r.id}L`, r.left / r.scale);
      paint(`b${r.id}R`, r.right / r.scale);
      swatch = Math.max(r.left, r.right) / r.scale;
    } else paint(`b${r.id}`, r.value / r.scale, pal);
    if (r.kind === 'paired' || r.kind === 'midline') {
      $(`l${r.id}`).textContent = dec(r.left);
      $(`r${r.id}`).textContent = dec(r.right);
    }
    $(`v${r.id}`).textContent = dec(r.value);
    $(`sw${r.id}`).style.background = pal(swatch);
    $(`row${r.id}`).classList.toggle('top', r.id === s.top);
  }
  limit('l5', s.limits.five_hour, s.limits.five_hour_resets_at);
  limit('l7', s.limits.seven_day, s.limits.seven_day_resets_at);
  $('sessions').replaceChildren(...s.sessions.map(x => {
    const tr = document.createElement('tr');
    tr.append(text('td', x.name, 'cut'), text('td', short(x.model)), text('td', x.status), text('td', String(x.subagents), 'num'));
    return tr;
  }));
  const list = $('events');
  if (s.boot !== boot) { list.replaceChildren(); boot = s.boot; lastSeq = 0; }
  for (const e of s.events.slice().reverse()) {
    if (e.seq <= lastSeq) continue;
    const li = document.createElement('li');
    li.append(text('span', clock(e.t)), text('span', e.source), text('span', short(e.model)),
              text('span', e.tool || e.kind), text('span', names[e.region] || String(e.region)));
    list.prepend(li);
    lastSeq = e.seq;
  }
  while (list.children.length > 15) list.lastElementChild.remove();
}
let seen = Date.now();
fetch('/state').then(r => r.json()).then(render).catch(() => {});
new EventSource('/events').onmessage = m => { seen = Date.now(); render(JSON.parse(m.data)); };
setInterval(() => {   // the stream reconnects every few seconds by design, so only a long gap is an outage
  if (Date.now() - seen > 5000) $('headline').textContent = 'Brak danych z serwera agent-fmri od ponad 5 s.';
}, 1000);
</script>
</body>
</html>
"""


def build_page():
    return (PAGE.replace("__SVG__", render_svg()).replace("__ROWS__", render_rows())
            .replace("__FULL__", repr(FULL_SCALE)).encode("utf-8"))


class Handler(BaseHTTPRequestHandler):
    collector = None
    page = b""
    hosts = None              # allowed Host header names; None turns the check off

    def log_message(self, *args):
        pass                  # no request log

    def reply(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        host = self.headers.get("Host", "").rsplit(":", 1)[0].strip("[]")
        if self.hosts is not None and host not in self.hosts:     # DNS rebinding guard
            return self.reply(403, "text/plain; charset=utf-8", b"forbidden host\n")
        path = self.path.split("?", 1)[0]
        if path == "/":
            self.reply(200, "text/html; charset=utf-8", self.page)
        elif path == "/state":
            body = json.dumps(self.collector.snapshot(), ensure_ascii=False).encode("utf-8")
            self.reply(200, "application/json; charset=utf-8", body)
        elif path == "/events":
            self.stream()
        else:
            self.reply(404, "text/plain; charset=utf-8", b"not found\n")

    def stream(self):
        # Each stream ends after STREAM_FRAMES frames and EventSource reconnects after `retry` ms. A stream
        # that never ends pins a server thread per tab and freezes headless Chromium's virtual time.
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(b"retry: 1000\n\n")
            for i in range(STREAM_FRAMES):
                if i:
                    time.sleep(1.0)
                frame = json.dumps(self.collector.snapshot(), ensure_ascii=False)
                self.wfile.write(b"data: " + frame.encode("utf-8") + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def selftest():
    region_of = {rule[0]: rule[5] for rule in RULES}
    cases = (  # (block kind, tool, input, expected rule)
        ("prompt", "", None, 0),
        ("thinking", "", None, 1),
        ("text", "", None, 2),
        ("tool_use", "AskUserQuestion", {}, 3),
        ("tool_use", "mcp__plugin_claude-mem_mcp-search__work_state_write", {}, 3),
        ("tool_use", "SendMessage", {}, 4),
        ("tool_use", "ScheduleWakeup", {}, 5),
        ("tool_use", "mcp__plugin_claude-mem_mcp-search__search", {}, 6),
        ("tool_use", "Grep", {}, 7),
        ("tool_use", "mcp__chrome-devtools__click", {}, 7),
        ("tool_use", "Edit", {"file_path": "/x/.claude/projects/p/memory/a.md"}, 8),
        ("tool_use", "Write", {"file_path": "/x/AGENTS.md"}, 8),
        ("tool_use", "Write", {"file_path": "/x/silverbullet/space/dziennik/2026-11-15.md"}, 9),
        ("tool_use", "Edit", {"file_path": "/x/silverbullet/space/projects/a.md"}, 10),
        ("tool_use", "Edit", {"file_path": "/x/a.py"}, 11),
        ("tool_use", "NotebookEdit", {"notebook_path": "/x/a.ipynb"}, 11),
        ("tool_use", "Bash", {"command": "git push origin main"}, 12),
        ("tool_use", "Bash", {"command": "python3 a.py --selftest"}, 13),
        ("tool_use", "Bash", {"command": "ntfy-push alarm"}, 14),
        ("tool_use", "Bash", {"command": "ls -la"}, 15),
        ("tool_use", "TaskStop", {}, 15),
    )
    for kind, tool, args, rule in cases:
        got = classify(kind, tool, args)
        assert got == (rule, region_of[rule]), (kind, tool, got)
    assert {c[3] for c in cases} == set(region_of), "every rule needs a case"
    assert classify("tool_result") == (None, None)

    a = Activation()
    a.add(1000.0)
    v0 = a.at(1000.0)
    assert abs(a.at(1015.0) - v0 / 2) <= 0.01 * v0 / 2, a.at(1015.0)
    b = Activation()
    b.add(1010.0)
    b.add(1000.0)                 # out of order
    a.add(1010.0)
    assert abs(a.at(1020.0) - b.at(1020.0)) < 1e-12

    assert hemisphere("claude-opus-5-5") == (1.0, 0.0) and hemisphere("claude-fable-5-2") == (0.0, 1.0)
    assert hemisphere("claude-sonnet-4-6") == (0.5, 0.5)

    now = 2_000_000_000.0
    c = Collector(root="/nonexistent/agent-fmri")
    c.poll(now)                   # missing files must not stop the collector
    line = json.dumps({"type": "assistant", "timestamp": iso(now - 1), "message": {
        "model": "claude-opus-5-5", "content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "git push secret-token"}},
            {"type": "tool_result", "content": "secret-token"}]}}).encode()
    events = entry_events(parse_line(line), "s1", now)
    assert [(e["tool"], e["region"]) for e in events] == [("Bash", 14)], events
    with c.lock:
        c.add(events)
    dump = json.dumps(c.snapshot(now), ensure_ascii=False)
    assert "secret-token" not in dump and "git push" not in dump
    assert c.snapshot(now)["regions"][13]["left"] > 0.9       # region 14, left hemisphere (Opus)
    old = json.dumps({"type": "assistant", "timestamp": iso(now - WINDOW - 1),
                      "message": {"model": "m", "content": [{"type": "text"}]}}).encode()
    assert entry_events(parse_line(old), "s1", now) == []

    data = b'{"type": "user"}\n{"type": broken\n[1, 2]\n\xff\xfe\n{"type": "assistant"}\n{"part'
    objs, used = parse_chunk(data)
    assert [o["type"] for o in objs] == ["user", "assistant"] and used == len(data) - len(b'{"part'), (objs, used)
    assert parse_line(b"[" * 100000) is None
    assert read_new("/nonexistent/agent-fmri/a.jsonl", {}) == []

    for cmd, rule in (("pip install latest", 15), ("echo high quality", 15), ("cd /x && git push origin main", 12),
                      ("python3 -m src.pklint a.md", 13), ("/x/.local/bin/ntfy-push alarm", 14), ("echo 'open", 15)):
        got = classify("tool_use", "Bash", {"command": cmd})
        assert got[0] == rule, (cmd, got)          # rules 12-14 match whole words of the command, not substrings

    import tempfile
    with tempfile.TemporaryDirectory() as root:
        sid = "00000000-0000-0000-0000-000000000000"
        sub = os.path.join(root, "projects", "p", sid, "subagents")
        os.makedirs(sub)
        os.makedirs(os.path.join(root, "sessions"))
        open(os.path.join(root, "projects", "p", sid + ".jsonl"), "w").close()
        with open(os.path.join(root, "sessions", "1.json"), "w") as fh:
            json.dump({"pid": 1, "sessionId": sid, "name": "s", "status": "busy"}, fh)
        for name, meta in (("a", {"description": "done", "finished": True}), ("b", {"description": "running"})):
            open(os.path.join(sub, f"agent-{name}.jsonl"), "w").close()
            with open(os.path.join(sub, f"agent-{name}.meta.json"), "w") as fh:
                json.dump(meta, fh)
        c2 = Collector(root=root)
        c2.poll(now)
        got = [s["subagents"] for s in c2.snapshot(now)["sessions"]]
        assert got == [1], got                      # a subagent with "finished" in its meta is not counted

    svg, page = render_svg(), build_page().decode("utf-8")
    assert 'id="cool"' in svg and "r.kind === 'busy' || r.kind === 'limit'" in page   # state regions: own colours


def main():
    ap = argparse.ArgumentParser(description="Live fMRI-style view of Claude Code sessions and subagents.")
    ap.add_argument("--port", type=int, default=8777)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--selftest", action="store_true", help="run the built-in checks and exit")
    args = ap.parse_args()
    if args.selftest:
        selftest()
        print("selftest: ok")
        return
    collector = Collector()
    collector.poll()
    threading.Thread(target=collect_forever, args=(collector,), daemon=True).start()
    Handler.collector, Handler.page = collector, build_page()
    if args.host in ("0.0.0.0", "::"):
        Handler.hosts = None
    else:
        Handler.hosts = {"127.0.0.1", "localhost", "::1", args.host}
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"agent-fmri: warning: {args.host} is not loopback; session names and tool names are visible "
              "to every client that reaches it", file=sys.stderr)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"agent-fmri: http://{args.host}:{args.port}/", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
