import importlib.machinery
import importlib.util
import json
import os
import pathlib
import uuid
from datetime import datetime, timezone

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "bin" / "budget-tally.py"

DAY = "2026-12-09"
PREV = "2026-12-08"


def _load_bt(monkeypatch, tmp_path, cowork_dir=None):
    empty_proj = tmp_path / "empty_projects"
    empty_proj.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BUDGET_TALLY_PROJECTS_DIR", str(empty_proj))
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(tmp_path / "config"))   # never the real prices.json
    if cowork_dir is not None:
        monkeypatch.setenv("COST_TRACKER_COWORK_DIR", str(cowork_dir))
    mod_name = f"budget_tally_{uuid.uuid4().hex}"
    loader = importlib.machinery.SourceFileLoader(mod_name, str(SCRIPT_PATH))
    spec = importlib.util.spec_from_loader(mod_name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _cowork_tree(root, sub="c"):
    base = root / "a" / "b" / sub
    proj_dir = base / ".claude" / "projects" / "session"
    proj_dir.mkdir(parents=True, exist_ok=True)
    session_file = proj_dir / "11111111-2222-3333-4444-555555555555.jsonl"
    audit_file = base / "audit.jsonl"

    records = [
        {
            "type": "assistant",
            "entrypoint": "local-agent",
            "sessionId": "11111111-2222-3333-4444-555555555555",
            "timestamp": f"{DAY}T10:00:00Z",
            "message": {
                "id": "msg_bdrk_A",
                "model": "claude-sonnet",
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "cache_read_input_tokens": 1000,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 50,
                        "ephemeral_1h_input_tokens": 0,
                    },
                },
            },
        },
        {
            "type": "assistant",
            "entrypoint": "local-agent",
            "sessionId": "11111111-2222-3333-4444-555555555555",
            "timestamp": f"{DAY}T10:00:01Z",
            "message": {
                "id": "msg_bdrk_A",
                "model": "claude-sonnet",
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "cache_read_input_tokens": 1000,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 50,
                        "ephemeral_1h_input_tokens": 0,
                    },
                },
            },
        },
        {
            "type": "assistant",
            "entrypoint": "local-agent",
            "sessionId": "11111111-2222-3333-4444-555555555555",
            "timestamp": f"{DAY}T10:00:02Z",
            "message": {
                "id": "msg_bdrk_A",
                "model": "claude-sonnet",
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "cache_read_input_tokens": 1000,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 50,
                        "ephemeral_1h_input_tokens": 0,
                    },
                },
            },
        },
        {
            "type": "assistant",
            "entrypoint": "local-agent",
            "sessionId": "11111111-2222-3333-4444-555555555555",
            "timestamp": f"{DAY}T10:05:00Z",
            "message": {
                "id": "msg_bdrk_B",
                "model": "claude-sonnet",
                "usage": {
                    "input_tokens": 7,
                    "output_tokens": 3,
                    "cache_read_input_tokens": 0,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 0,
                        "ephemeral_1h_input_tokens": 0,
                    },
                },
            },
        },
        {
            "type": "assistant",
            "entrypoint": "local-agent",
            "sessionId": "11111111-2222-3333-4444-555555555555",
            "timestamp": f"{PREV}T23:59:00Z",
            "message": {
                "id": "msg_bdrk_C",
                "model": "claude-sonnet",
                "usage": {
                    "input_tokens": 999,
                    "output_tokens": 999,
                    "cache_read_input_tokens": 0,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 0,
                        "ephemeral_1h_input_tokens": 0,
                    },
                },
            },
        },
    ]

    with open(session_file, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")

    audit_record = {
        "type": "assistant",
        "entrypoint": "local-agent",
        "sessionId": "11111111-2222-3333-4444-555555555555",
        "timestamp": f"{DAY}T10:00:00Z",
        "message": {
            "id": "msg_bdrk_AUDIT",
            "model": "claude-sonnet",
            "usage": {
                "input_tokens": 50000,
                "output_tokens": 50000,
                "cache_read_input_tokens": 0,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 0,
                    "ephemeral_1h_input_tokens": 0,
                },
            },
        },
    }
    with open(audit_file, "w", encoding="utf-8") as f:
        f.write(json.dumps(audit_record) + "\n")

    noon = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    os.utime(session_file, (noon, noon))
    os.utime(audit_file, (noon, noon))
    return session_file


