"""The digitized page: what the page says, set cleanly as a page to read.

The four image views of a page — flat, processed, bin, raw — are pictures of paper. This is the fifth
view, and the first one made of text: the page's reconciled reading typeset as a clean page, the way
an e-book shows a printed book. Headings, paragraphs, lists, tables, captions and footnotes keep their
roles; each figure is the crop of the photograph at the place it sits in the reading; the running head
stands at the top and the printed page number at the foot. It is not a facsimile. An earlier version
held every line to the box it was photographed in, and on camera pages (skewed, curled, two engines
boxing one row differently) that made a page harder to read than the scan; `reconstruct` already makes
the facsimile. It is one column, ragged right, whatever the paper did: the model reads a multi-column
page in order, the page model's column count is a guess on camera pages (it said two for a one-column
page with a cut-off margin), and narrow justified columns open gaps between words. It is real text:
it selects, copies and searches.

Nothing is decided here. The text is the page file's body — reconciled by the pipeline, with a
person's edits — so a disagreement still open stays open: `==[…]==` is drawn as a quiet highlight
carrying both readings, never resolved. A page no model has read is set from local OCR and says so;
a page whose model reading came back empty (marked suspect) shows local OCR's text under that warning
rather than a blank sheet. It is derived like the flat rendering and the exports: no stage, no
version, nothing written. One renderer serves the page view's fifth tab (`fragment`), a page opened on
its own and the whole-document `html` export (`standalone`); the type lives in
`web/static/digitized.css`, inlined into a standalone file so it works offline.
"""
from __future__ import annotations
import base64, html, re
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path

from .config import Settings
from .layout import parse_markdown
from .store import Store
from . import pipeline, render, review

_FIG = re.compile(r"^\s*!\[(?P<alt>[^\]]*)\]\((?P<src>[^)]*)\)\s*$")
# A figure the page model found as leftover ink is shown only when it looks like a picture: captioned by
# the model, or inside the page (EDGE clear of every side) and at least MIN_W x MIN_H of it. On the 19
# pages of the bundled captures read by qwen3-vl 8B, the detector found 17 regions and the model reported
# none; 16 were strips along an edge (the desk, a shadow, the paper's edge) and the one that was a
# picture was captioned. The crops stay on disk and in the page file; a reading view just does not
# draw a strip of desk as if it were an illustration.
EDGE, MIN_W, MIN_H = 0.02, 0.08, 0.06
SHORT_LINE = 60      # a paragraph of several lines this short is line-structured (contents, an address, verse)
_LIST_ITEM = re.compile(r"^\s{0,3}(?P<mark>[-*+]|\d+[.)])\s+(?P<text>.*)$")


@dataclass
class Digitized:
    document: str
    sequence: int
    page_id: str
    status: str
    reading: str                       # reconciled (a model read it) | ocr (local OCR only, so far) | none
    provider: str | None
    model: str | None
    body: str                          # the Markdown set on the page
    language: str = "en"               # for hyphenation and the screen reader
    running_head: str | None = None
    page_label: str | None = None
    note: str | None = None            # said above the page: why the text is what it is
    flags: dict[int, tuple[str, str]] = field(default_factory=dict)   # n -> (ocr, llm), the open ones
    figures: dict[str, Path] = field(default_factory=dict)            # asset name -> file

    @property
    def open_flags(self) -> int:
        return len(self.flags)

    def as_dict(self) -> dict:
        return {"document": self.document, "sequence": self.sequence, "page_id": self.page_id, "status": self.status,
                "reading": self.reading, "provider": self.provider, "model": self.model, "language": self.language,
                "running_head": self.running_head, "page_label": self.page_label, "note": self.note,
                "open_flags": self.open_flags, "text": plain_text(self.body)}


