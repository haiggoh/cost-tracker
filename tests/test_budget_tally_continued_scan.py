"""2026-12-13: _find_continued_in_pairs() walked every transcript under PROJECTS_DIR
(~10k dirs, ~3 GB, read to EOF) during the SessionStart hook, though its only caller
(_dedupe_rewind_pairs) keeps a pair only when BOTH ends are in today's ledger set.
Profiled: ~22 s of the hook's 25 s warm run, killed at its 10 s timeout in 38% of CLI
and 60% of desktop sessions. The scan now accepts the candidate session ids and opens
only those transcripts; the file holding a continued-in record always belongs to one
end of the pair, and both ends are in the caller's set, so nothing used is lost."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
D = "2026-12-13"


def _load_bt(projects, ledger_dir, history, monkeypatch):
    monkeypatch.setenv("BUDGET_TALLY_PROJECTS_DIR", str(projects))
    monkeypatch.setenv("BUDGET_TALLY_LEDGER_DIR", str(ledger_dir))
    monkeypatch.setenv("BUDGET_TALLY_TODAY", D)
    monkeypatch.setenv("COST_TRACKER_HISTORY", str(history))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    loader = importlib.machinery.SourceFileLoader("bt_continued_scan_under_test",
                                                  str(ROOT / "bin" / "budget-tally.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


def _write_transcript(projects, sid, records):
    d = projects / ("proj-" + sid)
    d.mkdir(parents=True, exist_ok=True)
    (d / (sid + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in records))


def _continued_record(parent, child):
    return {"type": "system", "sessionId": parent, "continuedInSessionId": child,
            "timestamp": D + "T10:00:00Z"}


def _counting_open(monkeypatch, projects):
    """Counts opens of *.jsonl under `projects` so the test can prove the scan did not
    read the transcripts it does not need."""
    real_open = open
    opened = []

    def counting(file, *a, **k):
        try:
            p = os.fspath(file)
        except TypeError:
            p = None
        if p and p.startswith(str(projects)) and p.endswith(".jsonl"):
            opened.append(p)
        return real_open(file, *a, **k)

    monkeypatch.setattr("builtins.open", counting)
    return opened


def test_dedupe_rewind_pairs_scans_only_ledger_sessions(tmp_path, monkeypatch):
    """Red on the old code: it opened all 201 fixture transcripts; the fix opens only
    the candidate session's own file, and the rewind pair is still detected."""
    projects = tmp_path / "projects"
    ledger = tmp_path / "cost-ledger"
    ledger.mkdir()
    hist = tmp_path / "cost-ledger-history.log"
    parent, child = "sess-parent", "sess-child"
    _write_transcript(projects, parent, [_continued_record(parent, child)])
    for i in range(200):
        _write_transcript(projects, "sess-dummy-%03d" % i,
                          [{"type": "user", "timestamp": D + "T09:00:00Z"}])
    (ledger / parent).write_text(D + " 10.00 0\n")
    (ledger / child).write_text(D + " 12.50 10.00\n")
    hist.write_text(D + "T09:30:00Z " + child + " " + D + " 10.00 0 10.00\n")
    bt = _load_bt(projects, ledger, hist, monkeypatch)
    opened = _counting_open(monkeypatch, projects)
    out = {parent: 5.0, child: 2.5}
    bt._dedupe_rewind_pairs(out)
    assert out[parent] == 0.0   # rewind signature matched: parent's spend subsumed by child
    assert opened == [str(projects / ("proj-" + parent) / (parent + ".jsonl"))]


def test_find_continued_in_pairs_candidate_filter(tmp_path, monkeypatch):
    """candidate_sids restricts the scan; the default (None) keeps the old full scan."""
    projects = tmp_path / "projects"
    ledger = tmp_path / "cost-ledger"
    ledger.mkdir()
    hist = tmp_path / "cost-ledger-history.log"
    hist.write_text("")
    parent, child = "sess-parent", "sess-child"
    _write_transcript(projects, parent, [_continued_record(parent, child)])
    _write_transcript(projects, "sess-other", [_continued_record("x", "y")])
    bt = _load_bt(projects, ledger, hist, monkeypatch)
    assert sorted(bt._find_continued_in_pairs({parent, child})) == [(parent, child)]
    assert sorted(bt._find_continued_in_pairs()) == [(parent, child), ("x", "y")]
