"""The Gemini embedding child: protocol, idle stop, and where the client is imported."""

from __future__ import annotations

import inspect
import json
from io import StringIO

from zettel.embedding_worker import ProcessEmbeddings, WorkerStatus, serve
from zettel.index import _GeminiChromaEF


class _Proc:
    def __init__(self) -> None:
        self.terminated = False

    def poll(self) -> int | None:
        return 0 if self.terminated else None

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        return 0


def test_idle_stops_when_quiet_and_not_during_a_call():
    worker = ProcessEmbeddings("m", None, idle_seconds=3600)
    proc = _Proc()
    worker._proc = proc
    worker._generation = 3
    worker._on_idle(3)
    assert proc.terminated

    proc.terminated = False
    worker._proc = proc
    worker._in_flight = 1
    worker._generation = 4
    worker._on_idle(4)
    assert not proc.terminated

    worker._on_idle(3)
    assert not proc.terminated


def test_ensure_closes_a_dead_child_before_respawning(monkeypatch):
    closed: list[object] = []
    spawned: list[_Proc] = []

    class _Dead(_Proc):
        def poll(self) -> int | None:
            return 1

    def fake_popen(*_args, **_kwargs):
        proc = _Proc()
        spawned.append(proc)
        return proc

    import zettel.embedding_worker as worker_mod

    monkeypatch.setattr(worker_mod, "_close_handle", closed.append)
    monkeypatch.setattr(worker_mod, "_assign_job", lambda _proc: None)

    worker = ProcessEmbeddings("m", None, popen=fake_popen)
    dead = _Dead()
    job = object()
    worker._proc = dead
    worker._job = job
    worker._ensure()

    assert closed == [job]
    assert worker._proc is spawned[0]
    assert worker._job is None


def test_serve_returns_vectors_and_the_provider_status():
    class _Emb:
        def embed_documents(self, texts, task_type=None):
            assert task_type == "RETRIEVAL_QUERY"
            return [[1.0, 0.0] for _ in texts]

        def embed_query(self, text):
            error = type("Boom", (Exception,), {})("quota")
            error.code = 429
            raise error

    request = {"id": 7, "op": "embed_documents", "texts": ["a"], "task_type": "RETRIEVAL_QUERY"}
    stdout = StringIO()
    serve(_Emb(), StringIO(json.dumps(request) + "\n"), stdout)
    assert json.loads(stdout.getvalue()) == {"id": 7, "vectors": [[1.0, 0.0]]}

    stdout = StringIO()
    serve(_Emb(), StringIO(json.dumps({"id": 8, "op": "embed_query", "text": "q"}) + "\n"), stdout)
    assert json.loads(stdout.getvalue())["error"]["status"] == 429


def test_worker_status_is_a_transient_embedding_error():
    assert _GeminiChromaEF._is_transient(WorkerStatus(429, "quota"))
    assert not _GeminiChromaEF._is_transient(WorkerStatus(400, "bad"))


def test_gemini_adapter_does_not_import_the_langchain_client():
    import zettel.embedding_worker as worker

    assert "langchain_google_genai" not in inspect.getsource(_GeminiChromaEF)
    assert "langchain_google_genai" in inspect.getsource(worker.main)
    assert "langchain_google_genai" not in inspect.getsource(worker.gemini_embeddings)
