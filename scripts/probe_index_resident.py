"""Measure what stays resident after opening and closing StateDB and VectorIndex.

Three rounds of each, the same shape as an MCP tool that opens the stores and
closes them. Prints RSS, tracemalloc and how many Chroma ``System`` objects
the process still holds. On Linux the end calls ``malloc_trim(0)`` and prints
RSS again. The query uses a ready vector, so the embedding provider is not called.

A fresh process does not see the uvicorn that is already running. Run it in
the hub container, with the CPU idle, when the question is the live server's
plateau:

    python scripts/probe_index_resident.py
    python scripts/probe_index_resident.py --offline

``--offline`` builds a throwaway store with the test embedding. The default
opens the configured ``state.db`` and Chroma and does not write notes.
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import sys
import tempfile
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROUNDS = 3


def rss_bytes() -> int:
    """Resident set of this process, in bytes."""
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        counters = _WindowsCounters()
        counters.cb = ctypes.sizeof(counters)
        psapi.GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_WindowsCounters),
            ctypes.c_ulong,
        ]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        ok = psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        )
        if not ok:
            return 0
        return int(counters.WorkingSetSize)
    status = Path("/proc/self/status").read_text(encoding="utf-8")
    for line in status.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    return 0


class _WindowsCounters(ctypes.Structure):
    _fields_ = (
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    )


def nofile_soft() -> str:
    if sys.platform == "win32":
        return "n/a"
    import resource

    return str(resource.getrlimit(resource.RLIMIT_NOFILE)[0])


def dir_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    if path.is_file():
        return path.stat().st_size
    for child in path.rglob("*"):
        if child.is_file():
            total += child.stat().st_size
    return total


def malloc_trim() -> str:
    """Ask glibc to return free arenas. ``n/a`` where that call does not exist."""
    if sys.platform == "win32":
        return "n/a"
    try:
        libc = ctypes.CDLL("libc.so.6")
    except OSError as exc:
        return f"erro {exc}"
    trim = getattr(libc, "malloc_trim", None)
    if trim is None:
        return "ausente"
    try:
        returned = trim(0)
    except (AttributeError, OSError) as exc:
        return f"erro {exc}"
    return "devolveu" if returned else "nada"


def systems() -> int:
    from chromadb.api.shared_system_client import SharedSystemClient

    return len(SharedSystemClient._identifier_to_system)


def sample(label: str) -> tuple[int, int, int]:
    gc.collect()
    current, _peak = tracemalloc.get_traced_memory()
    row = (rss_bytes(), current, systems())
    print(
        f"{label} rss_mib={row[0] / (1024 * 1024):.1f} "
        f"trace_mib={row[1] / (1024 * 1024):.1f} sistemas={row[2]}",
        flush=True,
    )
    return row


def _query(idx) -> None:
    width = idx.dimensions or 0
    if not width:
        meta = getattr(idx.permanent, "metadata", None) or {}
        raw = meta.get("embedding_dimensions")
        width = int(raw) if raw else 0
    if width:
        idx.query_similar_notes_by_vector([0.0] * width, n_results=1)
        return
    idx.permanent.count()


def _round_db(path: Path, number: int) -> tuple[int, int, int]:
    from zettel.state import StateDB

    db = StateDB(path)
    try:
        db.conn.execute("SELECT 1").fetchone()
    finally:
        db.close()
    return sample(f"db {number}")


def _round_index(open_index, number: int) -> tuple[int, int, int]:
    idx = open_index()
    try:
        _query(idx)
    finally:
        idx.close()
    return sample(f"indice {number}")


def _verdict(rows: list[tuple[int, int, int]], before: int, after_trim: int) -> str:
    """One line an operator can match to the two causes. Not a pass/fail."""
    stuck = [row for row in rows if row[2] > 0]
    if stuck:
        return "cliente preso: o mapa do Chroma nao ficou vazio depois do close"
    rss = [row[0] for row in rows]
    step = 8 * 1024 * 1024
    climbed = all(rss[i] > rss[i - 1] + step for i in range(1, len(rss)))
    if len(rss) >= 2 and climbed:
        return "sobe em toda volta com o cache vazio: retencao nativa, malloc_trim nao alcança"
    held = rss[-1] - before if rss else 0
    gave = before + held - after_trim
    if held > step and gave < step:
        return "degrau unico com cache vazio: arena que o processo nao devolveu"
    return "cache vazio e o RSS nao segurou um degrau maior que 8 MiB"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Loja temporaria e embedding de teste, sem abrir o acervo configurado",
    )
    args = parser.parse_args()
    tracemalloc.start()
    print(f"nofile={nofile_soft()}", flush=True)
    sample("antes")

    hold: tempfile.TemporaryDirectory[str] | None = None
    try:
        if args.offline:
            from tests.fakes import OFFLINE_EMBEDDING_PROVIDER, token_hash_ef_builder
            from zettel import index as index_mod
            from zettel.state import StateDB

            hold = tempfile.TemporaryDirectory()
            root = Path(hold.name)
            db_path = root / "state.db"
            chroma_path = root / "chroma"
            StateDB(db_path).close()
            index_mod._EF_BUILDERS[OFFLINE_EMBEDDING_PROVIDER] = token_hash_ef_builder
            seeded = index_mod.VectorIndex(
                chroma_path, OFFLINE_EMBEDDING_PROVIDER, "m", dimensions=64
            )
            try:
                seeded.upsert_permanent_note("n1", "grafos de conhecimento", {"source_id": "@S"})
            finally:
                seeded.close()

            def open_index():
                return index_mod.VectorIndex(
                    chroma_path, OFFLINE_EMBEDDING_PROVIDER, "m", dimensions=64
                )

        else:
            from zettel.config import load_config
            from zettel.index import VectorIndex, index_kwargs

            cfg = load_config()
            db_path = cfg.state_db_path
            chroma_path = cfg.chroma_path

            def open_index():
                return VectorIndex(**index_kwargs(cfg))

        print(
            f"state_mib={dir_bytes(db_path) / (1024 * 1024):.1f} "
            f"chroma_mib={dir_bytes(chroma_path) / (1024 * 1024):.1f}",
            flush=True,
        )
        sample("importado")
        for number in range(1, ROUNDS + 1):
            _round_db(db_path, number)
        before_index = rss_bytes()
        index_rows = [_round_index(open_index, number) for number in range(1, ROUNDS + 1)]
        print(f"malloc_trim={malloc_trim()}", flush=True)
        after = sample("depois do trim")
        print(_verdict(index_rows, before_index, after[0]), flush=True)
    finally:
        if hold is not None:
            hold.cleanup()


if __name__ == "__main__":
    main()
