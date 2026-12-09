"""History archives (plan docs/superpowers/plans/2026-12-08-history-archive.md, Task 2):
keys --reconstruct reads the gzipped monthly archives the capture trim writes; the
statusline path never does; a --since before every kept row says so."""
import gzip
import pathlib

import pytest

from conftest import load_ct

D = "2026-09-03"
SID = "33333333-3333-3333-3333-333333333333"


def _setup(tmp_path, archive_rows, live_rows):
    ct, _ = load_ct(tmp_path, today=D)
    hist = pathlib.Path(ct.HISTORY_PATH)
    hist.write_text("".join(r + "\n" for r in live_rows))
    arc = hist.with_name(hist.stem + "-2026-09.log.gz")
    with gzip.open(arc, "wt") as f:
        f.write("".join(r + "\n" for r in archive_rows))
    return ct


ARCHIVED = [f"2026-09-02T10:00:00Z {SID} 2026-09-02 5 0 5 k=aaaa p=1",
            f"2026-09-02T20:00:00Z {SID} 2026-09-02 12 0 12 k=aaaa p=1"]
LIVE = [f"{D}T09:00:00Z {SID} {D} 15 12 15 k=aaaa p=1"]


def test_reconstruct_reads_archived_days(tmp_path):
    ct = _setup(tmp_path, ARCHIVED, LIVE)
    out = ct.reconstruct_days("2026-09-02", D)
    assert out["2026-09-02"]["before"] == pytest.approx({"aaaa": 12.0})
    assert out[D]["before"] == pytest.approx({"aaaa": 3.0})       # boundary not double-booked


def test_previous_month_since_includes_next_month_archive(tmp_path):
    ct = _setup(tmp_path, ARCHIVED, LIVE)
    assert "2026-09-02" in ct.reconstruct_days("2026-08-31", D)


def test_statusline_path_never_reads_archives(tmp_path):
    ct = _setup(tmp_path, [f"{D}T08:00:00Z {SID} {D} 999 12 999 k=aaaa p=1"], LIVE)
    assert ct.collect("today")["by_key"] == pytest.approx({"aaaa": 3.0})


def test_since_before_history_prints_note(tmp_path, capsys):
    ct = _setup(tmp_path, ARCHIVED, LIVE)
    assert ct.main(["keys", "--reconstruct", "--since", "2026-08-01"]) == 0
    assert "history starts 2026-09-02" in capsys.readouterr().out


def test_unreadable_archive_warns_but_live_still_reads(tmp_path, capsys):
    """A torn/unreadable archive must not silently hide rows the trim removed
    from the live log: warn on stderr, keep reading the rest (QC finding 2026-12-08)."""
    ct = _setup(tmp_path, ARCHIVED, LIVE)
    hist = pathlib.Path(ct.HISTORY_PATH)
    hist.with_name(hist.stem + "-2026-09.log.gz").write_bytes(b"not a gzip member")
    out = ct.reconstruct_days("2026-09-02", D)
    err = capsys.readouterr().err
    assert "unreadable" in err and "2026-09.log.gz" in err
    assert D in out                                   # live rows still reconstructed


def test_undecodable_bytes_quarantine_the_row_instead_of_misreading_it(tmp_path, capsys):
    """errors='ignore' deleted a corrupt byte: cum '1\\xff2' read as 12 — a plausible wrong
    figure. A row with undecodable bytes is quarantined and reconstruct says how many."""
    ct = _setup(tmp_path, [ARCHIVED[0]], LIVE)
    arc = pathlib.Path(ct.HISTORY_PATH).with_name("history-2026-09.log.gz")
    with gzip.open(arc, "ab") as f:
        f.write(f"2026-09-02T20:00:00Z {SID} 2026-09-02 1".encode()
                + b"\xff" + f"2 0 12 k=aaaa p=1\n".encode())
    out = ct.reconstruct_days("2026-09-02", D)
    assert out["2026-09-02"]["before"] == pytest.approx({"aaaa": 5.0})
    assert "undecodable" in capsys.readouterr().err


def test_undecodable_live_row_is_quarantined_too(tmp_path):
    ct = _setup(tmp_path, [], [])
    pathlib.Path(ct.HISTORY_PATH).write_bytes(
        f"{D}T09:00:00Z {SID} {D} 3 0 3 k=aaaa p=1\n".encode()
        + f"{D}T10:00:00Z {SID} {D} 1".encode() + b"\xff" + f"9 0 19 k=aaaa p=1\n".encode())
    assert ct.collect("today")["by_key"] == pytest.approx({"aaaa": 3.0})
