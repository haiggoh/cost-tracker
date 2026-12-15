"""Key identity = last-4 hint only, and per-app probing pairs a key with the
base URL of the config it was found in — never by key shape.

The load-bearing test here is the URL-pairing gotcha (seen live 2026-11-24):
the gateway CLI's config.json held a gateway key under ai.openai.api_key paired with
api.openai.com — pairing by key shape would wrongly tag it as a gateway key.

All secrets in this file are FAKE ("sk-fake-..."). No real key value is ever
read, printed or asserted on; the tests assert the hint is exactly 4 chars and
never carries more of the secret.
"""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import pytest
import sqlite3

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load_ki():
    spec = importlib.util.spec_from_loader(
        "key_identity",
        importlib.machinery.SourceFileLoader("key_identity", str(ROOT / "bin" / "key_identity.py")),
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


K1 = "sk-fake-00000000aaaa"
K2 = "sk-fake-00000000bbbb"
K3 = "sk-fake-00000000cccc"
GW = "gw.example.test"


def _cfg(tmp_path, host=GW):
    """A throwaway config dir whose cap.json host_map names `host` as a known
    gateway — the allowlist the probes check against."""
    cfg = tmp_path / "config"
    cfg.mkdir(exist_ok=True)
    (cfg / "cap.json").write_text(json.dumps(
        {"contract": 2, "connection": {"host_map": {host: "fake-gw"}}}))
    return cfg


def _env(tmp_path, **kw):
    e = {"COST_TRACKER_CONFIG_DIR": str(_cfg(tmp_path))}
    e.update(kw)
    return e


# --- hint_of / display -------------------------------------------------------

def test_hint_of_returns_exactly_the_last_four_chars():
    ki = load_ki()
    h = ki.hint_of(K1)
    assert h == "aaaa"
    assert len(h) == 4
    # the hint must never carry more of the secret than those 4 chars
    assert K1[:-4] not in h


def test_hint_display_and_parse_round_trip():
    ki = load_ki()
    assert ki.hint_display("aaaa") == "sk-...aaaa"
    assert ki.hint_from_display("sk-...aaaa") == "aaaa"
    assert ki.hint_from_display("aaaa") == "aaaa"  # bare hint tolerated
    assert not ki.HINT_RE.match("toolong")
    assert ki.HINT_RE.match("aA9_")


def test_is_gateway_host_is_an_allowlist_not_a_shape():
    ki = load_ki()
    known = {GW, "llmgw.joyia.example.io"}
    assert ki.is_gateway_host(GW, known=known) is True
    assert ki.is_gateway_host("llmgw.joyia.example.io", known=known) is True
    # a direct-provider API host is NEVER a gateway, even gateway-shaped keys aside
    assert ki.is_gateway_host("api.openai.com", known=known) is False
    assert ki.is_gateway_host("api.openai.com", known=set()) is False
    # ...and NOT even if a user maps it into host_map by accident (dispatch finding 2026-11-24)
    assert ki.is_gateway_host("api.openai.com", known={"api.openai.com"}) is False
    # local and first-party Anthropic are excluded even if listed
    assert ki.is_gateway_host("localhost", known={"localhost"}) is False
    assert ki.is_gateway_host("127.0.0.1", known=set()) is False
    assert ki.is_gateway_host("api.anthropic.com", known={"api.anthropic.com"}) is False
    assert ki.is_gateway_host("", known=known) is False


def test_malformed_providers_registry_never_raises(tmp_path):
    """Dispatch finding: providers.json = [] or {"providers": null} must not
    crash the probe (best-effort: None, never raise)."""
    ki = load_ki()
    cfg = _cfg(tmp_path)
    reg = tmp_path / "providers.json"
    reg.write_text("[]")
    env = {"COST_TRACKER_CONFIG_DIR": str(cfg), "COST_TRACKER_PROVIDERS": str(reg)}
    assert GW in ki.known_gateway_hosts(env)          # host_map still read
    reg.write_text('{"providers": null}')
    assert GW in ki.known_gateway_hosts(env)
    reg.write_text('{"providers": ["not", "a", "dict"]}')
    assert GW in ki.known_gateway_hosts(env)
    reg.write_text("{ not json")
    assert GW in ki.known_gateway_hosts(env)


def test_known_gateway_hosts_unions_registry_hostmap_and_price_cache(tmp_path):
    ki = load_ki()
    cfg = _cfg(tmp_path, host=GW)
    (cfg / "proxy-prices.json").write_text(json.dumps({"priced.example.test": {"markup": 1.1}}))
    reg = tmp_path / "providers.json"
    reg.write_text(json.dumps({"providers": {"reg-gw": {"hosts": ["reg.example.test"]}}}))
    env = {"COST_TRACKER_CONFIG_DIR": str(cfg), "COST_TRACKER_PROVIDERS": str(reg)}
    known = ki.known_gateway_hosts(env)
    assert {GW, "priced.example.test", "reg.example.test"} <= known


# --- probe_claude_cli ---------------------------------------------------------

def test_probe_claude_cli_pairs_token_with_gateway_base_url(tmp_path):
    ki = load_ki()
    env = _env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW + "/v1",
               ANTHROPIC_AUTH_TOKEN=K1)
    out = ki.probe_claude_cli(env)
    assert out == {"app": "claude-code", "host": GW, "hint": "aaaa"}


