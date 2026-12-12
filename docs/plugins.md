# Plugins

> How another Python package adds an OCR engine, a vision-model provider or a destination to ocrmd through entry points, the contract each must keep, and the three rules that keep a plugin from changing what ocrmd does unasked.

ocrmd reads every page twice, once with local OCR engines and once with a vision model, and diffs the two readings. Which engines and which model do the reading is what people most often want to change, so those are the seams a separate package can plug into, without forking ocrmd. The decision and its trade-offs are in [ADR 0003](adr/0003-plugin-entry-points.md).

| Entry-point group | Adds | Used when |
| --- | --- | --- |
| `ocrmd.engines` | a local OCR engine (transcription A) | `ocr_engines` names it |
| `ocrmd.providers` | a vision-model provider (transcription B) | `provider` names it |
| `ocrmd.sinks` | a destination a page can be sent to ([integrations](integrations.md)) | it is installed |

`ocrmd plugins` lists everything installed in the three groups. It imports and checks each entry point and says why any of them cannot be used; `ocrmd plugins --json` gives the same report as data. `ocrmd doctor` and the web UI's Settings → Doctor show a one-line summary.

## The three rules

- **Opt-in.** Installing a plugin engine changes nothing until `ocr_engines` names it. The automatic engine set is always the built-ins (Apple Vision, RapidOCR, Tesseract). The OCR stage version `ocr@N:<engines>` names the engine set, so an engine that joined on install would make every page look stale, and it would be re-read by an engine nobody had measured. A plugin provider is used only when it is `provider`.
- **Built-ins win.** An entry point named `anthropic`, `xai`, `local`, `apple_vision`, `rapidocr` or `tesseract` is reported and never loaded. No package can quietly replace the default reading.
- **A broken plugin is reported, not raised.** An entry point that fails to import, or builds something that breaks its contract, shows up in `ocrmd plugins` with the reason. If the settings name it, a scan runs OCR-only (a provider) or the OCR stage reports no engine (an engine). Nothing else is affected.

The cross-check does not loosen for a plugin. An engine's reading is voted and diffed like Apple Vision's. A provider's answer is a `Transcription`, diffed against local OCR like Claude's, and digits are never auto-resolved. Measure an engine before you trust it: `ocrmd ocr-bench --compare` scores every installed engine, plugins included, against the model transcriptions already in your store.

## An OCR engine

The entry point is a class or factory. ocrmd calls it as `factory(languages=list[str] | None, min_side=int)` and expects an object with:

- `name`: a string equal to the entry-point name. It is the engine's identity in the OCR stage version and on every `Block`.
- `version() -> str`: for example `"myengine@1.4.2"`. It is recorded on every page the engine reads. Change it when the engine's output would change.
- `lines(bgr: numpy.ndarray) -> list[ocrmd.ocr.Block]`: one `Block` per line. Each has `text`, a `confidence` from 0 to 1, a `bbox` of `[x, y, w, h]` normalised to 0–1 with the origin at the top left, and `engine=name`. Return them in reading order; ocrmd sorts them again by position.

An optional `available() -> bool` on the factory says whether the engine's runtime (a binary, model weights) is present. One that returns `False` is listed as unavailable and refused if named.

Keep the constructor cheap and load models on the first `lines()` call. ocrmd builds the engine set every time it computes the OCR stage version, and that happens far more often than a page is read. `ocrmd.ocr.upscale_for_ocr(bgr, min_side)` is the preparation the built-in engines use, and you can use it too.

```python
# src/ocrmd_myengine/__init__.py
from ocrmd.ocr import Block, upscale_for_ocr


class MyEngine:
    name = "myengine"
    _model = None

    def __init__(self, languages=None, min_side=1400):
        self.languages, self.min_side = languages, min_side

    @staticmethod
    def available() -> bool:
        import importlib.util
        return importlib.util.find_spec("myengine_runtime") is not None

    def version(self) -> str:
        from importlib.metadata import version
        return f"myengine@{version('myengine-runtime')}"

    def lines(self, bgr):
        if MyEngine._model is None:                     # heavy: once, on first use
            import myengine_runtime
            MyEngine._model = myengine_runtime.load()
        img = upscale_for_ocr(bgr, self.min_side)
        h, w = img.shape[:2]
        return [Block(text=t, confidence=c, bbox=[x0 / w, y0 / h, (x1 - x0) / w, (y1 - y0) / h], engine=self.name)
                for t, c, (x0, y0, x1, y1) in MyEngine._model.read(img)]
```

