# Setup

> What a working install needs beyond `pip install`: macOS camera permission, Claude credentials and which models they reach, the local OCR engines, and where settings come from.

The install commands are in the README's [Quick start](../README.md#quick-start). This page covers what they assume.

## Camera, credentials and engines

**Camera permission:** macOS must authorize the app that runs `ocrmd` (Terminal, iTerm, VS Code…): System Settings → Privacy & Security → Camera. `ocrmd doctor` tells you if it's denied.

**Claude credentials** (put them in `.env` next to the project, or `~/.config/ocrmd/.env`; [`.env.example`](../.env.example) is the template, so start with `cp .env.example .env`):

| Variable | Notes |
|---|---|
| `ANTHROPIC_API_KEY` | Console API key. All models; default model is `claude-opus-5-5`. Needed for `verify --batch`. |
| `CLAUDE_CODE_OAUTH_TOKEN` | Claude Code / subscription OAuth token (`sk-ant-oat…`). Works, but as of Aug 2026 the API only serves **`claude-haiku-5-5`** to it — set `OCRMD_MODEL=claude-haiku-5-5` too. Other models return a bare 429 `Error`; ocrmd reports this as "not available to this OAuth token". |
| `ANTHROPIC_AUTH_TOKEN` | Any other bearer token; same rules as above. |
| `XAI_API_KEY` | For `--provider xai` (Grok vision; implemented against xAI's OpenAI-compatible endpoint, not exercised live here). |
| `LOCAL_LLM_API_KEY` | Optional, for `--provider local` behind a proxy that wants a bearer token. Ollama, LM Studio and llama.cpp need none (below). |

Without credentials ocrmd runs OCR-only and you can fill in the LLM pass later with `ocrmd verify`.

**A vision model on your own hardware** (`provider = "local"`, PRD FR4). The second reading can come from a model you run yourself, so page images never leave your machines. Any server that speaks OpenAI's chat-completions API works: Ollama, LM Studio, llama.cpp's `llama-server`, vLLM. With Ollama:

```sh
ollama pull qwen3-vl:8b                        # any model that reads images; ~6 GB at Q4
export OCRMD_PROVIDER=local                    # or provider = "local" in ocrmd.toml
ocrmd doctor                                   # local: http://127.0.0.1:11434/v1 answers, model qwen3-vl:8b; …
ocrmd verify --doc mybook
```

`local_url` defaults to Ollama's `http://127.0.0.1:11434/v1`. LM Studio listens on `:1234/v1` and llama.cpp on `:8080/v1`. `local_model` names the model; `--model` overrides it for one run. No key is needed. `LOCAL_LLM_API_KEY` is sent as a bearer token only when it is set, for a server behind a proxy that asks for one. `ocrmd doctor` probes the server once (`GET /models`) and says which host page images go to. A loopback URL can still be a tunnel (`ssh -L`) to another machine, so the doctor names the host rather than promising "this computer". When nothing answers, a scan runs OCR-only from the start instead of retrying every page.

The cross-check does not loosen for a smaller model. Its answer is reconciled against local OCR exactly like Claude's, and digits are never auto-resolved. A page it cannot read comes back empty and is marked `suspect`, not filled in. Three things are specific to local servers. The schema is sent with its references inlined. Its side fields (`notes`, `illegible_reason`, captions and so on) are length-capped, because without the caps an 8B model ran on in `notes` until its context was full. The temperature is pinned to 0. Give the server a context of at least 8 k tokens: a page costs about 2 k tokens in (image, instructions, the OCR draft) plus the transcription out. On Ollama that is `OLLAMA_CONTEXT_LENGTH=8192` or more.

Measured once, on 2026-12-12: `qwen3-vl:8b-instruct` (Ollama 0.40, Q4_K_M, 8 k context) read the 8 pages the four bundled `lsat-page-*` captures split into in 45 s, about 5.6 s a page with two workers. 3 pages verified at 0.96-0.99 agreement and 4 were flagged. Most flags were OCR misreads the model got right (`teat`/`test`, `fust secuon`/`first section`); some were the model's own, such as page numbers dropped from contents lines and one `370`/`378`, left unresolved as digits always are. 1 page was suspect: the cut-off half of a contents spread, which the model returned empty rather than guess at. That is one model on one small set, not a benchmark. Run `ocrmd ocr-bench` and review the flags before you trust a model on your own material.

**Local OCR engines.** On macOS Apple Vision (through pyobjc, no extra install) is the primary engine; `pip install 'ocrmd[rapidocr]'` adds RapidOCR (PP-OCR on ONNX Runtime, models fetched on first use), which is the primary engine on Linux/Windows. When two engines are installed they both read every page and *vote*: words they agree on are trusted, words they disagree on are flagged for the LLM comparison, lines one missed are filled from the other (`ocr_ensemble = false` turns this off, or set `ocr_engines = ["apple_vision"]`). Tesseract (`ocrmd[tesseract]` + the binary) is supported but measured far behind on camera images. `ocrmd ocr-bench` measures whatever is installed against the LLM transcriptions already in your store, so you can see what a change buys before trusting it.

**A phone as the camera.** `pip install 'ocrmd[mobile]'` adds QR codes for pairing (without it you type the code); then `ocrmd serve --lan` and `ocrmd pair`. The phone needs the ocrmd app from [mobile/](../mobile/README.md) and the same network as this computer — [the phone app](mobile.md) has the rest.

Page images are sent to the provider you configure; nothing else leaves the machine.

## Configuration

Every setting has a default, can be set in `ocrmd.toml` (project root) or `~/.config/ocrmd/config.toml`, and can be overridden by an `OCRMD_<KEY>` environment variable; CLI flags win over all of them. Every key, its `OCRMD_*` variable and its default is in the generated [settings reference](reference/settings.md); [ocrmd.example.toml](../ocrmd.example.toml) is a commented file to start from. Invalid values fail fast with the offending key named. `ocrmd doctor` prints the effective model/provider/focus/workers.