def test_probe_claude_cli_auth_token_beats_api_key(tmp_path):
    ki = load_ki()
    env = _env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW,
               ANTHROPIC_AUTH_TOKEN=K1, ANTHROPIC_API_KEY=K2)
    assert ki.probe_claude_cli(env)["hint"] == "aaaa"
    env2 = _env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW, ANTHROPIC_API_KEY=K2)
    assert ki.probe_claude_cli(env2)["hint"] == "bbbb"


def test_probe_claude_cli_never_tags_a_non_gateway_url(tmp_path):
    """The 2026-11-24 gotcha: a gateway-shaped key under api.openai.com (or a
    local lane, or an UNKNOWN host) is NOT tagged — the allowlist decides."""
    ki = load_ki()
    assert ki.probe_claude_cli(_env(tmp_path, ANTHROPIC_BASE_URL="https://api.openai.com/v1",
                                   ANTHROPIC_AUTH_TOKEN=K1)) is None
    assert ki.probe_claude_cli(_env(tmp_path, ANTHROPIC_BASE_URL="http://127.0.0.1:4141",
                                   ANTHROPIC_AUTH_TOKEN=K1)) is None
    assert ki.probe_claude_cli(_env(tmp_path, ANTHROPIC_BASE_URL="https://unknown.example.net",
                                   ANTHROPIC_AUTH_TOKEN=K1)) is None
    assert ki.probe_claude_cli(_env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW)) is None
    assert ki.probe_claude_cli(_env(tmp_path)) is None


def _ks_session(tmp_path, label="Joyia-Code", **extra):
    """A joyia-keyswitch launch: token env STRIPPED, key via apiKeyHelper `<helper> cli`,
    the session marker + config dir in env (keyswitch/launch.py launch_env)."""
    ks = tmp_path / "keyswitch"
    ks.mkdir(exist_ok=True)
    (ks / "state-cli").write_text(label + "\n")
    return _env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW, JOYIA_KEYSWITCH_SESSION="1",
                KEYSWITCH_CONFIG_DIR=str(ks), **extra)


def test_probe_claude_cli_keyswitch_session_uses_state_cli_label(tmp_path):
    """2026-12-11: keyswitch-launched terminal sessions carried no k= and read as
    unattributed ($13.54 that day) — the token lives in the apiKeyHelper, not in env."""
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    out = ki.probe_claude_cli(_ks_session(tmp_path))
    assert out == {"app": "claude-code", "host": GW, "hint": "k4vA", "basis": "keyswitch-state"}


def test_probe_claude_cli_keyswitch_needs_marker_gateway_and_unique_label(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code",
                                                         "zzzz": "Joyia-Dup", "yyyy": "Joyia-Dup"}
    env = _ks_session(tmp_path)
    env.pop("JOYIA_KEYSWITCH_SESSION")
    assert ki.probe_claude_cli(env) is None                       # no marker: not a keyswitch launch
    assert ki.probe_claude_cli(_ks_session(tmp_path, label="Joyia-Code9")) is None  # unknown label
    assert ki.probe_claude_cli(_ks_session(tmp_path, label="Joyia-Dup")) is None    # ambiguous
    assert ki.probe_claude_cli(dict(_ks_session(tmp_path),
                                    ANTHROPIC_BASE_URL="https://api.openai.com/v1")) is None
    # a real token env still wins over the state file
    assert ki.probe_claude_cli(_ks_session(tmp_path, ANTHROPIC_AUTH_TOKEN=K1))["hint"] == "aaaa"


def test_probe_claude_cli_keyswitch_corrupt_state_file_fails_soft(tmp_path):
    """2026-12-11 (dispatch review): a corrupted (non-UTF-8) state-cli raised
    UnicodeDecodeError, which `except OSError` does not catch. Corrupt DATA is
    unprobeable -> None (render never breaks); only an invalid EXPLICIT
    KEYSWITCH_CONFIG_DIR raises, and that path is pinned separately below."""
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"k4vA": "Joyia-Code"}
    ks = tmp_path / "keyswitch"
    ks.mkdir(exist_ok=True)
    (ks / "state-cli").write_bytes(b"\xff\xfe\x00\x01 not utf-8")
    env = _env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW, JOYIA_KEYSWITCH_SESSION="1",
               KEYSWITCH_CONFIG_DIR=str(ks))
    assert ki.probe_claude_cli(env) is None


# --- probe_codex --------------------------------------------------------------

def _codex_home(tmp_path, base_url, env_key="FAKE_JOYIA_KEY", auth=None):
    home = tmp_path / "codex"
    home.mkdir()
    (home / "config.toml").write_text(
        'model_provider = "joyia"\n\n[model_providers.joyia]\n'
        f'name = "Joyia"\nbase_url = "{base_url}"\nenv_key = "{env_key}"\n')
    if auth is not None:
        (home / "auth.json").write_text(json.dumps({"tokens": {"access_token": auth}}))
    return home


def test_probe_codex_reads_provider_base_url_and_env_key(tmp_path):
    ki = load_ki()
    home = _codex_home(tmp_path, "https://" + GW + "/v1")
    env = _env(tmp_path, FAKE_JOYIA_KEY=K3)
    out = ki.probe_codex(codex_home=home, env=env)
    assert out == {"app": "codex", "host": GW, "hint": "cccc"}


def test_probe_codex_openai_url_is_not_a_gateway_key(tmp_path):
    ki = load_ki()
    home = _codex_home(tmp_path, "https://api.openai.com/v1")
    assert ki.probe_codex(codex_home=home, env=_env(tmp_path, FAKE_JOYIA_KEY=K1)) is None


