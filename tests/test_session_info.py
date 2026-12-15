"""`cost-tracker session-info` — the Cost panel's transcript reader (Task 9).

Drives the REAL CLI as a subprocess with a hermetic environment (own projects,
Cowork, ledger, config roots), because what is under test is the argv the panel
will build plus the transcript derivation behind it — not a function in isolation.
Every fixture is a hand-written JSONL in a tmp dir; the user's real
~/.claude/projects is never read.
"""
import datetime
import json
import os
import pathlib
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
CT = ROOT / "bin" / "cost-tracker"

SID = "b3506ecc-54ee-4cc7-a79c-f050f3f1c626"
CWD = "/tmp/ct-t9-cwd"

KEYS = ["branch", "ctx_pct", "ctx_tokens", "dir", "effort", "ended_at",
        "lines_added", "lines_removed", "model", "rate_5h_pct", "rate_7d_pct",
        "session_kind", "session_saved_usd", "session_usd", "source", "worktree"]


def _env(tmp_path, cowork=None):
    projects = tmp_path / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    cowork = pathlib.Path(cowork or (tmp_path / "cowork-none"))
    cowork.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "COST_TRACKER_PROJECTS_DIR": str(projects),
        "BUDGET_TALLY_PROJECTS_DIR": str(projects),
        "COST_TRACKER_COWORK_DIR": str(cowork),
        "COST_TRACKER_CONFIG_DIR": str(tmp_path / "config"),
        "COST_TRACKER_LEDGER_DIR": str(tmp_path / "cost-ledger"),
        "COST_TRACKER_HISTORY": str(tmp_path / "history.log"),
        "COST_TRACKER_SAVINGS_CMD": "/bin/false",
        "COST_TRACKER_TODAY": "2026-12-10",
        "COST_TRACKER_JOYIA_HOME": str(tmp_path / "no-joyia"),
        "COST_TRACKER_NO_SPAWN": "1",
        "COST_TRACKER_NO_MENU": "1",
    })
    for var in ("COST_TRACKER_CAP_USD", "BUDGET_TALLY_CAP_USD",
                "COST_TRACKER_REMEMBER_DIRS", "COST_TRACKER_SG_LOG"):
        env.pop(var, None)
    # a saved figure is shown at the phantom basis; tests start on the stored one (opus, uncached)
    env.update({"COST_TRACKER_PHANTOM_BASIS": "opus", "COST_TRACKER_PHANTOM_CACHE": "off"})
    return env


def _run(env, *args):
    return subprocess.run(["sh", str(CT)] + list(args),
                           capture_output=True, text=True, env=env)


def _write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")
    return path


def _assistant(model, ts, usage, cwd=CWD):
    return {"type": "assistant", "sessionId": SID, "timestamp": ts, "cwd": cwd,
            "gitBranch": "t9", "version": "2.1.332",
            "message": {"model": model, "usage": usage}}


def _api_request(ts, effort):
    return {"type": "api-request", "sessionId": SID, "timestamp": ts,
            "params": {"model": "claude-opus-5-5",
                       "output_config": {"effort": effort}}}


def _cost_state(cost, added, removed, ts):
    return {"type": "cost-state", "sessionId": SID, "startTime": ts,
            "totalCostUSD": cost, "totalLinesAdded": added,
            "totalLinesRemoved": removed}


def _local_hms(iso_z):
    """ended_at's expected value: the UTC ISO instant in LOCAL time, HH:MM:SS."""
    dt = datetime.datetime.fromisoformat(iso_z.replace("Z", "+00:00"))
    return dt.astimezone().strftime("%H:%M:%S")


