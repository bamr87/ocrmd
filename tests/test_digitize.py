"""The digitized page (ocrmd/digitize.py): the page's text, selectable, where it was printed — through the real
pipeline, the web routes, the page view's "read this page" job and the `html` export."""
from __future__ import annotations
import re
import time

import pytest
from fastapi.testclient import TestClient

from conftest import FakeProvider, needs_vision, on_desk, text_page
from ocrmd import digitize, pipeline, render
from ocrmd.export import export_document
from ocrmd.layout import _norm
from ocrmd.ocr import available_engine
from ocrmd.web import jobs as jobs_mod
from ocrmd.web.app import create_app

needs_ocr = pytest.mark.skipif(available_engine() is None, reason="no local OCR engine")
LINES = ["the quick brown fox jumps over the lazy dog again and again"] * 6 + ["invoice total 44.60 paid in full"]
EXTRA = "a sentence the camera lost entirely"          # in the model's reading, on no line OCR produced
MODEL_MD = "\n\n".join(LINES[:3] + [EXTRA] + LINES[3:])


def _page(root, store, md=MODEL_MD, slug="dig", lines=LINES, provider=True):
    pid = pipeline.ingest_frame(root, store, on_desk(text_page(lines)), slug, "test").pages[0]
    pipeline.run_page(root, store, store.page(pid), FakeProvider(markdown=md) if provider else None, slug)
    return store.page(pid)


def _words(text: str) -> list[str]:
    return [w for w in (_norm(x) for x in text.split()) if w]


@needs_ocr
def test_the_whole_reading_is_drawn_including_what_only_the_model_read(root, store):
    d = digitize.digitize(root, store, _page(root, store))
    assert d.reading == "reconciled" and d.model == "fake-model" and d.counts["reconciled"] > 0
    drawn = " ".join(ln.text for ln in d.lines)
    model = [ln for ln in d.lines if ln.source == "model"]
    assert _words(EXTRA) == _words(" ".join(ln.text for ln in model)), "the lost line is drawn, marked as estimated"
    assert set(_words(MODEL_MD)) <= set(_words(drawn))
    assert all(0 <= v <= 1 for ln in d.lines for v in ln.bbox[:2]) and all(ln.size > 0 for ln in d.lines)


@needs_ocr
def test_the_markup_is_text_in_boxes_and_the_standalone_file_needs_nothing_else(root, store):
    d = digitize.digitize(root, store, _page(root, store))
    frag = digitize.fragment(d, underlay="/api/x/image/processed", reading_with="local/qwen3-vl:8b")
    assert 'class="dpage"' in frag and 'class="dl dmodel"' in frag and 'class="dunder"' in frag
    assert re.search(r'style="left:[\d.]+%;top:[\d.]+%;width:[\d.]+%;height:[\d.]+%;font-size:[\d.]+cqw', frag)
    assert "lost entirely" in frag                          # real text in the DOM, so it selects and copies
    page = digitize.standalone([d], "Dig")
    assert page.startswith("<!DOCTYPE html>") and ".dpage {" in page and "fitDigitized(document)" in page
    assert not re.search(r'(src|href)="https?://', page), "a standalone page makes no request"


@needs_vision
@needs_ocr
def test_an_open_disagreement_is_highlighted_with_both_readings(root, store):
    """Asserts Vision's reading of the synthetic page (44.60); RapidOCR leaves nothing to flag there."""
    d = digitize.digitize(root, store, _page(root, store, md=MODEL_MD.replace("44.60", "44.80")))
    (fl,) = [f for ln in d.lines for f in ln.flags]
    assert fl["llm"] == "44.80" and fl["ocr"] == "44.60" and d.counts["flags"] == 1
    assert re.search(r'<mark class="dflag" data-n="1" title="disagreement 1: OCR read “44.60”, the model read “44.80”',
                     digitize.fragment(d))