def test_probe_codex_falls_back_to_auth_json(tmp_path):
    ki = load_ki()
    home = _codex_home(tmp_path, "https://" + GW + "/v1", auth=K2)
    out = ki.probe_codex(codex_home=home, env=_env(tmp_path))
    assert out["hint"] == "bbbb"


def test_probe_codex_home_override_and_missing(tmp_path):
    ki = load_ki()
    home = _codex_home(tmp_path, "https://" + GW + "/v1")
    os.environ["COST_TRACKER_CODEX_HOME"] = str(home)
    try:
        assert ki.probe_codex(env=_env(tmp_path, FAKE_JOYIA_KEY=K1))["hint"] == "aaaa"
    finally:
        os.environ.pop("COST_TRACKER_CODEX_HOME", None)
    assert ki.probe_codex(codex_home=tmp_path / "nope", env=_env(tmp_path)) is None


# --- probe_desktop ------------------------------------------------------------

def test_probe_desktop_reads_config_library(tmp_path):
    ki = load_ki()
    lib = tmp_path / "configLibrary"
    lib.mkdir()
    (lib / "aaaa.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW,
        "inferenceGatewayApiKey": K1,
        "inferenceCredentialKind": "apiKey",
    }))
    out = ki.probe_desktop(config_library=lib, env=_env(tmp_path))
    assert out == {"app": "desktop", "host": GW, "hint": "aaaa", "basis": "static-key"}


def test_probe_desktop_non_gateway_or_missing_is_none(tmp_path):
    ki = load_ki()
    lib = tmp_path / "configLibrary"
    lib.mkdir()
    (lib / "b.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://api.anthropic.com",
        "inferenceGatewayApiKey": K1}))
    assert ki.probe_desktop(config_library=lib, env=_env(tmp_path)) is None
    assert ki.probe_desktop(config_library=tmp_path / "missing", env=_env(tmp_path)) is None


def test_probe_desktop_helper_script_uses_keyswitch_label(tmp_path):
    ki = load_ki()
    lib = tmp_path / "configLibrary"
    lib.mkdir()
    (lib / "aaaa.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW,
        "inferenceCredentialKind": "helper-script",
        "inferenceCredentialHelperArgs": ["desktop"],
        "inferenceGatewayApiKey": K1,  # dormant: its last-4 is NOT the label's hint
    }))
    ks = tmp_path / "keyswitch"
    ks.mkdir()
    (ks / "state-desktop").write_text("Joyia-Code3\n")
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    out = ki.probe_desktop(config_library=lib, env=_env(tmp_path), keyswitch_dir=ks)
    mtime = (ks / "state-desktop").stat().st_mtime
    assert out == {"app": "desktop", "host": GW, "hint": "6fWQ", "basis": "keyswitch-state",
                   "periods": [(mtime, "6fWQ")]}


def _ks_history(ks, rows):
    # the exact line keyswitch >= 0.4.2 _write_state appends: datetime.now(timezone.utc).isoformat()
    from datetime import datetime, timezone
    with open(ks / "history-desktop.log", "a") as f:
        for epoch, label in rows:
            f.write("%s %s\n" % (datetime.fromtimestamp(epoch, timezone.utc).isoformat(), label))


def test_keyswitch_periods_follow_the_logged_switches(tmp_path):
    ki = load_ki()
    ks = tmp_path / "keyswitch"
    ks.mkdir()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "3quw": "Joyia-Code4"}
    _ks_history(ks, [(1000.5, "Joyia-Code3"), (2000.25, "Joyia-Code4")])
    (ks / "history-desktop.log").open("a").write("garbage line\n\n")  # skipped, never fatal
    (ks / "state-desktop").write_text("Joyia-Code4\n")
    os.utime(ks / "state-desktop", (3000, 3000))  # a same-label rewrite: not a switch
    assert ki.keyswitch_periods("desktop", _env(tmp_path), ks) == [(1000.5, "6fWQ"), (2000.25, "3quw")]


def test_keyswitch_periods_without_history_start_at_the_state_write(tmp_path):
    ki = load_ki()
    ks = tmp_path / "keyswitch"
    ks.mkdir()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"3quw": "Joyia-Code4"}
    (ks / "state-desktop").write_text("Joyia-Code4\n")
    os.utime(ks / "state-desktop", (3000, 3000))
    assert ki.keyswitch_periods("desktop", _env(tmp_path), ks) == [(3000, "3quw")]
    # the log's newest label disagrees with the state (written by a pre-0.4.2 helper): the state wins from its mtime
    _ks_history(ks, [(1000, "Joyia-Code3")])
    assert ki.keyswitch_periods("desktop", _env(tmp_path), ks) == [(1000, None), (3000, "3quw")]
    assert ki.keyswitch_periods("desktop", _env(tmp_path), tmp_path / "none") == []


def test_probe_desktop_label_unknown_is_none(tmp_path):
    ki = load_ki()
    lib = tmp_path / "configLibrary"
    lib.mkdir()
    (lib / "a.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW,
        "inferenceCredentialKind": "helper-script",
        "inferenceCredentialHelperArgs": ["desktop"],
        "inferenceGatewayApiKey": K1,
    }))
    ks = tmp_path / "keyswitch"
    ks.mkdir()
    (ks / "state-desktop").write_text("Joyia-Code9\n")  # no gateway key is named this
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3"}
    assert ki.probe_desktop(config_library=lib, env=_env(tmp_path), keyswitch_dir=ks) is None


