"""2026-12-14: after 0.33.6 the SessionStart hook still took 7-8 s of its 10 s timeout.
_estimate_split() calls tally() once per key-period / process-start SLICE, and every call
re-opened and re-parsed the same transcripts (106 tally calls, ~384k json.loads in one run).
tally() now parses each transcript once per process into compact rows and filters those in
memory, in the same order as before; the cache key includes mtime and size, so a file that
changes is re-read."""
import builtins
import importlib.machinery
import importlib.util
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
D = "2026-12-14"


def _load_bt(tmp_path, monkeypatch):
    monkeypatch.setenv("BUDGET_TALLY_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("BUDGET_TALLY_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("BUDGET_TALLY_TODAY", D)
    monkeypatch.setenv("COST_TRACKER_HISTORY", str(tmp_path / "history.log"))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    loader = importlib.machinery.SourceFileLoader("bt_parse_once_under_test",
                                                  str(ROOT / "bin" / "budget-tally.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


def _asst(ts, mid, out, model="claude-opus-5"):
    return {"type": "assistant", "timestamp": ts,
            "message": {"id": mid, "model": model, "usage": {"input_tokens": 1, "output_tokens": out}}}


def _epoch(hhmm):
    from datetime import datetime, timezone
    return datetime.fromisoformat("%sT%s:00+00:00" % (D, hhmm)).replace(tzinfo=timezone.utc).timestamp()


RECORDS = [
    _asst(D + "T09:00:00Z", "msg_bdrk_a", 100),
    _asst(D + "T09:00:01Z", "msg_bdrk_a", 100),          # same response, 2nd content block: once
    _asst(D + "T11:00:00Z", "msg_bdrk_b", 20),
    _asst(D + "T11:30:00Z", "chatcmpl-local", 999),      # local-lane id: never priced
    _asst("2026-12-13T23:00:00Z", "msg_bdrk_old", 7),    # yesterday: not today's
    {"type": "user", "timestamp": D + "T11:31:00Z", "message": {"content": "hi"}},
]


def _write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def _out(usage):
    return {m: u["output"] for m, u in usage.items()}


def test_windowed_tallies_parse_the_transcript_once(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    p = tmp_path / "projects" / "proj" / "s1.jsonl"
    _write(p, RECORDS)
    opens = []
    real_open = builtins.open

    def counting_open(f, *a, **k):
        if str(f) == str(p):
            opens.append(f)
        return real_open(f, *a, **k)

    monkeypatch.setattr(builtins, "open", counting_open)
    whole, _ = bt.tally([str(p)])
    early, _ = bt.tally([str(p)], window=(_epoch("00:00"), _epoch("10:00")))
    late, _ = bt.tally([str(p)], window=(_epoch("10:00"), _epoch("23:59")))
    assert _out(whole) == {"claude-opus-5": 120}
    assert _out(early) == {"claude-opus-5": 100}
    assert _out(late) == {"claude-opus-5": 20}
    assert len(opens) == 1, "transcript re-opened per window: %d opens" % len(opens)


def test_changed_transcript_is_reread(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    p = tmp_path / "projects" / "proj" / "s2.jsonl"
    _write(p, RECORDS)
    assert _out(bt.tally([str(p)])[0]) == {"claude-opus-5": 120}
    _write(p, RECORDS + [_asst(D + "T12:00:00Z", "msg_bdrk_c", 5)])
    assert _out(bt.tally([str(p)])[0]) == {"claude-opus-5": 125}


def test_skip_sids_and_cross_file_ids_unchanged(tmp_path, monkeypatch):
    """A Cowork re-adopted copy (same ids, second file) still prices each id once, and a
    skipped (local-lane) session still contributes nothing."""
    bt = _load_bt(tmp_path, monkeypatch)
    a = tmp_path / "projects" / "p1" / "s3.jsonl"
    b = tmp_path / "projects" / "p2" / "s3copy.jsonl"
    c = tmp_path / "projects" / "p3" / "s4.jsonl"
    _write(a, RECORDS)
    _write(b, RECORDS)
    _write(c, [_asst(D + "T13:00:00Z", "msg_bdrk_z", 50)])
    assert _out(bt.tally([str(a), str(b)])[0]) == {"claude-opus-5": 120}
    assert _out(bt.tally([str(a), str(c)], skip_sids={"s4"})[0]) == {"claude-opus-5": 120}
