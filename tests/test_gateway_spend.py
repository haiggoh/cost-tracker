"""Authoritative per-key spend from the gateway (0.29, Task 10).

The gateway's own `/user/info` lists every key of the caller's user with its spend in the
CURRENT budget window (`litellm_budget_table.budget_duration` "24h", reset at 00:00 UTC) —
probed live 2026-12-10, receipt in the plan workspace (route -> status -> field names only).
The fixture below is a REDACTED shape: field names as observed, invented values, and a
placeholder where the gateway returns each key's hashed token.
"""
import importlib.machinery
import importlib.util
import json
import os
import time

import pytest

from conftest import load_ct, ROOT


def _load_gs():
    loader = importlib.machinery.SourceFileLoader("gateway_spend_under_test",
                                                  str(ROOT / "bin" / "gateway_spend.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _entry(name, spend, duration: "str | None" = "24h", cap=40.0, reset="2026-12-11T00:00:00+00:00"):
    return {"key_name": name, "key_alias": "alias", "token": "<redacted-hash>", "spend": spend,
            "total_spend": 999.0, "max_budget": None, "budget_duration": None,
            "litellm_budget_table": ({"max_budget": cap, "budget_duration": duration,
                                      "budget_reset_at": reset} if duration else None)}


USER_INFO = {"user_id": "u", "user_info": {}, "teams": [], "admin_mcp_permissions": [],
             "keys": [_entry("sk-...3quw", 32.21), _entry("sk-...6fWQ", 5.05),
                      _entry("sk-...WKHg", 7.0, duration=None)]}   # no daily window -> skipped


@pytest.fixture
def gs(tmp_path, monkeypatch):
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example.test")
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    return _load_gs()


def test_parse_keeps_daily_window_keys_only_and_no_token(gs):
    keys = gs.parse_user_info(USER_INFO)
    assert keys == {"3quw": {"spend_usd": 32.21, "cap_usd": 40.0,
                             "reset_at": "2026-12-11T00:00:00+00:00"},
                    "6fWQ": {"spend_usd": 5.05, "cap_usd": 40.0,
                             "reset_at": "2026-12-11T00:00:00+00:00"}}
    assert "redacted" not in json.dumps(keys)


def test_parse_rejects_non_user_info(gs):
    assert gs.parse_user_info({"detail": "Not Found"}) is None
    assert gs.parse_user_info(["x"]) is None


def test_refresh_caches_spend_and_never_the_token(gs, monkeypatch):
    monkeypatch.setattr(gs, "_fetch", lambda url, env: USER_INFO)
    gs.refresh(force=True)
    raw = open(gs.cache_path()).read()
    assert "redacted" not in raw and "token" not in raw
    now = time.time()
    assert gs.key_spend(now=now, today_reset_after="2026-12-10T23:59:59+00:00") == {
        "3quw": 32.21, "6fWQ": 5.05}


def test_key_spend_drops_stale_or_past_window(gs, monkeypatch):
    monkeypatch.setattr(gs, "_fetch", lambda url, env: USER_INFO)
    gs.refresh(force=True)
    later = time.time() + gs.MAX_AGE_S + 1
    assert gs.key_spend(now=later, today_reset_after="2026-12-10T23:59:59+00:00") == {}
    # a window that already reset before today's end is yesterday's figure
    assert gs.key_spend(now=time.time(), today_reset_after="2026-12-11T00:00:01+00:00") == {}


def test_gateway_unreachable_falls_back_to_floor(gs, monkeypatch):
    monkeypatch.setenv("COST_TRACKER_GATEWAY_SPEND_URL", "http://127.0.0.1:9/user/info")
    gs.refresh(force=True)                       # real curl to a closed port: fails fast
    assert gs.key_spend(now=time.time(), today_reset_after="2026-12-10T23:59:59+00:00") == {}
    assert "unreachable" in json.dumps(gs.read_cache())


def test_off_never_probes(gs, monkeypatch):
    monkeypatch.setenv("COST_TRACKER_GATEWAY_SPEND_URL", "off")
    monkeypatch.setattr(gs, "_fetch", lambda url, env: pytest.fail("probed while off"))
    assert gs.refresh(force=True) is None


def test_spawn_seam_argv_is_accepted_by_main(gs, monkeypatch):
    """The detached refresh's REAL argv, fed to the module's own main (spawn-seam rule)."""
    seen = []
    monkeypatch.delenv("COST_TRACKER_NO_SPAWN")
    monkeypatch.setattr(gs.subprocess, "Popen", lambda argv, **kw: seen.append(argv))
    gs.spawn_refresh()
    assert seen and seen[0][1].endswith("gateway_spend.py")
    monkeypatch.setenv("COST_TRACKER_GATEWAY_SPEND_URL", "off")
    assert gs.main(seen[0][2:]) == 0


def test_help_runs(gs, capsys):
    assert gs.main(["--help"]) == 0
    assert "COST_TRACKER_GATEWAY_SPEND_URL" in capsys.readouterr().out


def _rows_data(**over):
    d = {"by_key": {"3quw": 20.0}, "by_key_estimated": {}, "markup": 1.1,
         "period_days_utc": ["d"], "key_caps": {"3quw": {"cap_usd": 40.0, "approx": False}},
         "key_labels": {"3quw": "Joyia-Code4"}, "unattributed_usd": 0.0}
    d.update(over)
    return d


def test_gateway_spend_overrides_floor_in_cap_verdict(tmp_path):
    ct, _ = load_ct(tmp_path)
    rows = ct.render_key_rows(_rows_data(by_key_gateway={"3quw": 40.5}))   # floor $22.00
    row = next(r for r in rows if "Joyia-Code4" in r)
    assert "CAP REACHED" in row and "gateway $40.50" in row, rows


def test_floor_still_reaches_cap_when_gateway_lags(tmp_path):
    ct, _ = load_ct(tmp_path)
    rows = ct.render_key_rows(_rows_data(by_key={"3quw": 37.0}, by_key_gateway={"3quw": 39.0}))
    assert any("CAP REACHED" in r for r in rows), rows      # floor $40.70 wins the verdict


def test_statusline_cap_verdict_matches_render_key_rows_with_gateway(tmp_path, monkeypatch):
    # M6 QC (Nemotron 3 Ultra): the status line judged the cap on the floor alone, so a key the
    # gateway already counts over its cap read OK there while report/keys/panel said CAP REACHED.
    monkeypatch.setenv("COST_TRACKER_STATUSLINE_KEYS", "all")
    ct, _ = load_ct(tmp_path)
    data = _rows_data(by_key_gateway={"3quw": 40.5}, local_saved_usd=0.0, cap_usd=None,
                      period="today")                                       # floor $22.00
    assert any("CAP REACHED" in r for r in ct.render_key_rows(data))
    assert "CAP REACHED" in ct.render_statusline(data)


def test_no_gateway_figure_renders_as_before(tmp_path):
    ct, _ = load_ct(tmp_path)
    rows = ct.render_key_rows(_rows_data())
    keyrows = rows[1:]                      # rows[0] is the header, which names the axis
    assert not any("gateway $" in r for r in keyrows) and not any("CAP REACHED" in r for r in rows)


def test_collect_carries_cached_gateway_spend(tmp_path, monkeypatch):
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example.test")
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    ct, _ = load_ct(tmp_path)
    gs = ct._gateway_spend()
    monkeypatch.setattr(gs, "_fetch", lambda url, env: USER_INFO)
    gs.refresh(force=True)
    data = ct.collect("today", fast=True)
    assert data["by_key_gateway"] == {"3quw": 32.21, "6fWQ": 5.05}


# --- dogfood 2026-12-10: a key limited to llm_api_routes gets 403 + JSON on /user/info ---------

def _serve_once(status, body):
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_route_denied_reaches_the_cache_as_a_named_reason(gs, monkeypatch):
    """Live: Org-Code2 got 403 'Virtual key is not allowed to call this route' — `curl -f`
    threw the body away, so the cache said 'unreachable' and the panel just lost its column."""
    # the REAL shape (FastAPI `detail`, probed live) — an invented {"error": …} shape passed
    # this test while the live gateway still read as 'not a /user/info answer'
    body = json.dumps({"detail": "Virtual key is not allowed to call this route. Only allowed "
                                 "to call routes: ['llm_api_routes']. Tried to call route: "
                                 "/user/info"}).encode()
    srv = _serve_once(403, body)
    try:
        monkeypatch.setenv("COST_TRACKER_GATEWAY_SPEND_URL", f"http://127.0.0.1:{srv.server_port}/user/info")
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "sk-test-0000")
        entry = gs.refresh(force=True)                 # real curl, real 403
    finally:
        srv.shutdown()
    assert entry["last_error"] == gs.ROUTE_DENIED
    assert gs.last_error() == gs.ROUTE_DENIED
    assert "sk-test" not in open(gs.cache_path()).read()


def test_a_200_clears_the_reason(gs, monkeypatch):
    monkeypatch.setattr(gs, "_fetch", lambda url, env: {"error": {"message": "Virtual key is not "
                        "allowed to call this route."}})
    gs.refresh(force=True)
    assert gs.last_error() == gs.ROUTE_DENIED
    monkeypatch.setattr(gs, "_fetch", lambda url, env: USER_INFO)
    gs.refresh(force=True)
    assert gs.last_error() is None


def test_report_names_why_the_gateway_column_is_missing(tmp_path):
    os.environ["COST_TRACKER_CONFIG_DIR"] = str(tmp_path / "config")
    ct, _ = load_ct(tmp_path)
    data = {"by_key": {"HzPw": 10.0}, "markup": 1.1, "period_days_utc": ["d"],
            "gateway_error": "this key may not read /user/info (gateway route policy)"}
    rows = ct.render_key_rows(data)
    assert any("gateway figure unavailable: this key may not read /user/info" in r
               and "floor only" in r for r in rows), rows
    assert not any("unavailable" in r for r in ct.render_key_rows(dict(data, gateway_error=None)))


def test_collect_carries_the_gateway_reason(tmp_path, monkeypatch):
    os.environ["COST_TRACKER_CONFIG_DIR"] = str(tmp_path / "config")
    os.environ["COST_TRACKER_PROJECTS_DIR"] = str(tmp_path / "projects")
    ct, _ = load_ct(tmp_path)
    gs_mod = ct._gateway_spend()
    monkeypatch.setattr(gs_mod, "key_spend", lambda **k: {})
    monkeypatch.setattr(gs_mod, "last_error", lambda env=None: gs_mod.ROUTE_DENIED)
    assert ct.collect("today", fast=True)["gateway_error"] == gs_mod.ROUTE_DENIED


# --- deferred minors (M6 QC): every refusal is named for what it is, never echoed ----------------
@pytest.mark.parametrize("detail", [
    "Virtual key is not allowed to call this route. Only allowed: llm_api_routes",
    "Key is not permitted to access /user/info",
    "Forbidden: route requires admin permission",
])
def test_route_refusals_in_other_words_are_the_route_policy(gs, detail):
    assert gs._why({"detail": detail}) == gs.ROUTE_DENIED


@pytest.mark.parametrize("detail", ["Forbidden", "Forbidden: invalid API key",
                                    "Permission denied: key expired", "Key not allowed: revoked"])
def test_auth_refusals_are_not_the_route_policy(gs, detail):
    # cross-check (Gemini 3.8 Flash): 'forbidden'/'permission' matched plain auth errors
    assert gs._why({"detail": detail}) == gs.REFUSED


def test_other_refusals_are_named_as_refusals_without_echoing_them(gs):
    secretish = "Authentication Error, invalid token sk-TESTONLY-0000"
    why = gs._why({"detail": secretish})
    assert why == gs.REFUSED and "sk-" not in why
    assert gs._why({"error": {"message": "budget exceeded"}}) == gs.REFUSED


def test_a_new_200_shape_names_its_field_names_only(gs):
    why = gs._why({"data": {"keys": []}, "user_id": "someone@example.test"})
    assert why == "unexpected /user/info answer (fields: data, user_id)"
    assert "someone" not in why


# --- 0.32 (2026-12-12): the gateway's per-key figure survives its window, and is shown -------
# Live: $50.76 of desktop spend had no key while the gateway knew every key's own figure
# (Code3 $40.05, Code4 $40.04); the next day's first fetch would have overwritten them.

def test_each_fetch_files_its_figures_under_the_window_day(gs, monkeypatch):
    monkeypatch.setattr(gs, "_fetch", lambda url, env: USER_INFO)      # window resets 12-11 00:00
    gs.refresh(force=True)
    fig, at = gs.day_key_spend("2026-12-10")
    assert fig == {"3quw": 32.21, "6fWQ": 5.05} and at is not None
    assert gs.day_key_spend("2026-12-11") == ({}, None)
    later = dict(USER_INFO, keys=[_entry("sk-...3quw", 39.0)])
    monkeypatch.setattr(gs, "_fetch", lambda url, env: later)
    gs.refresh(force=True)
    fig, _ = gs.day_key_spend("2026-12-10")
    assert fig == {"3quw": 39.0, "6fWQ": 5.05}           # newer replaces; an absent key stays


def test_a_failed_fetch_files_nothing(gs, monkeypatch):
    monkeypatch.setattr(gs, "_fetch", lambda url, env: None)
    gs.refresh(force=True)
    assert not os.path.exists(gs.days_path())


def _past_day_ct(tmp_path, monkeypatch, filed):
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example.test")
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    ct, _ = load_ct(tmp_path)
    gs = ct._gateway_spend()
    for day, keys in filed.items():
        gs.record_days({h: {"spend_usd": v, "reset_at": day + "T23:59:59+00:00"} for h, v in keys.items()},
                       time.time())
    return ct


def test_a_past_day_reads_the_figures_kept_for_it(tmp_path, monkeypatch):
    ct = _past_day_ct(tmp_path, monkeypatch, {"2026-12-01": {"6fWQ": 40.05, "3quw": 12.0}})
    data = ct.collect(days=["2026-12-01"], fast=True)
    assert data["by_key_gateway"] == {"3quw": 12.0, "6fWQ": 40.05}
    assert set(data["gateway_as_of"]) == {"2026-12-01"}
    assert any("kept from its last answer" in r for r in ct.render_key_rows(data))


def test_a_day_without_figures_blanks_the_whole_period_and_says_which(tmp_path, monkeypatch):
    ct = _past_day_ct(tmp_path, monkeypatch, {"2026-12-01": {"6fWQ": 40.05}})
    data = ct.collect(days=["2026-12-01", "2026-12-02"], fast=True)
    assert data["by_key_gateway"] == {}
    assert data["gateway_error"] == "no gateway figures kept for 2026-12-02"


def test_gateway_complete_needs_a_figure_for_every_spending_key(tmp_path):
    ct, _ = load_ct(tmp_path)
    assert ct.gateway_complete(_rows_data(by_key_gateway={"3quw": 22.5}))
    assert not ct.gateway_complete(_rows_data(by_key={"3quw": 20.0, "HzPw": 3.0},
                                              by_key_gateway={"3quw": 22.5}))
    assert ct.gateway_complete(_rows_data(by_key={"3quw": 20.0, "HzPw": 0.001},
                                          by_key_gateway={"3quw": 22.5}))   # under half a cent
    assert not ct.gateway_complete(_rows_data())                             # no gateway at all


def test_no_key_line_is_dropped_only_when_the_gateway_holds_every_key(tmp_path):
    ct, _ = load_ct(tmp_path)
    nokey = dict(estimated_no_key_usd=45.0)
    assert any("no key known" in r for r in ct.render_key_rows(_rows_data(**nokey)))
    rows = ct.render_key_rows(_rows_data(by_key_gateway={"3quw": 22.5, "6fWQ": 40.05}, **nokey))
    assert not any("no key known" in r for r in rows), rows
    assert any("gateway $40.05" in r for r in rows), rows    # the key the floor never saw has a row


def test_today_falls_back_to_its_kept_figures_when_the_live_answer_is_stale(tmp_path, monkeypatch):
    """2026-12-12: a desktop Code-tab session has no token, so it cannot refresh the live cache;
    once that was 10 min old the panel lost the gateway's per-key figures for the rest of the day."""
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example.test")
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    ct, _ = load_ct(tmp_path)
    gs = ct._gateway_spend()
    monkeypatch.setattr(gs, "_fetch", lambda url, env: None)  # the live fetch fails: a named error
    gs.refresh(force=True)
    assert gs.last_error() == "unreachable"
    at = time.time() - 3600                                  # an hour old: the live view is stale
    gs.record_days({"6fWQ": {"spend_usd": 40.05, "reset_at": ct.TODAY + "T23:59:59+00:00"}}, at)
    data = ct.collect("today", fast=True)
    assert data["by_key_gateway"] == {"6fWQ": 40.05}
    assert data["gateway_as_of"] == {ct.TODAY: at} and data["gateway_error"] is None
    # nothing kept for today: no figures, and the reason stays named
    os.remove(gs.days_path())
    data = ct.collect("today", fast=True)
    assert data["by_key_gateway"] == {} and data["gateway_as_of"] is None
    assert data["gateway_error"] == "unreachable"


# --- 0.33 (2026-12-12): a desktop session refreshes through the desktop app's credential helper ---
# All tokens here are fake; the helper is a throwaway script that also leaves a marker when run.

def _desktop_helper(tmp_path, host, exit_code=0):
    lib = tmp_path / "configLibrary"
    lib.mkdir(exist_ok=True)
    marker = tmp_path / "helper-ran"
    helper = tmp_path / "fake-helper"
    helper.write_text(f"#!/bin/sh\necho \"$@\" > '{marker}'\nprintf 'sk-fake-helper-0000'\nexit {exit_code}\n")
    helper.chmod(0o755)
    (lib / "_meta.json").write_text(json.dumps({"appliedId": "e1"}))
    (lib / "e1.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": f"http://{host}", "inferenceCredentialKind": "helper-script",
        "inferenceCredentialHelper": str(helper), "inferenceCredentialHelperArgs": ["desktop"]}))
    return lib, marker