def test_probe_desktop_label_ambiguous_is_none(tmp_path):
    ki = load_ki()
    lib = tmp_path / "configLibrary"
    lib.mkdir()
    (lib / "a.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW,
        "inferenceCredentialKind": "helper-script",
        "inferenceCredentialHelperArgs": ["desktop"],
        "inferenceGatewayApiKey": K1,
    }))
    ks = tmp_path / "keyswitch"
    ks.mkdir()
    (ks / "state-desktop").write_text("Joyia-Code3\n")
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code3"}
    assert ki.probe_desktop(config_library=lib, env=_env(tmp_path), keyswitch_dir=ks) is None


def test_probe_desktop_reads_applied_entry_only(tmp_path):
    ki = load_ki()
    lib = tmp_path / "configLibrary"
    lib.mkdir()
    (lib / "aaa.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW, "inferenceGatewayApiKey": K1}))
    (lib / "zzz.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW, "inferenceGatewayApiKey": K2}))
    (lib / "_meta.json").write_text(json.dumps({"appliedId": "zzz"}))
    out = ki.probe_desktop(config_library=lib, env=_env(tmp_path))
    assert out == {"app": "desktop", "host": GW, "hint": "bbbb", "basis": "static-key"}


def test_probe_desktop_broken_meta_is_none(tmp_path):
    ki = load_ki()
    lib = tmp_path / "configLibrary"
    lib.mkdir()
    (lib / "aaa.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW, "inferenceGatewayApiKey": K1}))
    (lib / "_meta.json").write_text("{not json")  # unreadable meta: never glob-fallback
    assert ki.probe_desktop(config_library=lib, env=_env(tmp_path)) is None
    (lib / "_meta.json").write_text(json.dumps({"appliedId": "ghost"}))  # missing file
    assert ki.probe_desktop(config_library=lib, env=_env(tmp_path)) is None


def test_keyswitch_dir_override_invalid_raises(tmp_path):
    ki = load_ki()
    lib = tmp_path / "configLibrary"
    lib.mkdir()
    (lib / "a.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW,
        "inferenceCredentialKind": "helper-script",
        "inferenceCredentialHelperArgs": ["desktop"],
    }))
    with pytest.raises(ValueError, match="KEYSWITCH_CONFIG_DIR"):
        ki.probe_desktop(
            config_library=lib,
            env=_env(tmp_path, KEYSWITCH_CONFIG_DIR=str(tmp_path / "missing")),
        )


def test_cli_probe_bad_keyswitch_dir_is_loud_on_stderr_and_silent_on_stdout(tmp_path):
    """Pins the 0.30.4 behaviour: the entry point the capture hook runs names the bad
    KEYSWITCH_CONFIG_DIR on stderr (exit != 0) and prints nothing on stdout, so the hook
    (2>/dev/null) reads an empty hint = unattributed, never a crash or a wrong key."""
    import subprocess
    import sys
    env = {**os.environ, **_env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW,
                                JOYIA_KEYSWITCH_SESSION="1",
                                KEYSWITCH_CONFIG_DIR=str(tmp_path / "missing"))}
    for var in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
        env.pop(var, None)
    r = subprocess.run([sys.executable, str(ROOT / "bin" / "key_identity.py"), "--probe-claude-cli"],
                       env=env, capture_output=True, text=True)
    assert r.returncode != 0 and "KEYSWITCH_CONFIG_DIR" in r.stderr and r.stdout.strip() == ""


# --- gateway label store (last-4 only) ------------------------------------------

def _joyia_db(tmp_path):
    db = tmp_path / ".joyia" / "joyia.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE ai_keys (id INTEGER PRIMARY KEY, name TEXT, key TEXT)")
    conn.execute("CREATE TABLE ai_key_folder_links (id INTEGER PRIMARY KEY, folder_path TEXT, key_name TEXT, linked_at TEXT)")
    conn.execute("INSERT INTO ai_keys (name, key) VALUES (?, ?)", ("Fake-One", K1))
    conn.execute("INSERT INTO ai_keys (name, key) VALUES (?, ?)", ("Fake-Two", K2))
    conn.execute("INSERT INTO ai_key_folder_links (folder_path, key_name, linked_at) VALUES (?, ?, ?)",
                 ("/tmp/some-project", "Fake-Two", "2026-11-24"))
    conn.commit()
    conn.close()
    return db.parent


def test_joyia_labels_maps_last4_to_name_and_never_exposes_the_key(tmp_path):
    ki = load_ki()
    home = _joyia_db(tmp_path)
    labels = ki.joyia_labels(joyia_home=home)
    assert labels == {"aaaa": "Fake-One", "bbbb": "Fake-Two"}
    blob = repr(labels) + repr(ki.joyia_folder_links(joyia_home=home))
    assert K1 not in blob and K2 not in blob and "00000000" not in blob


def test_joyia_folder_links_are_a_probe_input(tmp_path):
    ki = load_ki()
    home = _joyia_db(tmp_path)
    links = ki.joyia_folder_links(joyia_home=home)
    assert links == [{"folder_path": "/tmp/some-project", "key_name": "Fake-Two"}]


# --- registry -----------------------------------------------------------------

