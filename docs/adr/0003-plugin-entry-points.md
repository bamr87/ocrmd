# ADR 0003 — Engines and vision providers are pluggable through entry points

- **Status**: proposed
- **Date**: 2026-12-12
- **Deciders**: the maintainer (on merge); proposed by an AI agent at the maintainer's request
- **Related**: [docs/plugins.md](../plugins.md), [ARCHITECTURE.md §7](../ARCHITECTURE.md#7-local-ocr-transcription-a) and [§8](../ARCHITECTURE.md#8-llm-pass-transcription-b--structure), [constitution §1](../constitution.md#1-missions), feature OCRMD-014, PRD FR8; issues #35, #36, #37

## Context

The maintainer asked for ocrmd to grow from one tool into a framework and platform. The constitution's direction says the same: "the ultimate open home for all things document digitization — data, tools, resources", for archivists, librarians, scholars and practitioners. Those people bring their own engines. Surya, docTR, PaddleOCR-VL, Docling, olmOCR and a dozen hosted vision APIs all read pages, and each has a constituency. Three open issues already propose adding heavy ones: a local VLM (#35), Docling or Marker on digital PDFs (#36), and a table-structure model (#37).

The forces:

- **The cross-check is the product.** Every page is read by local OCR and by a vision model, and the two are diffed. What reads the page is exactly the part people want to change, and the part least worth forking the repository for.
- **The heavy dependencies don't belong in ocrmd's own install.** Docling and Marker pull in torch and hundreds of megabytes of models. #36 itself says to "depend on a pinned extra, never vendor".
- **Installing a package must not change what ocrmd does.** The OCR stage version `ocr@N:<engines>` names the engine set. If a newly installed engine joined the automatic set, every page would look stale and be re-read by an engine nobody had measured. If a package could register a provider called `anthropic`, it could silently take over the default reading.
- **A precedent already exists.** Destinations have been pluggable through the `ocrmd.sinks` entry-point group since 0.2, and that has cost nothing.

## Decision

1. **Three entry-point groups are ocrmd's extension API**: `ocrmd.engines` (a local OCR engine), `ocrmd.providers` (a vision-model provider) and the existing `ocrmd.sinks` (a destination). Each has one contract, written in [`ocrmd/plugins.py`](../../ocrmd/plugins.py) and [docs/plugins.md](../plugins.md). An engine has `name`, `version()` and `lines(bgr) -> list[Block]`. A provider has `name`, `model` and `transcribe(...) -> LLMResult`, and raises `LLMUnavailable` or `LLMPageError`. `PLUGIN_API = 1` is bumped only by a breaking change to a contract; additions are optional attributes that features check for.
2. **Plugins are opt-in.** A plugin engine runs only when `ocr_engines` names it, and a plugin provider only when it is `provider`. The automatic engine set stays the built-ins.
3. **Built-ins win.** An entry point that takes a built-in's name is reported and never loaded.
4. **A broken plugin is reported, not raised.** `ocrmd plugins` (and `doctor`, CLI and web) imports every entry point, checks it against its contract and says why one cannot be used. A scan whose settings name a broken provider runs OCR-only with that reason, the same way it degrades for a provider that is down. Nothing else is affected.
5. **Discovery reads metadata only.** Nothing is imported until a setting names it, or until `ocrmd plugins` is asked.
6. `ocr-bench --compare` measures plugin engines next to the built-ins, so an engine is measured before it is trusted.

The reconcile contract does not move. A plugin engine's reading is voted and diffed like Apple Vision's. A plugin provider's answer is a `Transcription`, diffed like Claude's, with digits never auto-resolved.

## Consequences

**Positive**

- #36 and #37 can ship as separate packages (`ocrmd-docling`, a table-structure engine) with their own heavy dependencies, without ocrmd vendoring or depending on them. #35 shipped in-tree as `provider = "local"`, because one OpenAI-compatible client reaches every local server.
- A new hosted vision API is a small package, not a fork.
- What is installed, and what is broken, is visible in one command.

**Negative**

- The contracts are now public. `Block`, `LLMResult`, `Transcription`, `PageHint`, `FocusViews` and the error classes can no longer be renamed or reshaped freely. A breaking change means bumping `PLUGIN_API` and saying so in the changelog.
- Code ocrmd does not test runs inside the pipeline. The opt-in rule and the contract checks limit the damage, and the cross-check still diffs whatever a plugin reads, but a plugin that fabricates text is caught only as well as any model is: by the diff.
- An engine's constructor runs every time the OCR stage version is computed (`pipeline.ocr_version`), so a plugin must load its models lazily. docs/plugins.md says so.

## Alternatives considered

- **A `plugins = ["module:attr"]` setting** that imports by path. It works without packaging, but it moves trust decisions into a config file that can arrive with a project directory. Entry points need a deliberate `pip install`.
- **Folding each engine into ocrmd behind an extra** (`ocrmd[docling]`). That suits one or two engines, but every one adds CI weight, version pins and maintenance here. Extras remain the right home for the engines ocrmd itself measures and recommends (RapidOCR).
- **A generic hook system** (pluggy). It is more general than these three seams need, and the seams are where ocrmd actually varies.

## Supersedes / Superseded by

- Supersedes: none
- Superseded by: none
