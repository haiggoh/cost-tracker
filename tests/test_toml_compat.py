"""tests/test_toml_compat.py — the vendored-tomli layer (Task 9, 2026-12-07).

Layer order: stdlib tomllib (3.11+) -> vendored pinned tomli (bin/_vendor/tomli/) ->
one TomlUnavailable, which the Codex readers turn into None ("unreadable"), reason
recorded once per process. cost-tracker must import and run on Python 3.9.
"""
import importlib.machinery
import importlib.util
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"


def _load(name, path):
    spec = importlib.util.spec_from_loader(
        name, importlib.machinery.SourceFileLoader(name, str(path)))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def tc():
    sys.modules.pop("toml_compat", None)
    return _load("toml_compat", BIN / "toml_compat.py")


# Synthetic copy of the real Codex config's SHAPE (measured 2026-12-07: multi-line
# developer_instructions BEFORE top-level model_provider, [model_providers.<n>] with
# name/base_url/env_key, arrays, quoted section names) plus edge fixtures.
FIXTURES = {
    "real_shape": '''developer_instructions = """
Multi
line
"""
model_provider = "myprov"

[model_providers.myprov]
name = "My Prov"
base_url = "https://gw.example.test/v1"
env_key = "MYPROV_KEY"

["weird.name"]
x = 1
arr = [1, 2, 3]
inline = {a = 1, b = "x"}
dotted.key = "v"
''',
    "multiline_containing_headers": '''s = """
[model_providers.x]
model_provider = "x"
"""
t = "plain"
''',
    "edge": 'a = 1\n[m]\nb = "x"\narr = [1, {k = "v"}]\n',
}


def test_vendored_tomli_matches_tomllib(tc):
    tomllib = pytest.importorskip("tomllib")  # differential test runs on 3.11+
    for name, text in FIXTURES.items():
        assert tc._vendored_loads(text) == tomllib.loads(text), name
        assert tc.loads(text) == tomllib.loads(text), name


def test_import_without_tomllib_works(monkeypatch):
    """bin/key_identity.py imports cleanly with tomllib hidden (Python 3.9 shape)."""
    monkeypatch.setitem(sys.modules, "tomllib", None)
    sys.modules.pop("key_identity", None)
    ki = _load("key_identity", BIN / "key_identity.py")
    assert callable(ki.probe_codex)


def test_codex_probe_without_tomllib_uses_vendored(tmp_path, monkeypatch, tc):
    """On 3.9 (tomllib hidden) the Codex reader still parses via the vendored tomli."""
    monkeypatch.setitem(sys.modules, "tomllib", None)
    sys.modules.pop("key_identity", None)
    ki = _load("key_identity", BIN / "key_identity.py")
    root = tmp_path / "codex"
    root.mkdir()
    (root / "config.toml").write_text(FIXTURES["real_shape"])
    config = ki._codex_config(root)
    assert config is not None
    assert config["model_provider"] == "myprov"
    assert config["model_providers"]["myprov"]["env_key"] == "MYPROV_KEY"


def test_fallback_when_vendored_missing(tmp_path, monkeypatch, tc):
    """Neither tomllib nor the vendored copy -> one TomlUnavailable; the Codex reader
    returns None and the rest of cost-tracker keeps running."""
    monkeypatch.setitem(sys.modules, "tomllib", None)

    def _gone(text):
        raise tc.TomlUnavailable("vendored tomli missing")
    monkeypatch.setattr(tc, "_vendored_loads", _gone)
    with pytest.raises(tc.TomlUnavailable, match="vendored tomli missing"):
        tc.loads("a = 1")
    sys.modules.pop("key_identity", None)
    ki = _load("key_identity", BIN / "key_identity.py")
    root = tmp_path / "codex"
    root.mkdir()
    (root / "config.toml").write_text(FIXTURES["real_shape"])
    assert ki._codex_config(root) is None


def test_fallback_reason_is_visible(tc, monkeypatch):
    """The TomlUnavailable reason is recorded once per process and stays visible."""
    monkeypatch.setitem(sys.modules, "tomllib", None)
    calls = []

    def _gone(text):
        calls.append(1)
        raise tc.TomlUnavailable("vendored tomli broken")
    monkeypatch.setattr(tc, "_vendored_loads", _gone)
    with pytest.raises(tc.TomlUnavailable):
        tc.loads("a = 1")
    with pytest.raises(tc.TomlUnavailable):
        tc.loads("b = 2")
    assert len(calls) == 2
    assert tc.unavailable_reason() == "vendored tomli broken"


def test_shared_costs_reader_uses_vendored(tmp_path, monkeypatch):
    """The shared_costs half of the fallback chain (tomllib hidden -> vendored tomli)."""
    monkeypatch.setitem(sys.modules, "tomllib", None)
    sc = _load("shared_costs", BIN / "shared_costs.py")
    root = tmp_path / "codex"
    root.mkdir()
    (root / "config.toml").write_text(FIXTURES["real_shape"])
    monkeypatch.setenv("COST_TRACKER_CODEX_HOME", str(root))
    _r, config, _diags = sc._root()
    assert config.get("model_provider") == "myprov"
    assert config["model_providers"]["myprov"]["base_url"] == "https://gw.example.test/v1"


def test_fallback_when_vendor_dir_really_missing(tmp_path, monkeypatch):
    """Real on-disk missing _vendor (not a monkeypatched function): a copy of bin/
    without _vendor, tomllib hidden -> TomlUnavailable with the real reason, and the
    Codex reader returns None instead of crashing."""
    import shutil
    monkeypatch.setitem(sys.modules, "tomllib", None)
    host = tmp_path / "bin"
    shutil.copytree(BIN, host, ignore=shutil.ignore_patterns("__pycache__", "_vendor"))
    sys.modules.pop("toml_compat", None)
    tc2 = _load("toml_compat", host / "toml_compat.py")
    with pytest.raises(tc2.TomlUnavailable, match="missing"):
        tc2.loads("a = 1")
    reason = tc2.unavailable_reason()
    assert reason and "missing" in reason
    sys.modules.pop("key_identity", None)
    ki = _load("key_identity", host / "key_identity.py")
    root = tmp_path / "codex"
    root.mkdir()
    (root / "config.toml").write_text(FIXTURES["real_shape"])
    assert ki._codex_config(root) is None


def test_portable_build_ships_vendor():
    """The portable package ships scripts/_vendor/ and scripts/toml_compat.py, pinned in
    PORTABLE-BUILD.json (a builder that drops them must go RED here)."""
    import json
    root = ROOT / "portable"
    d = json.loads((root / "PORTABLE-BUILD.json").read_text(encoding="utf-8"))
    assert any(k.startswith("scripts/_vendor/tomli/") for k in d["files"])
    assert (root / "scripts" / "_vendor" / "tomli" / "tomli" / "__init__.py").is_file()
    assert (root / "scripts" / "toml_compat.py").is_file()
