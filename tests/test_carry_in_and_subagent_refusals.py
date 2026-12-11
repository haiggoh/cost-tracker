"""0.27.3 regressions (2026-12-08).

1. History trim: a session's first SURVIVING row sits mid-lifetime (cum 208.94, baseline
   199.12, p= tagged). The carry-in seed must be continued, so the day is cum - baseline —
   not the whole lifetime (4cbbcaf1 booked $208.94 to cccc on the log's first day).
2. Refusals written inside subagent transcripts (<proj>/<sid>/subagents/[workflows/<wf>/]
   agent-*.jsonl) are real gateway refusals of the PARENT session and must be found.
"""
import json
import os
import pathlib

import pytest

from conftest import load_ct

D = "2026-09-03"
SID = "22222222-2222-2222-2222-222222222222"
KILL = ("API Error: Request rejected (429) · Budget has been exceeded! "
        "Key=Fake-A (sk-...aaaa) Current cost: {cost}, Max budget: {cap}")


def _hist(ct, *rows):
    pathlib.Path(ct.HISTORY_PATH).write_text("".join(r + "\n" for r in rows))


@pytest.mark.parametrize("pid", [" p=17959", ""], ids=["pid-tagged", "legacy"])
def test_first_surviving_row_mid_lifetime_books_only_the_day(tmp_path, pid):
    ct, _ = load_ct(tmp_path, today=D)
    _hist(ct,
          f"{D}T01:58:15Z {SID} {D} 208.94 199.12 208.94 k=aaaa{pid}",
          f"{D}T03:00:00Z {SID} {D} 212.00 199.12 212.00 k=aaaa{pid}")
    by_key = ct.collect("today")["by_key"]
    assert by_key == pytest.approx({"aaaa": 212.00 - 199.12})


def _refusal_line(ts):
    return json.dumps({"type": "assistant", "timestamp": ts, "isApiErrorMessage": True,
                       "message": {"content": [{"type": "text",
                                                "text": KILL.format(cost="43.1", cap="40.0")}]}})


@pytest.mark.parametrize("sub", ["subagents", "subagents/workflows/wf_1"])
def test_subagent_refusal_is_found_and_names_the_parent_session(tmp_path, sub):
    os.environ["COST_TRACKER_JOYIA_HOME"] = str(tmp_path / "no-joyia")
    ct, _ = load_ct(tmp_path, today=D)
    d = pathlib.Path(ct.TRANSCRIPTS_DIR) / "-Users-someone" / SID / sub
    d.mkdir(parents=True)
    (d / "agent-abc.jsonl").write_text(_refusal_line(f"{D}T11:00:00.000Z") + "\n")
    obs = ct.find_refusals(since_days=100000)["observations"]
    assert len(obs) == 1
    assert obs[0]["sid"] == SID
