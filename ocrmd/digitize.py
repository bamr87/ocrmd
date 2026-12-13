"""The digitized page: its reconciled text, selectable, laid out where each line was printed.

The four image views of a page — flat, processed, bin, raw — are pictures of paper. This is the fifth
view, and the first one made of text: every line of the page model (`layout.py`) drawn at the box it
was photographed in, sized to the type and squeezed to the width the line actually occupied, as real
text a reader can select, copy and search. It is what a searchable PDF's hidden text layer is, made
visible, and it answers "what did ocrmd make of this page" with the page's own shape rather than a
reflowed column of Markdown.

Nothing is decided here. The text is the page model's: reconciled where the model's reading could be
matched to a line, local OCR's where it could not, and — marked as such, in a different colour — what
the model read on lines no engine produced, at a position that is estimated, not measured
(`Layout.unplaced`). Open disagreements stay open: each `==[…]==` mark is found on its line
(`pipeline.locate_flags`, the same lookup the image overlay uses) and highlighted with both readings,
never resolved. A page with no model reading yet is drawn from local OCR alone and says so.

It is derived like the flat rendering and the exports: no stage, no version, nothing written. One
renderer serves the page view's fifth tab (`fragment`), a page opened on its own and the whole-document
`html` export (`standalone`); the layout rules live in `web/static/digitized.css` and the small script
that fits each line to its measured width in `web/static/digitized.js`, inlined into a standalone file
so it works offline.
"""
from __future__ import annotations
import html
from dataclasses import asdict, dataclass, field
from importlib.resources import files

from .config import Settings
from .layout import Layout, Line, _norm, build as build_layout
from .ocr import OcrResult
from .store import Store
from . import pipeline, render

SOURCES = {
    "reconciled": "the model's reading, matched to the line local OCR found here",
    "ocr": "local OCR's reading: the model's text could not be matched to this line",
    "model": "read by the model only: no OCR line was found here, so the position is estimated",
}


@dataclass
class DLine:
    """One line as drawn: the text, its box (x, y, w, h as page fractions), where the text came from."""
    text: str
    bbox: list[float]
    source: str                        # reconciled | ocr | model
    heading: int = 0
    size: float = 0.0                  # type size as a share of the page height
    flags: list[dict] = field(default_factory=list)   # {n, start, end, ocr, llm}: word ranges in text.split()
    block_end: bool = False            # the last line of its paragraph, heading, list…: a blank line follows in a copy


@dataclass
class Digitized:
    document: str
    sequence: int
    page_id: str
    width: int
    height: int
    status: str
    reading: str                       # reconciled (a model read the page) | ocr (local OCR only, so far)
    geometry: str                      # measured (lines where they were photographed) | none (no image: one column)
    provider: str | None               # who gave the model reading, from the page file
    model: str | None
    lines: list[DLine]
    figures: list[dict]                # {bbox, caption}
    unlocated_flags: list[int]         # open flags whose reading no line carries; listed, not drawn

    @property
    def counts(self) -> dict:
        c = {k: 0 for k in SOURCES}
        for ln in self.lines:
            c[ln.source] += 1
        return c | {"flags": sum(len(ln.flags) for ln in self.lines) + len(self.unlocated_flags)}

    def as_dict(self) -> dict:
        return asdict(self) | {"counts": self.counts}


def _size(ln: Line, body: float) -> float:
    """Type size from the box, clamped around the page's median line as the facsimile does
    (`reconstruct.to_svg`): engines box one row of text differently — with or without descenders."""
    h = ln.bbox[3]
    h = max(h, body) if ln.heading else min(max(h, body * 0.75), body * 1.6)
    return h * 0.78


def _fit_sizes(lines: list[DLine]) -> None:
    """Keep each line's type smaller than the gap to its nearest neighbour above or below. On a skewed
    or curled page the boxes are taller than the lines are apart (a slanted row's upright box takes in
    its slope), and type sized from the box alone runs into the next line."""
    for a in lines:
        ca, gap = a.bbox[1] + a.bbox[3] / 2, None
        for b in lines:
            if b is a or min(a.bbox[0] + a.bbox[2], b.bbox[0] + b.bbox[2]) <= max(a.bbox[0], b.bbox[0]):
                continue
            d = abs(b.bbox[1] + b.bbox[3] / 2 - ca)
            if d > 0.25 * min(a.bbox[3], b.bbox[3]) and (gap is None or d < gap):
                gap = d
        if gap:
            a.size = round(min(a.size, gap * 0.85), 5)


