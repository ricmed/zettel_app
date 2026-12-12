"""The LIV note (#389): sequential code, round trip, version check, author sections."""

from __future__ import annotations

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st
from zettel.library import book_file as bf
from zettel.markdown_fences import headings_outside_fences, unclosed_fence
from zettel.vault import partition_vault_notes

from tests.library_support import library_config

H2 = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.MULTILINE)


def test_code_joins_the_universal_number_and_the_format_letter(tmp_path):
    cfg = library_config(tmp_path)
    first = bf.create_book(cfg, {"title": "O Hobbit", "format": "fisico"})
    second = bf.create_book(cfg, {"title": "Duna", "format": "digital"})
    third = bf.create_book(cfg, {"title": "Ensaio sobre a cegueira", "format": "audiolivro"})

    assert first.code == "0001 - F"
    assert second.code == "0002 - D"
    assert third.code == "0003 - A"


def test_changing_the_format_changes_only_the_letter(tmp_path):
    cfg = library_config(tmp_path)
    book = bf.create_book(cfg, {"title": "O Hobbit", "format": "fisico"})
    book.meta["format"] = "digital"
    saved = bf.save_book(cfg, book, expected_version=book.version)

    assert saved.code == "0001 - D"
    assert bf.load_book(cfg, book.source_id).meta["code_number"] == 1


def test_a_code_line_without_code_number_keeps_the_number_and_the_letter(tmp_path):
    cfg = library_config(tmp_path)
    book = bf.create_book(cfg, {"title": "O Hobbit", "format": "fisico"})
    text = book.path.read_text(encoding="utf-8")
    kept = "".join(
        line
        for line in text.splitlines(keepends=True)
        if not line.startswith(("code_number:", "format:"))
    )
    book.path.write_text(kept, encoding="utf-8", newline="\n")

    loaded = bf.load_book(cfg, book.source_id)
    assert loaded.code == "0001 - F"
    assert loaded.meta["code_number"] == 1
    assert loaded.format == "fisico"
    assert bf.next_code_number(cfg) == 2
    nxt = bf.create_book(cfg, {"title": "Duna", "format": "digital"})
    assert nxt.code == "0002 - D"


def test_numbers_are_never_reused(tmp_path):
    cfg = library_config(tmp_path)
    bf.create_book(cfg, {"title": "A"})
    gone = bf.create_book(cfg, {"title": "B"})
    gone.path.unlink()
    # The highest number is kept as long as a file carries it; a later one goes past it.
    bf.create_book(cfg, {"title": "C"})
    numbers = sorted(b.meta["code_number"] for b in bf.list_books(cfg))
    assert numbers == [1, 2]


def test_book_is_an_author_note_kept_by_reset(tmp_path):
    cfg = library_config(tmp_path)
    book = bf.create_book(cfg, {"title": "O Hobbit"})
    pipeline, kept = partition_vault_notes(cfg.vault_path)
    assert book.path in kept and book.path not in pipeline
    assert book.path.parent.name == "10_Sources"
    assert book.path.name.startswith("SRC - ")
    assert "o-hobbit" in book.path.name


def test_every_property_is_present_in_order(tmp_path):
    cfg = library_config(tmp_path)
    book = bf.create_book(cfg, {"title": "O Hobbit", "genres": ["Fantasia"]})
    meta = bf.load_book(cfg, book.source_id).meta
    assert list(meta)[: len(bf.FIELD_ORDER)] == list(bf.FIELD_ORDER)
    assert meta["genres"] == ["Fantasia"]
    assert meta["ratings"] == {}
    assert meta["status"] == cfg.library.initial_status


def test_save_reports_when_windows_denies_the_replace(tmp_path, monkeypatch):
    cfg = library_config(tmp_path)
    book = bf.create_book(cfg, {"title": "Pílulas azuis"})
    before = book.path.read_bytes()

    def denied(src, dst):
        raise PermissionError(5, "Acesso negado", src, None, dst)

    monkeypatch.setattr(bf.os, "replace", denied)
    book.meta["isbn"] = "9788582861585"
    with pytest.raises(bf.BookFileBusy, match="pílulas-azuis") as caught:
        bf.save_book(cfg, book, expected_version=book.version)

    assert "Windows negou acesso" in str(caught.value)
    assert book.path.read_bytes() == before
    assert list(book.path.parent.glob(".*.part")) == []


def test_save_refuses_a_file_changed_since_it_was_read(tmp_path):
    cfg = library_config(tmp_path)
    book = bf.create_book(cfg, {"title": "O Hobbit"})
    stale = book.version
    book.path.write_text(book.path.read_text(encoding="utf-8") + "\nNota no Obsidian.\n", "utf-8")
    with pytest.raises(bf.BookConflict):
        bf.save_book(cfg, book, expected_version=stale)


def test_author_keys_survive_a_save(tmp_path):
    cfg = library_config(tmp_path)
    book = bf.create_book(cfg, {"title": "O Hobbit"})
    text = book.path.read_text(encoding="utf-8").replace(
        "type: source", "type: source\nmeu_campo: 7", 1
    )
    book.path.write_text(text, encoding="utf-8")
    fresh = bf.read_book(book.path)
    fresh.meta["status"] = "lido"
    bf.save_book(cfg, fresh, expected_version=fresh.version)
    assert bf.load_book(cfg, book.source_id).meta["meu_campo"] == 7


def test_load_finds_a_file_renamed_in_obsidian(tmp_path):
    cfg = library_config(tmp_path)
    book = bf.create_book(cfg, {"title": "O Hobbit"})
    renamed = book.path.with_name("Meu Hobbit.md")
    book.path.rename(renamed)
    assert bf.load_book(cfg, book.source_id).path == renamed


