"""Gemini embeddings in a child process, so the web process can drop them.

The child only turns text into vectors. It does not open Chroma. The parent
keeps the unit-norm step and the transient-error retry. One shared child per
model stays up for an hour after the last request, then the parent terminates
it. A request in flight is not interrupted.

The module's import does not load ``langchain_google_genai``. That import
happens in :func:`main`, which is the child entry point.
"""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import json
import logging
import os
import signal
import subprocess
import sys
import threading
from typing import Any

logger = logging.getLogger(__name__)

IDLE_SECONDS = 3600
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
# Linux prctl(2); not exported by the stdlib ``signal`` module.
_PR_SET_PDEATHSIG = 1

_pools: dict[tuple[str, int | None], ProcessEmbeddings] = {}
_pools_lock = threading.Lock()


class WorkerStatus(Exception):
    """A provider status code carried back from the child."""

    def __init__(self, code: int, message: str) -> None:
        self.code = code
        super().__init__(message)


class ProcessEmbeddings:
    """One child. ``embed_documents`` / ``embed_query`` match the LangChain client."""

    def __init__(
        self,
        model: str,
        dimensions: int | None,
        *,
        idle_seconds: float = IDLE_SECONDS,
        popen: Any = subprocess.Popen,
    ) -> None:
        self.model = model
        self.dimensions = dimensions
        self.idle_seconds = idle_seconds
        self._popen = popen
        self._lock = threading.Lock()
        self._proc: Any = None
        self._job: Any = None
        self._timer: threading.Timer | None = None
        self._generation = 0
        self._in_flight = 0
        self._next_id = 0

    def embed_documents(self, texts: list[str], task_type: str | None = None) -> list[list[float]]:
        payload: dict[str, Any] = {"op": "embed_documents", "texts": list(texts)}
        if task_type:
            payload["task_type"] = task_type
        return self._rpc(payload)

    def embed_query(self, text: str) -> list[float]:
        return self._rpc({"op": "embed_query", "text": text})[0]

    def _rpc(self, payload: dict[str, Any]) -> list[list[float]]:
        with self._lock:
            self._bump()
            self._in_flight += 1
            try:
                self._ensure()
                self._next_id += 1
                payload = {**payload, "id": self._next_id}
                proc = self._proc
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    self._stop_locked()
                    # Not ConnectionError: that reason collapses to "connection refused".
                    raise RuntimeError("processo de embedding encerrou")
                message = json.loads(line)
                if "error" in message:
                    err = message["error"] or {}
                    raise WorkerStatus(int(err.get("status") or 0), str(err.get("message") or ""))
                return message["vectors"]
            finally:
                self._in_flight -= 1
                if self._in_flight == 0 and self._proc is not None:
                    self._arm()

    def _ensure(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        # A dead child still holds the Windows job handle until _stop_locked.
        self._stop_locked()
        self._proc = self._spawn()

    def _spawn(self) -> Any:
        env = os.environ.copy()
        env["ZETTEL_EMBED_MODEL"] = self.model
        if self.dimensions is None:
            env.pop("ZETTEL_EMBED_DIMS", None)
        else:
            env["ZETTEL_EMBED_DIMS"] = str(self.dimensions)
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = self._popen(
            [sys.executable, "-m", "zettel.embedding_worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
            encoding="utf-8",
            bufsize=1,
            **kwargs,
        )
        self._job = _assign_job(proc)
        stderr = getattr(proc, "stderr", None)
        if stderr is not None:
            threading.Thread(target=_drain_stderr, args=(stderr,), daemon=True).start()
        return proc

    def _bump(self) -> None:
        self._generation += 1
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _arm(self) -> None:
        self._bump()
        generation = self._generation
        timer = threading.Timer(self.idle_seconds, lambda: self._on_idle(generation))
        timer.daemon = True
        timer.start()
        self._timer = timer

    def _on_idle(self, generation: int) -> None:
        """Stop the child when this arm is still the latest and nothing is running."""
        with self._lock:
            if generation != self._generation or self._in_flight:
                return
            self._stop_locked()

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        job = self._job
        self._job = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if proc is not None:
            stdin = getattr(proc, "stdin", None)
            if stdin is not None:
                with contextlib.suppress(OSError):
                    stdin.close()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if job is not None:
            _close_handle(job)


class _Handle:
    """Delegates to the process-wide child for one model and width."""

    def __init__(self, model: str, dimensions: int | None) -> None:
        self._key = (model, dimensions)

    def _pool(self) -> ProcessEmbeddings:
        with _pools_lock:
            pool = _pools.get(self._key)
            if pool is None:
                pool = ProcessEmbeddings(self._key[0], self._key[1])
                _pools[self._key] = pool
            return pool

    def embed_documents(self, texts: list[str], task_type: str | None = None) -> list[list[float]]:
        return self._pool().embed_documents(texts, task_type=task_type)

    def embed_query(self, text: str) -> list[float]:
        return self._pool().embed_query(text)


def gemini_embeddings(model: str, dimensions: int | None) -> _Handle:
    """The embeddings object Chroma holds. The child starts on the first call."""
    return _Handle(model, dimensions)


def _shutdown_pools() -> None:
    with _pools_lock:
        pools = list(_pools.values())
    for pool in pools:
        pool.stop()


atexit.register(_shutdown_pools)


def _drain_stderr(stream: Any) -> None:
    for line in stream:
        logger.debug("embedding worker: %s", line.rstrip())


def _assign_job(proc: Any) -> Any:
    """Windows: kill the child when the parent exits. Elsewhere, nothing to hold."""
    if sys.platform != "win32" or getattr(proc, "_handle", None) is None:
        return None
    try:
        return _windows_job(proc)
    except OSError:
        logger.warning("Nao foi possivel prender o processo de embedding ao job", exc_info=True)
        return None


def _windows_job(proc: Any) -> Any:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _Basic(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        )

    class _Io(ctypes.Structure):
        _fields_ = tuple(
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        )

    class _Extended(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", _Basic),
            ("IoInfo", _Io),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    info = _Extended()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    if not kernel32.SetInformationJobObject(
        job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
    ):
        _close_handle(job)
        raise ctypes.WinError(ctypes.get_last_error())
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    if not kernel32.AssignProcessToJobObject(job, proc._handle):
        _close_handle(job)
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def _close_handle(handle: Any) -> None:
    if sys.platform != "win32" or not handle:
        return
    ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)


def _row(vector: Any) -> list[float]:
    return [float(item) for item in vector]


def _exception_status(exc: BaseException) -> int | None:
    seen: BaseException | None = exc
    while seen is not None:
        code = getattr(seen, "code", None)
        if isinstance(code, int) and 100 <= code <= 599:
            return code
        seen = seen.__cause__
    return None


def serve(client: Any, stdin: Any, stdout: Any) -> None:
    """Read one JSON request per line and write one JSON response per line."""
    for line in stdin:
        text = line.strip()
        if not text:
            continue
        try:
            request = json.loads(text)
        except json.JSONDecodeError:
            stdout.write(
                json.dumps({"id": None, "error": {"status": 400, "message": "json"}}) + "\n"
            )
            stdout.flush()
            continue
        ident = request.get("id")
        try:
            if request.get("op") == "embed_query":
                vectors = [_row(client.embed_query(request["text"]))]
            else:
                kwargs: dict[str, Any] = {}
                if request.get("task_type"):
                    kwargs["task_type"] = request["task_type"]
                vectors = [
                    _row(vector) for vector in client.embed_documents(request["texts"], **kwargs)
                ]
            stdout.write(json.dumps({"id": ident, "vectors": vectors}) + "\n")
        except Exception as exc:
            status = _exception_status(exc) or 500
            stdout.write(
                json.dumps({"id": ident, "error": {"status": status, "message": str(exc)}}) + "\n"
            )
        stdout.flush()


def _die_with_parent() -> None:
    """Linux: the child gets SIGTERM if the parent is gone. Windows uses a job.

    Do not treat ``getppid() == 1`` as orphaned: in Docker without tini the web
    process *is* PID 1, and that check killed the child on every spawn (#532).
    The race is only "parent died between read and prctl" (ppid changed).
    """
    if sys.platform == "win32":
        return
    try:
        libc = ctypes.CDLL("libc.so.6")
    except OSError:
        return
    prctl = getattr(libc, "prctl", None)
    if prctl is None:
        return
    prctl.argtypes = [ctypes.c_int, ctypes.c_ulong]
    prctl.restype = ctypes.c_int
    parent = os.getppid()
    prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)
    if os.getppid() != parent:
        raise SystemExit(0)


def main() -> None:
    """Child entry point. The API key is the inherited environment, never argv."""
    _die_with_parent()
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    model = os.environ["ZETTEL_EMBED_MODEL"]
    raw_dims = os.environ.get("ZETTEL_EMBED_DIMS") or ""
    dimensions = int(raw_dims) if raw_dims else None
    key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY") or ""
    from langchain_google_genai import GoogleGenerativeAIEmbeddings

    kwargs: dict[str, Any] = {"model": model, "google_api_key": key}
    if dimensions is not None:
        kwargs["output_dimensionality"] = dimensions
    serve(GoogleGenerativeAIEmbeddings(**kwargs), sys.stdin, sys.stdout)


if __name__ == "__main__":
    main()
