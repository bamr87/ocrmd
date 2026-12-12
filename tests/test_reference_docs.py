"""docs/reference/ is generated from the CLI and the Settings model (tools/gen_reference.py); a command, option
or setting added without regenerating it fails here. The generator runs in its own process because it imports
`ocrmd.cli` against pure defaults, which must not disturb the settings the rest of the suite patches."""
import subprocess, sys
from pathlib import Path
import pytest

GEN = Path(__file__).resolve().parent.parent / "tools" / "gen_reference.py"


def test_the_generated_reference_matches_the_code():
    r = subprocess.run([sys.executable, str(GEN), "--check"], capture_output=True, text=True, timeout=300)
    if r.returncode == 2:   # the generator could not import ocrmd in this interpreter
        pytest.skip(r.stderr.strip())
    assert r.returncode == 0, r.stderr + "\nregenerate with: python3 tools/gen_reference.py --write"


def _generator():
    """The generator as a module. Importing it is safe: only `main()` imports ocrmd and swaps its settings."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen_reference", GEN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_openapi_document_does_not_depend_on_the_fastapi_release():
    """FastAPI 0.167 added `format: binary` beside `contentMediaType` on an upload (#51); both say the same thing."""
    norm = _generator().normalise_openapi
    upload = lambda **extra: {"paths": {"/x": {"post": {"requestBody": {"content": {"multipart/form-data": {"schema": {
        "properties": {"file": {"type": "string", **extra, "contentMediaType": "application/octet-stream"}}}}}}}}}}
    newer, older = upload(format="binary"), upload()
    assert norm(newer) == norm(older) == older
    assert "format" in newer["paths"]["/x"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"][
        "properties"]["file"], "the normaliser works on a copy"
    alone = {"type": "string", "format": "binary"}            # the only statement of the type: kept
    assert norm({"items": [alone]}) == {"items": [alone]}
    other = {"type": "string", "format": "date-time", "contentMediaType": "text/plain"}   # not ours to drop
    assert norm(other) == other