```toml
# pyproject.toml
[project]
name = "ocrmd-myengine"
dependencies = ["ocrmd>=0.4", "myengine-runtime"]

[project.entry-points."ocrmd.engines"]
myengine = "ocrmd_myengine:MyEngine"
```

Then:

```sh
pip install ocrmd-myengine
ocrmd plugins                                        # myengine  ocrmd-myengine 0.1.0  (ocrmd_myengine:MyEngine)
ocrmd ocr-bench --engines apple_vision+myengine      # measure it against your store first
OCRMD_OCR_ENGINES=apple_vision,myengine ocrmd verify --doc mybook
```

The first engine named is the primary. The others vote on its lines, fill lines it missed and swap lines it read badly (ARCHITECTURE.md §7). Changing the engine set changes the OCR stage version, and `ocrmd verify` re-reads pages at no cost.

## A vision-model provider

The entry point is a class or factory. ocrmd calls it as `factory(model, timeout=float, max_retries=int, effort=str)` and expects an object with `name`, `model`, and:

- `transcribe(image_bgr, ocr_hint, hint=None, focus=None) -> ocrmd.llm.LLMResult`, whose `transcription` is an `ocrmd.llm.Transcription`. `hint` is an `ocrmd.llm.PageHint`: where the page sits in the document. `focus` is an `ocrmd.llm.FocusViews`, with extra exposures of the same page, or `None`.
- Failures are raised in two families, because a scan reacts differently to each. `ocrmd.llm.LLMUnavailable` means the service cannot be used (auth, network, quota, model not served); after `llm_failure_limit` of them in a row the scan carries on OCR-only. `ocrmd.llm.LLMPageError` means this page failed (refusal, schema mismatch, a truncated answer); it is recorded on the page and the scan moves on.

Use ocrmd's own prompt and schema rather than writing new ones. `ocrmd.llm.SYSTEM` carries the Markdown dialect and the anti-fabrication rule. `ocrmd.llm.TRANSCRIPTION_SCHEMA` is the strict JSON schema, `ocrmd.llm.user_text(ocr_hint, hint, focus)` the user turn, and `ocrmd.llm.parse_transcription(text)` validates an answer, raising `LLMPageError` when it does not fit. A provider that follows those inherits the rule that unreadable text is never invented. A server that speaks OpenAI's chat-completions API needs no plugin at all: use `provider = "local"` ([setup](setup.md)).

Optional, on the factory: `default_model`, the model asked when no `--model` is given, and `credentials_available() -> bool`, which `ocrmd doctor` and the scan check before they send anything. Optional, on the provider: `read_region(image_bgr, ocr_hint="", question=None) -> str` (drag-a-box region reads), `read_handwriting(image_bgr) -> str` (annotation sync) and `complete_json(system, user, schema, max_tokens=4000, image_bgr=None) -> ocrmd.llm.JsonResult` (`ocrmd etl`). Each feature that needs one checks for it, and says so when it is missing.

```toml
[project.entry-points."ocrmd.providers"]
myvision = "ocrmd_myvision:MyVisionProvider"
```

```sh
OCRMD_PROVIDER=myvision ocrmd verify --doc mybook
```

## A destination

The `ocrmd.sinks` group predates the other two and is unchanged. Its contract, and the HTTP receivers that need no code, are in [integrations](integrations.md) and [`ocrmd/sinks.py`](../ocrmd/sinks.py).

## Testing a plugin

ocrmd's own tests install a real plugin without pip. They write a module and a `.dist-info` directory holding `METADATA` and `entry_points.txt` into a temporary directory, put it on `sys.path`, and run pages through the pipeline with it ([tests/test_plugins.py](../tests/test_plugins.py)). Use the same fixtures for a plugin's own suite: `text_page` and `on_desk` draw synthetic pages, and `ocrmd.pipeline.run_page` takes a page all the way to its Markdown file.

## Stability

`ocrmd.plugins.PLUGIN_API` (currently `1`) changes only when a contract above changes in a way that breaks an existing plugin, and the changelog says so. Adding an optional attribute or method does not change it. The names a plugin imports are part of that contract: `ocrmd.ocr.Block`, `ocrmd.ocr.upscale_for_ocr`, and from `ocrmd.llm` `LLMResult`, `Transcription`, `PageHint`, `FocusViews`, `JsonResult`, `LLMUnavailable`, `LLMPageError`, `SYSTEM`, `TRANSCRIPTION_SCHEMA`, `user_text` and `parse_transcription`.
