"""2026-12-15: `report --days 7` took 24.6 s and `--days 30` 209.5 s. The profile put 35 of 64 s in
transcript_paths(), which re-walked every transcript folder once per DAY (paths_for_day calls it
per estimate_day), and 11.7 s in classifier_calls(), which re-read every file once per day. Both
now do their work once per process: the walk is memoized on (PROJECTS_DIR, cowork root), and the
classifier events of a file are parsed once (keyed by mtime+size, like _ROWS_CACHE) and bucketed
by UTC day, with the tool-call dedupe kept per day so results equal the old per-day pass."""
import builtins
import glob
import importlib.machinery
import importlib.util
import json
import pathlib

import pytest
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DAYS = ["2026-12-%02d" % d for d in range(9, 16)]          # 7 UTC days, 12-09 .. 12-15


def _load_bt(tmp_path, monkeypatch, name="bt_range_perf_under_test"):
    monkeypatch.setenv("BUDGET_TALLY_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("BUDGET_TALLY_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("BUDGET_TALLY_TODAY", DAYS[-1])
    monkeypatch.setenv("COST_TRACKER_HISTORY", str(tmp_path / "history.log"))
    monkeypatch.setenv("COST_TRACKER_COWORK_DIR", str(tmp_path / "no-cowork"))
    (tmp_path / "no-cowork").mkdir(exist_ok=True)
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / "bin" / "budget-tally.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


def _tool_turn(day, hh, mid, tool_id, ctx=1000, mode=None):
    rec = {"type": "assistant", "timestamp": "%sT%s:00:00Z" % (day, hh),
           "message": {"id": mid, "model": "claude-opus-5",
                       "usage": {"input_tokens": ctx, "output_tokens": 5},
                       "content": [{"type": "tool_use", "id": tool_id, "name": "Bash"}]}}
    if mode:
        rec["permissionMode"] = mode
    return rec


def _write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def _tree(tmp_path):
    """Two sessions over three days: auto mode set once at the top of s1 (it carries across
    days), a tool_use block repeated within one day (counted once), and the SAME block id on
    two different days (each day counts it, as the per-day pass did)."""
    p = tmp_path / "projects"
    s1 = [{"type": "user", "permissionMode": "auto", "timestamp": "2026-12-10T08:00:00Z"},
          _tool_turn("2026-12-10", "09", "msg_bdrk_1", "tu_a"),
          _tool_turn("2026-12-10", "10", "msg_bdrk_1", "tu_a"),       # same block again: once
          _tool_turn("2026-12-11", "09", "msg_bdrk_2", "tu_b", ctx=2000),
          _tool_turn("2026-12-12", "00", "msg_bdrk_3", "tu_b")]       # same id, next day: counted
    s2 = [_tool_turn("2026-12-11", "12", "msg_bdrk_4", "tu_c", mode="auto")]
    _write(p / "proj-a" / "s1.jsonl", s1)
    _write(p / "proj-b" / "s2.jsonl", s2)
    return p


@pytest.mark.parametrize("mode", ["walk", "glob"])
def test_seven_days_walk_the_tree_once(tmp_path, monkeypatch, mode):
    """Listing the tree happens ONCE across seven days, in the default single-pass walk (0.39.7) and in the
    opt-in glob alike: paths_for_day() must never re-list it per day."""
    monkeypatch.setenv("BUDGET_TALLY_TRANSCRIPT_WALK", mode)
    bt = _load_bt(tmp_path, monkeypatch)
    _tree(tmp_path)
    calls = []
    real_glob = glob.glob
    real_walk = bt._walk_jsonl

    def counting_glob(pattern, *a, **k):
        calls.append(("glob", pattern))
        return real_glob(pattern, *a, **k)

    def counting_walk(root):
        calls.append(("walk", root))
        return real_walk(root)

    monkeypatch.setattr(bt.glob, "glob", counting_glob)
    monkeypatch.setattr(bt, "_walk_jsonl", counting_walk)
    for d in DAYS:
        bt.paths_for_day(d)
    walks = [c for c in calls if c[0] == mode and c[1].startswith(str(tmp_path / "projects"))]
    assert len(walks) == 1, calls
    other = "glob" if mode == "walk" else "walk"
    assert not [c for c in calls if c[0] == other and c[1].startswith(str(tmp_path / "projects"))], calls


def test_each_transcript_opened_once_for_classifier_calls(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    _tree(tmp_path)
    paths = bt.transcript_paths()
    opens = {}
    real_open = builtins.open

    def counting_open(f, *a, **k):
        opens[str(f)] = opens.get(str(f), 0) + 1
        return real_open(f, *a, **k)

    monkeypatch.setattr(builtins, "open", counting_open)
    for d in DAYS:
        bt.classifier_calls(paths, d)
    assert paths and all(opens.get(p, 0) <= 1 for p in paths), opens


def test_results_identical_to_a_cold_run(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    _tree(tmp_path)
    paths = bt.transcript_paths()
    warm = {d: bt.classifier_calls(paths, d) for d in DAYS}
    # the expected per-day counts, worked out from _tree by hand
    assert warm["2026-12-10"] == (1, 1000)
    assert warm["2026-12-11"] == (2, 3000)
    assert warm["2026-12-12"] == (1, 1000)
    assert warm["2026-12-09"] == (0, 0)
    # a file that changes (size and mtime) is read again, not served from the memo
    s2 = tmp_path / "projects" / "proj-b" / "s2.jsonl"
    with open(s2, "a") as f:
        f.write(json.dumps(_tool_turn("2026-12-11", "13", "msg_bdrk_5", "tu_d")) + "\n")
    assert bt.classifier_calls(paths, "2026-12-11") == (3, 4000)
    bt._clear_scan_memos()
    assert not bt._PATHS_MEMO and not bt._CLASSIFIER_MEMO      # M1 R5: the clear clears
    cold = {d: bt.classifier_calls(paths, d) for d in DAYS}
    assert cold == {**warm, "2026-12-11": (3, 4000)}


def test_memo_keyed_on_projects_dir(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    _tree(tmp_path)
    first = sorted(bt.transcript_paths())
    other = tmp_path / "other-projects"
    _write(other / "p" / "only.jsonl", [_tool_turn("2026-12-10", "09", "msg_bdrk_9", "tu_z")])
    monkeypatch.setattr(bt, "PROJECTS_DIR", str(other))
    assert sorted(bt.transcript_paths()) == [str(other / "p" / "only.jsonl")]
    monkeypatch.setattr(bt, "PROJECTS_DIR", str(tmp_path / "projects"))
    assert sorted(bt.transcript_paths()) == first


def test_warm_days_never_touch_the_file_again(tmp_path, monkeypatch):
    """M1 R2: counting builtins.open misses a read through pathlib or os.open. This one holds
    for any read API: once a day has been asked, the files are made unreadable and every other
    day must still answer from the parse already done (mode 0 keeps mtime and size)."""
    bt = _load_bt(tmp_path, monkeypatch)
    _tree(tmp_path)
    paths = bt.transcript_paths()
    first = bt.classifier_calls(paths, DAYS[0])
    for f in paths:
        pathlib.Path(f).chmod(0)
    try:
        later = {d: bt.classifier_calls(paths, d) for d in DAYS}
    finally:
        for f in paths:
            pathlib.Path(f).chmod(0o644)
    assert first == (0, 0)
    assert later["2026-12-10"] == (1, 1000) and later["2026-12-11"] == (2, 3000)