def _order(lay: Layout) -> list[Line]:
    """Measured lines in reading order, each estimated line right after the measured line it follows:
    the last one above it whose horizontal extent it shares (or the end, when none does)."""
    out = list(lay.lines)
    for u in lay.unplaced:
        ux0, ux1 = u.bbox[0], u.bbox[0] + u.bbox[2]
        at = None
        for k, ln in enumerate(out):
            x0, x1 = ln.bbox[0], ln.bbox[0] + ln.bbox[2]
            if ln.bbox[1] <= u.bbox[1] + 1e-6 and min(x1, ux1) > max(x0, ux0) - 0.02:
                at = k
        out.insert(len(out) if at is None else at + 1, u)
    return out


def _window(line: DLine, want: list[str], start: int = 0) -> int | None:
    """Where the words `want` sit on `line`, from word `start` on, not overlapping a flag already there."""
    words = [_norm(w) for w in line.text.split()]
    taken = {i for fl in line.flags for i in range(fl["start"], fl["end"])}
    for i in range(start, len(words) - len(want) + 1):
        if words[i:i + len(want)] == want and not taken & set(range(i, i + len(want))):
            return i
    return None


def _mark(lines: list[DLine], flags: list[dict]) -> list[int]:
    """Attach each open flag to the words on a line that carry it; return the ones no line carries.

    The model's reading is looked for first; on a line that kept local OCR's text (the model's words
    could not be matched to it) the OCR reading is what is drawn, so that is looked for there. Flags are
    numbered in reading order, so the search starts on the line `locate_flags` found and then walks
    forward from the previous flag before wrapping round — a short reading like "is" is otherwise
    found in the first line that happens to contain it."""
    missed, cur_line, cur_word = [], 0, 0
    for f in sorted(flags, key=lambda f: f["n"]):
        located = next((k for k, ln in enumerate(lines) if f.get("bbox") and ln.bbox == f["bbox"]), None)
        hit = None
        for reading, only in ((f.get("llm"), None), (f.get("ocr"), "ocr")):
            want = [w for w in (_norm(x) for x in (reading or "").split()) if w]
            if not want:
                continue
            order = ([located] if located is not None else []) + list(range(cur_line, len(lines))) + list(range(cur_line))
            for k in order:
                if only and lines[k].source != only:
                    continue
                at = _window(lines[k], want, cur_word if k == cur_line and k != located else 0)
                if at is not None:
                    hit = (k, at, len(want)); break
            if hit:
                break
        if hit is None:
            missed.append(f["n"]); continue
        k, at, n = hit
        lines[k].flags.append({"n": f["n"], "start": at, "end": at + n, "ocr": f.get("ocr"), "llm": f.get("llm")})
        cur_line, cur_word = k, at + n
    return missed


def digitize(s: Settings, st: Store, page) -> Digitized:
    """The page as drawn text. Reads the page model (rebuilt from the artifacts when stale, which is
    local and free) and the page file; writes nothing of its own."""
    path = render.page_path(s.documents / page["document"], page["sequence"])
    fm, body = render.read_page(path) if path.exists() else ({}, "")
    llm = fm.get("llm") or {}
    try:
        lay, geometry = pipeline.page_layout(s, st, page), "measured"
    except FileNotFoundError:          # no processed image to measure: the text, set in one column
        w = page["width_px"] or 1000
        lay = build_layout(OcrResult(text="", blocks=[], mean_confidence=0.0, engine="none"), body,
                           (w, int(w * 1.414)), page["id"])
        geometry = "none"
    body_h = lay.body_size
    ends = {id(b.lines[-1]) for b in lay.blocks if b.lines}
    lines = [DLine(text=ln.text, bbox=[round(v, 5) for v in ln.bbox], source=ln.source, heading=ln.heading,
                   size=round(_size(ln, body_h), 5), block_end=id(ln) in ends)
             for ln in _order(lay) if ln.text.strip() and ln.bbox[2] > 0 and ln.bbox[3] > 0]
    if not llm:      # no model has read the page: its body is local OCR's own text, so every line is OCR's
        for ln in lines:
            ln.source = "ocr"
    _fit_sizes(lines)
    flags = pipeline.locate_flags(lay, body)
    for f in flags:
        if f.get("bbox"):
            f["bbox"] = [round(v, 5) for v in f["bbox"]]
    missed = _mark(lines, flags)
    figures = [{"bbox": [round(v, 5) for v in b.bbox], "caption": b.caption} for b in lay.figures]
    return Digitized(document=page["document"], sequence=page["sequence"], page_id=page["id"], width=lay.width,
                     height=lay.height, status=page["status"], reading="reconciled" if llm else "ocr", geometry=geometry,
                     provider=llm.get("provider"), model=llm.get("model"), lines=lines, figures=figures,
                     unlocated_flags=missed)


# --- HTML ------------------------------------------------------------------------------------------
def _pct(v: float) -> str:
    return f"{v * 100:.3f}%"


