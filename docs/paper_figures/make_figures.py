"""Generate the vector paper figures (Fig. 1, 2 and 4) as plain SVG. No network, no model calls, no database access.

Every component, step and branch below was checked against the source (see FIGURE_CAPTIONS.md, "Sources").
Figure 4 values are the recorded scores of data/reports/retrieval_eval/annotation_labelled_ai_fresh.csv, computed by
backend/scripts/evaluate_evidence_retrieval.py (evaluate_labels); counts are given so every percentage is checkable.

Run:  ..\\..\\.venv\\Scripts\\python.exe make_figures.py      (from docs/paper_figures)
"""
from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

import pymupdf as fitz  # used only for Helvetica text metrics (overflow checks)

OUT = Path(__file__).resolve().parent
FONT = "Arial, Helvetica, sans-serif"
INK, MUTED, LINE, TINT_GRAY = "#1A1A1A", "#4D4D4D", "#333333", "#F0F0F0"
ACCENT, ACCENT_TINT = "#E0782F", "#FCEBDD"   # the single accent: requests to the Google Gemini API
BASELINE = "#595959"                          # neutral reference arm in Fig. 4
TITLE, BODY, SMALL = 13.5, 12.0, 11.0
problems: list[str] = []


def width(text: str, size: float, bold: bool = False) -> float:
    return fitz.get_text_length(text, fontname="hebo" if bold else "helv", fontsize=size)


class Svg:
    def __init__(self, w: int, h: int, label: str):
        self.w, self.h, self.label, self.parts = w, h, label, []

    def add(self, s: str):
        self.parts.append(s)

    def text(self, x, y, s, size=BODY, bold=False, anchor="start", color=INK, italic=False, limit=None, where=""):
        if limit is not None and width(s, size, bold) > limit:
            problems.append(f"{self.label}: text overflows {where or 'box'} ({width(s, size, bold):.0f} > {limit:.0f}): {s!r}")
        style = (' font-weight="bold"' if bold else "") + (' font-style="italic"' if italic else "")
        self.add(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}"{style} text-anchor="{anchor}" fill="{color}">{escape(s)}</text>')

    def save(self, name: str):
        body = "\n".join(self.parts)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" width="{self.w}" height="{self.h}" '
               f'font-family="{FONT}" role="img" aria-label="{escape(self.label)}">\n'
               f'<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
               f'<path d="M0,0 L10,5 L0,10 z" fill="{LINE}"/></marker>'
               f'<marker id="arrow-muted" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
               f'<path d="M0,0 L10,5 L0,10 z" fill="#8A8A8A"/></marker></defs>\n'
               f'<rect width="{self.w}" height="{self.h}" fill="#FFFFFF"/>\n{body}\n</svg>\n')
        (OUT / name).write_text(svg, encoding="utf-8")


STYLES = {
    "local": dict(fill="#FFFFFF", stroke=LINE, sw=1.2, dash=""),
    "gemini": dict(fill=ACCENT_TINT, stroke=ACCENT, sw=2.2, dash=""),
    "external": dict(fill=TINT_GRAY, stroke="#7A7A7A", sw=1.1, dash=""),
    "store": dict(fill=TINT_GRAY, stroke=LINE, sw=1.2, dash=""),
    "outcome": dict(fill=TINT_GRAY, stroke="#7A7A7A", sw=1.1, dash=""),
    "future": dict(fill="#FFFFFF", stroke="#7A7A7A", sw=1.2, dash=' stroke-dasharray="5 3"'),
}


