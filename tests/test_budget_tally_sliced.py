"""2026-12-20: `_estimate_split` called tally() once per desktop-app-start slice (230 per hook run) and
each call walked every cached row to apply its window. tally_sliced() buckets the same records in ONE
pass; these tests pin it EQUAL to the per-window tally() on the shapes where a bucketing shortcut
goes wrong (boundary record, id claimed across slices, zero-width slice, local id, no timestamp,
other day) and pin that _estimate_split now needs at most two passes."""
import importlib.machinery
import importlib.util
import json
import pathlib
import sys
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parent.parent
DAY = "2026-12-15"


def _load_bt(tmp_path, monkeypatch, name="bt_sliced_under_test"):
    monkeypatch.setenv("BUDGET_TALLY_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("BUDGET_TALLY_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("BUDGET_TALLY_TODAY", DAY)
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


def _epoch(hhmmss, day=DAY):
    return datetime.fromisoformat("%sT%s+00:00" % (day, hhmmss)).timestamp()


def _rec(hhmmss, mid, inp, out=1, day=DAY, model="claude-opus-5", ts=True):
    r = {"type": "assistant",
         "message": {"id": mid, "model": model, "usage": {"input_tokens": inp, "output_tokens": out}}}
    if ts:
        r["timestamp"] = "%sT%sZ" % (day, hhmmss)
    return r


def _write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def _fixture(tmp_path):
    p = tmp_path / "projects"
    _write(p / "a" / "s1.jsonl", [
        _rec("03:00:00", "msg_bdrk_dup", 1000),          # first copy: slice 0
        _rec("05:59:59", "msg_bdrk_a", 10),              # just before boundary 1
        _rec("06:00:00", "msg_bdrk_b", 200),             # EXACTLY on boundary 1 -> slice 1
        _rec("09:00:00", "msg_bdrk_dup", 1000),          # same id again, slice 1: counted once, in slice 0
        _rec("12:00:00", "msg_bdrk_c", 3000),            # on boundary 2 (== duplicate boundary)
        _rec("13:00:00", "chatcmpl-local", 77777),       # local id: never priced
        _rec("00:00:01", "msg_bdrk_prev", 55, day="2026-12-14"),   # other day
        _rec("14:00:00", "msg_bdrk_nots", 99, ts=False),            # no timestamp
        _rec("20:00:00", "msg_bdrk_d", 40000, model="claude-opus-5"),
    ])
    _write(p / "b" / "s2.jsonl", [
        _rec("07:00:00", "msg_bdrk_e", 500, model="claude-sonnet-5"),
        _rec("15:00:00", "msg_bdrk_f", 6, model="some-unknown-model"),
    ])
    return sorted(str(x) for x in p.rglob("*.jsonl"))


def _starts():
    inf = float("inf")
    b1, b2, b3 = _epoch("06:00:00"), _epoch("12:00:00"), _epoch("18:00:00")
    return [-inf, b1, b2, b2, b3]           # slice 2 = [b2, b2) is zero-width


def _plain(usage):
    return {m: dict(v) for m, v in usage.items()}


def test_sliced_equals_per_window_tally(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    paths = _fixture(tmp_path)
    starts = _starts()
    bt.SEEN_MODELS.clear()
    got = bt.tally_sliced(paths, starts, day=DAY)
    # asserted HERE, before the reference tally() calls below add the same models themselves
    assert {"claude-opus-5", "claude-sonnet-5", "some-unknown-model"} <= bt.SEEN_MODELS
    assert len(got) == len(starts)
    inf = float("inf")
    ends = starts[1:] + [inf]
    nonempty = 0
    for i, (usage, unknown) in enumerate(got):
        want_usage, want_unknown = bt.tally(paths, day=DAY, window=(starts[i], ends[i]))
        assert _plain(usage) == _plain(want_usage), i
        assert unknown == want_unknown, i
        nonempty += bool(want_usage)
    assert nonempty >= 3                      # the fixture really spreads across several slices
    assert not got[2][0]                      # the zero-width slice stays empty
    flat = {m: v["input"] for m, v in got[0][0].items()}
    assert flat["claude-opus-5"] == 1000 + 10  # dup id counted once, in its FIRST slice
    assert got[1][0]["claude-opus-5"]["input"] == 200   # the on-boundary record belongs to the later slice
    assert "some-unknown-model" in got[-2][1] | got[-1][1]   # 15:00 falls in slice [b2, b3) = index 3


def test_sliced_skips_sessions(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    paths = _fixture(tmp_path)
    starts = _starts()
    got = bt.tally_sliced(paths, starts, day=DAY, skip_sids={"s2"})
    for i, (usage, unknown) in enumerate(got):
        ends = starts[1:] + [float("inf")]
        want, _unk = bt.tally(paths, day=DAY, skip_sids={"s2"}, window=(starts[i], ends[i]))
        assert _plain(usage) == _plain(want), i


def test_estimate_split_single_pass(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    paths = _fixture(tmp_path)
    monkeypatch.setattr(bt, "surface_of", lambda p: "desktop" if p.endswith("s1.jsonl") else "other")
    b = [_epoch("06:00:00"), _epoch("12:00:00"), _epoch("18:00:00")]
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: [(b[0], "k1"), (b[1], "k2"), (b[2], "k3")])
    monkeypatch.setattr(bt, "desktop_process_starts", lambda: {})
    monkeypatch.setattr(bt, "desktop_app_starts", lambda: [])
    calls = {"tally": 0, "sliced": 0}
    real_tally, real_sliced = bt.tally, bt.tally_sliced

    def counting_tally(*a, **k):
        calls["tally"] += 1
        return real_tally(*a, **k)

    def counting_sliced(*a, **k):
        calls["sliced"] += 1
        return real_sliced(*a, **k)

    # reference answer from the OLD per-window loop, computed before the counters go in
    by_hint, unattributed, unknown, priced_any = bt._estimate_split(paths, day=DAY)
    monkeypatch.setattr(bt, "tally", counting_tally)
    monkeypatch.setattr(bt, "tally_sliced", counting_sliced)
    got = bt._estimate_split(paths, day=DAY)
    assert got == (by_hint, unattributed, unknown, priced_any)
    assert calls == {"tally": 0, "sliced": 2}, calls     # one pass per job, no per-window calls
    assert by_hint and priced_any


def _split_env(bt, monkeypatch, paths, periods, skip=None):
    monkeypatch.setattr(bt, "surface_of", lambda p: "desktop" if p.endswith("s1.jsonl") else "other")
    monkeypatch.setattr(bt, "desktop_key_periods", lambda: periods)
    monkeypatch.setattr(bt, "desktop_process_starts", lambda: {})
    monkeypatch.setattr(bt, "desktop_app_starts", lambda: [])


def _reference_split(bt, paths, slices_by_job, skip=None):
    """The OLD per-window loop, spelled out: one tally() per non-zero-width slice."""
    by_hint, unattributed = {}, 0.0
    for ps, slices in slices_by_job:
        for a, b, hint in slices:
            if a >= b or not ps:
                continue
            usd, _p, _u = bt._price(bt.tally(ps, day=DAY, skip_sids=skip, window=(a, b))[0])
            if hint:
                by_hint[hint] = round(by_hint.get(hint, 0.0) + usd, 4)
            else:
                unattributed += usd
    return by_hint, round(unattributed, 4)


def test_estimate_split_falls_back_on_unsorted_periods(tmp_path, monkeypatch):
    """Slices that chain end-to-start but whose starts go DOWN are not bucketable: the guard must send
    them down the per-window path, and the answer must equal the old loop's (overlaps and all)."""
    bt = _load_bt(tmp_path, monkeypatch)
    paths = _fixture(tmp_path)
    p1, p2 = _epoch("12:00:00"), _epoch("06:00:00")          # descending
    _split_env(bt, monkeypatch, paths, [(p1, "k1"), (p2, "k2")])
    inf = float("inf")
    desk = [p for p in paths if p.endswith("s1.jsonl")]
    oth = [p for p in paths if not p.endswith("s1.jsonl")]
    want = _reference_split(bt, paths, [(oth, [(-inf, inf, None)]),
                                        (desk, [(-inf, p1, None), (p1, p2, "k1"), (p2, inf, "k2")])])
    calls = {"sliced": 0}
    real = bt.tally_sliced
    monkeypatch.setattr(bt, "tally_sliced", lambda *a, **k: (calls.__setitem__("sliced", calls["sliced"] + 1), real(*a, **k))[1])
    got = bt._estimate_split(paths, day=DAY)
    assert (got[0], got[1]) == want
    assert calls["sliced"] == 1                              # only the 'other' job (a single slice) is bucketed


def test_estimate_split_honours_skip_sids(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    paths = _fixture(tmp_path)
    b = [_epoch("06:00:00"), _epoch("12:00:00")]
    _split_env(bt, monkeypatch, paths, [(b[0], "k1"), (b[1], "k2")])
    inf = float("inf")
    desk = [p for p in paths if p.endswith("s1.jsonl")]
    oth = [p for p in paths if not p.endswith("s1.jsonl")]
    want = _reference_split(bt, paths, [(oth, [(-inf, inf, None)]),
                                        (desk, [(-inf, b[0], None), (b[0], b[1], "k1"), (b[1], inf, "k2")])],
                            skip={"s1"})
    by_hint, unattributed, _u, _p = bt._estimate_split(paths, day=DAY, skip_sids={"s1"})
    assert (by_hint, unattributed) == want
    assert set(by_hint.values()) == {0.0} and unattributed > 0   # s1 (desktop) fully skipped, s2 still priced
    unskipped = bt._estimate_split(paths, day=DAY)[0]
    assert any(v > 0 for v in unskipped.values())            # the fixture does carry desktop spend


def test_estimate_split_skips_zero_width_slice(tmp_path, monkeypatch):
    bt = _load_bt(tmp_path, monkeypatch)
    paths = _fixture(tmp_path)
    b0, b1 = _epoch("06:00:00"), _epoch("12:00:00")
    _split_env(bt, monkeypatch, paths, [(b0, "k1"), (b1, "k2"), (b1, "k3")])   # k2 = [b1, b1)
    by_hint = bt._estimate_split(paths, day=DAY)[0]
    assert "k2" not in by_hint and {"k1", "k3"} <= set(by_hint), by_hint