def _line_html(ln: DLine, ratio: float) -> str:
    """One line: a box in page fractions, the type in container-width units so it scales with the page."""
    x, y, w, h = ln.bbox
    words = ln.text.split()
    marks = {fl["start"]: fl for fl in ln.flags}
    parts, i = [], 0
    while i < len(words):
        fl = marks.get(i)
        if fl:
            shown = html.escape(" ".join(words[fl["start"]:fl["end"]]))
            tip = html.escape(f"disagreement {fl['n']}: OCR read “{fl['ocr'] or ''}”, the model read "
                              f"“{fl['llm'] or ''}” — unresolved", quote=True)
            parts.append(f'<mark class="dflag" data-n="{fl["n"]}" title="{tip}">{shown}</mark>')
            i = fl["end"]
        else:
            parts.append(html.escape(words[i])); i += 1
    cls = f"dl d{ln.source}" + (f" dh dh{ln.heading}" if ln.heading else "")
    size = ln.size * ratio * 100                      # share of the page height -> container-width units
    lh = h * ratio * 100
    return (f'<div class="{cls}" title="{html.escape(SOURCES[ln.source], quote=True)}" '
            f'style="left:{_pct(x)};top:{_pct(y)};width:{_pct(w)};height:{_pct(h)};'
            f'font-size:{size:.3f}cqw;line-height:{lh:.3f}cqw"><span>{" ".join(parts)}</span>'
            # Boxes placed absolutely give a selection no line breaks of their own ("shouldnote that"):
            # a break after each line, and a blank line after each block, keep a copy's lines and
            # paragraphs. They render nothing: the box ends where its text does.
            f'<br>{"<br>" if ln.block_end else ""}</div>')


def legend(d: Digitized, reading_with: str | None = None) -> str:
    c = d.counts
    if d.reading == "ocr":
        src = ('<b class="docr-note">local OCR only</b> — no model has read this page yet'
               + (f"; it would be read by <span class=\"mono\">{html.escape(reading_with)}</span>" if reading_with else ""))
    else:
        src = f'read by local OCR and <span class="mono">{html.escape(f"{d.provider}/{d.model}")}</span>, reconciled'
    bits = [f'<span class="key dreconciled">{c["reconciled"]} reconciled</span>',
            f'<span class="key docr">{c["ocr"]} OCR only</span>',
            f'<span class="key dmodel">{c["model"]} model only (position estimated)</span>',
            f'<span class="key dflagkey">{c["flags"]} open disagreement(s)</span>']
    extra = (f' · flag(s) {", ".join(str(n) for n in d.unlocated_flags)} not located on a line'
             if d.unlocated_flags else "")
    if d.geometry == "none":
        extra += " · no page image to measure, so the text is set in one column"
    return (f'<div class="dlegend" data-reading="{d.reading}">{src}. {" ".join(bits)}{extra}</div>')


def fragment(d: Digitized, underlay: str | None = None, reading_with: str | None = None) -> str:
    """The page box with its lines: for the page view, which brings the stylesheet and the fit script."""
    ratio = d.height / d.width if d.width else 1.414
    out = [legend(d, reading_with),
           f'<div class="dpage" style="aspect-ratio:{d.width} / {d.height}" data-page="{html.escape(d.page_id)}">']
    if underlay:
        out.append(f'<img class="dunder" src="{html.escape(underlay, quote=True)}" alt="" aria-hidden="true">')
    for f in d.figures:
        x, y, w, h = f["bbox"]
        cap = html.escape(f["caption"] or "figure")
        out.append(f'<div class="dfig" style="left:{_pct(x)};top:{_pct(y)};width:{_pct(w)};height:{_pct(h)}" '
                   f'title="{cap}"><span>{cap}</span></div>')
    out += [_line_html(ln, ratio) for ln in d.lines]
    out.append("</div>")
    return "\n".join(out)


def _asset(name: str) -> str:
    return (files("ocrmd.web") / "static" / name).read_text(encoding="utf-8")


def standalone(pages: list[Digitized], title: str) -> str:
    """A self-contained HTML file — stylesheet and fit script inlined, no request leaves it — with each
    page in sequence under a small header: what a page opened on its own and the `html` export are."""
    body = []
    for d in pages:
        head = (f'<h2 class="dhead">{html.escape(d.document)} · page {d.sequence:04d} '
                f'<span class="dstatus">{html.escape(d.status)}</span></h2>')
        body.append(f'<section class="dsheet" id="p{d.sequence:04d}">{head}{fragment(d)}</section>')
    return ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{html.escape(title)}</title><style>{_asset('digitized.css')}</style></head>"
            f"<body class=\"dstandalone\"><h1>{html.escape(title)}</h1>\n" + "\n".join(body)
            + f"\n<script>{_asset('digitized.js')}\nfitDigitized(document);</script></body></html>\n")