def _recording_server(body):
    import http.server
    import threading
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def _desktop_env(monkeypatch, lib, port):
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop-3p")
    monkeypatch.setenv("COST_TRACKER_DESKTOP_CONFIG_LIBRARY", str(lib))
    monkeypatch.setenv("COST_TRACKER_GATEWAY_SPEND_URL", f"http://127.0.0.1:{port}/user/info")


def test_a_desktop_session_refreshes_with_the_desktop_helpers_token(gs, monkeypatch, tmp_path):
    srv, seen = _recording_server(json.dumps(USER_INFO).encode())
    try:
        lib, marker = _desktop_helper(tmp_path, f"127.0.0.1:{srv.server_port}")
        _desktop_env(monkeypatch, lib, srv.server_port)
        entry = gs.refresh(force=True)                      # real helper, real curl, real server
    finally:
        srv.shutdown()
    assert seen == ["Bearer sk-fake-helper-0000"]
    assert marker.read_text().strip() == "desktop"          # run with the config's own args
    assert set(entry["keys"]) == {"3quw", "6fWQ"} and "last_error" not in entry
    assert "sk-fake-helper" not in open(gs.cache_path()).read()


def test_the_helper_is_never_run_for_another_gateway_or_a_non_desktop_session(gs, monkeypatch, tmp_path):
    srv, seen = _recording_server(json.dumps(USER_INFO).encode())
    try:
        lib, marker = _desktop_helper(tmp_path, "gw-other.example.test")   # config names ANOTHER host
        _desktop_env(monkeypatch, lib, srv.server_port)
        gs.refresh(force=True)
        assert not marker.exists() and seen == []           # its token never travels elsewhere
        lib, marker = _desktop_helper(tmp_path, f"127.0.0.1:{srv.server_port}")
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")                 # a terminal session
        gs.refresh(force=True)
        assert not marker.exists() and seen == []
    finally:
        srv.shutdown()


