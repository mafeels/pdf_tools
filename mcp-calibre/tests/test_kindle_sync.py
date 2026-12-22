"""Unit tests for mcp_calibre.kindle_sync (SHA-256 version diff and orphan cleanup)."""

from pathlib import Path

from mcp_calibre import kindle_sync as ksync


def test_kindle_sync_diff_and_apply(tmp_path: Path, monkeypatch):
    # Fake Calibre files
    cal_dir = tmp_path / "calibre"
    cal_dir.mkdir()
    stewart_v2 = cal_dir / "Calculo - James Stewart.pdf"
    stewart_v2.write_bytes(b"NEW_PDF_WITH_DIGITAL_TOC_V2")

    coletanea = cal_dir / "Coletanea de Economia.azw3"
    coletanea.write_bytes(b"COLETANEA_AZW3_V1")

    wilke = cal_dir / "Fundamentals of Data Visualization.azw3"
    wilke.write_bytes(b"WILKE_SAME_BYTES")

    # Fake Kindle documents folder
    kindle_docs = tmp_path / "kindle" / "documents"
    kindle_docs.mkdir(parents=True)
    # 1. Outdated Stewart on Kindle (different hash)
    (kindle_docs / "Calculo - James Stewart.pdf").write_bytes(b"OLD_PDF_NO_TOC_V1")
    # 2. Up-to-date Wilke on Kindle (same hash)
    (kindle_docs / "Fundamentals of Data Visualization.azw3").write_bytes(b"WILKE_SAME_BYTES")
    # 3. Orphan old Economy cut on Kindle (no longer in Calibre)
    (kindle_docs / "Hayek_1945_old_cut.azw3").write_bytes(b"OLD_ORPHAN_FILE")

    fake_books = [
        {"id": 21, "title": "Cálculo — Volume 1", "tags": ["kindle-sync"], "files": {"PDF": str(stewart_v2)}},
        {"id": 24, "title": "Coletânea de Economia", "tags": ["kindle-sync"], "files": {"AZW3": str(coletanea)}},
        {"id": 2, "title": "Fundamentals of Data Visualization", "tags": ["kindle-sync"], "files": {"AZW3": str(wilke)}},
    ]
    monkeypatch.setattr(ksync.core, "list_books", lambda **kwargs: {"books": fake_books})

    diff = ksync.kindle_sync_diff(kindle_root=str(kindle_docs), tag="kindle-sync")
    assert diff["summary"]["up_to_date"] == 1
    assert diff["summary"]["outdated_on_kindle"] == 1
    assert diff["summary"]["missing_on_kindle"] == 1
    assert diff["summary"]["orphans_on_kindle"] == 1

    # Apply sync (real write + delete orphan)
    applied = ksync.kindle_sync_apply(
        kindle_root=str(kindle_docs),
        tag="kindle-sync",
        update_outdated=True,
        send_missing=True,
        delete_orphans=True,
        dry_run=False,
    )
    assert applied["actions_count"] == 3
    assert (kindle_docs / "Calculo - James Stewart.pdf").read_bytes() == b"NEW_PDF_WITH_DIGITAL_TOC_V2"
    assert (kindle_docs / "Estudos_Calibre" / "Coletanea de Economia.azw3").exists()
    assert not (kindle_docs / "Hayek_1945_old_cut.azw3").exists()

    # Re-diff should now be 100% clean
    diff2 = ksync.kindle_sync_diff(kindle_root=str(kindle_docs), tag="kindle-sync")
    assert diff2["summary"]["up_to_date"] == 3
    assert diff2["summary"]["outdated_on_kindle"] == 0
    assert diff2["summary"]["missing_on_kindle"] == 0
    assert diff2["summary"]["orphans_on_kindle"] == 0