def test_registry_round_trip_and_register(tmp_path):
    ki = load_ki()
    cfg = tmp_path / "config"
    cfg.mkdir()
    data = ki.load_registry(cfg)
    assert data == {"keys": {}}
    data = ki.register(data, "aaaa", "claude-code", now="2026-11-24T00:00:00Z")
    data = ki.register(data, "aaaa", "codex", now="2026-11-24T01:00:00Z")
    data = ki.register(data, "aaaa", "codex", now="2026-11-24T02:00:00Z")  # no dup
    ki.save_registry(cfg, data)
    again = ki.load_registry(cfg)
    assert again["keys"]["aaaa"]["apps"] == ["claude-code", "codex"]
    assert again["keys"]["aaaa"]["first_seen"] == "2026-11-24T00:00:00Z"
    mode = (cfg / "keys.json").stat().st_mode & 0o777
    assert mode == 0o600


def test_registry_save_is_atomic_and_private(tmp_path):
    ki = load_ki()
    cfg = tmp_path / "config"
    cfg.mkdir()
    ki.save_registry(cfg, {"keys": {"aaaa": {"first_seen": "t", "apps": []}}})
    assert not (cfg / "keys.json.tmp").exists()
    assert json.loads((cfg / "keys.json").read_text())["keys"]["aaaa"]["apps"] == []


# --- label resolution precedence ----------------------------------------------

def test_probe_claude_cli_subcommand_prints_host_and_hint_only(tmp_path, monkeypatch, capsys):
    ki = load_ki()
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(_cfg(tmp_path)))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://" + GW)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", K1)
    assert ki.main(["--probe-claude-cli"]) == 0
    out = capsys.readouterr().out.strip()
    assert out == GW + " aaaa"
    assert K1 not in out and "00000000" not in out
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.openai.com/v1")
    assert ki.main(["--probe-claude-cli"]) == 0
    assert capsys.readouterr().out.strip() == ""


def test_resolve_labels_precedence_joyia_then_refusal_then_file(tmp_path):
    ki = load_ki()
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "key-labels.json").write_text(json.dumps({"cccc": "File-Label"}))
    cap_cfg = {"keys": {"bbbb": {"label": "Refusal-Label"}}}
    labels = ki.resolve_labels(["aaaa", "bbbb", "cccc", "dddd"],
                               cap_cfg=cap_cfg, config_dir=cfg,
                               joyia={"aaaa": "Joyia-Name"})
    assert labels == {"aaaa": "Joyia-Name", "bbbb": "Refusal-Label",
                      "cccc": "File-Label", "dddd": "sk-...dddd"}


def test_register_records_route():
    ki = load_ki()
    data = ki.register({"keys": {}}, "abcd", "claude-code", host="gw-a.example")
    ki.register(data, "abcd", "claude-code", host="gw-a.example")
    assert data["keys"]["abcd"]["routes"] == ["gw-a.example"]


def test_probe_register_writes_route_to_registry(tmp_path, capsys):
    ki = load_ki()
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "cap.json").write_text(json.dumps(
        {"contract": 2, "connection": {"host_map": {"gw-a.example": "fake"}}}))
    env = {"ANTHROPIC_BASE_URL": "https://gw-a.example", "ANTHROPIC_AUTH_TOKEN": "sk-xxxxabcd",
           "COST_TRACKER_CONFIG_DIR": str(cfg)}
    old = dict(os.environ)
    try:
        os.environ.update(env)
        assert ki.main(["--probe-claude-cli", "--register"]) == 0
    finally:
        os.environ.clear()
        os.environ.update(old)
    assert capsys.readouterr().out.strip() == "gw-a.example abcd"
    reg = json.loads((cfg / "keys.json").read_text())
    assert reg["keys"]["abcd"]["routes"] == ["gw-a.example"]


def test_keyswitch_periods_stay_ascending_when_the_state_mtime_predates_the_log(tmp_path):
    # A restored or synced state file can be OLDER than the log's newest line. The periods must
    # still ascend, or the consumer drops the backwards slice and books the day to the wrong key.
    ki = load_ki()
    ks = tmp_path / "keyswitch"
    ks.mkdir()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"k1ab": "Joyia-A", "k2cd": "Joyia-B"}
    _ks_history(ks, [(2000, "Joyia-A")])
    (ks / "state-desktop").write_text("Joyia-B\n")
    os.utime(ks / "state-desktop", (1000, 1000))
    periods = ki.keyswitch_periods("desktop", _env(tmp_path), ks)
    assert [t for t, _h in periods] == sorted(t for t, _h in periods)
    assert periods[-1] == (2000, "k1ab")          # the log is the record of switches: its newest wins


def _desktop_session(tmp_path, label="Joyia-Code3", lib_host=GW, **extra):
    """A Claude Desktop 3P Code-tab session: the app injects auth itself, so the token env
    is EMPTY; only CLAUDE_CODE_ENTRYPOINT + the gateway base URL are set (live 2026-12-12)."""
    lib = tmp_path / "configLibrary"
    lib.mkdir(exist_ok=True)
    (lib / "aaaa.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + lib_host,
        "inferenceCredentialKind": "helper-script",
        "inferenceCredentialHelperArgs": ["desktop"]}))
    ks = tmp_path / "keyswitch"
    ks.mkdir(exist_ok=True)
    (ks / "state-desktop").write_text(label + "\n")
    return _env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW, CLAUDE_CODE_ENTRYPOINT="claude-desktop-3p",
                ANTHROPIC_AUTH_TOKEN="", COST_TRACKER_DESKTOP_CONFIG_LIBRARY=str(lib),
                KEYSWITCH_CONFIG_DIR=str(ks), **extra)