def test_a_failing_helper_or_no_applied_entry_sends_nothing(gs, monkeypatch, tmp_path):
    srv, seen = _recording_server(json.dumps(USER_INFO).encode())
    try:
        lib, marker = _desktop_helper(tmp_path, f"127.0.0.1:{srv.server_port}", exit_code=1)
        _desktop_env(monkeypatch, lib, srv.server_port)
        gs.refresh(force=True)
        assert marker.exists() and seen == []               # ran, failed: nothing sent
        (lib / "_meta.json").unlink()                       # no applied entry: never guessed
        marker.unlink()
        lib2, _ = _desktop_helper(tmp_path, f"127.0.0.1:{srv.server_port}")
        (lib2 / "_meta.json").unlink()
        gs.refresh(force=True)
        assert not marker.exists() and seen == []
    finally:
        srv.shutdown()


# --- 0.33: joyia-keyswitch's own good read (>= 0.5.0) is adopted when ours fails -------------

def _ks_file(at, host="gw.example.test", contract=1, spend=40.04):
    d = os.environ["KEYSWITCH_CONFIG_DIR"]                    # a temp dir (conftest)
    with open(os.path.join(d, "gateway-spend.json"), "w") as f:
        json.dump({"contract": contract, "host": host, "fetched_at": at,
                   "keys": [{"key_name": "sk-...3quw", "spend": spend, "max_budget": 40.0,
                             "budget_duration": "24h", "budget_reset_at": "2026-12-11T00:00:00+00:00"}]}, f)