def test_session_info_from_code_tab_transcript(tmp_path):
    """Full parity payload from a Code-tab-shaped transcript: the NEWEST record of
    each kind wins, not the first, and the exact key set is what the panel reads."""
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _assistant("claude-sonnet-5-5", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 11, "cache_read_input_tokens": 22,
                    "cache_creation_input_tokens": 33, "output_tokens": 4}),
        _cost_state(1.75, 12, 3, 1795771285153),
        _api_request("2026-12-10T09:05:00.000Z", "high"),
        _assistant("claude-opus-5-5", "2026-12-10T12:34:56.789Z",
                   {"input_tokens": 70000, "cache_read_input_tokens": 20000,
                    "cache_creation_input_tokens": 80000, "output_tokens": 9}),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert sorted(d) == KEYS
    assert d["model"] == "claude-opus-5-5"
    assert d["ctx_tokens"] == 170000
    assert d["ctx_pct"] is None            # no [1m] in the model id
    assert d["effort"] == "high"
    assert d["session_usd"] == 1.75
    assert d["lines_added"] == 12
    assert d["lines_removed"] == 3
    assert d["ended_at"] == _local_hms("2026-12-10T12:34:56.789Z")
    assert d["source"] == "transcript"
    assert d["dir"] == CWD


def test_session_info_missing_fields_are_null(tmp_path):
    """Every field the transcript cannot supply is null — never 0 as a stand-in.
    A non-[1m] model keeps ctx_tokens (missing parts count 0) but drops ctx_pct."""
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _assistant("claude-sonnet-5-5", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 10}),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert d["ctx_tokens"] == 10
    for key in ("ctx_pct", "rate_5h_pct", "rate_7d_pct", "session_usd",
                "lines_added", "lines_removed", "effort"):
        assert d[key] is None, key


def test_session_info_ctx_pct_for_1m_model(tmp_path):
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _assistant("claude-opus-5-5[1m]", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 100000, "cache_read_input_tokens": 50000,
                    "cache_creation_input_tokens": 100000}),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert d["ctx_tokens"] == 250000
    assert d["ctx_pct"] == 25.0


def test_session_info_cowork_root(tmp_path):
    """The same id living only under the Cowork host tree still resolves —
    the roots come from budget-tally's transcript_paths(), not a re-implementation."""
    env = _env(tmp_path, cowork=tmp_path / "cowork")
    _write(tmp_path / "cowork" / "x" / ".claude" / "projects" / "p" / (SID + ".jsonl"), [
        _assistant("claude-opus-5-5", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 5, "cache_read_input_tokens": 5}),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(r.stdout)["model"] == "claude-opus-5-5"


def test_session_info_unknown_session_exits_nonzero(tmp_path):
    env = _env(tmp_path)
    r = _run(env, "session-info", "--session", "no-such-session", "--json")
    assert r.returncode == 1
    assert r.stdout.strip() == ""
    assert "no-such-session" in r.stderr


def test_session_info_help():
    r = _run(dict(os.environ), "session-info", "--help")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "--session" in r.stdout


def test_session_info_text_output_skips_null_fields(tmp_path):
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _assistant("claude-opus-5-5", "2026-12-10T09:00:00.000Z",
                   {"input_tokens": 4}),
    ])
    r = _run(env, "session-info", "--session", SID)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = [ln for ln in r.stdout.splitlines() if ln]
    assert "model: claude-opus-5-5" in lines
    assert "source: transcript" in lines
    assert not any(ln.startswith("effort:") or ln.startswith("session_usd:")
                   for ln in lines), lines


