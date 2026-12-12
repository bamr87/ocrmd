"""Plugins — what another installed package adds to ocrmd, through Python entry points.

ocrmd reads every page twice and diffs the readings; which engines and which model do the reading is
the part people most want to change, and the part least worth forking the repository for. Three
entry-point groups are the extension API (ADR 0003, PRD FR8), each one contract:

    ocrmd.engines    a local OCR engine (transcription A). The entry point is a class or factory,
                     called as `factory(languages=list[str] | None, min_side=int)`, returning an object
                     with `name` (equal to the entry-point name), `version() -> str` and
                     `lines(bgr) -> list[ocrmd.ocr.Block]` (normalised [x, y, w, h] boxes, top-left
                     origin, confidence 0-1). An optional `available() -> bool` on the factory says
                     whether its runtime (a binary, model files) is present.
    ocrmd.providers  a vision-model provider (transcription B). Called as `factory(model, timeout=,
                     max_retries=, effort=)`, returning an object with `name`, `model` and
                     `transcribe(image_bgr, ocr_hint, hint=None, focus=None) -> ocrmd.llm.LLMResult`,
                     raising `LLMUnavailable` for a service failure and `LLMPageError` for one page.
                     Optional on the factory: `default_model` (asked when no `--model` is given),
                     `credentials_available() -> bool`. Optional on the provider: `read_region`,
                     `read_handwriting`, `complete_json` — each feature that needs one checks for it.
    ocrmd.sinks      a destination (ocrmd/sinks.py): constructed with the `Settings`, with `name`,
                     `describe()` and `send(envelope, options)`.

Three rules hold for all of them, because a package someone installs must not change what ocrmd does
without being asked to:

- **Opt-in.** A plugin engine runs only when it is named in `ocr_engines`, a provider only when it is
  the `provider`. Installing one changes nothing about the default engine set — otherwise every page
  would look stale (`ocr@N:<engines>` flips) and be re-read by an engine nobody had measured.
- **Built-ins win.** An entry point that takes a built-in's name (`anthropic`, `apple_vision`, …) is
  reported and never loaded: no package can quietly replace the default provider.
- **A broken plugin is reported, not raised.** `ocrmd plugins` and `ocrmd doctor` list what failed and
  why; nothing else is affected unless the broken plugin is the one the settings name.

Nothing here is imported until it is used: discovery reads package metadata only, and `load` imports
one entry point when a setting names it.
"""
from __future__ import annotations
import logging
from dataclasses import asdict, dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import Any

log = logging.getLogger("ocrmd.plugins")

PLUGIN_API = 1               # bumped only on a breaking change to a contract above; additions do not bump it
GROUPS = {
    "ocrmd.engines": "local OCR engines (transcription A)",
    "ocrmd.providers": "vision-model providers (transcription B)",
    "ocrmd.sinks": "destinations a page can be sent to",
}
BUILTIN = {
    "ocrmd.engines": ("apple_vision", "rapidocr", "tesseract"),
    "ocrmd.providers": ("anthropic", "xai", "local"),
    "ocrmd.sinks": (),
}
REQUIRED = {"ocrmd.engines": ("lines", "version"), "ocrmd.providers": ("transcribe",)}


class PluginError(RuntimeError):
    """A plugin the settings name could not be loaded, or does not keep its group's contract."""


@dataclass
class Plugin:
    group: str
    name: str
    value: str                       # `module:attr`, as the package declared it
    dist: str | None = None          # the distribution that declares it
    version: str | None = None
    error: str | None = None         # why it cannot be used; None = it can

    @property
    def ok(self) -> bool:
        return self.error is None

    def as_dict(self) -> dict:
        return asdict(self) | {"ok": self.ok}


_loaded: dict[tuple[str, str], Any] = {}


def _entry_points(group: str) -> list[EntryPoint]:
    try:
        eps = entry_points(group=group)
    except Exception as e:                       # an odd metadata backend must not take ocrmd down
        log.warning("cannot read entry points for %s: %s", group, e)
        return []
    seen: dict[str, EntryPoint] = {}
    for ep in sorted(eps, key=lambda e: e.name):
        seen.setdefault(ep.name, ep)              # the first on sys.path wins, as importlib resolves it
    return list(seen.values())