def test_probe_claude_cli_desktop_session_uses_the_desktop_key(tmp_path):
    """2026-12-12: the cost panel in a desktop Code-tab session read 'key unknown' — the
    session env carries no token, the desktop app's own config names the key."""
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    out = ki.probe_claude_cli(_desktop_session(tmp_path))
    mtime = (tmp_path / "keyswitch" / "state-desktop").stat().st_mtime
    assert out == {"app": "claude-code", "host": GW, "hint": "6fWQ", "basis": "keyswitch-state",
                   "periods": [(mtime, "6fWQ")]}


def test_probe_claude_cli_desktop_needs_entrypoint_and_the_same_gateway(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3"}
    env = _desktop_session(tmp_path)
    env.pop("CLAUDE_CODE_ENTRYPOINT")
    assert ki.probe_claude_cli(env) is None                # a terminal session is not the desktop's
    other = "gw2.example.test"
    env = _desktop_session(tmp_path, lib_host=other)
    cfg = json.loads((tmp_path / "config" / "cap.json").read_text())
    cfg["connection"]["host_map"][other] = "fake-gw2"
    (tmp_path / "config" / "cap.json").write_text(json.dumps(cfg))
    assert ki.probe_claude_cli(env) is None                # desktop config names another gateway
    # a real token env still wins over the desktop config
    assert ki.probe_claude_cli(_desktop_session(tmp_path, ANTHROPIC_API_KEY=K1))["hint"] == "aaaa"


# --- 2026-12-13: a desktop session bills the key its PROCESS started with ------------------------
# Claude Code's live registry (<config>/sessions/<pid>.json) dates every process; it only lists
# live ones, so cost-tracker keeps its own log of the starts it has seen.
def _registry(tmp_path, *entries):
    reg = tmp_path / "sessions"
    reg.mkdir(exist_ok=True)
    for pid, sid, started_ms in entries:
        (reg / ("%d.json" % pid)).write_text(json.dumps(
            {"pid": pid, "sessionId": sid, "startedAt": started_ms, "kind": "interactive"}))
    return reg


def test_process_starts_are_recorded_and_survive_the_process(tmp_path):
    ki = load_ki()
    reg = _registry(tmp_path, (11, "sess-a", 1000_500), (12, "sess-b", 2000_000))
    (reg / "junk.json").write_text("{not json")
    env = _env(tmp_path, COST_TRACKER_SESSIONS_DIR=str(reg))
    cfg = _cfg(tmp_path)
    assert ki.record_process_starts(cfg, env) == 2
    assert ki.record_process_starts(cfg, env) == 0                  # already known: nothing appended
    (reg / "11.json").unlink()                                      # the process exited
    _registry(tmp_path, (13, "sess-a", 5000_000))                   # and was resumed in a new one
    assert ki.record_process_starts(cfg, env) == 1
    assert ki.process_starts(cfg, env) == {"sess-a": [1000.5, 5000.0], "sess-b": [2000.0]}
    assert "sk-" not in (cfg / "process-starts.log").read_text()    # ids and times only


def test_process_starts_without_a_registry_and_with_a_bad_override(tmp_path):
    ki = load_ki()
    env = _env(tmp_path, CLAUDE_CONFIG_DIR=str(tmp_path / "no-such-claude-dir"))
    assert ki.record_process_starts(_cfg(tmp_path), env) == 0       # no registry: nothing, no crash
    assert ki.process_starts(_cfg(tmp_path), env) == {}
    with pytest.raises(ValueError, match="COST_TRACKER_SESSIONS_DIR"):
        ki.record_process_starts(_cfg(tmp_path), _env(tmp_path, COST_TRACKER_SESSIONS_DIR=str(tmp_path / "nope")))


# --- 2026-12-13 (K10 guard): a long-lived desktop process bills its SPAWN-TIME key -------------
# The applied config's keyswitch state (or a swapped static entry) only describes processes
# started after it was applied; the guard answers PER SESSION from the switch timeline and the
# process-start log, never from the state alone. Scenario (live 2026-12-13): a keyswitch applied
# a new key while the app kept running; the probe named the NEW key, the revival classifier read
# a false "recovered (new key)" and cancelled the takeover hold while the app was still walled.

def test_live_key_returns_the_spawn_time_key_not_the_state(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    env = _desktop_session(tmp_path)                       # state-desktop: Joyia-Code3 (6fWQ) NOW
    _ks_history(tmp_path / "keyswitch", [(1000.0, "Joyia-Code"), (2000.0, "Joyia-Code3")])
    reg = _registry(tmp_path, (11, "sess-a", 1_500_000))   # the process started BETWEEN the switches
    env = dict(env, COST_TRACKER_SESSIONS_DIR=str(reg))
    out = ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path))
    assert out["hint"] == "k4vA"                           # the spawn-time key, NOT the state's 6fWQ
    assert out["basis"] == "keyswitch-state+session"       # the answer is session-corrected


