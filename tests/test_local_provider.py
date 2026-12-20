"""The `local` provider: a vision model on a server the operator runs, reached over OpenAI's chat-completions
API (PRD FR4). Tested against a real HTTP server in-process that speaks that API, so the request on the wire,
the error taxonomy and the page that comes out are all the code's own; only the model is canned."""
from __future__ import annotations
import json, socket, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest

from conftest import needs_vision, on_desk, text_page
from ocrmd import llm as llm_mod, pipeline, render
from ocrmd.llm import LLMPageError, LLMUnavailable
from ocrmd.ocr import available_engine
from ocrmd.session import make_provider, provider_model
from ocrmd.web.health import doctor_report

needs_ocr = pytest.mark.skipif(available_engine() is None, reason="no local OCR engine")
LINES = ["the quick brown fox jumps over the lazy dog"] * 6 + ["invoice total 44.60 paid"]


class FakeServer:
    """`GET /v1/models` and `POST /v1/chat/completions`, answering from a queue of (status, body)."""

    def __init__(self, models=("qwen3-vl:8b",)):
        self.models, self.requests, self.replies = list(models), [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status: int, body: dict):
                raw = json.dumps(body).encode()
                self.send_response(status); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/v1/models":
                    return self._send(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in outer.models]})
                self._send(404, {"error": "no such path"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                status, reply = outer.replies.pop(0) if outer.replies else (500, {"error": "no reply queued"})
                self._send(status, reply)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def answer(self, content: str, finish: str = "stop", status: int = 200):
        self.replies.append((status, {"id": "chatcmpl-1", "model": self.models[0], "object": "chat.completion",
                                      "choices": [{"index": 0, "finish_reason": finish,
                                                   "message": {"role": "assistant", "content": content}}],
                                      "usage": {"prompt_tokens": 2600, "completion_tokens": 120}}))

    def transcription(self, markdown: str, **extra):
        self.answer(json.dumps({"kind": "book_page", "markdown": markdown, "legible": True, **extra}))


@pytest.fixture
def server():
    srv = FakeServer()
    yield srv
    srv.httpd.shutdown()


def _closed_port() -> int:
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


def test_the_request_is_self_contained_bounded_and_deterministic(monkeypatch):
    """No `$ref` for a grammar compiler to drop, `kind` an enum, side fields capped, `markdown` never capped."""
    monkeypatch.delenv(llm_mod.LOCAL_KEY_ENV, raising=False)
    p = llm_mod.LocalProvider("qwen3-vl:8b", base_url="http://127.0.0.1:11434/v1/")
    assert p.endpoint == "http://127.0.0.1:11434/v1/chat/completions" and "Authorization" not in p._headers()
    body = p.request_body(np.zeros((20, 20, 3), np.uint8), "draft", llm_mod.PageHint(prev_page_label="3"))
    sch = body["response_format"]["json_schema"]["schema"]
    assert "$ref" not in json.dumps(sch) and "$defs" not in sch and body["response_format"]["json_schema"]["strict"]
    assert sch["properties"]["kind"]["enum"] == llm_mod.KINDS and "maxLength" not in sch["properties"]["markdown"]
    notes = next(a for a in sch["properties"]["notes"]["anyOf"] if a["type"] == "string")
    assert notes["maxLength"] == llm_mod.LOCAL_BOUNDS["notes"]
    assert sch["properties"]["uncertain"]["maxItems"] == llm_mod.LOCAL_MAX_ITEMS["uncertain"]
    assert sch["properties"]["uncertain"]["items"]["properties"]["text"]["maxLength"] == llm_mod.LOCAL_BOUNDS["text"]
    assert body["temperature"] == 0 and body["model"] == "qwen3-vl:8b"
    assert body["messages"][1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "$ref" in json.dumps(llm_mod.TRANSCRIPTION_SCHEMA), "the hosted providers' schema is untouched"
    monkeypatch.setenv(llm_mod.LOCAL_KEY_ENV, "proxy-key")
    assert llm_mod.LocalProvider("m")._headers()["Authorization"] == "Bearer proxy-key"


def test_an_answer_is_unwrapped_from_a_fence_or_a_reasoning_block():
    assert llm_mod.json_text('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert llm_mod.json_text('<think>which way up?</think>\n{"a": 1}') == '{"a": 1}'
    assert llm_mod.json_text(' {"a": 1} ') == '{"a": 1}'


def test_another_provider_left_on_the_default_model_asks_its_own(root):
    root.local_model, root.xai_model = "qwen3-vl:8b", "grok-4"
    assert provider_model(root, "local", root.model) == "qwen3-vl:8b"
    assert provider_model(root, "xai", root.model) == "grok-4"
    assert provider_model(root, "anthropic", root.model) == root.model
    assert provider_model(root, "local", "gemma3:12b") == "gemma3:12b"          # named on the command line


def _read_by_local_model(root, store, server):
    """Ingest a page, read it with local OCR, then with the local model, which disagrees on one digit."""
    root.provider, root.local_url, root.local_model = "local", server.url, "qwen3-vl:8b"
    pid = pipeline.ingest_frame(root, store, on_desk(text_page(LINES)), "book", "test").pages[0]
    prov = make_provider(root, False, "local", root.model)
    assert isinstance(prov, llm_mod.LocalProvider) and prov.model == "qwen3-vl:8b"
    server.transcription("\n\n".join(LINES[:-1] + ["invoice total 44.80 paid"]), page_number="7")
    r = pipeline.run_page(root, store, store.page(pid), prov, "book")
    return r, *render.read_page(r.path)


@needs_ocr
def test_a_page_is_read_by_a_local_model_and_reconciled_like_any_other(root, store, server):
    """The whole path on any engine: ingest, local OCR, the local model's reading over the wire, reconcile."""
    r, fm, body = _read_by_local_model(root, store, server)
    assert fm["llm"]["provider"] == "local" and fm["llm"]["model"] == "qwen3-vl:8b" and fm["page_label"] == "7"
    assert r.status in ("verified", "flagged") and "invoice total" in body
    req = server.requests[0]
    assert req["path"] == "/v1/chat/completions" and req["body"]["temperature"] == 0
    assert "Local OCR draft" in req["body"]["messages"][1]["content"][-1]["text"]


@needs_vision
@needs_ocr
def test_a_digit_the_local_model_reads_differently_is_flagged_not_resolved(root, store, server):
    """The contract does not loosen because the model is small. Asserts Vision's reading of the synthetic
    page (44.60); RapidOCR reads that line differently and leaves nothing to flag (see `needs_vision`)."""
    r, _fm, body = _read_by_local_model(root, store, server)
    assert r.status == "flagged" and "==[44.80]==" in body


def test_a_server_that_is_not_running_means_ocr_only_at_once(root):
    root.local_url = f"http://127.0.0.1:{_closed_port()}/v1"
    said: list[tuple[str, str]] = []
    assert make_provider(root, False, "local", root.model, lambda m, lvl="info": said.append((m, lvl))) is None
    assert said and said[0][1] == "warn" and "no model server answers" in said[0][0]


def test_a_model_the_server_does_not_list_is_named_and_the_run_carries_on(root, server):
    root.local_url, root.local_model = server.url, "gemma3:12b"
    said: list[str] = []
    prov = make_provider(root, False, "local", root.model, lambda m, lvl="info": said.append(m))
    assert prov is not None and any("does not list gemma3:12b" in m for m in said)
    server.replies.append((404, {"error": {"message": 'model "gemma3:12b" not found, try pulling it first'}}))
    with pytest.raises(LLMUnavailable, match="does not serve gemma3:12b"):       # a service failure: degrades a scan
        prov.transcribe(np.zeros((20, 20, 3), np.uint8), "")


def test_a_runaway_or_malformed_answer_fails_the_page_not_the_service(server):
    prov = llm_mod.LocalProvider("qwen3-vl:8b", base_url=server.url, max_retries=0)
    img = np.zeros((20, 20, 3), np.uint8)
    server.answer('{"kind": "book_page", "markdown": "text", "notes": "The text is not in a different', finish="length")
    with pytest.raises(LLMPageError, match="truncated"):
        prov.transcribe(img, "")
    server.answer("I cannot help with that.")
    with pytest.raises(LLMPageError):
        prov.transcribe(img, "")
    server.answer('```json\n{"kind": "book_page", "markdown": "fenced but fine"}\n```')
    assert prov.transcribe(img, "").transcription.markdown == "fenced but fine"


def test_a_region_and_a_structured_question_go_to_the_local_model_too(server):
    prov = llm_mod.LocalProvider("qwen3-vl:8b", base_url=server.url)
    server.answer("Theorem 4.2")
    assert prov.read_region(np.zeros((20, 20, 3), np.uint8), "Thcorem 4.2") == "Theorem 4.2"
    assert "Thcorem 4.2" in server.requests[-1]["body"]["messages"][1]["content"][1]["text"]
    assert "response_format" not in server.requests[-1]["body"]            # one short string, no schema
    server.answer('{"terms": ["gutter"]}')
    res = prov.complete_json("system", "list the terms", {"type": "object", "properties": {"terms": {"type": "array"}}})
    assert res.data == {"terms": ["gutter"]} and res.provider == "local" and res.usage["input_tokens"] == 2600


def test_the_doctor_says_where_page_images_go(root, store, server):
    root.provider, root.local_url, root.local_model = "local", server.url, "qwen3-vl:8b"
    loc = doctor_report(root, store, probe_cameras=False)["local"]
    assert loc["reachable"] and loc["has_model"] and loc["loopback"] and loc["host"] == server.url.split("/")[2]
    root.provider = "anthropic"
    assert doctor_report(root, store, probe_cameras=False)["local"] is None          # not probed when not in use
    assert not llm_mod.is_loopback("http://gpu-box.lan:11434/v1") and llm_mod.is_loopback("http://localhost:1234/v1")
    down = llm_mod.probe_local(f"http://127.0.0.1:{_closed_port()}/v1", "m", timeout=1)
    assert not down["reachable"] and down["error"]
