"""The digitized page (ocrmd/digitize.py): the page's reading set cleanly as a page — through the renderer, the
real pipeline, the web routes, the page view's "read this page" job and the `html` export."""
from __future__ import annotations
import re
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from conftest import FakeProvider, on_desk, text_page
from ocrmd import digitize, pipeline, render
from ocrmd.export import export_document
from ocrmd.ocr import available_engine
from ocrmd.web import jobs as jobs_mod
from ocrmd.web.app import create_app

needs_ocr = pytest.mark.skipif(available_engine() is None, reason="no local OCR engine")
LINES = ["the quick brown fox jumps over the lazy dog again and again"] * 6 + ["invoice total 44.60 paid in full"]
BODY = """# Chapter Seven

The *first* paragraph, with **bold** words and a ==[44.80]==[^ocrmd-1] that two readings disagree on.
It runs on a second line of the same paragraph.

- one item
- another item

| Score | Percentile |
|---|---|
| 151 | 50th |

> A boxed tip from the margin.

$$ e = mc^2 $$

[^ocrmd-1]: ocr="44.60" llm="44.80" — unresolved
"""


def _strip(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_the_body_is_set_in_its_roles_and_a_disagreement_stays_open():
    html = digitize.body_html(BODY, {1: ("44.60", "44.80")})
    assert "<h2>Chapter Seven</h2>" in html
    assert "<p>The <em>first</em> paragraph, with <strong>bold</strong> words" in html
    assert "paragraph disagree on. It runs on" not in html and "disagree on. It runs on a second line" in html   # one paragraph
    assert "<ul><li>one item</li><li>another item</li></ul>" in html
    assert "<th>Score</th>" in html and "<td>151</td>" in html
    assert "<blockquote>A boxed tip from the margin.</blockquote>" in html and "e = mc^2" in html
    assert re.search(r'<mark class="dflag" data-n="1" title="disagreement 1: OCR read “44.60”, the model read “44.80” — unresolved">44.80</mark>', html)
    assert "ocrmd-1]:" not in html and "==[" not in html, "the pipeline's own footnotes and marks are not text"
    assert "<script" not in digitize.body_html("<script>alert(1)</script>", {}), "text is escaped"


def test_the_plain_text_is_what_a_person_would_paste():
    text = digitize.plain_text(BODY)
    assert text.startswith("Chapter Seven\n") and "a 44.80 that two" in text and "**" not in text and "[^" not in text


@needs_ocr
def test_a_page_through_the_pipeline_is_its_whole_reading(root, store):
    pid = pipeline.ingest_frame(root, store, on_desk(text_page(LINES)), "dig", "test").pages[0]
    md = "\n\n".join(["# A Heading"] + LINES)
    pipeline.run_page(root, store, store.page(pid), FakeProvider(markdown=md, page_number="12"), "dig")
    d = digitize.digitize(root, store, store.page(pid))
    assert d.reading == "reconciled" and d.model == "fake-model" and d.page_label == "12"
    page = digitize.sheet(d)
    assert '<div class="dfolio">12</div>' in page and "<h2>A Heading</h2>" in page
    words = set(_strip(page).split())
    assert {"quick", "brown", "invoice", "total", "paid"} <= words
    assert d.as_dict()["text"].startswith("A Heading")


@needs_ocr
def test_a_page_no_model_has_read_is_set_from_ocr_and_says_so(root, store):
    pid = pipeline.ingest_frame(root, store, on_desk(text_page(LINES)), "dig", "test").pages[0]
    pipeline.run_page(root, store, store.page(pid), None, "dig")
    d = digitize.digitize(root, store, store.page(pid))
    assert d.reading == "ocr" and d.provider is None and "quick brown fox" in d.body
    leg = digitize.legend(d, reading_with="local/qwen3-vl:8b")
    assert 'data-reading="ocr"' in leg and "Local OCR only" in leg and "local/qwen3-vl:8b" in leg


@needs_ocr
def test_an_empty_model_reading_shows_local_ocr_under_a_warning(root, store):
    pid = pipeline.ingest_frame(root, store, on_desk(text_page(LINES)), "dig", "test").pages[0]
    pipeline.run_page(root, store, store.page(pid), FakeProvider(markdown=""), "dig")
    d = digitize.digitize(root, store, store.page(pid))
    assert d.note and "local OCR" in d.note and "quick" in d.body
    assert "returned no text" in digitize.legend(d)


def test_a_figure_is_the_crop_in_place_and_embedded_in_a_standalone_file(tmp_path):
    crop = tmp_path / "p1-1.png"
    cv2.imwrite(str(crop), np.full((40, 60, 3), 200, np.uint8))
    body = "Text.\n\n![A fox in a field](../figures/p1-1.png)\n\n![figure 2](figure-2)\n\n![figure](../figures/p1-3.png)\n\nMore."
    d = digitize.Digitized(document="dig", sequence=1, page_id="p1", status="verified", reading="reconciled",
                           provider="local", model="m", body=body, figures={"p1-1.png": crop})
    frag = digitize.fragment(d, lambda a: f"/fig/{a}" if a in d.figures else None)
    assert '<figure><img src="/fig/p1-1.png" alt="A fox in a field"><figcaption>A fox in a field</figcaption></figure>' in frag
    assert '<p class="dfigmark">[figure 2]</p>' in frag, "a picture the model saw, with no crop, is marked"
    assert "p1-3.png" not in frag, "a crop not worth showing is not drawn"
    page = digitize.standalone([d], "Dig")
    assert page.startswith("<!DOCTYPE html>") and ".dpage {" in page and 'src="data:image/jpeg;base64,' in page
    assert not re.search(r'(src|href)="https?://', page), "a standalone page makes no request"


def test_a_strip_of_desk_is_not_a_figure_but_a_captioned_or_inner_picture_is():
    assert not digitize.worth_showing({"bbox": [0.0, 0.94, 0.31, 0.06]})          # along the bottom edge
    assert not digitize.worth_showing({"bbox": [0.05, 0.40, 0.60, 0.03]})         # a thin rule
    assert digitize.worth_showing({"bbox": [0.25, 0.51, 0.49, 0.25]})             # inside the page
    assert digitize.worth_showing({"bbox": [0.0, 0.0, 1.0, 0.99], "caption": "Plate 3"})


def test_short_lines_keep_their_breaks_and_prose_flows():
    toc = digitize.body_html("Contents\nChapter One 1\nChapter Two 17", {})
    assert toc == "<p>Contents<br>Chapter One 1<br>Chapter Two 17</p>"
    prose = "A long sentence that the model wrote on one line because it rejoins paragraphs across line breaks.\n" * 2
    assert "<br>" not in digitize.body_html(prose, {})


def test_the_running_head_and_the_language_are_set_on_the_sheet():
    d = digitize.Digitized(document="d", sequence=1, page_id="p", status="verified", reading="reconciled",
                           provider="p", model="m", body="one\n\ntwo", language="fr", running_head="CHAPTER 3")
    s = digitize.sheet(d)
    assert 'lang="fr"' in s and '<div class="drun">CHAPTER 3</div>' in s and 'class="dbody"' in s


@needs_ocr
def test_the_web_routes_and_the_page_views_link(root, store):
    pid = pipeline.ingest_frame(root, store, on_desk(text_page(LINES)), "dig", "test").pages[0]
    pipeline.run_page(root, store, store.page(pid), FakeProvider(markdown="\n\n".join(LINES)), "dig")
    row = store.page(pid)
    with TestClient(create_app(root)) as c:
        base = f"/api/documents/dig/pages/{row['sequence']}"
        assert c.get(base).json()["digitized"] == f"{base}/digitized.html"
        data = c.get(f"{base}/digitized").json()
        assert data["reading"] == "reconciled" and "quick brown fox" in data["text"]
        frag = c.get(f"{base}/digitized.html", params={"fragment": 1})
        assert frag.status_code == 200 and 'class="dpage"' in frag.text and "<html" not in frag.text
        whole = c.get(f"{base}/digitized.html")
        assert whole.headers["content-type"].startswith("text/html") and "<!DOCTYPE html>" in whole.text
        assert c.get("/api/documents/dig/pages/99/digitized").status_code == 404
        assert "digitized.css" in c.get("/").text
        dl = c.get("/api/documents/dig/export.html")
        assert dl.status_code == 200 and dl.headers["content-type"].startswith("text/html") and "<!DOCTYPE html>" in dl.text


@needs_ocr
def test_read_this_page_runs_the_model_on_that_page_only(root, store, monkeypatch):
    """The page view's button: a verify job scoped to one sequence, with whatever provider is configured."""
    a = pipeline.ingest_frame(root, store, on_desk(text_page(LINES)), "dig", "test").pages[0]
    b = pipeline.ingest_frame(root, store, on_desk(text_page(["completely different words on another sheet"] * 7)),
                              "dig", "test").pages[0]
    for pid in (a, b):
        pipeline.run_page(root, store, store.page(pid), None, "dig")
    monkeypatch.setattr(jobs_mod, "make_provider", lambda *a_, **k: FakeProvider())
    with TestClient(create_app(root)) as c:
        job = c.post("/api/jobs", json={"kind": "verify", "doc": "dig", "options": {"pages": [store.page(b)["sequence"]]}}).json()
        t0 = time.time()
        while (j := c.get(f"/api/jobs/{job['id']}").json())["status"] not in ("done", "failed") and time.time() - t0 < 60:
            time.sleep(0.2)
    assert j["status"] == "done" and j["total"] == 1
    llm = lambda pid: render.read_page(render.page_path(root.documents / "dig", store.page(pid)["sequence"]))[0].get("llm")
    assert llm(b) and not llm(a)


def test_a_page_without_its_image_is_still_digitized(root, store):
    """Artifacts go missing (a page restored from its Markdown alone); the export must not fail on it."""
    from test_library import seed
    seed(root, store, "bare", [("1", "# Heading\n\nhello world from a page with no image")])
    d = digitize.digitize(root, store, store.pages("bare")[0])
    assert "<h2>Heading</h2>" in digitize.sheet(d)
    assert "hello world" in export_document(root, store, "bare", "html").read_text()
