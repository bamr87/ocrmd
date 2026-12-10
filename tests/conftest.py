"""Shared fixtures: synthetic pages, a temporary ocrmd root, and a fake LLM provider."""
from __future__ import annotations
import hashlib
import os
import sys
import threading
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ocrmd.config import load_settings          # noqa: E402
from ocrmd import ocr as ocr_mod                 # noqa: E402
from ocrmd.ocr import available_engines          # noqa: E402
from ocrmd.llm import LLMResult, PageContext, Transcription  # noqa: E402
from ocrmd.store import Store                  # noqa: E402

HAS_VISION = "apple_vision" in available_engines()
# Apple Vision is macOS-only. RapidOCR (the Linux/Windows engine) is a supported way to ingest and read
# pages, but these tests assert what Vision reads off synthetic pages: RapidOCR reads the same pages
# differently (an empty enlarged region, another orientation, no disagreement to flag), which says
# nothing about the pipeline. Marked, with a reason, rather than left to fail off macOS.
needs_vision = pytest.mark.skipif(not HAS_VISION, reason="asserts Apple Vision's reading of a synthetic page; "
                                  "RapidOCR (the Linux engine) reads it differently")

LONG = ("it is a truth universally acknowledged that a single man in possession of a good fortune "
        "must be in want of a wife however little known the feelings or views of such a man may be")


_FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Times New Roman.ttf",                     # macOS
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",           # Debian/Ubuntu (fonts-liberation)
    "/usr/share/fonts/liberation/LiberationSerif-Regular.ttf",                    # Fedora
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",                           # Debian/Ubuntu (fonts-dejavu-core)
    "/usr/share/fonts/dejavu/DejaVuSerif.ttf",                                    # Fedora
    "C:/Windows/Fonts/times.ttf",                                                 # Windows
)


def text_font(size: int = 40):
    """A font for drawing synthetic pages on any OS: Times New Roman on macOS, a system serif elsewhere,
    and PIL's built-in font (scalable on Pillow >= 10.1) when no system font is installed. Tests draw
    with this rather than a hard-coded path, so a missing font never raises `OSError` on Linux."""
    from PIL import ImageFont
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:  # Pillow < 10.1: only the tiny bitmap font exists
        return ImageFont.load_default()


def text_page(lines: list[str] | None = None, size=(1400, 1800), upside_down: bool = False) -> np.ndarray:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, (245, 242, 235))
    d = ImageDraw.Draw(img)
    f = text_font(40)
    y = 200
    for line in (lines or LONG.split(" however ")[0].split(" that ") * 6):
        d.text((120, y), line, font=f, fill="black"); y += 70
    a = np.array(img)[:, :, ::-1].copy()
    return cv2.rotate(a, cv2.ROTATE_180) if upside_down else a


def on_desk(page: np.ndarray, margin: int = 90, desk=(60, 60, 60)) -> np.ndarray:
    """Put a page on a background with a margin, the way a real capture sees it."""
    h, w = page.shape[:2]
    desk_img = np.full((h + 2 * margin, w + 2 * margin, 3), desk, dtype=np.uint8)
    desk_img[margin:margin + h, margin:margin + w] = page
    return desk_img


def with_hand(frame: np.ndarray, cx: float = 0.55, cy: float = 0.6, size: float = 0.22) -> np.ndarray:
    """A skin-toned blob with a few 'fingers', over the page."""
    out = frame.copy()
    h, w = out.shape[:2]
    skin = (80, 120, 170)  # BGR: a hand under a desk lamp, darker than white paper
    cv2.ellipse(out, (int(w * cx), int(h * cy)), (int(w * size * 0.5), int(h * size * 0.6)), 0, 0, 360, skin, -1)
    for i in range(4):
        x = int(w * (cx - size * 0.35 + i * size * 0.25))
        cv2.rectangle(out, (x, int(h * (cy - size * 0.9))), (x + int(w * 0.03), int(h * cy)), skin, -1)
    return out