def test_session_info_default_picks_newest_matching_cwd(tmp_path):
    """No --session: the newest transcript whose records carry --cwd wins, so a
    newer transcript from another directory is skipped, not merely deprioritised."""
    env = _env(tmp_path)
    older = tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl")
    _write(older, [_assistant("claude-opus-5-5", "2026-12-10T09:00:00.000Z",
                              {"input_tokens": 7})])
    other = tmp_path / "projects" / "-tmp-elsewhere" / ("f" * 36 + ".jsonl")
    _write(other, [_assistant("claude-sonnet-5-5", "2026-12-10T13:00:00.000Z",
                              {"input_tokens": 7}, cwd="/tmp/elsewhere")])
    import time
    os.utime(older, (time.time() - 100, time.time() - 100))
    os.utime(other, (time.time(), time.time()))
    r = _run(env, "session-info", "--cwd", CWD, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert d["model"] == "claude-opus-5-5"
    assert d["dir"] == CWD


def test_session_info_no_cwd_match_exits_nonzero(tmp_path):
    """A transcript in another directory is not a fallback: resolving by cwd misses
    and exits, rather than silently reporting somebody else's session."""
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-elsewhere" / (SID + ".jsonl"),
           [_assistant("claude-opus-5-5", "2026-12-10T09:00:00.000Z",
                       {"input_tokens": 7}, cwd="/tmp/elsewhere")])
    r = _run(env, "session-info", "--cwd", "/tmp/ct-t9-cwd", "--json")
    assert r.returncode == 1
    assert r.stdout.strip() == ""
    assert "no transcript" in r.stderr

def test_the_newest_cost_state_and_effort_win(tmp_path):
    """Deferred minor (M5 R3): with one record of each kind, 'newest wins' was untested —
    reading the FIRST cost-state / api-request would have stayed green."""
    env = _env(tmp_path)
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), [
        _cost_state(0.10, 1, 1, 1795771200000),
        _api_request("2026-12-10T09:00:00.000Z", "low"),
        _assistant("claude-opus-5-5", "2026-12-10T09:01:00.000Z", {"input_tokens": 5}),
        _cost_state(1.75, 12, 3, 1795771285153),
        _api_request("2026-12-10T09:05:00.000Z", "high"),
    ])
    r = _run(env, "session-info", "--session", SID, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(r.stdout)
    assert (d["session_usd"], d["lines_added"], d["effort"]) == (1.75, 12, "high")


# ---- 0.37.0: the session's kind (free lane or paid) and what a free session saved ----------------

def _info(tmp_path, *flags, cost=12.5, env_extra=None):
    """session-info --json for a fixture session; cost None = a transcript with no cost-state."""
    env = _env(tmp_path)
    env.update(env_extra or {})
    for var in [k for k, v in env.items() if v is None]:    # None in env_extra = unset
        del env[var]
    for var in ("LA_REMOTE_PROXY_PORT_MIN", "LA_REMOTE_PROXY_PORT_MAX"):
        if not (env_extra and var in env_extra):
            env.pop(var, None)
    recs = [_assistant("claude-opus-5-5", "2026-12-10T09:00:00.000Z", {"input_tokens": 5})]
    if cost is not None:
        recs.append(_cost_state(cost, 1, 0, 1795771285153))
    _write(tmp_path / "projects" / "-tmp-ct-t9-cwd" / (SID + ".jsonl"), recs)
    r = _run(env, "session-info", "--session", SID, "--json", *flags)
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout)