def test_cowork_transcript_is_found(monkeypatch, tmp_path):
    cowork_root = tmp_path / "cowork"
    session_file = _cowork_tree(cowork_root)
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=cowork_root)
    assert str(session_file) in bt.paths_for_day(DAY)


def test_cowork_audit_jsonl_ignored(monkeypatch, tmp_path):
    cowork_root = tmp_path / "cowork"
    _cowork_tree(cowork_root)
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=cowork_root)
    paths = bt.transcript_paths()
    assert len(paths) > 0
    assert not any(p.endswith("audit.jsonl") for p in paths)


def test_cowork_message_counted_once(monkeypatch, tmp_path):
    cowork_root = tmp_path / "cowork"
    _cowork_tree(cowork_root)
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=cowork_root)
    paths = bt.paths_for_day(DAY)
    usage, _ = bt.tally(paths, day=DAY)
    u = usage["claude-sonnet"]
    assert u["input"] == 107
    assert u["output"] == 13
    assert u["cache_read"] == 1000
    assert u["cache_write_5m"] == 50


def test_message_id_dedupe_spans_files(monkeypatch, tmp_path):
    cowork_root = tmp_path / "cowork"
    _cowork_tree(cowork_root, sub="c")
    _cowork_tree(cowork_root, sub="c2")
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=cowork_root)
    paths = bt.paths_for_day(DAY)
    assert len(paths) >= 2
    usage, _ = bt.tally(paths, day=DAY)
    u = usage["claude-sonnet"]
    assert u["input"] == 107
    assert u["output"] == 13
    assert u["cache_read"] == 1000
    assert u["cache_write_5m"] == 50


def test_previous_day_record_excluded(monkeypatch, tmp_path):
    cowork_root = tmp_path / "cowork"
    _cowork_tree(cowork_root)
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=cowork_root)
    paths = bt.paths_for_day(DAY)
    usage, _ = bt.tally(paths, day=DAY)
    u = usage["claude-sonnet"]
    assert u["input"] < 999
    assert u["input"] == 107


def test_missing_cowork_dir_is_zero(monkeypatch, tmp_path):
    monkeypatch.delenv("COST_TRACKER_COWORK_DIR", raising=False)
    bt = _load_bt(monkeypatch, tmp_path)
    bt.COWORK_DIR = str(tmp_path / "nope")
    assert bt.transcript_paths() == []


def test_cowork_dir_override_invalid_is_loud(monkeypatch, tmp_path):
    invalid_dir = tmp_path / "missing"
    monkeypatch.setenv("COST_TRACKER_COWORK_DIR", str(invalid_dir))
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=invalid_dir)
    with pytest.raises(ValueError, match="COST_TRACKER_COWORK_DIR"):
        bt.transcript_paths()


def test_default_cowork_dir_is_3p(monkeypatch, tmp_path):
    monkeypatch.delenv("COST_TRACKER_COWORK_DIR", raising=False)
    bt = _load_bt(monkeypatch, tmp_path)
    expected_suffix = os.path.join("Claude-3p", "local-agent-mode-sessions")
    assert bt.COWORK_DIR.endswith(expected_suffix)


# --- M1 QC (Mistral Large 4 review): close the green holes ------------------------------