def test_keyswitchs_fresher_read_is_adopted_when_our_own_ask_fails(gs, monkeypatch):
    monkeypatch.setattr(gs, "_fetch", lambda url, env: {"detail": "not allowed to call this route"})
    at = time.time() - 90
    _ks_file(at)
    entry = gs.refresh(force=True)
    assert entry["source"] == "keyswitch" and entry["fetched_at"] == at
    assert entry["checked_at"] > at and "last_error" not in entry       # never re-dated
    assert gs.key_spend(today_reset_after="2026-12-10T23:59:59+00:00") == {"3quw": 40.04}
    assert gs.day_key_spend("2026-12-10") == ({"3quw": 40.04}, at)


def test_keyswitchs_read_is_ignored_for_another_host_an_older_read_or_another_contract(gs, monkeypatch):
    monkeypatch.setattr(gs, "_fetch", lambda url, env: USER_INFO)
    gs.refresh(force=True)                                    # our own good answer, now
    monkeypatch.setattr(gs, "_fetch", lambda url, env: None)
    _ks_file(time.time() - 3600)                              # older than ours
    assert "source" not in gs.refresh(force=True)
    _ks_file(time.time() + 1, host="gw-other.example.test")
    assert gs.refresh(force=True)["last_error"] == "unreachable"
    _ks_file(time.time() + 1, contract=2)
    assert gs.refresh(force=True)["last_error"] == "unreachable"