class FakeProvider:
    """Deterministic stand-in for the LLM: returns whatever transcription the test hands it."""
    name = "anthropic"
    model = "fake-model"

    def __init__(self, markdown: str | None = None, page_number: str | None = None, legible: bool = True,
                 chapter: str | None = None, raise_exc: Exception | None = None, model: str = "fake-model"):
        self.markdown, self.page_number, self.legible, self.chapter, self.raise_exc = markdown, page_number, legible, chapter, raise_exc
        self.model = model
        self.calls: list[tuple[str, object]] = []
        self.focus: list[object] = []          # the FocusViews (or None) each call received

    def transcribe(self, image_bgr, ocr_hint, hint=None, focus=None) -> LLMResult:
        self.calls.append((ocr_hint, hint))
        self.focus.append(focus)
        if self.raise_exc:
            raise self.raise_exc
        md = self.markdown if self.markdown is not None else ocr_hint
        tr = Transcription(kind="book_page", markdown=md, page_number=self.page_number, legible=self.legible,
                           illegible_reason=None if self.legible else "blurry", context=PageContext(chapter=self.chapter))
        return LLMResult(transcription=tr, provider=self.name, model=self.model, request_id="msg_test",
                         usage={"input_tokens": 10, "output_tokens": 5}, latency_ms=1)


@pytest.fixture
def root(tmp_path: Path):
    s = load_settings(root=tmp_path, env={})
    s.ensure_dirs()
    return s


@pytest.fixture
def store(root):
    return Store(root.db_path)


class OcrMemo:
    """Session-wide memo of OCR engine results, keyed by the engine, its settings and the exact image.

    The suite reads the same synthetic pages many times (one profile: 83 model calls on 40 distinct
    images, ~107s of a ~260s Linux run). An engine's `lines()` is a pure function of its settings and
    the pixels, so a repeat is served from here. It is transparent: every hit returns fresh deep copies,
    so a test that mutates its `Block`s cannot change what another test reads, and an exception is never
    cached. It wraps each concrete engine's `lines()`, underneath every caller, so pipeline-level code
    still sees one `lines()` call per read. `OCRMD_TEST_OCR_MEMO=0` turns it off (to time or debug the
    engines themselves)."""

    def __init__(self):
        self.calls = 0          # real engine calls (misses)
        self.hits = 0
        self._results: dict[tuple, list] = {}
        self._lock = threading.Lock()

    @staticmethod
    def key(engine, bgr: np.ndarray) -> tuple:
        arr = np.ascontiguousarray(bgr)
        digest = hashlib.sha256(arr.tobytes()).hexdigest()
        settings = tuple(sorted((k, repr(v)) for k, v in vars(engine).items()))
        return (type(engine).__qualname__, settings, arr.shape, arr.dtype.str, digest)

    def wrap(self, fn):
        memo = self

        def lines(engine, bgr):
            k = memo.key(engine, bgr)
            with memo._lock:
                cached = memo._results.get(k)
                if cached is not None:
                    memo.hits += 1
                    return [b.model_copy(deep=True) for b in cached]
            out = fn(engine, bgr)
            with memo._lock:
                memo.calls += 1
                memo._results[k] = [b.model_copy(deep=True) for b in out]
            return out

        lines.__wrapped__ = fn
        return lines


OCR_MEMO = OcrMemo()
_MEMO_ENGINES = (ocr_mod.AppleVision, ocr_mod.RapidOcr, ocr_mod.Tesseract)


@pytest.fixture(scope="session", autouse=True)
def _ocr_memo():
    if os.environ.get("OCRMD_TEST_OCR_MEMO", "1") == "0":
        yield None
        return
    originals = {cls: cls.__dict__["lines"] for cls in _MEMO_ENGINES}
    for cls, fn in originals.items():
        cls.lines = OCR_MEMO.wrap(fn)
    try:
        yield OCR_MEMO
    finally:
        for cls, fn in originals.items():
            cls.lines = fn


def pytest_terminal_summary(terminalreporter):
    if OCR_MEMO.calls or OCR_MEMO.hits:
        terminalreporter.write_line(
            f"ocr memo: {OCR_MEMO.calls} engine calls on {len(OCR_MEMO._results)} distinct images, "
            f"{OCR_MEMO.hits} repeats served from the memo")
