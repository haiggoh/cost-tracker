import importlib.util
import os
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _hermetic_cowork(tmp_path_factory, monkeypatch):
    """Every test reads an EMPTY Cowork root unless it sets its own: budget-tally reads the
    override per call, so without this the user's real Claude-3p transcripts leak into every
    estimate in the suite."""
    monkeypatch.setenv("COST_TRACKER_COWORK_DIR", str(tmp_path_factory.mktemp("cowork-none")))
    # same for Claude Code's live-process registry (desktop process starts, 2026-12-13)
    monkeypatch.setenv("COST_TRACKER_SESSIONS_DIR", str(tmp_path_factory.mktemp("sessions-none")))
    # a suite run from a Claude Desktop session inherits its identity, which would let the key
    # probe and the gateway refresh reach the REAL desktop config and credential helper (0.33)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    monkeypatch.setenv("KEYSWITCH_CONFIG_DIR", str(tmp_path_factory.mktemp("keyswitch-none")))
    # a test running budget-tally's __main__ must never read or write the REAL scan cache (0.40.0)
    monkeypatch.setenv("BUDGET_TALLY_SCAN_CACHE", "off")


def _load():
    """bin/cost-tracker.py is the Python entry (bin/cost-tracker is its sh door wrapper),
    so import it by path."""
    spec = importlib.util.spec_from_loader(
        "cost_tracker",
        importlib.machinery.SourceFileLoader("cost_tracker", str(ROOT / "bin" / "cost-tracker.py")),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_ct(tmp_path, today="2026-09-03", cap=None, savings_cmd="/bin/false",
            make_dirs=True):
    """Fresh module bound to a throwaway ledger dir. The module reads its paths at
    IMPORT time, so every test that changes them must re-import — otherwise the
    first test's tmp dir leaks into the rest and a passing suite proves nothing."""
    ledger = tmp_path / "cost-ledger"
    if make_dirs:
        ledger.mkdir(parents=True, exist_ok=True)
    os.environ["COST_TRACKER_LEDGER_DIR"] = str(ledger)
    os.environ["COST_TRACKER_HISTORY"] = str(tmp_path / "history.log")
    os.environ["COST_TRACKER_TODAY"] = today
    os.environ["COST_TRACKER_SAVINGS_CMD"] = savings_cmd
    # Point the learned-cap config at the throwaway dir too. Without this the module
    # falls back to the REAL ~/.claude/cost-tracker/cap.json, so a test asserting "no
    # cap is invented" inherits whatever cap this machine has learned and fails on a
    # developer box while passing in CI (measured: $40 leaked in, 1 failure on a
    # pristine tree). Clearing the two override env vars is not sufficient on its own.
    os.environ["COST_TRACKER_CONFIG_DIR"] = str(tmp_path / "config")
    os.environ["COST_TRACKER_PROJECTS_DIR"] = str(tmp_path / "projects")
    # Same trap as the cap, one axis over: an inherited markup would rescale every
    # denominator in the suite. Tests that WANT one set it after loading.
    os.environ.pop("COST_TRACKER_MARKUP", None)
    os.environ.pop("COST_TRACKER_FEE", None)
    os.environ.pop("COST_TRACKER_APPLY_GAP", None)
    # The phantom is shown at Sonnet prices with caching assumed since 0.38.0. Inherited, this
    # machine's config would rescale every saved figure in the suite, so every test starts on the
    # stored basis (opus, uncached); tests of the real defaults delete these two variables.
    os.environ["COST_TRACKER_PHANTOM_BASIS"] = "opus"
    os.environ["COST_TRACKER_PHANTOM_CACHE"] = "off"
    # The CONNECTION decides which cap and fee apply (0.12.0). Inherited, this machine's real
    # ANTHROPIC_BASE_URL would decide it, so the suite would pass on a gateway box and fail on a
    # stranger's. Pin a neutral, UNREGISTERED gateway (fee 1.0, learned caps apply) — the shape
    # every pre-0.12 test was written against. Connection tests set their own.
    for var in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
                "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        os.environ.pop(var, None)
    os.environ["ANTHROPIC_BASE_URL"] = "https://gw.example.test"
    # Outside-process spend reads plugin logs under $HOME (remember, security-guidance). Same trap
    # as the cap: unpinned, this machine's real logs leak into every estimate in the suite.
    os.environ["COST_TRACKER_REMEMBER_DIRS"] = str(tmp_path / "remember-none")
    os.environ["COST_TRACKER_SG_LOG"] = str(tmp_path / "sg-none" / "log.txt")
    # The fast path would otherwise fork a background estimate refresh per render.
    os.environ["COST_TRACKER_NO_SPAWN"] = "1"
    if cap is None:
        os.environ.pop("COST_TRACKER_CAP_USD", None)
        os.environ.pop("BUDGET_TALLY_CAP_USD", None)
    else:
        os.environ["COST_TRACKER_CAP_USD"] = str(cap)
    sys.modules.pop("cost_tracker", None)
    return _load(), ledger