def digitize(s: Settings, st: Store, page) -> Digitized:
    """The page's reading and what is needed to set it. Reads the page file (and, for an empty reading, the
    OCR artifacts); writes nothing."""
    path = render.page_path(s.documents / page["document"], page["sequence"])
    fm, body = render.read_page(path) if path.exists() else ({}, "")
    llm = fm.get("llm") or {}
    ctx = fm.get("context") or {}
    note = None
    if not body.strip():
        try:      # an empty reading (a model that would not guess) is not an empty page
            body = pipeline._ocr_only_markdown(pipeline.run_ocr(s, st, page))
            if body.strip():
                note = "the model returned no text for this page, so this is local OCR's reading, unchecked"
        except FileNotFoundError:
            pass
    figs = {}
    fdir = pipeline.figures_dir(s, page["document"])
    for f in ((fm.get("references") or {}).get("figures") or []):
        if isinstance(f, dict) and f.get("asset") and (fdir / f["asset"]).exists() and worth_showing(f):
            figs[f["asset"]] = fdir / f["asset"]
    return Digitized(document=page["document"], sequence=page["sequence"], page_id=page["id"], status=page["status"],
                     reading="reconciled" if llm else ("ocr" if body.strip() else "none"),
                     provider=llm.get("provider"), model=llm.get("model"), body=body,
                     language=str(fm.get("language") or "en"),
                     running_head=ctx.get("running_head") or None, page_label=fm.get("page_label") or None, note=note,
                     flags={f.n: (f.ocr, f.llm) for f in review.parse_flags(body)}, figures=figs)


def worth_showing(figure: dict) -> bool:
    """A detected figure is a picture, not a patch of desk: the model captioned it, or it sits inside the page."""
    if figure.get("caption"):
        return True
    try:
        x, y, w, h = (float(v) for v in figure.get("bbox") or ())
    except (TypeError, ValueError):
        return False
    return (x >= EDGE and y >= EDGE and x + w <= 1 - EDGE and y + h <= 1 - EDGE and w >= MIN_W and h >= MIN_H)


def plain_text(body: str) -> str:
    """The body as text a person would paste: markup gone, an open flag reduced to the model's reading."""
    t = review.MARK_RE.sub(lambda m: m.group("llm"), body)
    t = re.sub(r"(?m)^\[\^ocrmd-\d+\]:.*\n?", "", t)
    t = re.sub(r"\[\^[^\]]+\]", "", t)
    t = re.sub(r"(?m)^\s*!\[[^\]]*\]\([^)]*\)\s*$\n?", "", t)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", t)
    t = re.sub(r"(\*\*|__|`)(.+?)\1", r"\2", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip() + "\n"


# --- HTML ------------------------------------------------------------------------------------------
def _inline(text: str, flags: dict[int, tuple[str, str]]) -> str:
    """One line of the dialect as HTML: emphasis, code, inline math, footnote refs, links reduced to their
    text — and an open flag as a highlight that carries both readings."""
    t = html.escape(text, quote=False)

    def flag(m: re.Match) -> str:
        n = int(m.group("n"))
        ocr, llm = flags.get(n, ("", m.group("llm")))
        tip = html.escape(f"disagreement {n}: OCR read “{ocr}”, the model read “{llm}” — unresolved", quote=True)
        return f'<mark class="dflag" data-n="{n}" title="{tip}">{m.group("llm")}</mark>'
    t = review.MARK_RE.sub(flag, t)
    t = re.sub(r"\[\^([^\]]+)\]", r'<sup class="dfn">\1</sup>', t)
    t = re.sub(r"!\[([^\]]*)\]\([^)]*\)", "", t)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", t)
    t = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])|(?<![_\w])_([^_\n]+)_(?![_\w])",
               lambda m: f"<em>{m.group(1) or m.group(2)}</em>", t)
    t = re.sub(r"(?<![\\$])\$([^$\n]+)\$", r'<span class="dmath">\1</span>', t)
    return t


