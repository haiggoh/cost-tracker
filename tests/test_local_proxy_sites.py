"""Every loopback decision goes through bin/local_proxy.py: a loopback ANTHROPIC_BASE_URL whose port
has a LIVE descriptor is a proxy to a paid gateway (key known, real spend, not a free lane); without
one, every site keeps its old local behaviour. One test per site and direction."""
import json

import pytest

from conftest import load_ct
from test_free_lane_tally import _load as load_bt
from test_key_identity import GW, K1, _env, load_ki
from test_local_proxy import write_desc

URL = "http://127.0.0.1:4135"
LABELS = {"6fWQ": "Gateway-Code3", "k4vA": "Gateway-Code"}


def _proxy(tmp_path, **over):
    d = tmp_path / "llm-proxies"
    d.mkdir(exist_ok=True)
    write_desc(d, **{"upstream": {"base_url": "https://" + GW}, **over})
    return str(d)


def _ks(tmp_path, label="Gateway-Code3"):
    ks = tmp_path / "keyswitch"
    ks.mkdir(exist_ok=True)
    (ks / "state-desktop").write_text(label + "\n")
    return str(ks)


# --- key_identity: the panel's "key unknown" ------------------------------------------------------

def test_cli_probe_through_a_keyswitch_proxy_names_the_profile_key_not_the_proxy_key(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda **_: LABELS  # the existing API's own name
    env = _env(tmp_path, ANTHROPIC_BASE_URL=URL, ANTHROPIC_AUTH_TOKEN=K1,  # K1 = the proxy's own key
               COST_TRACKER_PROXY_DIR=_proxy(tmp_path), KEYSWITCH_CONFIG_DIR=_ks(tmp_path))
    out = ki.probe_claude_cli(env)
    assert out is not None
    assert (out["app"], out["host"], out["hint"], out["basis"]) == ("claude-code", GW, "6fWQ", "local-proxy:keyswitch")
    assert out["periods"] and out["periods"][-1][1] == "6fWQ"


def test_cli_probe_through_a_hint_proxy_uses_the_published_hint(tmp_path):
    ki = load_ki()
    env = _env(tmp_path, ANTHROPIC_BASE_URL=URL, ANTHROPIC_AUTH_TOKEN=K1,
               COST_TRACKER_PROXY_DIR=_proxy(tmp_path, credential={"kind": "hint", "hint": "sk-...wxyz"}))
    out = ki.probe_claude_cli(env)
    assert out == {"app": "claude-code", "host": GW, "hint": "wxyz", "basis": "local-proxy:hint"}


def test_cli_probe_through_a_proxy_of_unknown_credential_or_unknown_gateway_is_none(tmp_path):
    ki = load_ki()
    env = _env(tmp_path, ANTHROPIC_BASE_URL=URL, ANTHROPIC_AUTH_TOKEN=K1,
               COST_TRACKER_PROXY_DIR=_proxy(tmp_path, credential={"kind": "unknown"}))
    assert ki.probe_claude_cli(env) is None, "never the proxy's own key"
    env["COST_TRACKER_PROXY_DIR"] = _proxy(tmp_path, upstream={"base_url": "https://not-a-gateway.example"})
    assert ki.probe_claude_cli(env) is None


def test_cli_probe_on_loopback_without_a_descriptor_is_unchanged(tmp_path):
    ki = load_ki()
    empty = tmp_path / "none"
    empty.mkdir()
    env = _env(tmp_path, ANTHROPIC_BASE_URL=URL, ANTHROPIC_AUTH_TOKEN=K1, COST_TRACKER_PROXY_DIR=str(empty))
    assert ki.probe_claude_cli(env) is None


def test_desktop_entry_pointing_at_a_proxy_names_the_profile_key(tmp_path):
    ki = load_ki()
    ki.joyia_labels = lambda **_: LABELS  # the existing API's own name
    lib = tmp_path / "configLibrary"
    lib.mkdir()
    (lib / "aaaa.json").write_text(json.dumps({"inferenceGatewayBaseUrl": URL, "inferenceCredentialKind": "static",
                                               "inferenceGatewayApiKey": K1}))  # the proxy's own key
    env = _env(tmp_path, COST_TRACKER_PROXY_DIR=_proxy(tmp_path))
    out = ki.probe_desktop(config_library=lib, env=env, keyswitch_dir=_ks(tmp_path))
    assert out is not None
    assert (out["app"], out["host"], out["hint"], out["basis"]) == ("desktop", GW, "6fWQ", "local-proxy:keyswitch")


# --- cost_connection: kind / host / fee ----------------------------------------------------------

def _cc(tmp_path, monkeypatch):
    import importlib.util
    import pathlib
    monkeypatch.setenv("COST_TRACKER_CONFIG_DIR", str(tmp_path / "cfg"))
    root = pathlib.Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("cost_connection", root / "bin" / "cost_connection.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_connection_through_a_live_proxy_is_the_upstream_gateway(tmp_path, monkeypatch):
    cc = _cc(tmp_path, monkeypatch)
    out = cc.resolve_connection({"ANTHROPIC_BASE_URL": URL, "COST_TRACKER_PROXY_DIR": _proxy(tmp_path)})
    assert (out["kind"], out["host"]) == ("gateway", GW)


def test_connection_on_loopback_without_a_descriptor_stays_local(tmp_path, monkeypatch):
    cc = _cc(tmp_path, monkeypatch)
    empty = tmp_path / "none"
    empty.mkdir()
    assert cc.resolve_connection({"ANTHROPIC_BASE_URL": URL, "COST_TRACKER_PROXY_DIR": str(empty)})["kind"] == "local"


# --- budget-tally: the "free lane — this session costs $0" banner -------------------------------

def test_a_session_through_a_live_proxy_is_not_a_free_session(tmp_path, monkeypatch):
    bt = load_bt(tmp_path, base_url=URL)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", URL)
    empty = tmp_path / "none"
    empty.mkdir()
    monkeypatch.setenv("COST_TRACKER_PROXY_DIR", str(empty))
    assert bt.is_free_session() is True, "precondition: loopback without a descriptor is free"
    monkeypatch.setenv("COST_TRACKER_PROXY_DIR", _proxy(tmp_path))
    assert bt.is_free_session() is False


# --- cost-tracker.session_kind: the panel's free/paid view ---------------------------------------

def test_session_kind_through_a_live_proxy_is_cloud(tmp_path):
    ct, _ = load_ct(tmp_path)
    assert ct.session_kind(URL, {"COST_TRACKER_PROXY_DIR": _proxy(tmp_path)}) == "cloud"
    band = "http://127.0.0.1:4142"  # a free-API proxy port with no descriptor stays free
    assert ct.session_kind(band, {"COST_TRACKER_PROXY_DIR": _proxy(tmp_path)}) == "free_api"


def test_a_missing_reader_falls_back_to_the_old_behaviour_never_a_crash(tmp_path, monkeypatch):
    """A partial copy (a test harness, an old install) without local_proxy.py beside the scripts must
    keep every site working as before the descriptor existed — the key hint above all."""
    ki = load_ki()
    ki.HERE = str(tmp_path / "nowhere")
    ki._LP = None
    env = _env(tmp_path, ANTHROPIC_BASE_URL="https://" + GW, ANTHROPIC_AUTH_TOKEN=K1)
    assert ki.probe_claude_cli(env)["hint"] == K1[-4:]
    cc = _cc(tmp_path, monkeypatch)
    monkeypatch.setattr(cc.os.path, "realpath", lambda p: str(tmp_path / "nowhere" / "x.py"))
    assert cc._local_proxy_upstream(URL, {}) is None


@pytest.mark.parametrize("profile", ["../../etc/x", "a/b", "desktop\n", "-rf", ""])
def test_a_hostile_profile_never_reaches_a_path(tmp_path, profile):
    ki = load_ki()
    ki.joyia_labels = lambda **_: LABELS  # the existing API's own name
    seen = []
    ki._keyswitch_hint = lambda p, *a, **k: seen.append(p) or "6fWQ"
    env = _env(tmp_path, ANTHROPIC_BASE_URL=URL, ANTHROPIC_AUTH_TOKEN=K1,
               COST_TRACKER_PROXY_DIR=_proxy(tmp_path, credential={"kind": "keyswitch", "profile": profile}))
    assert ki.probe_claude_cli(env) is None and seen == []


def test_an_invalid_override_reads_the_same_at_every_python_site(tmp_path, monkeypatch, capsys):
    bad = str(tmp_path / "missing")
    ct, _ = load_ct(tmp_path)
    assert ct.session_kind("http://127.0.0.1:4142", {"COST_TRACKER_PROXY_DIR": bad}) == "free_api"
    cc = _cc(tmp_path, monkeypatch)
    assert cc.resolve_connection({"ANTHROPIC_BASE_URL": URL, "COST_TRACKER_PROXY_DIR": bad})["kind"] == "local"
    assert "COST_TRACKER_PROXY_DIR" in capsys.readouterr().err, "the bad override is named"
