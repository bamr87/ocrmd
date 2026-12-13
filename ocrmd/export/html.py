"""HTML: the document digitized — every page's text drawn where it was printed, selectable and searchable.

The page view's fifth tab, for the whole document in one self-contained file (`ocrmd.digitize`): no
request leaves it, it prints one sheet per page, and the browser's find-in-page searches the text in
the shape of the book. A page no model has read yet is drawn from local OCR and says so; open
disagreements stay highlighted with both readings, never resolved."""
from __future__ import annotations
from pathlib import Path

from ..config import Settings
from ..store import Store
from .. import digitize, render
from . import default_path

FORMAT = "html"


def export_document(s: Settings, st: Store, slug: str, out: Path | None = None) -> Path:
    out = out or default_path(s, slug, FORMAT)
    pages = [digitize.digitize(s, st, p) for p in st.pages(slug)
             if render.page_path(s.documents / slug, p["sequence"]).exists()]
    title = render.load_document_meta(s.documents / slug).get("title") or slug
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(digitize.standalone(pages, title), encoding="utf-8")
    tmp.replace(out)
    return out