def _audit_inside_projects(root, sub="c"):
    """An audit.jsonl INSIDE .claude/projects/ — only the basename filter can keep it out."""
    p = root / "a" / "b" / sub / ".claude" / "projects" / "session" / "audit.jsonl"
    p.write_text(json.dumps({
        "type": "assistant", "sessionId": "audit", "timestamp": f"{DAY}T10:00:00Z",
        "message": {"id": "msg_bdrk_AUDIT2", "model": "claude-sonnet",
                    "usage": {"input_tokens": 50000, "output_tokens": 50000}}}) + "\n")
    noon = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    os.utime(p, (noon, noon))
    return p


def test_audit_jsonl_inside_projects_is_ignored(monkeypatch, tmp_path):
    cowork_root = tmp_path / "cowork"
    _cowork_tree(cowork_root)
    audit = _audit_inside_projects(cowork_root)
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=cowork_root)
    assert str(audit) not in bt.transcript_paths()
    usage, _ = bt.tally(bt.paths_for_day(DAY), day=DAY)
    assert usage["claude-sonnet"]["input"] == 107


def test_default_cowork_dir_is_actually_globbed(monkeypatch, tmp_path):
    cowork_root = tmp_path / "cowork"
    session_file = _cowork_tree(cowork_root)
    monkeypatch.delenv("COST_TRACKER_COWORK_DIR", raising=False)
    bt = _load_bt(monkeypatch, tmp_path)
    bt.COWORK_DIR = str(cowork_root)
    assert str(session_file) in bt.transcript_paths()


def test_files_modified_today_includes_cowork(monkeypatch, tmp_path):
    cowork_root = tmp_path / "cowork"
    session_file = _cowork_tree(cowork_root)
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=cowork_root)
    bt.TODAY, bt.YESTERDAY = DAY, PREV
    assert str(session_file) in bt.files_modified_today()


def test_transcript_paths_is_the_union_of_both_roots(monkeypatch, tmp_path):
    cowork_root = tmp_path / "cowork"
    session_file = _cowork_tree(cowork_root)
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=cowork_root)
    proj = tmp_path / "empty_projects" / "-Users-x-p"
    proj.mkdir(parents=True)
    term = proj / "99999999-0000-0000-0000-000000000000.jsonl"
    term.write_text("\n")
    paths = bt.transcript_paths()
    assert str(term) in paths and str(session_file) in paths


def test_same_id_different_usage_is_deterministic(monkeypatch, tmp_path):
    """A re-adoption copy may carry DIFFERENT usage for the same message.id: the total must not
    depend on set() order. Files are read in sorted path order, first one wins. Six copies so an
    unsorted read passes by luck about once in 720 runs, not every other one."""
    cowork_root = tmp_path / "cowork"
    noon = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    for i in range(6):
        f = _cowork_tree(cowork_root, sub="c%d" % i)
        f.write_text(f.read_text().replace('"input_tokens": 100', '"input_tokens": %d' % (100 + i)))
        os.utime(f, (noon, noon))
    bt = _load_bt(monkeypatch, tmp_path, cowork_dir=cowork_root)
    opened = []
    real_open = open
    def recording_open(path, *a, **k):
        opened.append(str(path))
        return real_open(path, *a, **k)
    bt.open = recording_open        # module global shadows the builtin inside tally()
    usage, _ = bt.tally(bt.paths_for_day(DAY), day=DAY)
    opened = [p for p in opened if p.endswith(".jsonl")]
    assert len(opened) == 6 and opened == sorted(opened)
    assert usage["claude-sonnet"]["input"] == 107      # c0's copy wins (100 + 7)


def test_bad_override_surfaces_as_unavailable_estimate(tmp_path, monkeypatch):
    from conftest import load_ct
    ct, _ledger = load_ct(tmp_path, today=DAY)
    monkeypatch.setenv("COST_TRACKER_COWORK_DIR", str(tmp_path / "missing"))
    est = ct.estimate_unseen([DAY], set())
    assert est["source"] == "unavailable (ValueError)"
