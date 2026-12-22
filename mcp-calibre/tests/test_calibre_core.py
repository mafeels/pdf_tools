"""Unit and read-only integration tests for mcp-calibre."""

from mcp_calibre import calibre_core as core


def test_path_conversions():
    assert core.to_win_path("/mnt/c/Users/example/Calibre Library") == r"C:\Users\example\Calibre Library"
    assert core.to_win_path(r"C:\Users\example\test.epub") == r"C:\Users\example\test.epub"
    assert core.to_wsl_path(r"C:\Users\example\Calibre Library") == "/mnt/c/Users/example/Calibre Library"
    assert core.to_wsl_path("/mnt/c/Users/example/test.epub") == "/mnt/c/Users/example/test.epub"


def test_make_book_tag():
    assert core.make_book_tag("Stabilizing an Unstable Economy (Caps. 1 e 13 — Kindle)") == "stabilizing_an_unstable_economy"
    assert core.make_book_tag("Dívida Pública: a experiência brasileira (Completo)") == "divida_publica_a_experiencia_brasileira"
    assert core.make_book_tag("Capital, Volume I (Completo)") == "capital_volume_i"


def test_missing_metadata_detection():
    complete = {"publisher": "MIT Press", "pubdate": "2004-01-01", "comments": "Great book", "has_cover": True}
    assert core._missing_metadata_fields(complete) == []

    incomplete = {"publisher": None, "pubdate": "0101-01-01 00:00:00+00:00", "comments": "", "has_cover": False}
    assert core._missing_metadata_fields(incomplete) == ["publisher", "pubdate", "comments", "cover"]


def test_deterministic_scoring():
    fm_book = {
        "title": "Stabilizing an Unstable Economy",
        "authors": ["Hyman P. Minsky"],
        "year": "1986",
        "isbn": "9780071592994",
        "doc_kind": "book",
        "frontmatter_snippet": "Stabilizing an Unstable Economy Hyman P. Minsky Yale University Press 1986",
    }
    # 1. ISBN exact match
    r1 = core.score_candidate_deterministic(fm_book, {"title": "Other", "authors": [], "isbns": ["9780071592994"]})
    assert r1["decision"] == "accepted_deterministic" and r1["score"] == 1.0

    # 2. Strong title + author + year match without ISBN
    r2 = core.score_candidate_deterministic(
        {**fm_book, "isbn": None},
        {"title": "Stabilizing an Unstable Economy", "authors": ["Hyman Minsky"], "pubdate": "1986-01-01", "isbns": []},
    )
    assert r2["decision"] == "accepted_deterministic" and r2["score"] >= 0.9

    # 3. False positive rejected deterministically
    r3 = core.score_candidate_deterministic(
        {**fm_book, "isbn": None},
        {"title": "Cooking Recipes for Beginners", "authors": ["Jane Doe"], "pubdate": "2020-01-01", "isbns": []},
    )
    assert r3["decision"] == "rejected_deterministic" and r3["score"] < 0.35

    # 4. Ambiguous match -> escalate to AI review
    r4 = core.score_candidate_deterministic(
        {**fm_book, "isbn": None},
        {"title": "Stabilizing an Unstable Economy: A Critical Commentary", "authors": ["Someone Else"], "pubdate": "2010-01-01", "isbns": []},
    )
    assert r4["decision"] == "needs_ai_review"


def test_live_frontmatter_article_vs_book():
    b_art = core.get_book(20)
    fm_art = core.extract_frontmatter_metadata(b_art["files"]["EPUB"])
    assert fm_art["doc_kind"] == "article"

    b_book = core.get_book(11)
    fm_book = core.extract_frontmatter_metadata(b_book["files"]["PDF"])
    assert fm_book["doc_kind"] == "book"


def test_live_library_info_and_list():
    info = core.library_info()
    assert "calibre" in info["calibre_version"].lower()
    assert info["library_path_win"]
    assert isinstance(info["total_books"], int)

    res = core.list_books(limit=5)
    assert res["returned"] <= 5
    assert isinstance(res["books"], list)
    if res["books"]:
        b = core.get_book(res["books"][0]["id"])
        assert "has_cover" in b


def test_enrich_complete_book_skips_network():
    b = core.get_book(12)
    if not core._missing_metadata_fields(b):
        res = core.enrich_book_metadata(12, overwrite=False)
        assert res["status"] == "already_complete"