@needs_ocr
def test_a_page_no_model_has_read_is_drawn_from_ocr_and_says_so(root, store):
    d = digitize.digitize(root, store, _page(root, store, provider=False))
    assert d.reading == "ocr" and d.provider is None and d.lines
    assert {ln.source for ln in d.lines} == {"ocr"}, "no model read it, so nothing on it is reconciled"
    leg = digitize.legend(d, reading_with="local/qwen3-vl:8b")
    assert 'data-reading="ocr"' in leg and "local OCR only" in leg and "local/qwen3-vl:8b" in leg


@needs_ocr
def test_the_web_routes_and_the_page_views_link(root, store):
    row = _page(root, store)
    with TestClient(create_app(root)) as c:
        base = f"/api/documents/dig/pages/{row['sequence']}"
        page = c.get(base).json()
        assert page["digitized"] == f"{base}/digitized.html"
        data = c.get(f"{base}/digitized").json()
        assert data["counts"]["model"] >= 1 and data["lines"][0]["bbox"]
        frag = c.get(f"{base}/digitized.html", params={"fragment": 1, "underlay": "processed"})
        assert frag.status_code == 200 and f'src="{base}/image/processed"' in frag.text and "<html" not in frag.text
        assert c.get(f"{base}/digitized.html", params={"fragment": 1, "underlay": "../../etc"}).text.count("dunder") == 0
        whole = c.get(f"{base}/digitized.html")
        assert whole.headers["content-type"].startswith("text/html") and "<!DOCTYPE html>" in whole.text
        assert c.get("/api/documents/dig/pages/99/digitized").status_code == 404
        assert "digitized.css" in c.get("/").text and "digitized.js" in c.get("/").text
        dl = c.get("/api/documents/dig/export.html")
        assert dl.status_code == 200 and dl.headers["content-type"].startswith("text/html") and "<!DOCTYPE html>" in dl.text


@needs_ocr
def test_read_this_page_runs_the_model_on_that_page_only(root, store, monkeypatch):
    """The page view's button: a verify job scoped to one sequence, with whatever provider is configured."""
    a = _page(root, store, provider=False)
    b = _page(root, store, provider=False, lines=["completely different words on another sheet of paper"] * 7)
    monkeypatch.setattr(jobs_mod, "make_provider", lambda *a_, **k: FakeProvider())
    with TestClient(create_app(root)) as c:
        job = c.post("/api/jobs", json={"kind": "verify", "doc": "dig", "options": {"pages": [b["sequence"]]}}).json()
        t0 = time.time()
        while (j := c.get(f"/api/jobs/{job['id']}").json())["status"] not in ("done", "failed") and time.time() - t0 < 60:
            time.sleep(0.2)
    assert j["status"] == "done" and j["total"] == 1
    llm = lambda row: render.read_page(render.page_path(root.documents / "dig", row["sequence"]))[0].get("llm")
    assert llm(b) and not llm(a)


@needs_ocr
def test_the_html_export_is_the_whole_document_digitized(root, store):
    a = _page(root, store)
    b = _page(root, store, md=None, lines=["completely different words on another sheet of paper"] * 7)
    out = export_document(root, store, "dig", "html")
    text = out.read_text()
    assert out.suffix == ".html" and text.startswith("<!DOCTYPE html>")
    assert f'id="p{a["sequence"]:04d}"' in text and f'id="p{b["sequence"]:04d}"' in text
    assert "lost entirely" in text and "another sheet" in text


def test_a_page_without_its_image_is_still_digitized_in_one_column(root, store):
    """Artifacts go missing (a page restored from its Markdown alone); the export must not fail on it."""
    from test_library import seed
    seed(root, store, "bare", [("1", "# Heading\n\nhello world from a page with no image")])
    d = digitize.digitize(root, store, store.pages("bare")[0])
    assert d.geometry == "none" and [ln.text for ln in d.lines] == ["Heading", "hello world from a page with no image"]
    assert "set in one column" in digitize.legend(d)
    assert "hello world" in export_document(root, store, "bare", "html").read_text()