def test_readings_and_ratings_tolerate_hand_written_yaml():
    meta = {
        "readings": [{"start": "2021-01-01", "end": None}, {"end": "2024-03-02"}, "lixo", {}],
        "ratings": {"plot": 4, "art": "4.5", "edition": None, "x": "abc"},
    }
    assert [(r.start, r.end) for r in bf.readings_of(meta)] == [
        ("2021-01-01", None),
        (None, "2024-03-02"),
    ]
    assert bf.ratings_of(meta) == {"plot": 4.0, "art": 4.5}


def test_replace_section_keeps_the_rest_of_the_body():
    body = bf.initial_body("O Hobbit")
    body = bf.replace_section(body, bf.SUMMARY_HEADING, "Bilbo sai de casa.")
    body = bf.replace_section(body, bf.IMPRESSIONS_HEADING, "Gostei.\n\n```\n## não é seção\n```")
    assert bf.section_text(body, bf.SUMMARY_HEADING) == "Bilbo sai de casa."
    assert "## não é seção" in bf.section_text(body, bf.IMPRESSIONS_HEADING)
    assert "<!-- zettel:auto-book-notes:start -->" in body
    assert bf.replace_section(body, bf.SUMMARY_HEADING, "Bilbo sai de casa.") == body


@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=200))
def test_summary_round_trip(text):
    body = bf.replace_section(bf.initial_body("T"), bf.SUMMARY_HEADING, text)
    expected = text.strip("\n")
    # A fence the text leaves open is closed, so it cannot swallow the next sections.
    if marker := unclosed_fence(expected):
        expected = f"{expected}\n{marker}"
    # A line that is itself an H2 would open a section: the author can write it, it just splits.
    if "\n## " not in "\n" + expected:
        assert bf.section_text(body, bf.SUMMARY_HEADING) == expected.strip()
        headings = [m.group(1) for m in headings_outside_fences(H2, body)]
        assert headings[-2:] == [bf.IMPRESSIONS_HEADING, "Notas de leitura"]


def test_an_open_fence_in_the_summary_does_not_swallow_the_note():
    summary = "Código:\n\n```python\nx = 1"
    body = bf.replace_section(bf.initial_body("T"), bf.SUMMARY_HEADING, summary)
    body = bf.replace_section(body, bf.IMPRESSIONS_HEADING, "Gostei.")
    assert bf.section_text(body, bf.SUMMARY_HEADING) == "Código:\n\n```python\nx = 1\n```"
    assert bf.section_text(body, bf.IMPRESSIONS_HEADING) == "Gostei."
    assert "<!-- zettel:auto-book-notes:start -->" in body


def test_replacing_a_reading_end_refuses_a_date_before_the_start(tmp_path):
    from zettel.library.editing import BookEditError, apply_reading_end

    cfg = library_config(tmp_path)
    book = bf.create_book(cfg, {"title": "Duna", "format": "fisico"})
    book.meta["readings"] = [{"start": "2024-06-01", "end": "2024-06-10"}]
    book.meta["status"] = "lido"
    with pytest.raises(BookEditError, match="anterior"):
        apply_reading_end(book, "2024-05-01")
    assert book.meta["readings"] == [{"start": "2024-06-01", "end": "2024-06-10"}]
    apply_reading_end(book, "2024-06-20")
    assert book.meta["readings"] == [{"start": "2024-06-01", "end": "2024-06-20"}]


def test_rewrite_moves_an_integer_count_and_keeps_interval_strings(tmp_path):
    from zettel.library.source_body import merge_frontmatter, refresh_source_header

    cfg = library_config(tmp_path)
    thesis = bf.create_book(cfg, {"title": "Uma tese", "document_type": "tese"})
    thesis.meta["author"] = ["Autora Silva"]
    thesis.meta["year"] = 2020
    thesis.meta["institution"] = "USP"
    thesis.meta["pages"] = 180
    refresh_source_header(thesis, vault_timezone=cfg.vault_timezone)
    assert thesis.meta["page_count"] == 180
    assert "pages" not in thesis.meta
    assert "180 p." not in thesis.body

    article = bf.create_book(cfg, {"title": "Um artigo", "document_type": "artigo_periodico"})
    article.meta["author"] = ["Autora Silva"]
    article.meta["year"] = 2021
    article.meta["journal"] = "Nature"
    article.meta["pages"] = "45-67"
    refresh_source_header(article, vault_timezone=cfg.vault_timezone)
    assert article.meta["pages"] == "45-67"
    assert article.meta.get("page_count") in (None, "")
    assert "p. 45-67" in article.body

    numbered = bf.create_book(cfg, {"title": "Outra tese", "document_type": "tese"})
    numbered.meta["author"] = ["Autora Silva"]
    numbered.meta["year"] = 2022
    numbered.meta["pages"] = "320"
    refresh_source_header(numbered, vault_timezone=cfg.vault_timezone)
    assert numbered.meta["pages"] == "320"
    assert numbered.meta.get("page_count") in (None, "")
    assert "320 p." in numbered.body

    marked = bf.create_book(cfg, {"title": "Com sufixo", "document_type": "tese"})
    marked.meta["pages"] = "320 p."
    refresh_source_header(marked, vault_timezone=cfg.vault_timezone)
    assert marked.meta["pages"] == "320 p."
    assert marked.meta.get("page_count") in (None, "")

    kept = merge_frontmatter({"pages": 320, "title": "T"}, {"pages": "12-20", "title": "T"})
    assert kept["page_count"] == 320
    assert kept["pages"] == "12-20"