def _list(text: str, flags) -> str:
    items, ordered = [], False
    for line in text.splitlines():
        m = _LIST_ITEM.match(line)
        if m:
            ordered = ordered or m.group("mark")[0].isdigit()
            items.append(m.group("text"))
        elif items:
            items[-1] += " " + line.strip()
    tag = "ol" if ordered else "ul"
    return f"<{tag}>" + "".join(f"<li>{_inline(i, flags)}</li>" for i in items) + f"</{tag}>"


def _table(text: str, flags) -> str:
    rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in text.splitlines() if ln.strip()]
    if not rows:
        return ""
    head, rest = rows[0], rows[1:]
    th = "".join(f"<th>{_inline(c, flags)}</th>" for c in head)
    trs = "".join("<tr>" + "".join(f"<td>{_inline(c, flags)}</td>" for c in r) + "</tr>" for r in rest)
    return f'<table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>'


def _figure(text: str, figure_src, shown: set[str]) -> str:
    """A figure reference: the crop, when there is one worth showing; the model's own placeholder for a
    picture it saw, as a quiet marker, when no crop stands for it; nothing for a patch of desk."""
    m = _FIG.match(text)
    if not m:
        return ""
    alt, src = m.group("alt").strip(), m.group("src")
    key = alt.lower() or "figure"
    if "/" in src or src.lower().endswith((".png", ".jpg", ".jpeg")):         # one of the page's crops
        url = figure_src(src.rsplit("/", 1)[-1]) if figure_src else None
        if not url:
            return ""
        shown.add(key)
        cap = "" if key in ("figure",) or re.fullmatch(r"figure \d+", key) else f"<figcaption>{html.escape(alt)}</figcaption>"
        return f'<figure><img src="{html.escape(url, quote=True)}" alt="{html.escape(alt or "figure", quote=True)}">{cap}</figure>'
    if key in shown:                                  # the model's placeholder for a crop already drawn
        return ""
    shown.add(key)
    return f'<p class="dfigmark">[{html.escape(alt or "figure")}]</p>'


_HEADING = re.compile(r"^\s*#{1,6}\s+")
_FENCE = re.compile(r"^```[^\n]*\n?|```\s*$")