def test_live_key_after_the_newest_switch_is_the_state(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    env = _desktop_session(tmp_path)
    _ks_history(tmp_path / "keyswitch", [(1000.0, "Joyia-Code"), (2000.0, "Joyia-Code3")])
    reg = _registry(tmp_path, (12, "sess-b", 5_000_000))   # started after the newest switch
    env = dict(env, COST_TRACKER_SESSIONS_DIR=str(reg))
    out = ki.live_key_for_session(env, "sess-b", config_dir=_cfg(tmp_path))
    assert out["hint"] == "6fWQ"                           # the state IS this session's key


def test_live_key_predating_every_known_key_is_none(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    env = _desktop_session(tmp_path)
    _ks_history(tmp_path / "keyswitch", [(1000.0, "Joyia-Code"), (2000.0, "Joyia-Code3")])
    reg = _registry(tmp_path, (13, "sess-c", 500_000))     # started BEFORE any known switch
    env = dict(env, COST_TRACKER_SESSIONS_DIR=str(reg))
    assert ki.live_key_for_session(env, "sess-c", config_dir=_cfg(tmp_path)) is None  # never guessed


def test_live_key_unknown_session_returns_the_uncorrected_probe(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    env = _desktop_session(tmp_path)
    reg = _registry(tmp_path, (11, "sess-a", 1_500_000))
    env = dict(env, COST_TRACKER_SESSIONS_DIR=str(reg))
    out = ki.live_key_for_session(env, "sess-unknown", config_dir=_cfg(tmp_path))
    assert out is not None and out["hint"] == "6fWQ"       # no start known: legacy behaviour


def test_live_key_static_entry_postdating_the_start_is_none(tmp_path):
    ki = load_ki()
    lib = tmp_path / "configLibrary"
    lib.mkdir(exist_ok=True)
    (lib / "aaaa.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW, "inferenceGatewayApiKey": K1}))
    (lib / "_meta.json").write_text(json.dumps({"appliedId": "aaaa"}))
    reg = _registry(tmp_path, (11, "sess-a", 1_500_000))
    env = dict(_desktop_session(tmp_path, label="Joyia-Code9"),
               COST_TRACKER_SESSIONS_DIR=str(reg),
               COST_TRACKER_DESKTOP_CONFIG_LIBRARY=str(lib))
    (lib / "aaaa.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW, "inferenceGatewayApiKey": K1,
        "inferenceCredentialKind": "apiKey"}))
    start = 1500.0
    # the apply moment is max(_meta.json, entry) — utime BOTH (QC2: a switch rewrites meta only)
    os.utime(lib / "aaaa.json", (start + 100, start + 100))
    os.utime(lib / "_meta.json", (start + 100, start + 100))  # applied AFTER the process started
    assert ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path)) is None
    os.utime(lib / "aaaa.json", (start - 100, start - 100))
    os.utime(lib / "_meta.json", (start - 100, start - 100))  # applied BEFORE it: the entry's key is live
    out = ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path))
    assert out is not None and out["hint"] == "aaaa"


def test_live_key_cli_keyswitch_session_keeps_the_live_state(tmp_path):
    """A keyswitch-LAUNCHED terminal session is served by the apiKeyHelper, which follows the
    live state — no correction may apply there even with a known process start."""
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"k4vA": "Joyia-Code"}
    reg = _registry(tmp_path, (11, "sess-a", 500_000))
    env = dict(_ks_session(tmp_path), COST_TRACKER_SESSIONS_DIR=str(reg))
    out = ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path))
    assert out is not None and out["hint"] == "k4vA"


def test_probe_claude_cli_desktop_passes_the_switch_periods_through(tmp_path):
    """live_key_for_session needs the switch timeline; probe_claude_cli's desktop branch must
    not drop it (the exact-shape test above pins the CLI keyswitch branch WITHOUT periods)."""
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    env = _desktop_session(tmp_path)
    _ks_history(tmp_path / "keyswitch", [(1000.0, "Joyia-Code"), (2000.0, "Joyia-Code3")])
    out = ki.probe_claude_cli(env)
    assert [h for _t, h in out["periods"]] == ["k4vA", "6fWQ"]


def test_live_key_none_hint_period_is_unreadable_not_an_older_key(tmp_path):
    """QC finding 1 (2026-12-13): a switch at/before the process start whose label is
    unknown/ambiguous yields a None-hint period. That means UNREADABLE at spawn time —
    the older period's key must NOT resurrect (it would fake a short revival or a
    recovery against the wrong key)."""
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    env = _desktop_session(tmp_path)                       # state: Joyia-Code3 (6fWQ)
    _ks_history(tmp_path / "keyswitch",
                [(1000.0, "Joyia-Code"), (1500.0, "Joyia-Code9"), (2000.0, "Joyia-Code3")])
    # Joyia-Code9 is unknown to joyia_labels -> its period hint is None
    reg = _registry(tmp_path, (11, "sess-a", 1_600_000))   # spawned under the UNNAMED switch
    env = dict(env, COST_TRACKER_SESSIONS_DIR=str(reg))
    assert ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path)) is None
    reg2 = _registry(tmp_path, (12, "sess-b", 1_200_000))  # spawned under the named one
    env2 = dict(env, COST_TRACKER_SESSIONS_DIR=str(reg2))
    assert ki.live_key_for_session(env2, "sess-b", config_dir=_cfg(tmp_path))["hint"] == "k4vA"


def test_live_key_token_env_probe_passes_through_unchanged(tmp_path):
    """A token-env probe is the spawn credential itself (no basis key): no correction."""
    ki = load_ki()
    reg = _registry(tmp_path, (11, "sess-a", 1_000_000))
    env = _env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW, ANTHROPIC_AUTH_TOKEN=K1,
               COST_TRACKER_SESSIONS_DIR=str(reg))
    out = ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path))
    assert out == {"app": "claude-code", "host": GW, "hint": "aaaa"}