def _plugin(group: str, ep: EntryPoint) -> Plugin:
    dist = getattr(ep, "dist", None)
    p = Plugin(group, ep.name, ep.value, getattr(dist, "name", None), getattr(dist, "version", None))
    if ep.name in BUILTIN.get(group, ()):
        p.error = f"takes the name of a built-in {group.split('.')[1][:-1]}; ignored (built-ins win)"
    return p


def discover(group: str, load: bool = False) -> list[Plugin]:
    """Every entry point in `group`. With `load`, each is imported and checked against its contract,
    and the reason it cannot be used goes in `error` — for `ocrmd plugins`, never for a scan."""
    if group not in GROUPS:
        raise ValueError(f"unknown plugin group {group!r} (choose from {', '.join(GROUPS)})")
    out = []
    for ep in _entry_points(group):
        p = _plugin(group, ep)
        if load and p.ok:
            try:
                factory = _load(group, ep)
                if group == "ocrmd.engines" and not _available(factory):
                    p.error = "installed, but reports its runtime unavailable (available() is false)"
            except PluginError as e:
                p.error = str(e)
        out.append(p)
    return out


def names(group: str) -> list[str]:
    """The usable names in `group`, without importing anything."""
    return [p.name for p in discover(group) if p.ok]


def _load(group: str, ep: EntryPoint):
    key = (group, ep.name)
    if key not in _loaded:
        try:
            obj = ep.load()
        except Exception as e:
            raise PluginError(f"{group} plugin {ep.name!r} ({ep.value}) failed to import: {type(e).__name__}: {e}") from e
        missing = [a for a in REQUIRED.get(group, ()) if not callable(getattr(obj, a, None))] if isinstance(obj, type) else []
        if missing:
            raise PluginError(f"{group} plugin {ep.name!r} does not keep the contract: no {', '.join(missing)}()")
        if not callable(obj):
            raise PluginError(f"{group} plugin {ep.name!r} is not a class or factory")
        _loaded[key] = obj
    return _loaded[key]


def factory(group: str, name: str):
    """The entry point `name` in `group`, imported. Raises `PluginError` saying why it cannot be used."""
    for ep in _entry_points(group):
        if ep.name == name:
            p = _plugin(group, ep)
            if not p.ok:
                raise PluginError(f"{group} plugin {name!r} {p.error}")
            return _load(group, ep)
    raise PluginError(f"no {group} plugin named {name!r}" + (f" (installed: {', '.join(n)})" if (n := names(group)) else ""))


def _available(fac) -> bool:
    check = getattr(fac, "available", None)
    if not callable(check):
        return True
    try:
        return bool(check())
    except Exception as e:
        log.warning("plugin availability check failed: %s", e)
        return False


def make(group: str, name: str, *args, **kwargs):
    """Construct plugin `name` and check what it built against the contract (`REQUIRED`, and an engine's
    `name` equal to its entry point — the name is the engine's identity in the OCR stage version)."""
    fac = factory(group, name)
    if group == "ocrmd.engines" and not _available(fac):
        raise PluginError(f"ocrmd.engines plugin {name!r} is installed but reports its runtime unavailable")
    obj = fac(*args, **kwargs)
    missing = [a for a in REQUIRED.get(group, ()) if not callable(getattr(obj, a, None))]
    if missing:
        raise PluginError(f"{group} plugin {name!r} built an object with no {', '.join(missing)}()")
    if group == "ocrmd.engines" and getattr(obj, "name", None) != name:
        raise PluginError(f"ocrmd.engines plugin {name!r} built an engine named {getattr(obj, 'name', None)!r}; "
                          "the two must match")
    return obj


def report() -> dict[str, list[dict]]:
    """Every group, every entry point, loaded and checked: what `ocrmd plugins` and the doctor show."""
    return {g: [p.as_dict() for p in discover(g, load=True)] for g in GROUPS}


def clear_cache() -> None:
    """Forget imported entry points (tests install and remove plugins between cases)."""
    _loaded.clear()