def test_our_own_good_answer_never_consults_keyswitch(gs, monkeypatch):
    _ks_file(time.time() + 60, spend=1.0)
    monkeypatch.setattr(gs, "_fetch", lambda url, env: USER_INFO)
    entry = gs.refresh(force=True)
    assert "source" not in entry and entry["keys"]["3quw"]["spend_usd"] == 32.21


# --- 0.33.1 (2026-12-13): a $0 gateway answer is an answer ---------------------------------
# Live 00:45Z: the gateway had 6fWQ at $0.00; `if v > 0` dropped it, so its desktop estimate
# made gateway_complete False and the panel fell back to the floor for every key.

def test_a_zero_gateway_figure_is_kept_and_counts_for_completeness(tmp_path, monkeypatch):
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example.test")
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    ct, _ = load_ct(tmp_path)
    gs = ct._gateway_spend()
    from datetime import date, timedelta
    reset = (date.fromisoformat(ct.TODAY) + timedelta(days=1)).isoformat() + "T00:00:00Z"  # as live
    zero = {"keys": [_entry("sk-...3quw", 12.0, reset=reset), _entry("sk-...6fWQ", 0.0, reset=reset)]}
    monkeypatch.setattr(gs, "_fetch", lambda url, env: zero)
    gs.refresh(force=True)
    data = ct.collect("today", fast=True)
    assert data["by_key_gateway"] == {"3quw": 12.0, "6fWQ": 0.0}
    data["by_key_estimated"] = {"6fWQ": 18.0}           # the desktop estimate the gateway contradicts
    assert ct.gateway_complete(data)
    rows = ct.render_key_rows(data)
    assert any("gateway $0.00" in r for r in rows)          # the estimated key shows the gateway's $0
    # a $0 key that spent nothing here gets no row of its own
    del data["by_key_estimated"]["6fWQ"]
    data["by_key"].pop("6fWQ", None)
    assert not any("6fWQ" in r for r in ct.render_key_rows(data))


def test_a_kept_record_keeps_its_zero_figures_too(tmp_path, monkeypatch):
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example.test")
    monkeypatch.setenv("COST_TRACKER_NO_SPAWN", "1")
    ct, _ = load_ct(tmp_path)
    gs = ct._gateway_spend()
    r = ct.TODAY + "T23:59:59+00:00"
    gs.record_days({"3quw": {"spend_usd": 12.0, "reset_at": r}, "6fWQ": {"spend_usd": 0.0, "reset_at": r}},
                   time.time() - 3600)                       # no live answer: the kept record serves
    assert ct.collect("today", fast=True)["by_key_gateway"] == {"3quw": 12.0, "6fWQ": 0.0}