def test_live_key_static_glob_fallback_without_meta_keeps_the_probe(tmp_path):
    """No _meta.json: probe_desktop's legacy glob picks the first gateway entry; there is
    no applied-entry timestamp to correct against, so the probe stands (deliberate)."""
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {}
    lib = tmp_path / "configLibrary"
    reg = _registry(tmp_path, (11, "sess-a", 1_000_000))
    env = dict(_desktop_session(tmp_path), COST_TRACKER_SESSIONS_DIR=str(reg),
               COST_TRACKER_DESKTOP_CONFIG_LIBRARY=str(lib))
    # _desktop_session writes a helper-script entry; overwrite it with a STATIC one AFTER
    (lib / "aaaa.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW, "inferenceGatewayApiKey": K1,
        "inferenceCredentialKind": "apiKey"}))
    out = ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path))
    assert out is not None and out["hint"] == "aaaa" and out["basis"] == "static-key"


def test_live_key_static_switch_to_an_older_entry_file_is_none(tmp_path):
    """QC2 finding (2026-12-13): switching Desktop to a profile whose entry FILE predates the
    process rewrites only _meta.json — max(meta, entry) must catch it, else the probe reports
    the new profile's key and the hook fakes a 'new key' recovery."""
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {}
    lib = tmp_path / "configLibrary"
    reg = _registry(tmp_path, (11, "sess-a", 1_500_000))
    env = dict(_desktop_session(tmp_path), COST_TRACKER_SESSIONS_DIR=str(reg),
               COST_TRACKER_DESKTOP_CONFIG_LIBRARY=str(lib))
    (lib / "aaaa.json").write_text(json.dumps({
        "inferenceGatewayBaseUrl": "https://" + GW, "inferenceGatewayApiKey": K1,
        "inferenceCredentialKind": "apiKey"}))
    (lib / "_meta.json").write_text(json.dumps({"appliedId": "aaaa"}))
    start = 1500.0
    os.utime(lib / "aaaa.json", (start - 100, start - 100))   # entry file predates the process
    os.utime(lib / "_meta.json", (start + 100, start + 100))   # but it was APPLIED after it
    assert ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path)) is None
    os.utime(lib / "_meta.json", (start - 100, start - 100))   # applied before the process: live
    out = ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path))
    assert out is not None and out["hint"] == "aaaa"


# --- 2026-12-14: the desktop APP holds one key for all its sessions --------------------------------
# It refetches the key whenever it spawns ANY session's process (29/29 named gateway refusals; the
# session's own start matched 27). 98b8051d was refused on M4m at 02:22, then billed on Code4 once the
# user opened another session — so the log keeps each start's entrypoint, and a live key answers from
# the latest DESKTOP start of any session. CLI processes take their key from their own helper.
def _registry_ep(tmp_path, *entries):
    reg = tmp_path / "sessions"
    reg.mkdir(exist_ok=True)
    for pid, sid, started_ms, ep in entries:
        (reg / ("%d.json" % pid)).write_text(json.dumps(
            {"pid": pid, "sessionId": sid, "startedAt": started_ms, "entrypoint": ep}))
    return reg


def test_start_log_keeps_the_entrypoint_and_reads_legacy_lines(tmp_path):
    ki = load_ki()
    cfg = _cfg(tmp_path)
    (cfg / "process-starts.log").write_text("900.0 sess-old\n")          # a pre-entrypoint line
    reg = _registry_ep(tmp_path, (11, "sess-a", 1_000_000, "claude-desktop-3p"), (12, "sess-c", 3_000_000, "cli"))
    env = _env(tmp_path, COST_TRACKER_SESSIONS_DIR=str(reg))
    assert ki.record_process_starts(cfg, env) == 2
    (reg / "11.json").unlink()                                           # the desktop process exited
    assert ki.record_process_starts(cfg, env) == 0
    assert ki.process_starts(cfg, env) == {"sess-old": [900.0], "sess-a": [1000.0], "sess-c": [3000.0]}
    assert ki.desktop_app_starts(cfg, env) == [1000.0]                   # desktop only, exited included


def test_live_key_follows_the_latest_desktop_start_of_any_session(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    env = _desktop_session(tmp_path)
    _ks_history(tmp_path / "keyswitch", [(1000.0, "Joyia-Code"), (2000.0, "Joyia-Code3")])
    reg = _registry_ep(tmp_path, (11, "sess-a", 1_500_000, "claude-desktop-3p"),     # under Joyia-Code
                       (12, "sess-b", 2_500_000, "claude-desktop-3p"))               # under Joyia-Code3
    env = dict(env, COST_TRACKER_SESSIONS_DIR=str(reg))
    out = ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path))
    assert out["hint"] == "6fWQ"                     # sess-b's spawn refetched the app's key
    assert out["basis"] == "keyswitch-state+session"


def test_live_key_ignores_a_cli_start(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda joyia_home=None, env=None: {"6fWQ": "Joyia-Code3", "k4vA": "Joyia-Code"}
    env = _desktop_session(tmp_path)
    _ks_history(tmp_path / "keyswitch", [(1000.0, "Joyia-Code"), (2000.0, "Joyia-Code3")])
    reg = _registry_ep(tmp_path, (11, "sess-a", 1_500_000, "claude-desktop-3p"),
                       (13, "sess-t", 2_500_000, "cli"))                             # a terminal session
    env = dict(env, COST_TRACKER_SESSIONS_DIR=str(reg))
    assert ki.live_key_for_session(env, "sess-a", config_dir=_cfg(tmp_path))["hint"] == "k4vA"