def box(svg: Svg, x, y, w, h, title, lines=(), kind="local", align="center", title_size=TITLE, body_size=BODY):
    st = STYLES[kind]
    svg.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="{st["fill"]}" stroke="{st["stroke"]}" '
            f'stroke-width="{st["sw"]}"{st["dash"]}/>')
    n = (1 if title else 0) + len(lines)
    line_h = body_size + 3.5
    block = (title_size + 3 if title else 0) + len(lines) * line_h
    ty = y + (h - block) / 2 + title_size - 2
    cx, anchor = (x + w / 2, "middle") if align == "center" else (x + 9, "start")
    limit = w - 14
    if title:
        svg.text(cx, ty, title, title_size, True, anchor, limit=limit, where=f"box '{title}'")
        ty += title_size + 3
    for line in lines:
        svg.text(cx, ty + 1, line, body_size, False, anchor, color=MUTED, limit=limit, where=f"box '{title or lines[0]}'")
        ty += line_h
    return (x, y, w, h)


def arrow(svg: Svg, points, muted=False, dashed=False, both=False):
    d = "M" + " L".join(f"{px:.1f},{py:.1f}" for px, py in points)
    m = "arrow-muted" if muted else "arrow"
    color = "#8A8A8A" if muted else LINE
    extra = (' stroke-dasharray="5 3"' if dashed else "") + (f' marker-start="url(#{m})"' if both else "")
    svg.add(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.3"{extra} marker-end="url(#{m})"/>')


def diamond(svg: Svg, cx, cy, w, h, lines):
    svg.add(f'<polygon points="{cx},{cy - h / 2} {cx + w / 2},{cy} {cx},{cy + h / 2} {cx - w / 2},{cy}" fill="#FFFFFF" '
            f'stroke="{LINE}" stroke-width="1.2"/>')
    y = cy - (len(lines) - 1) * (BODY + 2) / 2 + BODY / 2 - 2
    for i, line in enumerate(lines):
        base = y + i * (BODY + 2)
        # exact usable width of the rhombus at the line's furthest extent (cap height above, descender below), less padding
        reach = max(abs(base - BODY * 0.75 - cy), abs(base + BODY * 0.25 - cy))
        usable = w * (1 - 2 * reach / h) - 8
        svg.text(cx, base, line, BODY, False, "middle", limit=usable, where="decision")


def label(svg: Svg, x, y, s, anchor="start", size=SMALL, color=MUTED, italic=True):
    svg.text(x, y, s, size, False, anchor, color=color, italic=italic)


# ----------------------------------------------------------------------------------------------- Figure 1
def figure1():
    s = Svg(900, 700, "Fig. 1. Blindspot system architecture")
    cols = [160, 344, 528, 712]; bw, bh = 163, 66
    rows = [118, 220, 322, 424]
    # external sources (top band)
    box(s, cols[0], 18, bw, 50, "OpenAlex API", ["scholarly metadata"], "external")
    box(s, cols[2], 18, bw, 50, "Open-access hosts", ["arXiv · PMC · PLOS PDFs"], "external")
    # backend container
    s.add(f'<rect x="145" y="84" width="745" height="518" rx="8" fill="none" stroke="#9A9A9A" stroke-width="1"/>')
    s.text(877, 592, "FastAPI backend (Python): sequential, consent-gated pipeline", 12.5, True, anchor="end", color=MUTED)
    # row 1 (left to right)
    box(s, cols[0], rows[0], bw, bh, "Paper discovery", ["OpenAlex search,", "≤5 expanded queries"])
    box(s, cols[1], rows[0], bw, bh, "Screening", ["ranking, suitability,", "topic coverage"])
    box(s, cols[2], rows[0], bw, bh, "PDF acquisition", ["approved open-access", "PDF endpoints only"])
    box(s, cols[3], rows[0], bw, bh, "PyMuPDF processing", ["page-linked chunks;", "full-text topic check"])
    # row 2 (right to left)
    box(s, cols[3], rows[1], bw, bh, "Evidence selection", ["ranked, facet-diverse", "sentence spans"])
    box(s, cols[2], rows[1], bw, bh, "Agent 1 (Gemini)", ["typed claim extraction,", "≤5 claims per paper"], "gemini")
    box(s, cols[1], rows[1], bw, bh, "Provenance check", ["exact quote, page and", "offsets; else dropped"])
    box(s, cols[0], rows[1], bw, bh, "Semantic assessment", ["Gemini, batched per", "paper (AI-labelled)"], "gemini")
    # row 3 (left to right)
    box(s, cols[0], rows[2], bw, bh, "Finding-quality gate", ["provenance, referent,", "layout artefacts"])
    box(s, cols[1], rows[2], bw, bh, "Gap eligibility", ["≥2 papers; limitation", "or future-work anchor"])
    box(s, cols[2], rows[2], bw, bh, "Comparability gate", ["shared task, dataset", "or metric terms"])
    box(s, cols[3], rows[2], bw, bh, "Agent 2 (Gemini)", ["≤1 provisional gap", "or ABSTAIN"], "gemini")
    # row 4
    box(s, cols[3], rows[3], bw, bh, "Reference check", ["2 distinct papers and", "an anchor, else none"])
    box(s, cols[0], rows[3], cols[2] + bw - cols[0], bh, "Report and workspace views",
        ["deterministic templates (no LLM synthesis); PDF rendered with PyMuPDF,",
         "exact Unicode quotations, page citations and recorded no-gap reasons"])
    # SQLite store
    box(s, cols[0], 520, cols[3] + bw - cols[0], 52, "SQLite (SQLAlchemy) research store",
        ["jobs · papers · documents · page-linked chunks · claims and evidence · assessments · gaps · model-run log"], "store")
    # left column: user, frontend, outputs, future work
    box(s, 10, rows[0], 120, bh, "User", ["researcher,", "web browser"])
    box(s, 10, rows[1], 120, 168, "Web frontend", ["React + Vite", "", "sends topic and", "cloud consent;", "shows stages,", "evidence, findings,", "gaps"])
    box(s, 10, rows[3], 120, bh, "Outputs", ["PDF report and", "web workspace"])
    box(s, 10, 520, 120, 52, "Novelty", ["validation:", "future work"], "future", body_size=SMALL)

    cy = lambda r: rows[r] + bh / 2
    # external arrows
    arrow(s, [(cols[0] + bw / 2, 68), (cols[0] + bw / 2, rows[0])], both=True)
    arrow(s, [(cols[2] + bw / 2, 68), (cols[2] + bw / 2, rows[0])])
    # row flows
    for a, b in ((0, 1), (1, 2), (2, 3)):
        arrow(s, [(cols[a] + bw, cy(0)), (cols[b], cy(0))])
        arrow(s, [(cols[a] + bw, cy(2)), (cols[b], cy(2))])
        arrow(s, [(cols[b], cy(1)), (cols[a] + bw, cy(1))])
    arrow(s, [(cols[3] + bw / 2, rows[0] + bh), (cols[3] + bw / 2, rows[1])])
    arrow(s, [(cols[0] + bw / 2, rows[1] + bh), (cols[0] + bw / 2, rows[2])])
    arrow(s, [(cols[3] + bw / 2, rows[2] + bh), (cols[3] + bw / 2, rows[3])])
    arrow(s, [(cols[3], cy(3)), (cols[2] + bw, cy(3))])
    # store (persistence for every stage)
    arrow(s, [(cols[1] + bw / 2 + 50, rows[3] + bh), (cols[1] + bw / 2 + 50, 520)], both=True)
    arrow(s, [(cols[3] + bw / 2, rows[3] + bh), (cols[3] + bw / 2, 520)], both=True)
    # user side
    arrow(s, [(70, rows[0] + bh), (70, rows[1])], both=True)
    arrow(s, [(130, rows[1] + 30), (150, rows[1] + 30), (150, cy(0)), (cols[0], cy(0))])
    arrow(s, [(cols[0], cy(3)), (130, cy(3))])
    arrow(s, [(70, rows[3]), (70, rows[1] + 168)])
    arrow(s, [(70, rows[3] + bh), (70, 520)], muted=True, dashed=True)
    # legend
    ly = 620
    s.add(f'<rect x="10" y="{ly}" width="880" height="70" rx="5" fill="none" stroke="#C8C8C8" stroke-width="1"/>')
    items = [("gemini", "Request to Google Gemini API (gemini-3.5-flash-lite); ≤8 requests and ≤4,096 output tokens per job"),
             ("local", "Deterministic local step (no model call)"),
             ("external", "External service / persistent store"),
             ("future", "Not implemented (future work)")]
    positions = [(22, ly + 14), (22, ly + 42), (330, ly + 42), (612, ly + 42)]
    for (kind, text), (x, y) in zip(items, positions):
        st = STYLES[kind]
        s.add(f'<rect x="{x}" y="{y}" width="26" height="16" rx="3" fill="{st["fill"]}" stroke="{st["stroke"]}" stroke-width="{st["sw"]}"{st["dash"]}/>')
        s.text(x + 34, y + 12.5, text, SMALL, color=INK)
    s.save("fig1_system_architecture.svg")


# ----------------------------------------------------------------------------------------------- Figure 2
def figure2():
    A, B = 280, 620            # spine centre lines
    sw = 220                   # step width
    ox_a, ox_b, ow = 10, 760, 130   # outcome columns (left of spine A, right of spine B)
    s = Svg(900, 900, "Fig. 2. Autonomous research workflow with abstention paths")

    def step(cx, y, h, title, lines=(), kind="local", n=None):
        box(s, cx - sw / 2, y, sw, h, f"{n}. {title}" if n else title, lines, kind)
        return y + h

    def outcome(x, cy, lines):
        h = 16 + len(lines) * (SMALL + 3.5)
        box(s, x, cy - h / 2, ow, h, "", lines, "outcome", body_size=SMALL)
        return cy - h / 2, cy + h / 2

    def decision(cx, top, w, lines, side, outcome_lines):
        h = 58 if len(lines) <= 2 else 80
        cy = top + h / 2
        diamond(s, cx, cy, w, h, lines)
        ox = ox_a if side == "left" else ox_b
        span = outcome(ox, cy, outcome_lines)
        x0, x1 = (cx - w / 2, ox_a + ow) if side == "left" else (cx + w / 2, ox_b)
        arrow(s, [(x0, cy), (x1, cy)])
        label(s, (x0 + x1) / 2, cy - 5, "no", "middle")
        bottom = top + h
        arrow(s, [(cx, bottom), (cx, bottom + 16)])
        label(s, cx + 6, bottom + 12, "yes")
        return bottom + 16, span

    def down(cx, y):
        arrow(s, [(cx, y), (cx, y + 16)])
        return y + 16

    # ---- spine A
    y = step(A, 14, 46, "Enter topic + consent", ["explicit cloud-inference consent"], n=1)
    y, _ = decision(A, down(A, y), 222, ["Consent given and", "budget available?"], "left",
                    ["Request refused", "(HTTP 403/409);", "nothing is run"])
    y = step(A, y, 46, "Discover and rank papers", ["OpenAlex, ≤5 queries; shortlist 3–5"], n=2)
    y, _ = decision(A, down(A, y), 200, ["Discovery", "succeeded?"], "left", ["Retriable error;", "saved work kept"])
    y = step(A, y, 72, "Prepare full text", ["approved open-access PDFs;", "PyMuPDF text, bounded recovery;", "full-text topic check"], n=3)
    y, _ = decision(A, down(A, y), 200, ["≥1 verified", "full-text paper?"], "left",
                    ["No verified full", "text: Research", "Limitations", "Report"])
    y = step(A, y, 46, "Source-linked evidence", ["page-linked chunks, ranked spans"], n=4)
    y5 = down(A, y)
    e5 = step(A, y5, 46, "Generate typed findings", ["Agent 1: ≤3 papers, ≤5 claims each"], "gemini", n=5)
    outcome(ox_a, y5 + 23, ["Per-paper ABSTAIN", "or failure recorded;", "no automatic retry"])
    arrow(s, [(A - sw / 2, y5 + 23), (ox_a + ow, y5 + 23)], muted=True, dashed=True)

    # ---- spine B
    e = step(B, 14, 62, "Validate and assess", ["exact quote, page, offsets (local);", "semantic support (Gemini, batched)"], "gemini", n=6)
    outcome(ox_b, 14 + 31, ["Invalid lines", "dropped and", "counted"])
    arrow(s, [(B + sw / 2, 14 + 31), (ox_b, 14 + 31)], muted=True, dashed=True)
    e = step(B, down(B, e), 46, "Finding-quality filter", ["excluded findings stay visible"], n=7)
    y, s4 = decision(B, down(B, e), 230, ["≥2 papers with typed", "supported findings", "and an anchor?"], "right",
                     ["No gap:", "insufficient evidence;", "no Agent 2 request"])
    y, s5 = decision(B, y, 200, ["8. Papers", "comparable?"], "right", ["No gap: not", "comparable", "(recorded locally)"])
    e = step(B, y, 46, "Propose provisional gap", ["Agent 2: at most one, or ABSTAIN"], "gemini", n=9)
    y, s6 = decision(B, down(B, e), 230, ["Two papers cited,", "anchored and", "re-validated?"], "right",
                     ["No gap: abstained,", "not anchored or", "failed; findings", "kept"])
    e = step(B, y, 46, "Save provisional gap", ["labelled not globally validated"])
    y10 = down(B, e)
    e10 = step(B, y10, 62, "Produce report", ["PDF + workspace: findings, quotes,", "gap or recorded no-gap reason"], n=10)
    # every no-gap outcome still leads to the report (findings exist at this point)
    cx = ox_b + ow / 2
    dash = 'fill="none" stroke="#8A8A8A" stroke-width="1.3" stroke-dasharray="5 3"'
    s.add(f'<path d="M{cx},{s4[1]} L{cx},{s5[0]}" {dash}/>')
    s.add(f'<path d="M{cx},{s5[1]} L{cx},{s6[0]}" {dash}/>')
    s.add(f'<path d="M{cx},{s6[1]} L{cx},{y10 + 31} L{B + sw / 2},{y10 + 31}" {dash} marker-end="url(#arrow-muted)"/>')
    s.text(cx + 6, s6[1] + 16, "report still", SMALL, color=MUTED, italic=True)
    s.text(cx + 6, s6[1] + 29, "produced", SMALL, color=MUTED, italic=True)

    # A -> B connector through the middle channel
    mid = (A + sw / 2 + B - sw / 2) / 2
    arrow(s, [(A + sw / 2, y5 + 23), (mid, y5 + 23), (mid, 14 + 31), (B - sw / 2, 14 + 31)])

    # legend, placed under the taller spine
    ly = max(e5, e10) + 22
    s.h = int(ly + 48)
    s.add(f'<rect x="10" y="{ly}" width="880" height="38" rx="5" fill="none" stroke="#C8C8C8" stroke-width="1"/>')
    x = 22
    for kind, text in (("gemini", "Gemini request"), ("local", "Local deterministic step"), ("outcome", "Recorded outcome")):
        st = STYLES[kind]
        s.add(f'<rect x="{x}" y="{ly + 11}" width="26" height="16" rx="3" fill="{st["fill"]}" stroke="{st["stroke"]}" stroke-width="{st["sw"]}"/>')
        s.text(x + 34, ly + 23.5, text, SMALL); x += 34 + width(text, SMALL) + 30
    s.add(f'<polygon points="{x + 13},{ly + 9} {x + 26},{ly + 19} {x + 13},{ly + 29} {x},{ly + 19}" fill="#FFFFFF" stroke="{LINE}" stroke-width="1.2"/>')
    s.text(x + 34, ly + 23.5, "Decision", SMALL); x += 34 + width("Decision", SMALL) + 30
    s.add(f'<path d="M{x},{ly + 19} L{x + 26},{ly + 19}" stroke="#8A8A8A" stroke-width="1.3" stroke-dasharray="5 3"/>')
    s.text(x + 34, ly + 23.5, "Recorded side outcome (run continues)", SMALL)
    s.save("fig2_research_workflow.svg")


# ----------------------------------------------------------------------------------------------- Figure 4
# Recorded values: annotation_labelled_ai_fresh.csv scored by evaluate_labels(). Baseline n = 44 sentences, retrieval n = 42.
FIG4 = [  # metric, (baseline count, n), (retrieval count, n)
    ("Substantive + topic-relevant", (4, 44), (16, 42)),
    ("Topic-relevant", (14, 44), (16, 42)),
    ("Results sentences", (3, 44), (13, 42)),
    ("Future-work sentences", (1, 44), (3, 42)),
    ("Limitation sentences", (0, 44), (0, 42)),
]
FIG4_PERCENT = {  # as printed in the evaluation record (rounded to 0.1 pp); asserted below
    "Substantive + topic-relevant": (9.1, 38.1), "Topic-relevant": (31.8, 38.1), "Results sentences": (6.8, 31.0),
    "Future-work sentences": (2.3, 7.1), "Limitation sentences": (0.0, 0.0)}


def figure4():
    s = Svg(560, 384, "Fig. 4. Evidence sentence selection, first-page baseline vs ranked retrieval")
    left, plot_w, top = 178, 270, 46
    scale = plot_w / 50.0                      # axis 0-50 %
    group_h, bar_h, gap = 52, 16, 2
    # legend (two series)
    for i, (name, color) in enumerate((("First-page baseline (n = 44)", BASELINE), ("Ranked retrieval (n = 42)", ACCENT))):
        x = left + i * 186 - 168 + 8
        s.add(f'<rect x="{x}" y="12" width="14" height="12" rx="2" fill="{color}"/>')
        s.text(x + 20, 22.5, name, BODY)
    # grid + axis
    for t in range(0, 51, 10):
        x = left + t * scale
        s.add(f'<line x1="{x:.1f}" y1="{top - 6}" x2="{x:.1f}" y2="{top + group_h * len(FIG4)}" stroke="{"#9A9A9A" if t == 0 else "#E3E3E3"}" stroke-width="1"/>')
        s.text(x, top + group_h * len(FIG4) + 16, f"{t}%", SMALL, anchor="middle", color=MUTED)
    s.text(left + plot_w / 2, top + group_h * len(FIG4) + 34, "Share of selected sentences (AI-labelled)", SMALL, anchor="middle", color=MUTED)
    for i, (metric, base, retr) in enumerate(FIG4):
        gy = top + i * group_h + 8
        s.text(left - 10, gy + bar_h + 5, metric, BODY, anchor="end", limit=left - 16, where="category label")
        for j, ((count, n), color) in enumerate(((base, BASELINE), (retr, ACCENT))):
            pct = round(100 * count / n, 1)
            assert pct == FIG4_PERCENT[metric][j], (metric, j, pct)
            y = gy + j * (bar_h + gap)
            w = pct * scale
            if w > 0:  # 4px rounded data end, square at the baseline
                r = min(4, w)
                s.add(f'<path d="M{left},{y} H{left + w - r:.2f} Q{left + w:.2f},{y} {left + w:.2f},{y + r} V{y + bar_h - r} '
                      f'Q{left + w:.2f},{y + bar_h} {left + w - r:.2f},{y + bar_h} H{left} Z" fill="{color}"/>')
            text = f"{pct:.1f}% ({count}/{n})" if count else f"0% (0/{n})"
            s.text(left + w + 5, y + bar_h - 3.5, text, SMALL, color=INK, limit=s.w - (left + w + 5) - 6, where="value label")
    s.text(10, 362, "AI-labelled offline evaluation; 86 sentences from 13 papers.", SMALL, color=INK, italic=True)
    s.text(10, 377, "Sentence-selection metrics only: not human-confirmed claim accuracy or validated gap novelty.", SMALL, color=MUTED, italic=True,
           limit=s.w - 16, where="note")
    s.save("fig4_evidence_retrieval.svg")


if __name__ == "__main__":
    figure1(); figure2(); figure4()
    print("text overflow problems:", problems or "none")
