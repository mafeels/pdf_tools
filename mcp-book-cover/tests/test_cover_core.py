"""Unit tests for mcp_book_cover.cover_core."""

from pathlib import Path
from PIL import Image

from mcp_book_cover import cover_core as core


def test_resolve_subject_color():
    hex_eco, key_eco = core.resolve_subject_color(subject="economia")
    assert hex_eco == "#DC1E35"
    assert key_eco == "economia"

    hex_mat, key_mat = core.resolve_subject_color(subject="Álgebra Linear")
    assert hex_mat == "#1B5E8A"
    assert key_mat == "matematica"

    hex_custom, _ = core.resolve_subject_color(accent_color="#123456")
    assert hex_custom == "#123456"


def test_extract_translator_and_publisher():
    sample = """
    Capital: A Critique of Political Economy, Volume I
    Karl Marx
    Introduced by Ernest Mandel
    Translated by Ben Fowkes
    Published by Penguin Books Ltd
    """
    assert core._extract_translator(sample) == "Ben Fowkes"
    assert core._extract_publisher(sample) == "Penguin Books Ltd"

    sample_pt = "Tradução de Rubens Enderle\nBoitempo Editorial"
    assert core._extract_translator(sample_pt) == "Rubens Enderle"
    assert "Boitempo" in core._extract_publisher(sample_pt)


def test_render_routledge_cover_end_to_end(tmp_path: Path):
    art_path = tmp_path / "sample_art.png"
    Image.new("RGB", (800, 600), color=(40, 90, 120)).save(art_path)

    out_jpg = tmp_path / "cover_test.jpg"
    res = core.render_routledge_cover(
        title="Capital, Volume I",
        subtitle="A Critique of Political Economy",
        authors="Karl Marx",
        translator="Ben Fowkes",
        publisher="Penguin Classics",
        image_path_or_url=str(art_path),
        output_path=str(out_jpg),
        subject="economia",
    )
    assert res["status"] == "success"
    assert out_jpg.exists()
    with Image.open(out_jpg) as im:
        assert im.size == (1600, 2400)
