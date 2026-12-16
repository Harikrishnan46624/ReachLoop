"""Draws the two one-page diagrams in this folder as SVG, and renders each to PNG.

    python build_diagrams.py            # write both SVGs, then render PNGs with Chrome or Edge
    python build_diagrams.py --svg-only # write the SVGs only

Standard library only. The docs embed the PNGs, because SVG text uses the viewer's fonts. To change
a diagram, edit the content below and run the script again, so the SVG and the PNG stay in step.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
AS_OF = "16 December 2026"

FONT = "Segoe UI, Calibri, Arial, sans-serif"
MONO = "Consolas, Menlo, monospace"

INK = "#1B2B30"  # body text
NAVY = "#0E3B43"  # ReachLoop processes, headings
TEAL = "#1F7A6D"  # data stores, step badges
MIST = "#EEF4F3"  # panels
SAGE = "#DDEBE8"  # actors, chips
GREY = "#5F6B6E"  # arrows, captions
EDGE = "#3F6E73"  # external service borders
ORANGE = "#F2A33A"  # the contact, loops back to the dialler
GOLD = "#F5B04C"  # labels inside navy boxes
PALE = "#A9C9C4"  # captions inside navy boxes
WHITE = "#FFFFFF"


# --- Text measuring ------------------------------------------------------------------------------

_NARROW = set("il.,:;'|!()[]{}fjrt ")
_WIDE = set("mwMW@%")


def text_width(s: str, size: float, bold: bool = False, mono: bool = False) -> float:
    if mono:
        return len(s) * size * 0.55
    total = 0.0
    for ch in s:
        if ch in _NARROW:
            total += 0.30
        elif ch in _WIDE:
            total += 0.82
        elif ch.isupper() or ch.isdigit():
            total += 0.62 if ch.isupper() else 0.55
        else:
            total += 0.52
    return total * size * (1.06 if bold else 1.0)


def wrap(s: str, size: float, width: float, bold: bool = False, mono: bool = False) -> list[str]:
    lines: list[str] = []
    for para in s.split("\n"):
        line = ""
        for word in para.split(" "):
            trial = word if not line else f"{line} {word}"
            if text_width(trial, size, bold, mono) <= width or not line:
                line = trial
            else:
                lines.append(line)
                line = word
        lines.append(line)
    return lines


# --- SVG writer ----------------------------------------------------------------------------------


class Svg:
    def __init__(self, width: int, height: int, label: str) -> None:
        self.width, self.height, self.label = width, height, label
        self.parts: list[str] = []
        self.markers: set[str] = set()

    def rect(self, x, y, w, h, fill=WHITE, stroke=None, dash=False, rx=12, sw=1.5) -> None:
        attrs = f'x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" fill="{fill}"'
        if stroke:
            attrs += f' stroke="{stroke}" stroke-width="{sw}"'
            if dash:
                attrs += ' stroke-dasharray="7 5"'
        self.parts.append(f"<rect {attrs}/>")

    def text(self, x, y, s, size=15, fill=INK, bold=False, italic=False, mono=False, anchor=None, rotate=None):
        attrs = f'x="{x:.1f}" y="{y:.1f}" font-family="{MONO if mono else FONT}" font-size="{size}" fill="{fill}"'
        if bold:
            attrs += ' font-weight="700"'
        if italic:
            attrs += ' font-style="italic"'
        if anchor:
            attrs += f' text-anchor="{anchor}"'
        if rotate is not None:
            attrs += f' transform="rotate({rotate} {x:.1f} {y:.1f})"'
        self.parts.append(f"<text {attrs}>{escape(s)}</text>")

    def para(self, x, y, s, width, size=15, fill=INK, bold=False, italic=False, mono=False, lh=1.3) -> float:
        """Wrapped text whose first baseline is y; returns the baseline after the last line."""
        for line in wrap(s, size, width, bold, mono):
            self.text(x, y, line, size, fill, bold, italic, mono)
            y += size * lh
        return y

    def _marker(self, color: str, start: bool) -> str:
        mid = f"ah{color.strip('#')}{'s' if start else ''}"
        if mid not in self.markers:
            self.markers.add(mid)
            path = "M10,0 L0,5 L10,10 z" if start else "M0,0 L10,5 L0,10 z"
            ref = 1 if start else 9
            self.parts.insert(
                0,
                f'<marker id="{mid}" viewBox="0 0 10 10" refX="{ref}" refY="5" markerWidth="7" '
                f'markerHeight="7" orient="auto"><path d="{path}" fill="{color}"/></marker>',
            )
        return mid

    def line(self, points, color=GREY, width=2.2, dash=False, end=True, start=False) -> None:
        d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in points)
        attrs = f'd="{d}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linejoin="round"'
        if dash:
            attrs += ' stroke-dasharray="8 6"'
        if end:
            attrs += f' marker-end="url(#{self._marker(color, False)})"'
        if start:
            attrs += f' marker-start="url(#{self._marker(color, True)})"'
        self.parts.append(f"<path {attrs}/>")

    def circle(self, cx, cy, r, fill, stroke=None) -> None:
        extra = f' stroke="{stroke}" stroke-width="2"' if stroke else ""
        self.parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" fill="{fill}"{extra}/>')

    def save(self, path: Path) -> None:
        markers = [p for p in self.parts if p.startswith("<marker")]
        body = [p for p in self.parts if not p.startswith("<marker")]
        out = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" height="{self.height}" '
            f'viewBox="0 0 {self.width} {self.height}" role="img" aria-label="{escape(self.label)}">',
            f"<title>{escape(self.label)}</title>",
            "<defs>" + "".join(markers) + "</defs>",
            f'<rect width="{self.width}" height="{self.height}" fill="{WHITE}"/>',
            *body,
            "</svg>",
        ]
        path.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")


# --- Shared pieces -------------------------------------------------------------------------------


def chips(svg: Svg, x: float, y: float, right: float, items: list[str], size=15, fill=WHITE, mono=False) -> float:
    """Rounded labels flowing left to right; returns the y below the last row."""
    cx, h, gap = x, size + 17, 10
    for item in items:
        w = text_width(item, size, mono=mono) + 26
        if cx + w > right and cx > x:
            cx, y = x, y + h + gap
        svg.rect(cx, y, w, h, fill=fill, rx=7)
        svg.text(cx + 13, y + h / 2 + size * 0.35, item, size, INK, mono=mono)
        cx += w + gap
    return y + h


def process_box(svg: Svg, x, y, w, h, title, caption, rows, label_w) -> None:
    svg.rect(x, y, w, h, fill=NAVY, rx=14)
    svg.text(x + 22, y + 38, title, 25, WHITE, bold=True)
    svg.text(x + 22, y + 64, caption, 14.5, PALE, italic=True)
    ty = y + 92
    for label, body in rows:
        svg.text(x + 22, ty, label, 15.5, GOLD, bold=True)
        ty = svg.para(x + 22 + label_w, ty, body, w - 44 - label_w, 15, WHITE, lh=1.27) + 8


def process_height(w, rows, label_w) -> float:
    ty = 92
    for _, body in rows:
        ty += len(wrap(body, 15, w - 44 - label_w)) * 15 * 1.27 + 8
    return ty + 4


# --- The architecture diagram --------------------------------------------------------------------


def architecture() -> Svg:
    W, H = 2400, 1880
    svg = Svg(W, H, "ReachLoop complete system architecture")

    svg.text(40, 62, "ReachLoop: complete system architecture", 34, NAVY, bold=True)
    svg.text(
        40,
        94.7,
        f"As built on the dev branch, {AS_OF}. One Python image runs three stateless processes; all state is in "
        "PostgreSQL, with an optional Redis cache; every vendor sits behind an adapter. Dashed borders are planned, not built.",
        17,
        GREY,
    )

    # Legend
    lx, ly = 1830, 130
    svg.rect(lx, ly, 540, 205, fill=MIST)
    svg.text(lx + 22, ly + 32, "Legend", 17, NAVY, bold=True)
    svg.rect(lx + 22, ly + 48, 46, 26, fill=NAVY, rx=6)
    svg.text(lx + 80, ly + 67, "ReachLoop process", 15)
    svg.rect(lx + 260, ly + 48, 46, 26, fill=TEAL, rx=6)
    svg.text(lx + 318, ly + 67, "Data store", 15)
    svg.rect(lx + 22, ly + 86, 46, 26, fill=WHITE, stroke=EDGE, rx=6)
    svg.text(lx + 80, ly + 105, "External service", 15)
    svg.rect(lx + 260, ly + 86, 46, 26, fill=WHITE, stroke=EDGE, dash=True, rx=6)
    svg.text(lx + 318, ly + 105, "Planned", 15)
    svg.line([(lx + 22, ly + 138), (lx + 68, ly + 138)])
    svg.text(lx + 80, ly + 144, "Call or data flow", 15)
    svg.line([(lx + 260, ly + 138), (lx + 306, ly + 138)], ORANGE, 2.6, start=True)
    svg.text(lx + 318, ly + 144, "Contact interaction", 15)
    svg.text(lx + 22, ly + 180, "← into the service   → from the service (in the right-hand boxes)", 14, GREY, italic=True)

    # Actors
    actors = [
        (40, 330, "Platform operator", "Operator CLI as the schema owner: first platform admin, workspaces, credit, WhatsApp templates, cost reports"),
        (390, 560, "Workspace staff", "Owner, admin, campaign manager, counsellor, reviewer, viewer. Web console (React 19, Vite) or the REST API with a workspace key (rl_)"),
        (970, 420, "Platform admin", "The console's Platform area with a platform key (rlp_): workspaces, credit, keys, suspend, pause switches, support access"),
    ]
    for x, w, title, body in actors:
        svg.rect(x, 130, w, 110, fill=SAGE)
        svg.text(x + 20, 160, title, 20, NAVY, bold=True)
        svg.para(x + 20, 186, body, w - 40, 14.5, INK)

    # Edge
    svg.rect(150, 272, 400, 70, fill=WHITE, stroke=GREY, dash=True)
    svg.text(170, 300, "CDN", 17, NAVY, bold=True)
    svg.text(170, 326, "static web console build", 14.5)
    svg.rect(580, 272, 1115, 70, fill=WHITE, stroke=GREY, dash=True)
    svg.text(600, 300, "Load balancer + WAF", 17, NAVY, bold=True)
    svg.text(
        600, 326, "TLS · staff, platform admin and data API traffic, vendor callbacks · rate limits on public routes", 14.5
    )
    svg.line([(552, 240), (552, 270)])
    svg.line([(790, 240), (790, 270)])
    svg.line([(1180, 240), (1180, 270)])

    # Platform region
    top, left, right = 375, 118, 1695
    region_bottom = H - 95
    svg.rect(left, top, right - left, region_bottom - top, fill=WHITE, stroke=TEAL, dash=True, rx=16, sw=2)
    svg.text(left + 20, top + 30, "ReachLoop platform", 19, TEAL, bold=True)
    svg.text(right - 20, top + 30, "Mumbai region · private subnets", 19, TEAL, bold=True, anchor="end")

    # Processes
    py = 450
    api_rows = [
        ("v1 REST", "campaigns, imports, knowledge, visit slots, people and their journeys, calls and transcripts, review queue, tasks, conversations, analytics, numbers, data sharing"),
        ("Data API", "/v1/data, read-only; scoped rld_ keys; lists, change feed; phones and transcripts audited"),
        ("Platform", "/v1/platform, rlp_ keys; cross-workspace reads; credit, keys, holds, support access"),
        ("Agent API", "/v1/agent/attempts/{id}/ context, tools/{name}, result; per-attempt token"),
        ("Webhooks", "WhatsApp, signature-checked; Sarvam results with the attempt token; inbound on-start with the inbound key"),
    ]
    dialler_rows = [
        ("Plan", "running campaigns, skipping held workspaces; credit and opt-out spike checks; slots under campaign and platform (300) caps"),
        ("Check", "09:00–21:00 IST, campaign window, retry band, 7-day enquiry clock, DND, opt-out, caller series; nobody already on a call"),
        ("Dial", "open attempt, sign token, build and audit context, Sarvam Instant Outbound"),
        ("Sweep", "attempts with no result 10 min after the hard stop; a late result still replaces the placeholder"),
    ]
    worker_rows = [
        ("analyse_call", "analyser, schema, evidence rules, one repair; outcome or review"),
        ("playbook_step", "delays and only_if conditions; template, or a free session message in the window; task, recall"),
        ("whatsapp_reply", "rule answers inside the 24-hour window"),
        ("assistant_turn", "grounded reply ≤ 400 characters, one action, memory"),
        ("webhooks", "signed, ids only, retried up to 24 h; old data events pruned"),
    ]
    boxes = [
        (138, 512, "API", "FastAPI on Uvicorn · stateless replicas", api_rows, 100),
        (670, 502, "Dialler", "python -m reachloop.dialler · 2-second tick", dialler_rows, 70),
        (1192, 483, "Journey worker", "python -m reachloop.worker · leases with SKIP LOCKED", worker_rows, 138),
    ]
    ph = max(process_height(w, rows, lw) for _, w, _, _, rows, lw in boxes) + 46
    for x, w, title, caption, rows, lw in boxes:
        process_box(svg, x, py, w, ph, title, caption, rows, lw)
    svg.text(1214, py + ph - 38, "Backoff on failure; dead letter after 8 attempts;", 14, WHITE)
    svg.text(1214, py + ph - 18, "held jobs re-checked every 5 min, no attempt used", 14, WHITE)

    # Staff and admins come in through the balancer; outbound traffic leaves through NAT.
    svg.line([(603, 342), (603, py)])
    svg.line([(636, 425), (1747, 425)], end=False)
    for x in (636, 1133, 1636):
        svg.line([(x, py), (x, 425)], end=False)
    svg.text(700, 417, "outbound HTTPS via NAT, fixed IPs", 14, GREY, italic=True)

    # The shared package
    ky = py + ph + 42
    for x in (395, 922, 1434):
        svg.line([(x, py + ph), (x, ky)])
    pk_left, pk_right = 158, 1655
    inner = 385
    y = ky + 34
    svg.text(pk_left, y, "reachloop package: the code every process imports", 17, NAVY, bold=True)
    sections = [
        ("services/", "use cases and transactions", ["imports", "campaigns", "dialler", "agent calls", "inbound calls", "test calls", "calls", "journeys", "follow-up plans", "reviews", "conversations", "assistant", "contact memory", "contact views", "inbound", "WhatsApp numbers and templates", "knowledge", "billing", "analytics", "usage and costs", "opt-outs", "workspaces", "data keys", "data events", "data API", "webhooks", "platform", "holds"]),
        ("domain/", "pure rules, no I/O", ["compliance windows and eligibility", "campaign spec and publish checks", "call evidence rules", "import rows", "follow-up planning: delays, only_if", "grounding", "reply rules", "assistant checks", "memory"]),
        ("adapters", "injected into services", ["channels: Sarvam voice, WhatsApp Cloud, recording stand-ins", "llm: registry, gateway, fallbacks", "knowledge: parse, chunk, embed, hybrid search", "cache: Redis, circuit breaker, fail-open", "security: data keys, hashes, agent and API keys", "storage", "analysis: call analyser", "agent: tool contract, voices"]),
    ]
    body_top = y + 18
    rows_y = body_top
    for name, caption, items in sections:
        svg.text(pk_left, rows_y + 22, name, 17, TEAL, bold=True, mono=True)
        svg.text(pk_left, rows_y + 42, caption, 13.5, GREY, italic=True)
        end = chips(svg, inner, rows_y + 6, pk_right, items, 14.5)
        rows_y = max(end, rows_y + 52) + 14
    pk_bottom = rows_y + 6
    # draw the package panel behind its content
    panel = f'<rect x="138.0" y="{ky:.1f}" width="1537.0" height="{pk_bottom - ky:.1f}" rx="12" fill="{MIST}"/>'
    first = next(i for i, p in enumerate(svg.parts) if "reachloop package: the code" in p)
    svg.parts.insert(first, panel)

    # Data stores
    dy = pk_bottom + 48
    svg.line([(636, pk_bottom), (636, dy)])
    svg.text(651, pk_bottom + 30, "SQL as reachloop_app", 14, GREY, italic=True)
    dh = 300
    svg.rect(138, dy, 760, dh, fill=TEAL, rx=14)
    svg.text(160, dy + 36, "PostgreSQL 16 + pgvector", 23, WHITE, bold=True)
    svg.text(462, dy + 35, "system of record · 43 tables · migrations 0001–0015", 15.5, "#D7ECE8")
    groups = ["Tenancy and access · 4", "Data sharing · 3", "Contacts and consent · 5", "Campaigns · 4", "Numbers · 5", "Calling · 4", "Knowledge and vectors · 3", "Visits and tasks · 3", "Messaging and memory · 4", "Jobs · 1", "Money and audit · 3", "Platform · 4"]
    end = chips(svg, 160, dy + 54, 878, groups, 14.5)
    svg.para(
        160,
        end + 34,
        "Row-level security on every table, app.workspace_id set per transaction, application role without BYPASSRLS · "
        "composite (workspace_id, id) foreign keys · versions, audit events, the platform log, tool logs and the credit "
        "ledger are append-only · triggers write a data event with each change to shared data · platform sessions read "
        "across workspaces through read-only policies",
        716,
        14.5,
        WHITE,
    )
    stores = [
        (918, 240, "Redis cache", "Knowledge-search results of approved sets, keyed by a hash of the question. No personal data. Optional and fail-open: 100 ms timeout, circuit breaker", False),
        (1178, 240, "Object storage", "Uploads, documents and exports, encrypted per workspace. Local folder today; Mumbai bucket planned", True),
        (1438, 237, "Keys", "Per-workspace AES-256-GCM data keys, wrapped by a master key (dev) or KMS (planned). Keyed phone hash. Agent token key. API keys stored hashed", False),
    ]
    for x, w, title, body, planned in stores:
        if planned:
            svg.rect(x, dy, w, dh, fill=TEAL, stroke=NAVY, dash=True, rx=14, sw=2)
        else:
            svg.rect(x, dy, w, dh, fill=TEAL, rx=14)
        svg.text(x + 20, dy + 36, title, 21, WHITE, bold=True)
        svg.para(x + 20, dy + 64, body, w - 40, 14.5, WHITE)
    svg.line([(80, 240), (80, dy + 130), (136, dy + 130)])
    svg.text(70, 1000, "operator CLI · schema-owner role", 14, GREY, italic=True, rotate=-90)

    # Cross-cutting
    cy = dy + dh + 22
    cross = [
        (138, 372, "Versioned assets", "prompts/ (voice_agent 1.3.0, inbound 1.2.0, assistant 1.2.0), campaign templates, WhatsApp library, models.yaml, rate_card.yaml", False),
        (526, 372, "Audit", "approvals, runs, exports, transcript and data-API reads, reviews, opt-outs, support access; platform log; append-only", False),
        (914, 372, "Cost to serve", "a usage line for every vendor cost, per journey and step; free session messages add none; operator-only reports", False),
        (1302, 373, "Observability", "OpenTelemetry spans on model calls; /readyz with cache state; platform health screen; collector, metrics, alerts and LLM traces planned", True),
    ]
    ch = 116
    for x, w, title, body, planned in cross:
        svg.rect(x, cy, w, ch, fill=MIST, stroke=GREY if planned else None, dash=planned)
        svg.text(x + 18, cy + 30, title, 17, NAVY, bold=True)
        svg.para(x + 18, cy + 55, body, w - 36, 14.5)
    assert cy + ch < region_bottom - 10, "the platform region is too short"

    # External services on the right, joined by one bus
    ex, ew, bus = 1805, 380, 1747
    externals = [
        ("Sarvam Voice Agents", "Hosted voice agent and telephony. App first message {{opening_line}}, prompt {{call_instructions}}; 8 tools from agent/sarvam_tools.py; Bulbul voices. Calls out from the platform's number and answers it for the inbound line", ["← place call (dialler)", "→ inbound on-start (API)", "→ tool calls to the agent API", "→ call result webhooks"], False, "both"),
        ("WhatsApp Cloud API (Meta)", "Platform number or a workspace's own. Templates, interactive replies, Flows; free session messages in the 24-hour window", ["← templates and session replies (worker)", "→ signed webhooks: statuses, replies"], False, "both"),
        ("Sarvam model API", "sarvam-105b for analysis, fact sheets and the assistant; OpenAI-compatible", ["← model gateway (worker, API)"], False, "in"),
        ("Embeddings server", "BGE-M3, 1024 dimensions, on Text Embeddings Inference; optional reranker", ["← knowledge search on a cache miss (API, worker)"], True, "in"),
        ("DND scrub", "Operator scrub and daily re-scrub; a local table stands in today", [], True, "in"),
        ("A school's own systems", "CRM, ERP or data warehouse of one workspace", ["→ data API reads, scoped rld_ key", "← signed webhooks, ids only (worker)"], False, "both"),
    ]
    ey = 390
    centres = []
    for title, body, flows, planned, kind in externals:
        lines = len(wrap(body, 14.5, ew - 36))
        h = 62 + lines * 19 + len(flows) * 21 + 16
        own = title.startswith("A school")
        svg.rect(ex, ey, ew, h, fill=SAGE if own else WHITE, stroke=None if own else EDGE, dash=planned)
        svg.text(ex + 18, ey + 32, title, 18, NAVY, bold=True)
        fy = svg.para(ex + 18, ey + 57, body, ew - 36, 14.5)
        for flow in flows:
            fy += 2
            svg.text(ex + 18, fy, flow, 14.5, TEAL, bold=True)
            fy += 19
        c = ey + min(h / 2, 60)
        svg.line([(bus, c), (ex - 2, c)], start=kind == "both")
        centres.append((ey, h))
        ey += h + 22
    svg.line([(bus, ey - 22 - centres[-1][1] + 60), (bus, 305), (1697, 305)])
    svg.text(1702, 263, "callbacks and", 13.5, GREY, italic=True)
    svg.text(1702, 290, "data API", 13.5, GREY, italic=True)

    # The contact talks to Sarvam and WhatsApp
    (vy, vh), (wy, wh) = centres[0], centres[1]
    svg.rect(2222, vy, 113, wy + wh - vy, fill=ORANGE, rx=14)
    mid = vy + (wy + wh - vy) / 2
    svg.text(2278, mid - 10, "Contact", 20, NAVY, bold=True, anchor="middle")
    svg.text(2278, mid + 16, "parent or", 15, NAVY, anchor="middle")
    svg.text(2278, mid + 36, "student", 15, NAVY, anchor="middle")
    for y0, label in ((vy + 80, "call"), (wy + 50, "chat")):
        svg.line([(2187, y0), (2220, y0)], ORANGE, 2.6, start=True)
        svg.text(2203, y0 + 26, label, 13, GREY, italic=True, anchor="middle")

    svg.text(
        40,
        H - 40,
        "Production refuses to start (REACHLOOP_ENV=prod) until the KMS and object storage adapters exist. A campaign calls "
        "from the workspace's own declared caller IDs or, if it attaches none, the platform's number; it never falls back "
        "silently. Details: DOCS/architecture/01-system-architecture.md.",
        15,
        GREY,
        italic=True,
    )
    return svg


# --- The contact journey -------------------------------------------------------------------------

STAGES = [
    ("Enquiry", "day 0"),
    ("Campaign ready", "before any call"),
    ("Dial", "within the enquiry window"),
    ("Conversation", "up to the hard stop, 8 min"),
    ("Call result", "seconds after hang-up"),
    ("Outcome", "seconds to minutes"),
    ("Follow-up", "after its delay, 09:00–21:00 IST"),
    ("Reply and visit", "24-hour service window"),
]
LANES = [
    ("Contact", "parent or student", 165, ORANGE),
    ("Institution staff", "admissions team, counsellors, reviewers", 175, SAGE),
    ("Voice agent", "Sarvam Voice Agents", 160, SAGE),
    ("ReachLoop platform", "API, dialler, journey worker", 245, SAGE),
    ("WhatsApp", "platform number or the workspace's own", 165, SAGE),
    ("School's own systems", "CRM, ERP or warehouse, through the data API", 150, SAGE),
]
COL_X0, COL_W, COL_GAP = 240, 262, 14
LANE_Y0, LANE_GAP = 205, 12


def col_x(stage: int) -> float:
    return COL_X0 + (stage - 1) * (COL_W + COL_GAP)


def lane_top(lane: int) -> float:
    y = LANE_Y0
    for i in range(lane):
        y += LANES[i][2] + LANE_GAP
    return y


class Step:
    def __init__(
        self, svg: Svg, badge: str, title: str, body: str, stage: int, lane: int, dy: float = 38, dashed=False, inset=0
    ):
        self.x = col_x(stage) + 10 + inset
        self.w = COL_W - 20 - inset
        self.y = lane_top(lane) + dy
        lines = wrap(body, 14, self.w - 26)
        self.h = 36 + len(lines) * 17.5 + 10
        svg.rect(self.x, self.y, self.w, self.h, fill=WHITE, stroke=EDGE, dash=dashed, rx=8)
        svg.text(self.x + 13, self.y + 25, title, 16, NAVY, bold=True)
        svg.para(self.x + 13, self.y + 46, body, self.w - 26, 14, INK, lh=1.25)
        r = 15 if len(badge) == 1 else 17
        svg.circle(self.x, self.y, r, TEAL, WHITE)
        svg.text(self.x, self.y + 5, badge, 13.5 if len(badge) < 3 else 12, WHITE, bold=True, anchor="middle")

    @property
    def cx(self):
        return self.x + self.w / 2

    @property
    def cy(self):
        return self.y + self.h / 2

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h


def journey() -> Svg:
    W = 2480
    lanes_bottom = lane_top(len(LANES) - 1) + LANES[-1][2]
    strips_top = lanes_bottom + 22
    H = int(strips_top + 2 * 130 + 16 + 90)
    svg = Svg(W, H, "ReachLoop contact journey from enquiry to campus visit")

    svg.text(38, 58, "ReachLoop: one contact's journey, from enquiry to campus visit", 34, NAVY, bold=True)
    svg.text(
        38,
        88,
        f"Who does what at each stage, with the rules the platform checks and the records it writes. As built on dev, {AS_OF}. "
        "Numbers follow the main path; orange dashed paths loop back to the dialler.",
        17,
        GREY,
    )

    # Stage headers
    for i, (title, sub) in enumerate(STAGES, start=1):
        x = col_x(i)
        svg.rect(x, 125, COL_W, 64, fill=NAVY, rx=8)
        svg.circle(x + 28, 157, 15, ORANGE)
        svg.text(x + 28, 163, str(i), 15, NAVY, bold=True, anchor="middle")
        svg.text(x + 54, 152, title, 18, WHITE, bold=True)
        svg.text(x + 54, 176, sub, 13.5, PALE, italic=True)

    # Lanes
    for i, (title, sub, h, fill) in enumerate(LANES):
        y = lane_top(i)
        svg.rect(38, y, 2414, h, fill=MIST if i % 2 == 0 else WHITE, rx=0)
        svg.rect(38, y, 175, h, fill=fill, rx=8)
        ty = svg.para(52, y + 34, title, 150, 18, NAVY, bold=True, lh=1.25)
        svg.para(52, ty + 2, sub, 150, 13.5, GREY, italic=True)
    for i in range(1, 8):
        x = col_x(i) + COL_W + COL_GAP / 2
        svg.line([(x, LANE_Y0), (x, lanes_bottom)], "#C9D6D3", 1, dash=True, end=False)

    C, S, A, P, WA, CRM = range(6)
    s1 = Step(svg, "1", "Enquires", "Form, call or walk-in; the enquiry date starts the 7-day calling window", 1, C)
    s1b = Step(svg, "1b", "Or calls the school's line", "Any time: the agent of the inbound campaign answers; the caller becomes a contact", 2, C, dashed=True)
    s2 = Step(svg, "2", "Uploads the list", "CSV, Excel or typed in, in as many batches as needed; confirms the column mapping", 1, S)
    s3 = Step(svg, "3", "Cleans and records", "E.164 numbers, duplicates, opt-outs, DND status, minor flag; a consent record per row", 1, P)
    s4 = Step(svg, "4", "Gets the campaign ready", "Approves the knowledge pack, opens visit slots, publishes, approves the run", 2, S)
    s5 = Step(svg, "5", "Checks before calling", "Declared number (the platform's under its waiver), approved knowledge and templates, voices, credit", 2, P)
    s6 = Step(svg, "6", "Dialler picks the contact", "Callbacks and newest enquiries first; never someone already on a call; eligibility checked; one-call token", 3, P)
    s7 = Step(svg, "7", "Places the call", "From the platform's number; the opening line in the contact's language", 3, A)
    s8 = Step(svg, "8", "Answers", "", 3, C, dy=55)
    s9 = Step(svg, "9", "Talks and uses tools", "Disclosure and recording notice first; short replies from approved facts only", 4, A)
    s10 = Step(svg, "10", "Asks and decides", "Fees, courses, hostel; books a visit or asks for a call later", 4, C)
    s11 = Step(svg, "11", "Agent API applies the rules", "Validates each tool call: knowledge (through the shared cache), slots, booking, callback, language, do-not-call; logs it", 4, P)
    s12 = Step(svg, "12", "Ends the call", "Posts the result: status, connected seconds, transcript", 5, A)
    s13 = Step(svg, "13", "Records the result", "Verifies the token; charges once; checks every figure the agent spoke; do-not-call, callback or analyse", 5, P)
    s14 = Step(svg, "14", "Labels the call", "Outcome checked against the schema and evidence rules, one repair; confidence threshold", 6, P)
    s15 = Step(svg, "15", "Reviews when unsure", "Low-confidence or failed analyses, and calls with an unsourced figure, wait for a person", 6, S)
    s16 = Step(svg, "16", "Hears about the call", "Signed webhooks with ids only: call.completed, call.analysed; fetches details with a scoped data key", 6, CRM)
    s17 = Step(svg, "17", "Plans follow-ups", "Steps with delays and only_if conditions become journey jobs; a step whose test fails is kept as skipped", 7, P)
    s18 = Step(svg, "18", "Sends the follow-up", "Free session message if the person wrote in the last 24 h, else the template: confirmation, brochure, call me back", 7, WA)
    s19 = Step(svg, "19", "Counsellor follows up", "Hot lead: a task with the call summary, due in 15 minutes", 7, S)
    s20 = Step(svg, "20", "Replies and visits", "Taps a button or types a question; comes to the campus visit", 8, C)
    s21 = Step(svg, "21", "Answers in the chat", "Rules answer taps; the assistant answers typed questions from approved facts", 8, WA, inset=56)
    s22 = Step(svg, "22", "Acts and remembers", "Books or moves the visit, books a callback, or opts out everywhere; one memory for chat and calls", 8, P)
    s23 = Step(svg, "23", "Keeps its records current", "visit.booked, contact.opted_out and contact.erased arrive the same way; it stops contacting or deletes", 8, CRM)

    def gap_below(lane):
        return lane_top(lane) + LANES[lane][2] + LANE_GAP / 2

    main = GREY
    # Enquiry and set-up
    svg.line([(s1.cx, s1.bottom), (s1.cx, s2.y)])
    svg.line([(s2.cx, s2.bottom), (s2.cx, s3.y)])
    svg.line([(s3.right, s3.cy), (s3.right + 9, s3.cy), (s3.right + 9, s4.cy), (s4.x, s4.cy)])
    svg.line([(s4.cx, s4.bottom), (s4.cx, s5.y)])
    svg.line([(s5.right, s5.cy), (s6.x, s5.cy)])
    # Dial
    svg.line([(s6.cx, s6.y), (s6.cx, s7.bottom)])
    svg.line([(s7.cx, s7.y), (s7.cx, s8.bottom)])
    svg.line([(s8.right, s8.cy), (s8.right + 9, s8.cy), (s8.right + 9, s9.cy), (s9.x, s9.cy)])
    # Inbound: the caller reaches the agent directly
    ix = s9.x + 34
    svg.line(
        [(s1b.cx + 60, s1b.bottom), (s1b.cx + 60, gap_below(C)), (ix, gap_below(C)), (ix, s9.y - 1)],
        TEAL,
        2,
        dash=True,
    )
    svg.text(col_x(3) + 142, gap_below(C) + 17, "inbound call", 13, GREY, italic=True)
    # Conversation
    svg.line([(s10.cx, s10.bottom), (s9.cx, s9.y)], TEAL, 2, dash=True, start=True)
    svg.text(s10.cx + 8, (s10.bottom + s9.y) / 2, "talk", 13, GREY, italic=True)
    svg.line([(s9.cx, s9.bottom), (s11.cx, s11.y)], TEAL, 2, dash=True, start=True)
    svg.text(s9.cx + 8, (s9.bottom + s11.y) / 2 + 4, "tool calls", 13, GREY, italic=True)
    svg.line([(s9.right, s9.cy), (s12.x, s9.cy)])
    # Result and outcome
    svg.line([(s12.cx, s12.bottom), (s12.cx, s13.y)])
    svg.line([(s13.right, s13.cy), (s14.x, s13.cy)])
    svg.line([(s14.cx + 60, s14.y), (s14.cx + 60, s15.bottom)], TEAL, 2, dash=True)
    svg.text(s14.cx + 52, s14.y - 50, "low confidence", 13, GREY, italic=True, anchor="end")
    svg.line([(s14.right, s14.cy), (s17.x, s14.cy)])
    svg.line([(s15.right, s15.cy), (s15.right + 8, s15.cy), (s15.right + 8, s17.y + 12), (s17.x, s17.y + 12)], TEAL, 2, dash=True)
    svg.text(s15.right + 16, s15.bottom + 34, "reviewed", 13, GREY, italic=True)
    # Data events to the school's systems
    svg.line([(s14.cx - 60, s14.bottom), (s14.cx - 60, s16.y)], TEAL, 2, dash=True)
    svg.line([(s13.cx, s13.bottom), (s13.cx, s16.cy), (s16.x, s16.cy)], TEAL, 2, dash=True)
    svg.text(s16.x - 110, s16.cy - 8, "data events", 13, GREY, italic=True)
    # Follow-up
    svg.line([(s17.cx, s17.y), (s17.cx, s19.bottom)])
    svg.line([(s17.cx, s17.bottom), (s17.cx, s18.y)])
    svg.line([(s18.right, s18.y + 20), (s18.right + 8, s18.y + 20), (s18.right + 8, s20.cy), (s20.x, s20.cy)])
    svg.line([(s20.right, s20.cy), (s20.right + 10, s20.cy), (s20.right + 10, s21.cy), (s21.right, s21.cy)])
    svg.line([(s21.cx, s21.y), (s21.cx, s22.bottom)])
    svg.line([(s22.cx, s22.bottom), (s22.cx, s22.bottom + 6)], end=False)
    svg.line([(s22.x + 28, s22.bottom), (s22.x + 28, s23.y)], TEAL, 2, dash=True)

    # Loops back to the dialler
    loop1 = lane_top(P) + LANES[P][2] - 42
    svg.line([(s13.cx, s13.bottom), (s13.cx, loop1), (s6.cx + 28, loop1), (s6.cx + 28, s6.bottom + 2)], ORANGE, 2.6, dash=True)
    svg.text(s6.cx + 40, loop1 - 8, "no answer or busy: next time band · platform failure: retry in 2 min", 13.5, INK, italic=True)
    loop2 = lane_top(P) + LANES[P][2] - 14
    svg.line([(s22.cx + 50, s22.bottom), (s22.cx + 50, loop2), (s6.cx - 28, loop2), (s6.cx - 28, s6.bottom + 2)], ORANGE, 2.6, dash=True)
    svg.text(s6.cx - 20, loop2 + 18, "\"call me back\" on WhatsApp or a callback booked in the call: next calling time", 13.5, INK, italic=True)

    # Rules and records strips
    rules = [
        "E.164 · duplicates · opt-out · DND · minors · consent proof",
        "Publish checks · declared number (platform waiver) · a person approves the run, audited",
        "09:00–21:00 IST · campaign window · retry bands · 7-day clock · DND · opt-out · one call per person at a time · platform holds",
        "Disclosure first · approved facts only · strict tool schemas · parent only, for minors · short replies",
        "One-call token · charged once per attempt · spoken figures checked · vendor failures use no attempt",
        "JSON Schema · evidence rules · confidence threshold · review queue · webhooks signed, ids only",
        "only_if conditions · delays · opt-in · approved template, or free in the window · 09:00–21:00 · ≤ 3 a day",
        "Signed webhooks · STOP blocks every channel · 24-hour window · assistant ≥ 40% sure, ≤ 400 characters",
    ]
    records = [
        "contacts, consent_records, contact_imports",
        "knowledge_sets, visit_slots, campaign_versions, campaign_runs, audit_events",
        "call_attempts, audited call context",
        "tool_invocations, visit_bookings, tasks",
        "call_transcripts, credit_ledger, usage_records, data_events",
        "outcomes, review tasks, usage_records, webhook_deliveries",
        "journey_jobs, messages, tasks",
        "inbound_events, conversation_turns, contact_memories, visit_bookings",
    ]
    for row, (label, items, mono) in enumerate((("Rules checked", rules, False), ("Records written", records, True))):
        y = strips_top + row * 140
        svg.rect(38, y, 175, 126, fill=NAVY, rx=8)
        svg.text(52, y + 70, label, 18, WHITE, bold=True)
        for i, item in enumerate(items, start=1):
            x = col_x(i)
            svg.rect(x, y, COL_W, 126, fill=SAGE if row == 0 else MIST, rx=8)
            svg.para(x + 12, y + 24, item, COL_W - 24, 13 if mono else 13.5, INK, mono=mono, lh=1.3)

    # Legend
    ly = H - 52
    svg.line([(38, ly), (92, ly)])
    svg.text(102, ly + 5, "Main path", 15)
    svg.line([(220, ly), (274, ly)], TEAL, 2, dash=True)
    svg.text(284, ly + 5, "Exchange, exception or event", 15)
    svg.line([(520, ly), (574, ly)], ORANGE, 2.6, dash=True)
    svg.text(584, ly + 5, "Loop back to the dialler", 15)
    svg.circle(800, ly, 13, TEAL)
    svg.text(800, ly + 5, "n", 13, WHITE, bold=True, anchor="middle")
    svg.text(822, ly + 5, "Step on the main path (dashed box: another way in)", 15)
    svg.text(
        1240,
        ly + 5,
        "Ends at any point: STOP or do-not-call blocks the number on every channel; after the last unanswered attempt the playbook sends \"call me back\".",
        14,
        GREY,
        italic=True,
    )
    svg.text(
        38,
        H - 18,
        "Details: DOCS/architecture/02-workflows.md. Admissions template 1.5.0; other templates change the script, schema and playbook, not this journey.",
        14,
        GREY,
        italic=True,
    )
    return svg


# --- Rendering -----------------------------------------------------------------------------------


def find_browser() -> str | None:
    candidates = [
        os.environ.get("CHROME_PATH", ""),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    return next((c for c in candidates if c and Path(c).exists()), None)


def render_png(browser: str, svg_path: Path, width: int, height: int, scale: float = 4 / 3) -> None:
    png = svg_path.with_suffix(".png")
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "page.html"
        page.write_text(
            "<!doctype html><html><body style='margin:0'>"
            f"<img src='{svg_path.as_uri()}' width='{width}' height='{height}'></body></html>",
            encoding="utf-8",
        )
        subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--allow-file-access-from-files",
                f"--user-data-dir={tmp}",
                f"--force-device-scale-factor={scale}",
                f"--window-size={width},{height}",
                f"--screenshot={png}",
                page.as_uri(),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
    print(f"wrote {png.name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--svg-only", action="store_true", help="write the SVGs and skip the PNGs")
    args = parser.parse_args()
    drawings = {"reachloop-architecture.svg": architecture(), "reachloop-contact-journey.svg": journey()}
    for name, svg in drawings.items():
        svg.save(HERE / name)
        print(f"wrote {name}")
    if args.svg_only:
        return 0
    browser = find_browser()
    if browser is None:
        print("No Chrome or Edge found: set CHROME_PATH to render the PNGs.", file=sys.stderr)
        return 1
    for name, svg in drawings.items():
        render_png(browser, HERE / name, svg.width, svg.height)
    return 0


if __name__ == "__main__":
    sys.exit(main())