# the status line's rule (bin/statusline-render.sh _url_in_free_api_band + its local ports)
KIND_CASES = [
    ("http://localhost:4141", {}, "free_api"),
    ("http://localhost:4190", {}, "free_api"),
    ("http://127.0.0.1:4160/v1", {}, "free_api"),
    ("http://localhost:4140", {}, "unknown"),
    ("http://localhost:4191", {}, "unknown"),
    ("http://127.0.0.2:4150", {}, "unknown"),
    ("http://localhost.evil.test:4150", {}, "unknown"),
    ("http://example.com:4150", {}, "unknown"),
    ("http://localhost:abc", {}, "unknown"),
    ("localhost:4150", {}, "unknown"),
    ("http://localhost:8000", {}, "local"),
    ("http://127.0.0.1:8010", {}, "local"),
    ("http://localhost:8011", {}, "unknown"),
    ("http://localhost:7999", {}, "unknown"),                 # the local range starts at 8000
    ("https://localhost:8000", {}, "unknown"),                # a local server is plain http
    ("http://localhost:4140", {"LA_REMOTE_PROXY_PORT_MIN": "x"}, "unknown"),   # a bad bound is the DEFAULT, not 0
    ("http://localhost:4191", {"LA_REMOTE_PROXY_PORT_MAX": "y"}, "unknown"),   # ...nor 65535
    ("https://api.anthropic.com", {}, "cloud"),
    ("https://llmgw.example.test/x", {}, "cloud"),
    ("", {}, "unknown"),
    ("http://localhost:5005", {"LA_REMOTE_PROXY_PORT_MIN": "5000", "LA_REMOTE_PROXY_PORT_MAX": "5010"}, "free_api"),
    ("http://localhost:4150", {"LA_REMOTE_PROXY_PORT_MIN": "5000", "LA_REMOTE_PROXY_PORT_MAX": "5010"}, "unknown"),
    ("http://localhost:4150", {"LA_REMOTE_PROXY_PORT_MIN": "x"}, "free_api"),
    ("http://localhost:4190", {"LA_REMOTE_PROXY_PORT_MAX": "y"}, "free_api"),
]


@pytest.mark.parametrize("url,env_extra,kind", KIND_CASES)
def test_session_kind_table(tmp_path, url, env_extra, kind):
    assert _info(tmp_path, "--base-url", url, env_extra=env_extra)["session_kind"] == kind


def test_session_kind_unknown_without_base_url(tmp_path):
    d = _info(tmp_path)
    assert d["session_kind"] == "unknown"
    assert d["session_saved_usd"] is None


def test_free_session_saved_is_the_transcript_cost(tmp_path):
    """A free session's cost-state IS its phantom (measured 2026-12-15: equal to the ledger's
    field 4 to the cent), so that is what it saved; a paid session saved nothing."""
    free = _info(tmp_path, "--base-url", "http://localhost:4150")
    assert (free["session_kind"], free["session_saved_usd"], free["session_usd"]) == ("free_api", 12.5, 12.5)
    local = _info(tmp_path, "--base-url", "http://localhost:8000")
    assert (local["session_kind"], local["session_saved_usd"]) == ("local", 12.5)
    paid = _info(tmp_path, "--base-url", "https://api.anthropic.com")
    assert (paid["session_kind"], paid["session_saved_usd"], paid["session_usd"]) == ("cloud", None, 12.5)
    # a URL no rule claims saved nothing either, even though the transcript has a cost (M1 review)
    for url in ("http://localhost:4140", "https://custom-llm-proxy.example.test"):
        other = _info(tmp_path, "--base-url", url)
        assert (other["session_kind"], other["session_saved_usd"], other["session_usd"]) == ("unknown", None, 12.5), url


def test_free_session_without_cost_state_saved_is_null(tmp_path):
    for url, kind in (("http://localhost:4150", "free_api"), ("http://localhost:8000", "local")):
        d = _info(tmp_path, "--base-url", url, cost=None)
        assert d["session_kind"] == kind
        assert d["session_saved_usd"] is None      # a gap, never $0.00


STATUSLINE = ROOT / "bin" / "statusline-render.sh"


