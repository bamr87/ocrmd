"""The test-only OCR memo in conftest.py must be invisible to the tests it speeds up."""
from __future__ import annotations

import pytest

from conftest import OCR_MEMO, text_page
from ocrmd.ocr import available_engines, make_engine


@pytest.mark.skipif(not available_engines(), reason="needs a local OCR engine")
def test_a_repeat_read_is_served_from_the_memo_as_an_independent_copy(_ocr_memo):
    if _ocr_memo is None:
        pytest.skip("OCRMD_TEST_OCR_MEMO=0")
    engine = make_engine(available_engines()[0])
    page = text_page(["the memo returns copies", "never the cached objects"])

    first = engine.lines(page)
    calls = OCR_MEMO.calls
    second = engine.lines(page.copy())           # equal pixels, a different array

    assert OCR_MEMO.calls == calls               # no second engine call
    assert first, "the engine read nothing off the page"
    assert second == first                       # equal …
    assert second is not first
    assert all(a is not b for a, b in zip(first, second, strict=True))   # … but distinct objects

    first[0].text = "mutated"
    first[0].bbox[0] = -1.0
    first.clear()
    third = engine.lines(page)
    assert third == second                       # one test's mutation never reaches another
    assert third[0].text != "mutated" and third[0].bbox[0] != -1.0
