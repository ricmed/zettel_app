"""The SQLite mirror of the bookshelf (#389): incremental, rebuilt from the files."""

from __future__ import annotations

import json
import os

from zettel.library import book_file as bf
from zettel.library.mirror import refresh

from tests.library_support import library_config, library_db


def _rows(cfg, db, **filters):
    return db.list_shelf_rows(list(cfg.library.document_types), **filters)


def test_a_quiet_src_is_not_opened_again(tmp_path, monkeypatch):
    from zettel.library import mirror

    cfg = library_config(tmp_path)
    db = library_db(cfg)
    book = bf.create_book(cfg, {"title": "O Hobbit"})
    assert refresh(db, cfg).read == 1
    assert db.shelf_stamps()[book.source_id]["shelf_path"] == book.path.name

    opened: list = []
    real = mirror.read_book

    def spy(path):
        opened.append(path)
        return real(path)

    monkeypatch.setattr(mirror, "read_book", spy)
    assert refresh(db, cfg).read == 0
    assert opened == []

    text = book.path.read_text(encoding="utf-8").replace("status: quero_ler", "status: lido")
    book.path.write_text(text, encoding="utf-8", newline="\n")
    st = book.path.stat()
    os.utime(book.path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert refresh(db, cfg).read == 1
    assert opened == [book.path]
    assert db.get_source(book.source_id)["status"] == "lido"
    db.close()


def test_shelf_list_omits_extracted_text(tmp_path):
    cfg = library_config(tmp_path)
    db = library_db(cfg)
    book = bf.create_book(cfg, {"title": "O Hobbit"})
    refresh(db, cfg)
    db.conn.execute(
        "UPDATE sources SET extracted_text=? WHERE source_id=?",
        ("TEXTO EXTRAIDO", book.source_id),
    )
    db.conn.commit()

    row = _rows(cfg, db)[0]
    assert "extracted_text" not in row
    assert row["title"] == "O Hobbit"
    assert row["genres_json"]
    db.close()


def test_refresh_reads_new_books_and_skips_unchanged_ones(tmp_path):
    cfg = library_config(tmp_path)
    db = library_db(cfg)
    bf.create_book(cfg, {"title": "O Hobbit", "genres": ["Fantasia"], "country": "Inglaterra"})
    bf.create_book(cfg, {"title": "Código Limpo", "genres": ["Técnico"]})

    assert refresh(db, cfg).read == 2
    assert refresh(db, cfg).read == 0

    hobbit = _rows(cfg, db, query="hobbit")[0]
    assert hobbit["nature"] == "ficcao"
    assert hobbit["reading_mode"] == "reflexao"
    assert hobbit["rating_profile"] == "ficcao_traduzida"
    assert json.loads(hobbit["genres_json"]) == ["Fantasia"]
    assert _rows(cfg, db, query="codigo")[0]["reading_mode"] == "conceito"


def test_an_obsidian_edit_is_picked_up(tmp_path):
    cfg = library_config(tmp_path)
    db = library_db(cfg)
    book = bf.create_book(cfg, {"title": "O Hobbit"})
    refresh(db, cfg)
    text = book.path.read_text(encoding="utf-8").replace("status: quero_ler", "status: lido")
    book.path.write_text(text, encoding="utf-8")
    st = book.path.stat()
    os.utime(book.path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    assert refresh(db, cfg).read == 1
    assert db.get_source(book.source_id)["status"] == "lido"


def test_a_deleted_file_leaves_the_mirror(tmp_path):
    cfg = library_config(tmp_path)
    db = library_db(cfg)
    book = bf.create_book(cfg, {"title": "O Hobbit"})
    refresh(db, cfg)
    book.path.unlink()
    # A linha da fonte fica; quem apaga o documento é delete-source.
    assert refresh(db, cfg).removed == 0
    assert db.get_source(book.source_id) is not None


def test_mirror_is_rebuilt_from_files_after_a_reset(tmp_path):
    cfg = library_config(tmp_path)
    db = library_db(cfg)
    book = bf.create_book(cfg, {"title": "O Hobbit", "genres": ["Fantasia"]})
    book.meta["ratings"] = {"plot": 5, "characters": 5}
    book.meta["readings"] = [{"start": "2021-01-01", "end": "2021-02-01"}]
    bf.save_book(cfg, book, expected_version=book.version)
    refresh(db, cfg)
    db.close()
    os.remove(cfg.state_db_path)

    fresh = library_db(cfg)
    assert refresh(fresh, cfg).read == 1
    row = _rows(cfg, fresh, query="hobbit")[0]
    assert row["score"] == 5.0
    assert row["last_end"] == "2021-02-01"


def test_duplicate_book_id_keeps_the_first_file(tmp_path):
    cfg = library_config(tmp_path)
    db = library_db(cfg)
    book = bf.create_book(cfg, {"title": "O Hobbit"})
    (book.path.parent / "zz copia.md").write_bytes(book.path.read_bytes())
    report = refresh(db, cfg)
    assert report.duplicate_ids == [book.source_id]
    assert db.get_source(book.source_id)["source_id"] == book.source_id


def test_filters(tmp_path):
    cfg = library_config(tmp_path)
    db = library_db(cfg)
    hobbit = bf.create_book(
        cfg, {"title": "O Hobbit", "genres": ["Fantasia"], "format": "fisico", "status": "lido"}
    )
    hobbit.meta["readings"] = [{"end": "2021-05-01"}]
    bf.save_book(cfg, hobbit, expected_version=hobbit.version)
    duna = bf.create_book(
        cfg, {"title": "Duna", "genres": ["Ficção Científica"], "format": "digital"}
    )
    refresh(db, cfg)

    assert [r["title"] for r in _rows(cfg, db, genre="fantasia")] == ["O Hobbit"]
    assert [r["title"] for r in _rows(cfg, db, format="digital")] == ["Duna"]
    assert [r["title"] for r in _rows(cfg, db, year=2021)] == ["O Hobbit"]
    assert [r["title"] for r in _rows(cfg, db, status="lido")] == ["O Hobbit"]
    assert [r["title"] for r in _rows(cfg, db, sort="code")] == ["Duna", "O Hobbit"]
    assert set(db.list_reflective_source_ids()) == {hobbit.source_id, duna.source_id}


def test_code_sort_uses_the_code_text_when_the_number_column_is_empty(tmp_path):
    cfg = library_config(tmp_path)
    db = library_db(cfg)
    bf.create_book(cfg, {"title": "O Hobbit", "format": "fisico"})
    bf.create_book(cfg, {"title": "Duna", "format": "digital"})
    refresh(db, cfg)
    db.conn.execute("UPDATE sources SET code_number = NULL")
    db.conn.commit()

    assert [r["code_number"] for r in _rows(cfg, db, sort="code")] == [None, None]
    assert [r["title"] for r in _rows(cfg, db, sort="code")] == ["Duna", "O Hobbit"]


def test_a_chapter_leaves_the_shelf_when_the_file_says_so(tmp_path):
    cfg = library_config(tmp_path)
    db = library_db(cfg)
    book = bf.create_book(cfg, {"title": "Só o capítulo", "document_type": "livro"})
    refresh(db, cfg)
    assert [row["source_id"] for row in _rows(cfg, db)] == [book.source_id]

    text = book.path.read_text(encoding="utf-8").replace(
        "document_type: livro", "document_type: capitulo_livro"
    )
    book.path.write_text(text, encoding="utf-8", newline="\n")
    refresh(db, cfg)

    assert _rows(cfg, db) == []
    assert db.get_source(book.source_id)["document_type"] == "capitulo_livro"
    db.close()


def test_year_chart_is_the_last_ten_years_and_scores_leave_zero(tmp_path):
    from zettel.library.schema import schema_for
    from zettel.library.stats import _score_floor, build_dashboard

    class Shelf:
        def list_shelf_rows(self, _types):
            base = {
                "genres_json": "[]",
                "ratings_json": "{}",
                "country": None,
                "format": None,
                "status": None,
                "nature": None,
            }
            return [
                {**base, "title": "Alto", "score": 4.96, "source_id": "a"},
                {**base, "title": "Baixo", "score": 4.70, "source_id": "b"},
            ]

        def list_shelf_readings(self, _types):
            return [
                {"end_date": "1998-06-01", "source_id": "a", "page_count": 10},
                {"end_date": "2016-06-01", "source_id": "a", "page_count": 10},
                {"end_date": "2026-01-02", "source_id": "b", "page_count": 10},
            ]

    cfg = library_config(tmp_path)
    schema = schema_for(cfg)
    dashboard = build_dashboard(Shelf(), schema, 2024, ["livro"], current_year=2026)
    labels = [bar.label for bar in dashboard["per_year"].bars]
    assert labels == [f"{y}" for y in range(2017, 2027)]
    assert dashboard["per_year"].bars[-1].value == 1
    assert 1998 in dashboard["years"]
    assert round(dashboard["top_rated"].floor, 2) == 4.44

    past = build_dashboard(Shelf(), schema, 2016, ["livro"], current_year=2026)
    past_labels = [bar.label for bar in past["per_year"].bars]
    assert past_labels == [f"{y}" for y in range(2007, 2017)]
    assert past["per_year"].bars[past_labels.index("2016")].value == 1

    assert _score_floor([4.70, 4.70], schema.scale.step) == 4.20


def test_dashboard_averages_the_ratings_column(tmp_path):
    from zettel.library.schema import schema_for
    from zettel.library.stats import build_dashboard

    cfg = library_config(tmp_path)
    db = library_db(cfg)
    bf.create_book(cfg, {"title": "O Hobbit", "genres": ["Fantasia"], "ratings": {"plot": 4}})
    refresh(db, cfg)
    dashboard = build_dashboard(db, schema_for(cfg), 2026, list(cfg.library.document_types))

    assert [(bar.label, bar.value) for bar in dashboard["criteria"].bars] == [("Enredo", 4)]
    db.close()


def test_library_health_reports_repeated_codes(tmp_path):
    from zettel.library.mirror import library_health

    cfg = library_config(tmp_path)
    first = bf.create_book(cfg, {"title": "A"})
    ok, detail = library_health(cfg)
    assert ok and "1 item" in detail
    second = bf.create_book(cfg, {"title": "B"})
    second.meta["code_number"] = first.meta["code_number"]
    bf.save_book(cfg, second, expected_version=second.version)
    ok, detail = library_health(cfg)
    assert not ok and "0001" in detail


def test_library_health_reports_a_broken_vocabulary(tmp_path):
    from zettel.library.mirror import library_health

    cfg = library_config(tmp_path, rating_path=tmp_path / "nada.yaml")
    ok, detail = library_health(cfg)
    assert not ok and "nada.yaml" in detail


def test_the_mirror_reads_page_count_and_ignores_an_integer_pages(tmp_path):
    from zettel.library.source_body import refresh_source_header

    cfg = library_config(tmp_path)
    db = library_db(cfg)
    book = bf.create_book(cfg, {"title": "Contagem"})
    book.meta["pages"] = 320
    saved = bf.save_book(cfg, book, expected_version=book.version)
    refresh(db, cfg)
    assert db.get_source(saved.source_id)["page_count"] is None

    loaded = bf.load_book(cfg, saved.source_id)
    refresh_source_header(loaded, vault_timezone=cfg.vault_timezone)
    assert loaded.meta["page_count"] == 320
    assert "pages" not in loaded.meta
    bf.save_book(cfg, loaded, expected_version=loaded.version)
    refresh(db, cfg)
    assert db.get_source(saved.source_id)["page_count"] == 320
    db.close()
