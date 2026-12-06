"""Block-based PDF layout for Blindspot reports.

Every block is measured before it is placed. Blocks become small units (a line, a table row, a metric strip)
and a paginator moves units to a new page when they do not fit, keeps headings with the content that follows
them, and repeats table headers after a break. Text is drawn with embedded Unicode fonts and a ToUnicode map,
so extracted text keeps the stored code points; a character no font can draw raises ``MissingGlyphError``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

import pymupdf as fitz


class MissingGlyphError(RuntimeError):
    """A character none of the embedded fonts can draw. It is reported, never replaced or dropped."""


# Unicode fonts bundled inside PyMuPDF (no download, no system fonts). Both carry the SIL Open Font License 1.1 in
# their name tables, which permits embedding. Each character is drawn with the first font that has a real glyph.
_FONT_SOURCES = (({"script": 0}, "Noto Serif"), ({"script": 172}, "Noto Sans Math"))
_FONT_CHAIN: list | None = None
_GLYPHS: dict[str, tuple[object, float]] = {}


def _font_chain() -> list:
    global _FONT_CHAIN
    if _FONT_CHAIN is None:
        chain = []
        for kwargs, expected in _FONT_SOURCES:
            font = fitz.Font(**kwargs)
            if not font.name.startswith(expected):  # a PyMuPDF upgrade changed its bundled fonts: fail loudly
                raise RuntimeError(f"Bundled font {expected!r} is unavailable (got {font.name!r}).")
            chain.append(font)
        _FONT_CHAIN = chain
    return _FONT_CHAIN


def _glyph(char: str) -> tuple[object, float]:
    """The font that draws ``char`` and its advance at size 1."""
    found = _GLYPHS.get(char)
    if found is None:
        font = next((f for f in _font_chain() if f.has_glyph(ord(char), fallback=False)), None)
        if font is None:
            raise MissingGlyphError(f"The PDF report cannot draw character U+{ord(char):04X}; no embedded font has a glyph for it.")
        found = _GLYPHS[char] = (font, font.text_length(char, fontsize=1))
    return found


def runs(text: str) -> list[tuple[object, str]]:
    """Split text into (font, substring) runs."""
    out: list[list] = []
    for char in text:
        font = _glyph(char)[0]
        if out and out[-1][0] is font:
            out[-1][1] += char
        else:
            out.append([font, char])
    return [(font, part) for font, part in out]


def text_width(text: str, size: float) -> float:
    return sum(_glyph(char)[1] for char in text) * size


def wrap(text: str, size: float, width: float) -> list[str]:
    """Greedy wrap at spaces using real glyph widths; only a word wider than the column is split."""
    lines, current, current_w = [], "", 0.0
    space = text_width(" ", size)
    for word in " ".join(str(text).split()).split(" "):
        word_w = text_width(word, size)
        if current and current_w + space + word_w <= width:
            current, current_w = f"{current} {word}", current_w + space + word_w
            continue
        if current:
            lines.append(current)
        while word_w > width and len(word) > 1:
            cut = len(word) - 1
            while cut > 1 and text_width(word[:cut], size) > width:
                cut -= 1
            lines.append(word[:cut]); word = word[cut:]; word_w = text_width(word, size)
        current, current_w = word, word_w
    lines.append(current)
    return lines


# Page geometry and palette.
PAGE_W, PAGE_H = 595.0, 842.0
LEFT, CONTENT_W = 58.0, 479.0
TOP, BOTTOM = 76.0, 786.0
INK = (0.14, 0.14, 0.15)
MUTED = (0.43, 0.42, 0.41)
FAINT = (0.62, 0.61, 0.59)
ACCENT = (0.89, 0.45, 0.11)
ACCENT_TEXT = (0.70, 0.31, 0.04)
PAPER = (0.995, 0.990, 0.980)
TINT = (0.992, 0.952, 0.910)
NEUTRAL_TINT = (0.960, 0.955, 0.945)
RULE = (0.85, 0.83, 0.80)
TABLE_HEAD = (0.945, 0.930, 0.905)


# Blocks: what the report builder produces.
@dataclass
class Heading:
    text: str
    level: int = 1  # 1 section, 2 subsection, 3 minor


@dataclass
class Para:
    text: str
    size: float = 10.4
    color: tuple = INK
    indent: float = 0.0
    after: float = 7.0


@dataclass
class Meta:
    text: str
    indent: float = 0.0


@dataclass
class Bullets:
    items: list
    numbered: bool = False
    size: float = 10.4


@dataclass
class Callout:
    text: str
    label: str | None = None
    tone: str = "accent"  # accent | neutral
    size: float = 10.4


@dataclass
class Badge:
    text: str


@dataclass
class Metrics:
    items: list  # [(value, label)]


@dataclass
class Table:
    headers: list
    rows: list
    widths: list  # fractions of the content width
    size: float = 8.4


@dataclass
class PageBreak:
    pass


@dataclass
class Spacer:
    height: float


# Units: what the paginator places.
@dataclass
class Unit:
    height: float
    draw: Callable
    keep_next: int = 0
    header: "Unit | None" = None
    page_break: bool = False
    top_trim: float = 0.0  # space above the unit that is dropped at the top of a page


class ReportDocument:
    def __init__(self, header_text: str, footer_label: str):
        self.pdf = fitz.open()
        self.header_text, self.footer_label = header_text, footer_label
        self.segments: dict[int, list] = {}
        self.page = None
        self.y = TOP

    # -- drawing primitives
    def put(self, page, x: float, baseline: float, text: str, size: float, color: tuple) -> None:
        """Queue text; one writer per consecutive same-colour run keeps extraction in reading order."""
        segments = self.segments.setdefault(page.number, [])
        if not segments or segments[-1][0] != color:
            segments.append((color, fitz.TextWriter(page.rect)))
        for font, part in runs(text):
            segments[-1][1].append((x, baseline), part, font=font, fontsize=size)
            x += font.text_length(part, fontsize=size)

    def _background(self, page) -> None:
        page.draw_rect(page.rect, color=None, fill=PAPER, width=0)

    def new_page(self) -> None:
        page = self.pdf.new_page(width=PAGE_W, height=PAGE_H)
        self._background(page)
        self.put(page, LEFT, 44, self.header_text, 7.4, MUTED)
        page.draw_line((LEFT, 52), (LEFT + CONTENT_W, 52), color=RULE, width=0.6)
        self.page, self.y = page, TOP

    def cover(self, eyebrow: str, title: str, subtitle: str, lines: list[str], note: str) -> None:
        page = self.pdf.new_page(width=PAGE_W, height=PAGE_H)
        self._background(page)
        page.draw_rect((0, 0, 14, PAGE_H), color=None, fill=ACCENT, width=0)
        self.put(page, LEFT, 132, eyebrow, 9.5, ACCENT_TEXT)
        page.draw_line((LEFT, 146), (LEFT + 48, 146), color=ACCENT, width=1.6)
        y = 196
        for line in wrap(title, 25, CONTENT_W):
            self.put(page, LEFT, y, line, 25, INK); y += 33
        y += 8
        for line in wrap(subtitle, 12, CONTENT_W):
            self.put(page, LEFT, y, line, 12, MUTED); y += 17
        y = max(y + 40, 470)
        page.draw_line((LEFT, y - 22), (LEFT + CONTENT_W, y - 22), color=RULE, width=0.6)
        for line in lines:
            for part in wrap(line, 10.2, CONTENT_W):
                self.put(page, LEFT, y, part, 10.2, INK); y += 15
            y += 4
        y = max(y + 24, 700)
        for part in wrap(note, 8.6, CONTENT_W):
            self.put(page, LEFT, y, part, 8.6, MUTED); y += 12.5
        self.page = None

    # -- pagination
    def layout(self, units: list[Unit]) -> None:
        index = 0
        while index < len(units):
            unit = units[index]
            if unit.page_break:
                if self.page is not None and self.y > TOP:
                    self.page = None
                index += 1; continue
            if self.page is None:
                self.new_page()
            need = unit.height + sum(u.height for u in units[index + 1:index + 1 + unit.keep_next] if not u.page_break)
            if self.y + need > BOTTOM and self.y > TOP:
                self.new_page()
                if unit.header is not None:
                    unit.header.draw(self, self.page, self.y); self.y += unit.header.height
            if self.y <= TOP and unit.top_trim:
                self.y -= unit.top_trim
            unit.draw(self, self.page, self.y)
            self.y += unit.height
            index += 1

    def finish(self) -> bytes:
        total = len(self.pdf)
        for number, page in enumerate(self.pdf, start=1):
            if number == 1:
                continue  # no running footer on the cover
            label = f"{self.footer_label}  ·  {number} / {total}"
            self.put(page, LEFT + CONTENT_W - text_width(label, 7.4), 812, label, 7.4, MUTED)
        for number, segments in self.segments.items():
            for color, writer in segments:
                writer.write_text(self.pdf[number], color=color)
        self.pdf.subset_fonts()
        repair_to_unicode(self.pdf)
        value = self.pdf.tobytes(garbage=4, deflate=True)
        self.pdf.close()
        return value


_HEX = r"<([0-9A-Fa-f]+)>"
_BFRANGE = re.compile(rf"{_HEX}\s*{_HEX}\s*{_HEX}")
_BFCHAR = re.compile(rf"{_HEX}\s*{_HEX}")
_BLOCK = re.compile(r"\d+\s+begin(bfrange|bfchar)\s*(.*?)\s*end\1", re.S)


def _utf16(code: int) -> str:
    return chr(code).encode("utf-16-be").hex().upper()


def _destination(hex_value: str) -> str | None:
    """A correct UTF-16BE destination, or None if it is already valid.

    PyMuPDF writes code points above U+FFFF as raw hex (``<1d705>``) instead of a surrogate pair, so readers extract
    the wrong character. Valid UTF-16 destinations have a length that is a multiple of four hex digits.
    """
    if len(hex_value) % 4 == 0:
        return None
    return _utf16(int(hex_value, 16))


def repair_to_unicode(pdf) -> int:
    """Rewrite ToUnicode entries for characters beyond the Basic Multilingual Plane as surrogate pairs.

    Ranges that map to such characters are expanded into single-character entries, because incrementing a
    surrogate pair across a range is not well defined. Returns the number of entries repaired.
    """
    repaired = 0
    for xref in range(1, pdf.xref_length()):
        match = re.search(r"/ToUnicode\s+(\d+)\s+0\s+R", pdf.xref_object(xref) or "")
        if not match:
            continue
        cmap_xref = int(match.group(1))
        cmap = pdf.xref_stream(cmap_xref).decode("latin-1")
        kept_ranges, kept_chars, fixed = [], [], []
        for kind, body in _BLOCK.findall(cmap):
            if kind == "bfrange":
                for lo, hi, dst in _BFRANGE.findall(body):
                    if _destination(dst) is None:
                        kept_ranges.append(f"<{lo}> <{hi}> <{dst}>")
                        continue
                    start, width = int(dst, 16), len(lo)
                    for offset, cid in enumerate(range(int(lo, 16), int(hi, 16) + 1)):
                        fixed.append(f"<{cid:0{width}x}> <{_utf16(start + offset)}>")
            else:
                for src, dst in _BFCHAR.findall(body):
                    replacement = _destination(dst)
                    if replacement is None:
                        kept_chars.append(f"<{src}> <{dst}>")
                    else:
                        fixed.append(f"<{src}> <{replacement}>")
        if not fixed:
            continue
        repaired += len(fixed)

        def blocks(entries, kind):
            return "".join(f"{len(chunk)} begin{kind}\n" + "\n".join(chunk) + f"\nend{kind}\n"
                           for chunk in (entries[i:i + 100] for i in range(0, len(entries), 100)))
        head = cmap[:_BLOCK.search(cmap).start()]
        tail = cmap[[m.end() for m in _BLOCK.finditer(cmap)][-1]:]
        pdf.update_stream(cmap_xref, (head + blocks(kept_ranges, "bfrange") + blocks(kept_chars + fixed, "bfchar") + tail).encode("latin-1"))
    return repaired


# Block -> units
def _line_units(lines: list[str], size: float, color: tuple, x: float, step: float, after: float,
                background: Callable | None = None) -> list[Unit]:
    units = []
    for i, line in enumerate(lines):
        last = i == len(lines) - 1
        height = step + (after if last else 0)

        def draw(doc, page, y, line=line, last=last, height=height):
            if background:
                background(page, y, height if not last else step, last)
            doc.put(page, x, y + size, line, size, color)
        # Short paragraphs stay whole; longer ones never leave a lone first line at a page bottom or a lone last line at a top.
        if len(lines) <= 3:
            keep = 0 if last else 1
        else:
            keep = 1 if i == 0 or i == len(lines) - 2 else 0
        units.append(Unit(height, draw, keep_next=keep))
    return units


def to_units(blocks: list) -> list[Unit]:
    units: list[Unit] = []
    for block in blocks:
        if isinstance(block, PageBreak):
            units.append(Unit(0, lambda *a: None, page_break=True))
        elif isinstance(block, Spacer):
            units.append(Unit(block.height, lambda *a: None))
        elif isinstance(block, Heading):
            size, color, before, after = {1: (16.5, INK, 20, 10), 2: (12.4, INK, 10, 6), 3: (10.6, ACCENT_TEXT, 6, 4)}[block.level]
            lines = wrap(block.text, size, CONTENT_W)
            step = size * 1.28
            height = before + len(lines) * step + after + (6 if block.level == 1 else 0)

            def draw(doc, page, y, lines=lines, size=size, color=color, before=before, step=step, level=block.level):
                top = y + before
                if level == 1:
                    page.draw_line((LEFT, top), (LEFT + 28, top), color=ACCENT, width=2.2)
                    top += 8
                for i, line in enumerate(lines):
                    doc.put(page, LEFT, top + size + i * step, line, size, color)
            units.append(Unit(height, draw, keep_next=3, top_trim=before))
        elif isinstance(block, Para):
            units.extend(_line_units(wrap(block.text, block.size, CONTENT_W - block.indent), block.size, block.color,
                                     LEFT + block.indent, block.size * 1.48, block.after))
        elif isinstance(block, Meta):
            units.extend(_line_units(wrap(block.text, 8.3, CONTENT_W - block.indent), 8.3, MUTED, LEFT + block.indent, 11.6, 6))
        elif isinstance(block, Bullets):
            step, indent = block.size * 1.48, 16.0
            for n, item in enumerate(block.items, start=1):
                marker = f"{n}." if block.numbered else "•"
                lines = wrap(item, block.size, CONTENT_W - indent)
                item_units = _line_units(lines, block.size, INK, LEFT + indent, step, 4.5)
                first = item_units[0]

                def draw(doc, page, y, inner=first.draw, marker=marker, size=block.size):
                    doc.put(page, LEFT + 2, y + size, marker, size, ACCENT_TEXT)
                    inner(doc, page, y)
                item_units[0] = Unit(first.height, draw, keep_next=first.keep_next)
                units.extend(item_units)
            if units:
                units[-1].height += 3
        elif isinstance(block, Callout):
            pad, step = 9.0, block.size * 1.46
            fill, bar = (TINT, ACCENT) if block.tone == "accent" else (NEUTRAL_TINT, FAINT)
            lines = wrap(block.text, block.size, CONTENT_W - 2 * pad - 4)

            def background(page, y, height, last, fill=fill, bar=bar):
                # Segments overlap by half a point so the box and its bar show no seams between lines.
                page.draw_rect((LEFT, y - 0.5, LEFT + CONTENT_W, y + height + 0.5), color=None, fill=fill, width=0)
                page.draw_rect((LEFT, y - 0.5, LEFT + 3, y + height + 0.5), color=None, fill=bar, width=0)
            if block.label:
                label = block.label

                def draw_label(doc, page, y, label=label, background=background, pad=pad, tone=block.tone):
                    background(page, y, pad + 12, False)
                    doc.put(page, LEFT + pad + 4, y + pad + 7.5, label, 7.6, ACCENT_TEXT if tone == "accent" else MUTED)
                units.append(Unit(pad + 12, draw_label, keep_next=2))
            else:
                units.append(Unit(pad - 3, lambda doc, page, y, background=background, pad=pad: background(page, y, pad - 3, False), keep_next=2))
            units.extend(_line_units(lines, block.size, INK, LEFT + pad + 4, step, 0, background))
            units.append(Unit(pad + 8, lambda doc, page, y, background=background, pad=pad: background(page, y, pad - 2, False)))
        elif isinstance(block, Badge):
            def draw(doc, page, y, text=block.text):
                w = text_width(text, 7.8) + 16
                page.draw_rect((LEFT, y, LEFT + w, y + 17), color=ACCENT, fill=TINT, width=0.8, radius=0.25)
                doc.put(page, LEFT + 8, y + 11.6, text, 7.8, ACCENT_TEXT)
            units.append(Unit(25, draw, keep_next=2))
        elif isinstance(block, Metrics):
            def draw(doc, page, y, items=block.items):
                gap = 10.0
                w = (CONTENT_W - gap * (len(items) - 1)) / len(items)
                for i, (value, label) in enumerate(items):
                    x = LEFT + i * (w + gap)
                    page.draw_rect((x, y, x + w, y + 54), color=RULE, fill=(1, 1, 1), width=0.6, radius=0.08)
                    doc.put(page, x + 11, y + 27, str(value), 20, ACCENT_TEXT)
                    doc.put(page, x + 11, y + 44, label, 7.8, MUTED)
            units.append(Unit(66, draw))
        elif isinstance(block, Table):
            units.extend(_table_units(block))
        else:
            raise TypeError(f"Unknown report block: {block!r}")
    return units


def _table_units(table: Table) -> list[Unit]:
    pad, size = 5.0, table.size
    step = size * 1.38
    widths = [CONTENT_W * w for w in table.widths]

    def row_unit(cells, *, head: bool) -> Unit:
        cell_size = size - 0.6 if head else size
        wrapped = [wrap(str(cell), cell_size, width - 2 * pad) for cell, width in zip(cells, widths)]
        height = max(len(lines) for lines in wrapped) * step + 2 * pad

        def draw(doc, page, y, wrapped=wrapped, height=height):
            if head:
                page.draw_rect((LEFT, y, LEFT + CONTENT_W, y + height), color=None, fill=TABLE_HEAD, width=0)
            x = LEFT
            for lines, width in zip(wrapped, widths):
                for i, line in enumerate(lines):
                    doc.put(page, x + pad, y + pad + cell_size + i * step - 1, line, cell_size, MUTED if head else INK)
                x += width
            page.draw_line((LEFT, y + height), (LEFT + CONTENT_W, y + height), color=RULE, width=0.5)
        return Unit(height, draw)

    header = row_unit(table.headers, head=True)
    header.keep_next = 1
    rows = [row_unit(row, head=False) for row in table.rows]
    for row in rows:
        row.header = header
    if rows:
        rows[-1].height += 10
    return [header, *rows]


def render(blocks: list, *, header_text: str, footer_label: str, cover: dict) -> bytes:
    doc = ReportDocument(header_text, footer_label)
    doc.cover(**cover)
    doc.layout(to_units(blocks))
    return doc.finish()


def plain_text(blocks: list) -> str:
    """The text content of the blocks, for diagnostics and plain-text comparison."""
    out = []
    for block in blocks:
        if isinstance(block, Heading): out.append(block.text)
        elif isinstance(block, (Para, Meta, Callout, Badge)): out.append(((block.label + ": ") if getattr(block, "label", None) else "") + block.text)
        elif isinstance(block, Bullets): out.extend(block.items)
        elif isinstance(block, Metrics): out.append("; ".join(f"{v} {l}" for v, l in block.items))
        elif isinstance(block, Table): out.extend(" | ".join(map(str, row)) for row in [block.headers, *block.rows])
    return "\n".join(out)