@pytest.mark.parametrize("url,env_extra,expected", [
    ("http://localhost:4160", {}, "free_api"), ("http://localhost:4191", {}, "unknown"),
    ("http://localhost:4141", {}, "free_api"), ("http://localhost:4190", {}, "free_api"),
    ("http://localhost:4140", {}, "unknown"),
    ("http://localhost:8003", {}, "local"), ("http://localhost:8000", {}, "local"),
    ("http://localhost:8010", {}, "local"), ("http://localhost:7999", {}, "unknown"),
    ("https://api.anthropic.com", {}, "cloud"), ("http://127.0.0.2:4150", {}, "unknown"),
    ("http://localhost:5005", {"LA_REMOTE_PROXY_PORT_MIN": "5000", "LA_REMOTE_PROXY_PORT_MAX": "5010"}, "free_api"),
    ("http://localhost:4150", {"LA_REMOTE_PROXY_PORT_MIN": "5000", "LA_REMOTE_PROXY_PORT_MAX": "5010"}, "unknown"),
    ("http://localhost:4140", {"LA_REMOTE_PROXY_PORT_MIN": "x"}, "unknown"),
])
def test_kind_matches_the_statusline(tmp_path, url, env_extra, expected):
    """One rule, two implementations: the real status line, run down its legacy URL path,
    labels the session the way session-info does, at the band's edges and under its overrides."""
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "la-session-identity.sh").write_text(
        "#!/bin/sh\nprintf '{\"schema_version\":1,\"session_kind\":\"unknown\",\"unknown_fallback\":true}'\n")
    (stub / "la-session-identity.sh").chmod(0o755)
    env = _env(tmp_path)
    env.update({"COST_FREE_AGENTS_BIN": str(stub), "ANTHROPIC_BASE_URL": url,
                "COST_TRACKER_STATUSLINE": "1", "COST_TRACKER_REMEMBER_DIRS": str(tmp_path / "rem"),
                "COST_TRACKER_SG_LOG": str(tmp_path / "sg" / "log.txt")})
    for var in ("LA_REMOTE_PROXY_PORT_MIN", "LA_REMOTE_PROXY_PORT_MAX"):
        env.pop(var, None)
    env.update(env_extra)
    payload = '{"model":{"display_name":"Opus 5"},"workspace":{"current_dir":"/tmp"},"session_id":"sess-x"}'
    out = subprocess.run(["sh", str(STATUSLINE)], input=payload, capture_output=True, text=True, env=env).stdout
    # without a ledger line the status line draws cloud and unknown URLs alike, so it can only
    # tell the two free lanes from "everything else"; that is the split the panel acts on
    label = "free_api" if "free api session" in out else "local" if "local session" in out else "other"
    kind = _info(tmp_path, "--base-url", url, env_extra=env_extra)["session_kind"]
    assert label == (kind if kind in ("free_api", "local") else "other"), out
    assert kind == expected


# ---- 0.38.0: a saved figure is shown at the phantom basis (Sonnet 5.5, caching assumed) ----------

UNPINNED = {"COST_TRACKER_PHANTOM_BASIS": None, "COST_TRACKER_PHANTOM_CACHE": None}


def test_saved_is_scaled_by_the_default_phantom_basis_once(tmp_path):
    d = _info(tmp_path, "--base-url", "http://localhost:4150", env_extra=UNPINNED)
    assert d["session_saved_usd"] == 0.5938          # 12.5 x 0.0475 = 0.59375, rounded to 4 places
    assert d["session_usd"] == 12.5          # the transcript's own figure is never rescaled


@pytest.mark.parametrize("basis,cache,factor", [("opus", "off", 1.0), ("sonnet", "off", 0.5), ("opus", "0.2", 0.2)])
def test_saved_follows_the_configured_basis(tmp_path, basis, cache, factor):
    env = {"COST_TRACKER_PHANTOM_BASIS": basis, "COST_TRACKER_PHANTOM_CACHE": cache}
    d = _info(tmp_path, "--base-url", "http://localhost:8000", env_extra=env)
    assert d["session_saved_usd"] == pytest.approx(12.5 * factor, abs=1e-4)


def test_a_zero_cost_is_a_measured_zero_not_a_gap(tmp_path):
    d = _info(tmp_path, "--base-url", "http://localhost:4150", cost=0.0, env_extra=UNPINNED)
    assert d["session_saved_usd"] == 0.0 and d["session_saved_usd"] is not None


def test_a_missing_cost_stays_null_under_any_basis(tmp_path):
    d = _info(tmp_path, "--base-url", "http://localhost:4150", cost=None, env_extra=UNPINNED)
    assert d["session_saved_usd"] is None