def body_html(body: str, flags: dict[int, tuple[str, str]], figure_src=None) -> str:
    """The page body as clean HTML, block by block, in the roles the dialect gives them (`layout.parse_markdown`,
    the same parser the page model uses)."""
    out, shown = [], set()
    for b in parse_markdown(body):
        text = b.text
        if b.role == "heading":
            level = min(6, b.level + 1)
            out.append(f"<h{level}>{_inline(_HEADING.sub('', text), flags)}</h{level}>")
        elif b.role == "list":
            out.append(_list(text, flags))
        elif b.role == "table":
            out.append(_table(text, flags))
        elif b.role == "figure":
            out.append(_figure(text, figure_src, shown))
        elif b.role in ("quote", "caption"):
            inner = " ".join(re.sub(r"^\s{0,3}>\s?", "", ln) for ln in text.splitlines())
            out.append(f"<blockquote>{_inline(inner, flags)}</blockquote>" if b.role == "quote"
                       else f'<p class="dcaption">{_inline(inner, flags)}</p>')
        elif b.role == "math":
            out.append(f'<div class="dmath-block">{html.escape(text.strip().strip("$").strip())}</div>')
        elif b.role == "code":
            out.append(f"<pre>{html.escape(_FENCE.sub('', text))}</pre>")
        elif b.role == "footnote":
            m = re.match(r"\s*\[\^([^\]]+)\]:\s*(.*)", text, re.S)
            out.append(f'<p class="dnote"><sup class="dfn">{html.escape(m.group(1))}</sup> {_inline(m.group(2), flags)}</p>'
                       if m else f'<p class="dnote">{_inline(text, flags)}</p>')
        else:
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            short = sorted(len(ln) for ln in lines)[len(lines) // 2] < SHORT_LINE if lines else False
            # the model joins a prose paragraph into one line; several short lines are the page's own breaks
            sep = "<br>" if len(lines) > 1 and short else " "
            out.append(f"<p>{sep.join(_inline(ln, flags) for ln in lines)}</p>")
    return "\n".join(x for x in out if x)


def legend(d: Digitized, reading_with: str | None = None) -> str:
    if d.reading == "reconciled" and d.note:
        src = (f'<b class="dwarn"><span class="mono">{html.escape(f"{d.provider}/{d.model}")}</span> returned no text '
               "for this page</b> — this is local OCR's reading, unchecked")
    elif d.reading == "reconciled":
        src = f'Read by local OCR and <span class="mono">{html.escape(f"{d.provider}/{d.model}")}</span>, reconciled'
    elif d.reading == "ocr":
        src = ('<b class="dwarn">Local OCR only</b> — no model has read this page yet'
               + (f'; it would be read by <span class="mono">{html.escape(reading_with)}</span>' if reading_with else ""))
    else:
        src = '<b class="dwarn">No text</b> — nothing on this page was read'
    if d.note and d.reading != "reconciled":
        src += f' · <b class="dwarn">{html.escape(d.note)}</b>'
    if d.open_flags:
        src += (f' · <span class="key dflagkey">{d.open_flags} open disagreement{"s" if d.open_flags != 1 else ""}</span>'
                " — hover one for both readings")
    return f'<div class="dlegend" data-reading="{d.reading}">{src}</div>'


def sheet(d: Digitized, figure_src=None) -> str:
    """The page itself: running head, the body in its columns, the printed page number."""
    head = f'<div class="drun">{html.escape(d.running_head)}</div>' if d.running_head else ""
    foot = f'<div class="dfolio">{html.escape(str(d.page_label))}</div>' if d.page_label else ""
    body = body_html(d.body, d.flags, figure_src) or '<p class="dempty">No text was read on this page.</p>'
    return (f'<article class="dpage" lang="{html.escape(d.language, quote=True)}" data-page="{html.escape(d.page_id)}">'
            f'{head}<div class="dbody">{body}</div>{foot}</article>')


def fragment(d: Digitized, figure_src=None, reading_with: str | None = None) -> str:
    """What the page view shows: the legend line and the page (the view brings the stylesheet)."""
    return legend(d, reading_with) + "\n" + sheet(d, figure_src)


def _asset(name: str) -> str:
    return (files("ocrmd.web") / "static" / name).read_text(encoding="utf-8")


def embedded_figure(d: Digitized, max_side: int = 900):
    """A figure source for a self-contained file: each crop as a JPEG data URI, no larger than it needs."""
    def src(asset: str) -> str | None:
        p = d.figures.get(asset)
        if p is None:
            return None
        import cv2
        img = cv2.imread(str(p))
        if img is None:
            return None
        h, w = img.shape[:2]
        if max(h, w) > max_side:
            k = max_side / max(h, w)
            img = cv2.resize(img, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return f"data:image/jpeg;base64,{base64.b64encode(buf.tobytes()).decode()}" if ok else None
    return src


def standalone(pages: list[Digitized], title: str) -> str:
    """A self-contained HTML file — stylesheet inlined, figures embedded, no request leaves it — with each
    page in sequence under a small header: a page opened on its own, and the `html` export."""
    out = []
    for d in pages:
        head = f'<h2 class="dhead">page {d.sequence:04d} <span class="dstatus">{html.escape(d.status)}</span></h2>'
        out.append(f'<section class="dsheet" id="p{d.sequence:04d}">{head}{legend(d)}'
                   f'{sheet(d, embedded_figure(d))}</section>')
    return ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{html.escape(title)}</title><style>{_asset('digitized.css')}</style></head>"
            f"<body class=\"dstandalone\"><h1>{html.escape(title)}</h1>\n" + "\n".join(out) + "\n</body></html>\n")
