"""Plugins (ocrmd/plugins.py, ADR 0003): another installed package adds an OCR engine or a vision provider
through entry points. The test installs a real one — a module and a `.dist-info` with `entry_points.txt`
on a temporary `sys.path` entry — so discovery goes through `importlib.metadata` exactly as it does for
a package installed with pip."""
from __future__ import annotations
import importlib, json, sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from conftest import on_desk, text_page
from ocrmd import llm as llm_mod, ocr, pipeline, plugins, render
from ocrmd.session import make_provider, provider_model

PLUGIN = '''
from ocrmd.ocr import Block
from ocrmd.llm import LLMResult, Transcription

TEXT = ["the quick brown fox jumps over the lazy dog"] * 8


class EchoEngine:
    name = "echo"

    def __init__(self, languages=None, min_side=1400):
        self.languages = languages

    def version(self):
        return "echo@0.1"

    def lines(self, bgr):
        return [Block(text=t, confidence=0.99, bbox=[0.1, 0.1 + i * 0.08, 0.8, 0.05], engine="echo")
                for i, t in enumerate(TEXT)]


class Gone(EchoEngine):
    name = "gone"

    @staticmethod
    def available():
        return False


class Misnamed(EchoEngine):
    name = "something-else"


class EchoProvider:
    default_model = "echo-1"

    def __init__(self, model, timeout=180.0, max_retries=3, effort="medium"):
        self.name, self.model = "echo", model

    def transcribe(self, image_bgr, ocr_hint, hint=None, focus=None):
        return LLMResult(transcription=Transcription(kind="book_page", markdown=ocr_hint), provider=self.name,
                         model=self.model, request_id=None, usage={"input_tokens": 1, "output_tokens": 1}, latency_ms=1)
'''

ENTRY_POINTS = """[ocrmd.engines]
echo = ocrmd_testplugin:EchoEngine
gone = ocrmd_testplugin:Gone
misnamed = ocrmd_testplugin:Misnamed
broken = ocrmd_testplugin_missing:Nope
apple_vision = ocrmd_testplugin:EchoEngine

[ocrmd.providers]
echo = ocrmd_testplugin:EchoProvider
anthropic = ocrmd_testplugin:EchoProvider
broken = ocrmd_testplugin_missing:Nope
"""


@pytest.fixture
def installed(tmp_path: Path, monkeypatch):
    site = tmp_path / "site"
    (site / "ocrmd_testplugin-0.1.dist-info").mkdir(parents=True)
    (site / "ocrmd_testplugin.py").write_text(PLUGIN)
    (site / "ocrmd_testplugin-0.1.dist-info" / "METADATA").write_text("Metadata-Version: 2.1\nName: ocrmd-testplugin\nVersion: 0.1\n")
    (site / "ocrmd_testplugin-0.1.dist-info" / "entry_points.txt").write_text(ENTRY_POINTS)
    monkeypatch.syspath_prepend(str(site))
    importlib.invalidate_caches()
    plugins.clear_cache()
    yield site
    plugins.clear_cache()
    sys.modules.pop("ocrmd_testplugin", None)


def _by_name(rows):
    return {p["name"]: p for p in rows}


def test_every_entry_point_is_reported_and_an_unusable_one_says_why(installed):
    rep = plugins.report()
    eng, prov = _by_name(rep["ocrmd.engines"]), _by_name(rep["ocrmd.providers"])
    assert eng["echo"]["ok"] and eng["echo"]["dist"] == "ocrmd-testplugin" and eng["echo"]["version"] == "0.1"
    assert "failed to import" in eng["broken"]["error"] and "ModuleNotFoundError" in eng["broken"]["error"]
    assert "built-in" in eng["apple_vision"]["error"] and "built-in" in prov["anthropic"]["error"]
    assert "unavailable" in eng["gone"]["error"]
    assert prov["echo"]["ok"] and not prov["broken"]["ok"]
    # names from metadata alone, nothing imported: a broken one is listed, and fails only when a setting names it.
    # A subset, not equality: the machine running this may have real plugins installed too.
    names = ocr.plugin_engines()
    assert {"broken", "echo", "gone", "misnamed"} <= set(names) and "apple_vision" not in names


def test_installing_an_engine_changes_nothing_until_a_setting_names_it(installed, root):
    before = ocr.available_engines()
    assert "echo" not in before and "echo" not in ocr.recognizer(root).names
    root.ocr_engines = ["echo"]
    assert ocr.recognizer(root).version == f"{ocr.OCR_VERSION}:echo"


def test_a_page_read_by_a_plugin_engine_and_a_plugin_provider(installed, root, store):
    """Both halves of the cross-check from another package, through the real pipeline."""
    root.ocr_engines, root.provider = ["echo"], "echo"
    pid = pipeline.ingest_frame(root, store, on_desk(text_page()), "book", "test").pages[0]
    prov = make_provider(root, False, "echo", root.model)
    assert prov is not None and prov.model == "echo-1" == provider_model(root, "echo", root.model)
    r = pipeline.run_page(root, store, store.page(pid), prov, "book")
    fm, body = render.read_page(r.path)
    assert fm["ocr"]["engine"] == "echo@0.1" and fm["llm"]["provider"] == "echo" and fm["llm"]["model"] == "echo-1"
    assert r.status == "verified" and "quick brown fox" in body


def test_a_plugin_that_breaks_its_contract_is_refused_with_the_reason(installed, root):
    with pytest.raises(plugins.PluginError, match="must match"):
        ocr.make_engine("misnamed")
    root.ocr_engines = ["gone"]
    with pytest.raises(plugins.PluginError, match="unavailable"):
        ocr.recognizer(root)
    assert pipeline.ocr_version(root) is None             # the doctor reports "no engine", not a traceback
    said: list[tuple[str, str]] = []
    assert make_provider(root, False, "broken", root.model, lambda m, lvl="info": said.append((m, lvl))) is None
    assert said[-1][1] == "error" and "failed to import" in said[-1][0]
    assert not llm_mod.credentials_available("broken")


def test_a_plugin_cannot_replace_a_built_in(installed, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    assert isinstance(llm_mod.get_provider("anthropic", "claude-haiku-5-5"), llm_mod.AnthropicProvider)
    with pytest.raises(plugins.PluginError, match="built-in"):
        plugins.factory("ocrmd.engines", "apple_vision")


def test_the_plugins_command_lists_each_group(installed):
    from ocrmd.cli import app
    out = CliRunner().invoke(app, ["plugins"])
    assert out.exit_code == 0, out.output
    assert "ocrmd.engines" in out.output and "echo" in out.output and "failed to import" in out.output
    data = json.loads(CliRunner().invoke(app, ["plugins", "--json"]).output)
    assert data["api"] == plugins.PLUGIN_API and set(data["groups"]) == set(plugins.GROUPS)


def test_with_nothing_installed_the_report_is_empty_not_an_error():
    plugins.clear_cache()
    rep = plugins.report()
    assert set(rep) == set(plugins.GROUPS)
    assert all(p["dist"] != "ocrmd-testplugin" for rows in rep.values() for p in rows)
