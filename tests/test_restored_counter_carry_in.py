"""A session's FIRST history row can carry a restored lifetime counter of earlier, unrendered
processes (2026-12-13, 4e07a35f: a desktop Code-tab session resumed once in a terminal rendered
$58.97 cumulative — yesterday's $43.62 desktop spend included — with baseline 0). Booked whole to
the row's day it double-counted yesterday (already in yesterday's transcript estimate) and, by
marking the day covered, dropped the day's later desktop records from the estimate."""
import json
import pathlib

import pytest
from conftest import load_ct

D = "2026-09-03"
Y = "2026-09-02"


def _session(tmp_path, sid, recs):
    path = tmp_path / "projects" / "-Users-x-p" / (sid + ".jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "user", "entrypoint": "claude-desktop-3p", "sessionId": sid})]
    for ts, mid, inp in recs:
        lines.append(json.dumps({"type": "assistant", "entrypoint": "claude-desktop-3p",
                                 "sessionId": sid, "timestamp": ts,
                                 "message": {"id": mid, "model": "claude-sonnet-5-5",
                                             "usage": {"input_tokens": inp, "output_tokens": 0}}}))
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def _hist(ct, *rows):
    pathlib.Path(ct.HISTORY_PATH).write_text("".join(r + "\n" for r in rows))


def _priced(ct, path, day):
    bt = ct._budget_tally()
    return bt._price(bt.tally([path], day=day)[0])[0]


def test_first_row_carrying_earlier_days_is_not_booked_to_its_day(tmp_path):
    ct, _ = load_ct(tmp_path, today=D)
    path = _session(tmp_path, "s1", [(Y + "T20:00:00Z", "msg_bdrk_y", 400000),
                                     (D + "T01:00:00Z", "msg_bdrk_d1", 100000),
                                     (D + "T03:00:00Z", "msg_bdrk_d2", 100000)])
    today = _priced(ct, path, D)
    assert 0 < today < _priced(ct, path, Y)
    # one terminal render at 02:00: the restored counter holds yesterday plus today so far
    _hist(ct, f"{D}T02:00:00Z s1 {D} 9.0 0 9.0 k=aaaa p=7")
    data = ct.collect("today")
    assert data["cloud_usd"] == pytest.approx(0.0)             # not yesterday's spend again
    assert data["estimated_uncovered_usd"] == pytest.approx(today, abs=1e-4)   # the whole day, 03:00 too
    quarantined = ct._merged_records()[1]
    assert [q["reason"] for q in quarantined if q["session_id"] == "s1"] == ["restored-counter-carry-in"]


def test_first_row_of_a_session_that_began_today_stays_the_ledger_figure(tmp_path):
    # its first render came after its first billed turn: cum > 0, baseline 0, but nothing earlier
    ct, _ = load_ct(tmp_path, today=D)
    _session(tmp_path, "s2", [(D + "T01:00:00Z", "msg_bdrk_t1", 100000)])
    _hist(ct, f"{D}T01:05:00Z s2 {D} 0.45 0 0.45 k=aaaa p=8")
    data = ct.collect("today")
    assert data["cloud_usd"] == pytest.approx(0.45)
    assert data["estimated_uncovered_usd"] == pytest.approx(0.0)
