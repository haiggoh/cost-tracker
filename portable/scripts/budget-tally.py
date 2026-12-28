#!/usr/bin/env python3
"""budget-tally.py — SessionStart + Stop hook.

Purpose: tally today's actual Claude Code API spend against the gateway's
$40/day cap and print a summary the user sees as a system message.

Two invocations, two jobs:
  (no args)  — SessionStart: print today's tally-so-far, over every session
               that has a ledger entry today. For a session starting fresh,
               that is only the earlier sessions (its own transcript doesn't
               exist yet). But do NOT state it as "prior sessions": a session
               that has been running since an earlier day already has a ledger
               entry which the statusline wrapper keeps updating, so it is
               included. Assuming otherwise under-counted a real long-running
               session by ~$14 (2026-08-10). The label describes membership;
               it never infers it from session age.
  --check    — Stop (fires after every assistant turn): recompute today's
               tally, this time including the current session's turns so
               far. Stays silent unless the warning threshold is newly
               crossed today, so it doesn't spam a line after every turn.

The running session's own transcript is located deterministically via
CLAUDE_CODE_SESSION_ID (see current_session_path()) — the same mechanism
~/.claude/scripts/compact_session.py uses to find "the current session":
the env var holds the session's UUID, which is also its transcript's
filename under the cwd-slug project dir. Its usage is tallied both as part
of the aggregate "files modified today" scan (which independently catches
it by mtime) and in isolation, so the reported line can show the current
session's own contribution as a real number, not just a scope label.
Fixed 2026-07-16 — previously there was no way to isolate "this session"'s
spend at all. The separate overshoot bug (tally reading HIGHER than real spend,
because token reconstruction over-priced cache tokens ~4x) is addressed
2026-07-21 by reading the authoritative cost-ledger instead of reconstructing —
see the "Spend source" note below and memory: cost-ledger-capture. Overshoot
can still occur only for the fallback path (sessions with no ledger entry).

Trigger: SessionStart + Stop — deliberately NOT a cron job. The task ("how
much have I spent today") is only relevant while a session is actually
running; a cron would fire uselessly into the void on days with no session.
See memory: llm-gateway-budget-limit, and the measure-twice skill's
survey-then-match-trigger rule.

Spend source (as of 2026-07-21): PRIMARY is the authoritative per-session
cost-ledger at ~/.claude/cost-ledger/ — Claude Code's own .cost.total_cost_usd,
captured by the statusLine wrapper cost-ledger-capture.sh (one-way: the
statusline's proven cost info -> ledger -> here; budget-tally only READS it,
it does NOT touch the statusline). This replaces the old token-reconstruction
for every session the ledger covers, fixing the ~4x over-count (cache-token
rates were too high). FALLBACK for sessions with no ledger entry (ran before
the wrapper existed, or before their first statusLine render): reconstruct cost
from raw token usage in the transcript (*.jsonl under ~/.claude/projects/**)
using the same math Claude Code's built-in tracker uses (published Anthropic
per-token rates + time-boxed intro discounts). See the pricing table below and
memory: cost-ledger-capture, budget-tally-sessionstart-hook.

Warning threshold: when today's tally reaches BUDGET_TALLY_WARN_PCT (default
0.75) of the cap, the printed line is prefixed with a ⚠️ WARNING tag instead
of the plain summary. On the `--check` (Stop) path, once that warning has
fired for today it's suppressed for the rest of the day via a dated stamp
file (BUDGET_TALLY_STAMP) — otherwise every subsequent turn would repeat it.

Test overrides (all optional):
  BUDGET_TALLY_PROJECTS_DIR   root to scan for *.jsonl (default ~/.claude/projects)
  BUDGET_TALLY_CAP_USD        the daily cap to report against (default: resolved from the
                              connection; a gateway's learned key cap, else none)
  BUDGET_TALLY_WARN_PCT       warning threshold as a fraction (default 0.75)
  BUDGET_TALLY_STAMP          path to the once-per-day warn stamp (default ~/.claude/.budget-tally-warned)
  BUDGET_TALLY_TODAY          override "today" as YYYY-MM-DD (for testing)
"""
import bisect
import glob
import json
import time
import re
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

PROJECTS_DIR = os.environ.get(
    "BUDGET_TALLY_PROJECTS_DIR", os.path.expanduser("~/.claude/projects")
)
# Claude Desktop 3P's Cowork tab keeps Claude-Code-format transcripts on the HOST, one tree per
# VM session: <a>/<b>/<c>/.claude/projects/<proj>/<uuid>.jsonl (audit.jsonl beside .claude/ is
# not a transcript). The gateway build lives under Claude-3p/, never the older Claude/ dir.
# COST_TRACKER_COWORK_DIR overrides it and is read per call (see transcript_paths).
COWORK_DIR = os.path.join(os.path.expanduser("~"), "Library", "Application Support",
                          "Claude-3p", "local-agent-mode-sessions")
# 0.12.0: the cap, the fee and the measured gap come from the SAME resolver cost-tracker uses
# (bin/cost_connection.py), keyed on how this session connects. Before, CAP_USD defaulted to 40 —
# one gateway key's daily cap — so every subscription, Console-key and Bedrock user was warned
# against a ceiling that does not exist for them.
def _load_connection():
    import importlib.util
    from importlib.machinery import SourceFileLoader
    here = os.path.dirname(os.path.realpath(__file__))
    loader = SourceFileLoader("cost_connection", os.path.join(here, "cost_connection.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:  # caught by _resolve()'s fail-open except
        raise ImportError("cannot build a module spec for cost_connection.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(loader.name, mod)
    loader.exec_module(mod)
    return mod


def conn_config_path():
    return os.path.join(os.environ.get("COST_TRACKER_CONFIG_DIR",
                                       os.path.expanduser("~/.claude/cost-tracker")), "cap.json")


def _resolve():
    """(cap_usd or None, fee, gap or None, connection dict). Never raises."""
    try:
        conn = _load_connection().resolve_connection(os.environ)
    except Exception:
        conn = {"kind": "unknown", "fee": 1.0, "gap": None, "cap_kind": "none",
                "provider": None, "fee_source": "none (list price)"}
    cap = None
    for var in ("COST_TRACKER_CAP_USD", "BUDGET_TALLY_CAP_USD"):
        try:
            v = float(os.environ.get(var) or 0)
        except ValueError:
            v = 0
        if v > 0:
            cap = v
            break
    if cap is None and conn.get("kind") == "gateway":
        # A reselling gateway's daily key cap, learned by `cost-tracker cap` from its refusal.
        try:
            with open(conn_config_path()) as f:
                k = (json.load(f) or {}).get("key") or {}
            cap = float(k.get("cap_usd") or 0) or None
        except (OSError, ValueError, TypeError, AttributeError):
            cap = None
    elif cap is None and conn.get("cap_kind") in ("spend-limit", "daily-key"):
        # 0.16.0: "daily-key" reaches here only from a FREE/local session, which carries the
        # gateway key's cap as context for the day's aggregate. A gateway session takes the branch
        # above (kind == "gateway") and reads the same file directly, so widening this tuple cannot
        # change a gateway's resolution.
        cap = conn.get("cap_usd")
    gap = conn.get("gap") if os.environ.get("COST_TRACKER_APPLY_GAP", "1") != "0" else None
    return cap, float(conn.get("fee") or 1.0), gap, conn


CAP_USD, MARKUP, GAP, CONNECTION = _resolve()
# The cap in the units this script measures (list price). The warning PROJECTS with the measured
# gap as well (user decision 2026-10-11), so it fires before the gateway's own refusal does.
_PROJ = MARKUP * (GAP or 1.0)
EFFECTIVE_CAP_USD = (CAP_USD / _PROJ) if CAP_USD else None


_KI_MODULE = None


def _load_key_identity():
    """bin/key_identity.py loaded once by path — the SAME resolver the status line runs
    (cost-tracker._current_key_hint → key_identity.probe_claude_cli), so the hook and the
    statusline can never disagree about which key this session pays with."""
    global _KI_MODULE
    if _KI_MODULE is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        here = os.path.dirname(os.path.realpath(__file__))
        loader = SourceFileLoader("key_identity_bt", os.path.join(here, "key_identity.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load key_identity.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules.setdefault(loader.name, mod)
        loader.exec_module(mod)
        _KI_MODULE = mod
    return _KI_MODULE


_GS_MODULE = None


def _load_gateway_spend():
    """bin/gateway_spend.py loaded once by path. key_spend() reads its CACHE only — it never
    touches the network at read time — so preferring the gateway's own figure here is free."""
    global _GS_MODULE
    if _GS_MODULE is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        here = os.path.dirname(os.path.realpath(__file__))
        loader = SourceFileLoader("gateway_spend_bt", os.path.join(here, "gateway_spend.py"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load gateway_spend.py")
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        _GS_MODULE = mod
    return _GS_MODULE


def _gateway_all_keys_today():
    """(sum of the gateway's $ today across all cached keys, combined per-key cap, key
    count), or (None, 0.0, 0) when no fresh entry covers today. CACHE READ ONLY — this never
    touches the network (a free lane has no gateway URL in its env, so probe the whole
    cache, not one host)."""
    try:
        gs = _load_gateway_spend()
        now = time.time()
        floor = datetime.fromisoformat(TODAY + "T23:59:59+00:00").timestamp()
        total = cap = 0.0
        n = 0
        for entry in gs.read_cache().values():
            if not isinstance(entry, dict) or now - float(entry.get("fetched_at", 0)) > gs.MAX_AGE_S:
                continue
            for k in (entry.get("keys") or {}).values():
                r = gs._ts(k.get("reset_at"))
                if r is not None and r > floor:
                    total += float(k.get("spend_usd") or 0.0)
                    cap += float(k.get("cap_usd") or 0.0)
                    n += 1
        return (total, cap, n) if n else (None, 0.0, 0)
    except Exception:
        return (None, 0.0, 0)


def _current_key_hint(conn):
    """This session's paying key as a last-4 hint — via key_identity.probe_claude_cli, the
    same probe the statusline runs per render: the env token on a gateway connection, the
    keyswitch helper's state-<profile> on a switched launch, and on Claude Desktop 3P the
    credential helper (applied configLibrary entry → state-desktop), where the token env
    is empty. Never more than 4 chars."""
    if not isinstance(conn, dict) or conn.get("kind") != "gateway":
        return None
    try:
        out = _load_key_identity().probe_claude_cli(dict(os.environ))
        hint = (out or {}).get("hint") or ""
        return hint if _load_connection().HINT_RE.match(hint or "") else None
    except Exception:
        return None


def _hint_display(hint):
    try:
        return _load_connection().hint_display(hint)
    except Exception:
        return "sk-..." + str(hint)


CURRENT_KEY_HINT = _current_key_hint(CONNECTION)
# The cap is per KEY only on a gateway whose cap is a learned key cap; anywhere else
# (subscription window, monthly Console cap, no cap) the aggregate keeps its meaning.
CAP_KIND_IS_PER_KEY = bool(CAP_USD) and CONNECTION.get("cap_kind") == "daily-key"
CAP_IS_PER_KEY = CAP_KIND_IS_PER_KEY and bool(CURRENT_KEY_HINT)
# Per-key split of today's authoritative spend, filled by read_ledger_today() from the
# merged records' key_split (k= attribution); empty when nothing carries a hint, in
# which case the aggregate is used — never a silent $0.
LAST_BY_KEY = {}
LAST_INFERRED_BY_KEY = {}   # the inferred (untagged-prefix) part of LAST_BY_KEY: shown, never judged
LAST_UNATTRIBUTED = 0.0
LAST_EST_BY_KEY = {}        # {hint: usd} of the transcript estimate (desktop surfaces), 0.29.0
# The figure the cap is measured against: this session's key slice on a per-key cap,
# else the whole aggregate. Set by compute().
LAST_CAP_TOTAL = None
LAST_GATEWAY_BASED = False   # 0.35.4: the per-key verdict uses the gateway's own figure
LAST_GATEWAY_FIGURE = None   #    (LAST_CAP_TOTAL set to it), not the local ledger slice

WARN_PCT = float(os.environ.get("BUDGET_TALLY_WARN_PCT", "0.75"))
STAMP_PATH = os.environ.get("BUDGET_TALLY_STAMP", os.path.expanduser("~/.claude/.budget-tally-warned"))
# Authoritative per-session cost ledger written by the statusLine wrapper
# ~/.claude/scripts/cost-ledger-capture.sh (see memory: cost-ledger-capture).
LEDGER_DIR = os.environ.get("BUDGET_TALLY_LEDGER_DIR", os.path.expanduser("~/.claude/cost-ledger"))
# The reconstructed lines' own axis. Separate from LEDGER_DIR on purpose: everything that reads
# LEDGER_DIR treats what it finds as the authoritative .cost.total_cost_usd.
RECON_DIR = os.environ.get("COST_LEDGER_RECON_DIR", os.path.expanduser("~/.claude/cost-ledger-reconstructed"))
# "Today" is UTC, matching the gateway's cap-reset clock (not local time) — record
# timestamps in transcripts are UTC (`...Z`), so this keeps the tally window aligned
# with what's actually being priced instead of drifting by the local UTC offset.
TODAY = os.environ.get("BUDGET_TALLY_TODAY") or datetime.now(timezone.utc).date().isoformat()
YESTERDAY = (date.fromisoformat(TODAY) - timedelta(days=1)).isoformat()

# Rate = $ per token (not per-MTok) to keep the multiply-by-tokens math simple.
# intro_until: if set and TODAY <= that date, use intro_input/intro_output.
PRICING = {
    "claude-sonnet-5": {
        # $2/$10 announced as intro pricing, made the standard price (official footnote, 10-14).
        "input": 2.00e-6, "output": 10.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.1,
    },
    # Sonnet 5.5 (2026-09): $2 / $10 per MTok, cache read $0.10 (0.05x — official footnote;
    # 0.1x until 0.15.0). Missing until 0.10.1, so 2026-10-03's Sonnet 5.5 session priced at $0.
    "claude-sonnet-5-5": {
        "input": 2.00e-6, "output": 10.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.05,
    },
    "claude-sonnet-4-6": {
        "input": 3.00e-6, "output": 15.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.1,
    },
    # Opus 5.5 (2026-09): $4 / $20 per MTok, cache read $0.20 (= 0.05x, NOT the usual 0.1x),
    # per the claude-api skill's model table. Pricing it as Opus 5 would over-count ~25%.
    "claude-opus-5-5": {
        "input": 4.00e-6, "output": 20.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.05,
    },
    "claude-opus-5": {
        "input": 5.00e-6, "output": 25.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.1,
    },
    "claude-opus-4-8": {
        "input": 5.00e-6, "output": 25.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.1,
    },
    "claude-opus-4-7": {
        "input": 5.00e-6, "output": 25.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.1,
    },
    "claude-opus-4-6": {
        "input": 5.00e-6, "output": 25.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.1,
    },
    "claude-haiku-4-5": {
        "input": 1.00e-6, "output": 5.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.1,
    },
    "claude-fable-5": {
        "input": 10.00e-6, "output": 50.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.1,
    },
    # Fable 5.1: same $10 / $50 as Fable 5; its cache read is $0.25 (0.025x, not 0.1x).
    "claude-fable-5-1": {
        "input": 10.00e-6, "output": 50.00e-6,
        "cache_write_5m_mult": 1.25, "cache_write_1h_mult": 2.0, "cache_read_mult": 0.025,
    },
}


# 0.15.0: the table above is now only the FALLBACK. The source of truth is
# config/anthropic-prices.json — Anthropic's official list, cited and dated — shared with
# bin/proxy_prices.py, which compares a gateway's own table against it. Loading it here means a
# price change is one JSON edit, not two hand-kept copies drifting apart (the inline table had
# already drifted: Sonnet 5 was still at $3/$15 after Anthropic made $2/$10 permanent).
def _load_official_pricing():
    path = os.environ.get("COST_TRACKER_OFFICIAL_PRICES", os.path.join(
        os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "config", "anthropic-prices.json"))
    try:
        with open(path) as f:
            models = (json.load(f) or {}).get("models") or {}
    except (OSError, ValueError, AttributeError):
        return None
    out = {}
    for name, r in models.items():
        try:
            inp = float(r["input"]) / 1e6
            out[name] = {"input": inp, "output": float(r["output"]) / 1e6,
                         "cache_write_5m_mult": float(r["cache_write_5m"]) / 1e6 / inp,
                         "cache_write_1h_mult": float(r["cache_write_1h"]) / 1e6 / inp,
                         "cache_read_mult": float(r["cache_read"]) / 1e6 / inp}
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
    return out or None


PRICING = _load_official_pricing() or PRICING


# Pseudo-models that appear in the "model" field of a transcript record but are NOT billable
# and have no rates by design. They must not be reported as "unpriced model(s) excluded" —
# that note is meant to flag a real PRICING gap, and burying it among permanent non-entries is
# how a genuine gap goes unnoticed. `<synthetic>` is Claude Code's marker for records it
# generates itself (123 of them on this machine, all with zero token usage).
NON_BILLABLE_MODELS = {"<synthetic>"}

# Vendor prefixes served through the FREE lanes (free-tier APIs reached via the LiteLLM proxy).
# These are real hosted models with real list prices elsewhere, but WE are not billed for them,
# so pricing them against the daily cap would invent spend that never happened. A bare-slug id
# like `gemini-3.8-flash` is why the `/` discriminator below is not sufficient on its own.
NON_BILLABLE_PREFIXES = ("gemini-", "gemma-", "nemotron-", "llama-", "qwen", "deepseek-",
                         "mistral-", "mixtral-", "kimi-", "glm-", "grok-")


def is_non_billable(model):
    """True for a model id that has no cloud price BY DESIGN, so it must never be
    reported as a pricing gap.

    Two kinds:
      * `<synthetic>` — Claude Code's marker for records it generates itself.
      * a LOCAL model served under its on-disk path, e.g.
        `/Users/me/.models/Ornith-1.5-35B-A3B-MLX-4bit`. Local inference is free
        compute; pricing it is meaningless, and flagging it as unpriced buries a real
        gap in permanent noise. A `/` is the discriminator and a safe one: every
        cloud model id is a bare slug (`claude-opus-5`, optionally with a bracketed
        context variant) and never contains a path separator.

    Found by the recurrence guard on 2026-09-03, which is exactly its job: a local
    session's model id had started appearing in transcripts and was being reported as
    an unpriced cloud model."""
    if not model:
        return False
    if model in NON_BILLABLE_MODELS:
        return True
    if "/" in model or model.startswith("~"):
        return True
    # A free-lane model served under a bare slug (no vendor prefix, no path), e.g.
    # `gemini-3.8-flash`. Added 2026-09-18: a free-API session put exactly that id into a
    # transcript and the recurrence guard reported it as an unpriced CLOUD model, which is
    # the same "buries a real gap in noise" failure the path rule above exists to prevent.
    return model.lower().startswith(NON_BILLABLE_PREFIXES)


def _canonical_model(model):
    """Strip a trailing bracketed variant suffix, e.g. 'claude-opus-5[1m]' -> 'claude-opus-5'.

    Claude Code identifies a long-context variant that way (this machine's own model reports as
    `claude-opus-5[1m]`), and such an id is a DIFFERENT dict key — so an unstripped suffix
    silently prices the session at $0 while looking like an unknown model. Rates are per-token
    and identical across the context variants, so the base id is the correct lookup."""
    if not model:
        return model
    base, sep, _ = model.partition("[")
    base = base if sep else model
    # A dated snapshot id (`claude-haiku-4-5-20251001`) is the same rates as its alias; a
    # subagent put exactly that id into a transcript on 2026-09-24 and it read as unpriced.
    m = re.match(r"^(claude-.+?)-\d{8}$", base)
    return m.group(1) if m else base


# --- prices for models the table above does not know (0.10.1) ------------------------------
# A NEW Claude model used to price at $0 until someone edited PRICING by hand: claude-sonnet-5-5
# did exactly that on 2026-10-03. Two layers now close the gap, both deterministic and free:
#   1. prices.json in the config dir — rates pulled from LiteLLM's public price table (the same
#      table the gateway itself runs on) by `--sync-prices`. Pulled ONLY for a claude-* id that
#      is neither in PRICING nor already saved there, so a normal session never touches the net.
#   2. failing that, an ASSUMPTION: the newest known version of the same family (opus, sonnet,
#      haiku, fable). Past successors kept or lowered their family's price (Sonnet 5 -> 5.5 and
#      Fable 5 -> 5.1 the same, Opus 5 -> 5.5 cheaper), so this is the likeliest figure and errs
#      high rather than at $0. Assumed entries are saved with source "assumed" and re-checked
#      upstream at most once per PRICE_RECHECK_S.
CONFIG_DIR = os.environ.get("COST_TRACKER_CONFIG_DIR", os.path.expanduser("~/.claude/cost-tracker"))
PRICES_PATH = os.path.join(CONFIG_DIR, "prices.json")
PRICES_URL = os.environ.get(
    "COST_TRACKER_PRICES_URL",
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json")
PRICE_RECHECK_S = 24 * 3600
_FAMILY_RE = re.compile(r"^claude-(opus|sonnet|haiku|fable)(?:-(\d+)(?:-(\d{1,2}))?)?$")
# claude-* ids priced by ASSUMPTION during this run, and every model id tally() met. The
# SessionStart path hands the latter to the background sync, which itself filters down to ids
# that are not already known — so a day with only known models spawns nothing.
ASSUMED_SEEN = set()
SEEN_MODELS = set()


def _load_saved_prices():
    try:
        with open(PRICES_PATH) as f:
            d = json.load(f)
        return d.get("models", {}) if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


_SAVED_PRICES = None


def _saved_prices():
    global _SAVED_PRICES
    if _SAVED_PRICES is None:
        _SAVED_PRICES = _load_saved_prices()
    return _SAVED_PRICES


def _family_version(model):
    m = _FAMILY_RE.match(model or "")
    if not m:
        return None
    # a bare alias (claude-sonnet, Cowork's id) is version (0, 0): it never outranks a real one
    return m.group(1), (int(m.group(2) or 0), int(m.group(3) or 0))


def assumed_pricing(model):
    """The likeliest rates for an unknown claude-* id: the newest KNOWN version of its family.
    None for anything that is not a recognisable Claude family id."""
    fv = _family_version(model)
    if not fv:
        return None
    family, _ver = fv
    known = [(v, k) for k in list(PRICING) + list(_saved_prices())
             for f, v in [_family_version(k) or (None, None)]
             if f == family and (k in PRICING or _saved_prices()[k].get("source") != "assumed")]
    if not known:
        return None
    _v, best = max(known)
    return PRICING.get(best) or _saved_prices()[best]


def _pricing_entry(model):
    """(entry, source) where source is "builtin", "litellm", "assumed" or None."""
    canon = _canonical_model(model)
    p = PRICING.get(canon)
    if p is not None:
        return p, "builtin"
    saved = _saved_prices().get(canon)
    if saved is not None:
        return saved, saved.get("source", "litellm")
    p = assumed_pricing(canon)
    if p is not None:
        return p, "assumed"
    return None, None


def is_priced(model):
    return _pricing_entry(model)[0] is not None or _proxy_rate(model) is not None


def _entry_from_litellm(row):
    """LiteLLM's per-token row -> this table's shape (input/output + cache multipliers)."""
    inp = float(row["input_cost_per_token"])
    out = float(row["output_cost_per_token"])
    if inp <= 0 or out <= 0:
        raise ValueError("non-positive rate")
    def mult(key, default):
        v = row.get(key)
        return float(v) / inp if v else default
    return {"input": inp, "output": out,
            "cache_write_5m_mult": mult("cache_creation_input_token_cost", 1.25),
            "cache_write_1h_mult": mult("cache_creation_input_token_cost_above_1hr", 2.0),
            "cache_read_mult": mult("cache_read_input_token_cost", 0.1)}


def _fetch_price_table():
    """LiteLLM's price JSON, or None. curl first: it uses the macOS keychain, so it survives a
    TLS-intercepting corporate proxy that Python's bundled CA store rejects."""
    import subprocess
    try:
        r = subprocess.run(["curl", "-fsSL", "--max-time", "15", PRICES_URL],
                           capture_output=True, timeout=20)
        if r.returncode == 0:
            return json.loads(r.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    try:
        import urllib.request
        with urllib.request.urlopen(PRICES_URL, timeout=15) as resp:
            return json.loads(resp.read())
    except (OSError, ValueError):
        return None


def models_needing_prices(models):
    """The claude-* ids worth a lookup: not in PRICING, and either never saved or saved as an
    assumption that has not been re-checked within PRICE_RECHECK_S."""
    now = datetime.now(timezone.utc).timestamp()
    saved = _saved_prices()
    out = set()
    for m in models:
        canon = _canonical_model(m)
        if not canon or not canon.startswith("claude-") or canon in PRICING:
            continue
        s = saved.get(canon)
        if s is None or (s.get("source") == "assumed"
                         and now - float(s.get("checked_at", 0)) >= PRICE_RECHECK_S):
            out.add(canon)
    return sorted(out)


def sync_prices(models):
    """Look up `models` (only those models_needing_prices() lets through) and save them to
    prices.json. Fetches NOTHING when every id is already known. Returns {model: source}."""
    global _SAVED_PRICES
    todo = models_needing_prices(models)
    if not todo:
        return {}
    table = _fetch_price_table() or {}
    saved = dict(_saved_prices())
    now = datetime.now(timezone.utc).timestamp()
    result = {}
    for m in todo:
        row = table.get(m)
        entry = None
        if isinstance(row, dict) and row.get("litellm_provider") == "anthropic":
            try:
                entry = dict(_entry_from_litellm(row), source="litellm")
            except (KeyError, ValueError, TypeError):
                entry = None
        if entry is None:
            guess = assumed_pricing(m)
            if guess is None:
                continue
            entry = {k: guess[k] for k in ("input", "output", "cache_write_5m_mult",
                                           "cache_write_1h_mult", "cache_read_mult")}
            entry["source"] = "assumed"
        entry["checked_at"] = now
        saved[m] = entry
        result[m] = entry["source"]
    if result:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = PRICES_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"contract": 1, "source_url": PRICES_URL, "models": saved}, f,
                      indent=2, sort_keys=True)
        os.replace(tmp, PRICES_PATH)
        _SAVED_PRICES = saved
    return result


def spawn_price_sync(models):
    """Run --sync-prices detached so SessionStart never waits on the network. No-op unless a
    model actually needs a lookup; COST_TRACKER_NO_PRICE_SYNC=1 disables it."""
    if os.environ.get("COST_TRACKER_NO_PRICE_SYNC") == "1":
        return
    todo = models_needing_prices(models)
    if not todo:
        return
    import subprocess
    try:
        subprocess.Popen([sys.executable, os.path.realpath(__file__), "--sync-prices", *todo],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def _proxy_rate(model):
    """A gateway's OWN row for `model`, expressed on the LIST axis (divided by the connection
    fee), or None. Everything this script reconstructs is multiplied by the fee afterwards, so
    returning row / fee makes that product the gateway's exact row — a model the gateway
    prices off its usual markup (a CUSTOM row) is then priced as billed, not as list x markup."""
    pt = CONNECTION.get("price_table")
    if not pt or not MARKUP:
        return None
    try:
        mod = sys.modules.get("proxy_prices")
        if mod is None:
            return None
        row, basis = mod.price_for(model, mod.cached(os.environ))
    except Exception:
        return None
    if basis != "proxy table" or not row or "input" not in row or "output" not in row:
        return None
    k = 1e-6 / MARKUP
    inp = row["input"] * k
    return {"input": inp, "output": row["output"] * k,
            "cache_write_5m": row.get("cache_write_5m", row["input"] * 1.25) * k,
            "cache_write_1h": row.get("cache_write_1h", row["input"] * 2.0) * k,
            "cache_read": row.get("cache_read", row["input"] * 0.1) * k}


def rate_for(model):
    proxy = _proxy_rate(model)
    if proxy is not None:
        return proxy
    p, source = _pricing_entry(model)
    if p is None:
        return None
    if source == "assumed":
        ASSUMED_SEEN.add(_canonical_model(model))
    intro_until = p.get("intro_until")
    if intro_until and TODAY <= intro_until:
        in_rate = p.get("intro_input", p["input"])
        out_rate = p.get("intro_output", p["output"])
    else:
        in_rate, out_rate = p["input"], p["output"]
    return {
        "input": in_rate,
        "output": out_rate,
        "cache_write_5m": in_rate * p["cache_write_5m_mult"],
        "cache_write_1h": in_rate * p["cache_write_1h_mult"],
        "cache_read": in_rate * p["cache_read_mult"],
    }


def _session_id_of(path):
    """The session a transcript's spend belongs to.

    A subagent transcript (`<parent-sid>/subagents/agent-*.jsonl`) belongs to its PARENT: its
    cost is inside the parent's total_cost_usd (5e0d99c5 on 2026-09-26: the $10.40 ledger
    figure includes its $0.24 subagent). Keyed by its own filename it looked uncovered and was
    reconstructed on top of the parent's ledger entry — a double count. Keyed by the parent it
    is skipped whenever the parent is covered, and still counted when the parent is not (an SDK
    session with no statusline), which dropping subagents outright would lose."""
    parts = os.path.normpath(path).split(os.sep)
    if len(parts) >= 3 and parts[-2] == "subagents":
        return parts[-3]
    base = os.path.basename(path)
    return base[:-6] if base.endswith(".jsonl") else base


_CT_CACHE = {}
_LEDGER_TODAY_SOURCE = "ledger-file"


def _ledger_source_note():
    """Warning-text suffix naming the figure's source when it is a fallback floor."""
    return " (ledger-file floor)" if _LEDGER_TODAY_SOURCE == "ledger-file" else ""


def _load_cost_tracker():
    """Load the sibling cost-tracker CLI (bin/cost-tracker.py), walking __file__ THROUGH
    symlinks exactly like _load_connection does for cost_connection.py — a plain
    dirname(__file__) would resolve to ~/.claude/scripts when this file runs as the
    wired symlink and the sibling would silently vanish. Returns None on any failure
    (fail-open: the caller falls back to the ledger-file read). exec_module, not
    load_module — the latter is removed in Python 3.15."""
    # Derive the history path from THIS reader's ledger dir — never from an ambient
    # COST_TRACKER_HISTORY: conftest leaves that var pointing at another test's tmp
    # file, and inheriting it would read a foreign history log into today's figure.
    hist = os.path.join(os.path.dirname(LEDGER_DIR), "cost-ledger-history.log")
    key = (LEDGER_DIR, hist, TODAY)
    if key in _CT_CACHE:
        return _CT_CACHE[key]
    env_keys = ("COST_TRACKER_LEDGER_DIR", "COST_TRACKER_HISTORY",
                "COST_TRACKER_TODAY", "COST_TRACKER_NO_SPAWN")
    saved = {k: os.environ.get(k) for k in env_keys}
    try:
        here = os.path.dirname(os.path.realpath(__file__))
        path = os.path.join(here, "cost-tracker.py")
        if not os.path.isfile(path):
            return None
        # Point the sibling at THIS reader's ledger/history/today so both read the
        # same files (and a BUDGET_TALLY_LEDGER_DIR redirect applies to both). The
        # sibling binds them at import, so the env is restored right after exec —
        # a permanent set would leak this caller's tmp paths into later imports.
        os.environ["COST_TRACKER_LEDGER_DIR"] = LEDGER_DIR
        os.environ["COST_TRACKER_HISTORY"] = hist
        os.environ["COST_TRACKER_TODAY"] = TODAY
        os.environ.setdefault("COST_TRACKER_NO_SPAWN", "1")
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("cost_tracker_sibling", path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        _CT_CACHE[key] = mod
        return mod
    except Exception:
        return None
    finally:
        for k in env_keys:
            if saved[k] is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = saved[k]


def read_ledger_today():
    """Read the authoritative per-session cost ledger written by the statusLine
    wrapper ~/.claude/scripts/cost-ledger-capture.sh (see memory: cost-ledger-capture).

    Each file is named by session UUID and holds '<utc_date> <cum_cost_usd> <baseline>'
    (3-field, current), '<utc_date> <cum_cost_usd>' (legacy 2-field), or — on local
    records since 0.14.0 — up to two further fields (phantom, phantom baseline) that
    this reader ignores. cum_cost_usd
    is the session's latest cumulative .cost.total_cost_usd — Claude Code's own
    ground-truth number (same as the built-in cost tracker / gateway statusline). baseline
    is the cumulative CARRIED INTO <utc_date> (the cumulative at the last render on the
    prior UTC day). A session's spend attributable to <utc_date> is therefore
    (cum - baseline). budget-tally only READS this; capture is done entirely by the
    statusLine wrapper (one-way: statusline info -> ledger -> here). Returns
    {session_id: today_spend} for entries dated TODAY.

    Authoritative — replaces token reconstruction for any session it covers, because
    reconstruction over-counts (cache-token rates ~4x too high). Sessions with no ledger
    entry (ran before the wrapper existed, or before their first statusLine render) fall
    back to reconstruction so they're never dropped.

    Multi-day sessions (FIXED 2026-07-29): the 3-field baseline is what makes a session
    spanning several UTC days count only THAT day's delta instead of dumping its whole
    lifetime cumulative onto the day it last rendered. This bug is what once showed a
    4-day session's $75 lifetime cost as "today" (189% of the $40 cap). Legacy 2-field
    entries have no baseline -> baseline 0 -> today_spend = full cumulative (the old
    behaviour); such an entry self-heals the first time the capture wrapper re-renders it
    across a UTC midnight. An already-EXITED legacy multi-day entry can only be corrected
    by hand (we did this once for session 1b225c8c).

    0.23.0: when the sibling cost-tracker CLI loads, per-session values come from its
    merged history+ledger records instead — a counter reset that the history log
    recovered is then reported in full, not as a floor. On any load failure the
    ledger-file read below is the fallback and _LEDGER_TODAY_SOURCE says so."""
    global _LEDGER_TODAY_SOURCE, LAST_BY_KEY, LAST_INFERRED_BY_KEY, LAST_UNATTRIBUTED
    LAST_BY_KEY, LAST_INFERRED_BY_KEY, LAST_UNATTRIBUTED = {}, {}, 0.0
    ct = _load_cost_tracker()
    if ct is not None:
        try:
            # 0.39.4: fast=True — this caller consumes only TODAY, and the fast path
            # vouches for exactly that (0.39.1's guard). fast=False re-opened every
            # ledger file ever written on every session start (1524 on the real
            # machine, 3-10 s of compute(); the identical statusline bug measured
            # 110.9 s of 121.9 s on 2026-12-16).
            merged, _quarantined, _deltas = ct._merged_records(fast=True)
            out = {}
            for (sid, day), rec in merged.items():
                if day == TODAY and rec.valid:
                    out[sid] = rec.day_usd
                    # 0.25.2: keep the paying key's attribution (k= token -> key_split)
                    # so the per-key cap can be measured against this session's key.
                    split = getattr(rec, "key_split", None) or {}
                    for h, amt in split.items():
                        LAST_BY_KEY[h] = LAST_BY_KEY.get(h, 0.0) + float(amt)
                    for h, amt in (getattr(rec, "key_split_inferred", None) or {}).items():
                        LAST_INFERRED_BY_KEY[h] = LAST_INFERRED_BY_KEY.get(h, 0.0) + float(amt)
                    LAST_UNATTRIBUTED += max(0.0, float(rec.day_usd)
                                             - sum(float(v) for v in split.values()))
            _dedupe_rewind_pairs(out)
            _LEDGER_TODAY_SOURCE = "history+ledger"
            return out
        except Exception:
            pass
    _LEDGER_TODAY_SOURCE = "ledger-file"
    out = {}
    try:
        entries = os.listdir(LEDGER_DIR)
    except OSError:
        return out
    for name in entries:
        if name.endswith(".tmp"):
            continue
        path = os.path.join(LEDGER_DIR, name)
        try:
            if not os.path.isfile(path):
                continue
            # 0.39.4: same floor as _merged_records(fast=True) — a file last written
            # before UTC midnight cannot hold a today row, so it is never read.
            if os.path.getmtime(path) < datetime.fromisoformat(
                    TODAY + "T00:00:00+00:00").timestamp():
                continue
            with open(path, "r", errors="ignore") as f:
                parts = f.read().split()
        except OSError:
            continue
        # Accept 2-field (legacy) or 3-field (current, with baseline).
        if len(parts) < 2 or parts[0] != TODAY:
            continue
        try:
            cum = float(parts[1])
            baseline = float(parts[2]) if len(parts) >= 3 else 0.0
        except ValueError:
            continue
        # today's attributable spend = cumulative minus what was carried into today.
        out[name] = max(0.0, cum - baseline)
    # REWIND DEDUPE (added 2026-09-25). When Claude Code rewinds a session, it creates a
    # new session_id but carries the parent's total_cost_usd forward as the child's starting
    # point. Both sessions then render in the ledger with the same date, and budget-tally
    # sums both in full — double-counting the parent's spend. The gateway bills per-request,
    # not per-session, so the true cost is just the child's cumulative (which includes the
    # inherited parent portion as its baseline).
    #
    # Detection: scan transcripts for 'continued-in' records where the child's first ledger
    # cum exactly matches the parent's final ledger cum. This exact-match signature
    # distinguishes a true rewind from overlapping sessions (which have a continued-in
    # record but non-matching cums, e.g. 1a41aae4->06885ad1 where child started at 17.09
    # while parent ended at 16.95).
    #
    # Action: zero out the parent's today_spend so only the child's delta counts.
    if out:
        _dedupe_rewind_pairs(out)
    return out


def _dedupe_rewind_pairs(out):
    """Find and neutralise same-day rewind pairs in the ledger-today dict.

    A rewind is identified when a transcript contains a `continued-in` record whose
    `continuedInSessionId` points at another session that is also present in `out`, AND
    the child's first ledger cumulative exactly equals the parent's final ledger
    cumulative (measured against the on-disk ledger files, not the already-computed
    today_spend values). When both hold, the parent's entry is set to 0.0 — its spend
    is subsumed by the child.

    Guarded: best-effort only. If transcript scanning fails we leave `out` untouched;
    the worst case is a slight over-count, not a crash or missing session.
    """
    try:
        pairs = _find_continued_in_pairs(set(out))
    except OSError:
        return
    for parent, child in pairs:
        if parent not in out or child not in out:
            continue
        # Exact-cum match is the rewind signature. Use the on-disk ledger files (not the
        # already-computed today_spend) so we compare raw cumulatives, not deltas.
        parent_cum = _ledger_cum(parent)
        child_first_cum = _ledger_first_cum(child)
        if parent_cum is not None and child_first_cum is not None:
            if abs(parent_cum - child_first_cum) < 1e-9:
                out[parent] = 0.0


def read_reconstructed_today():
    """Permanent reconstructed lines: {session_id: usd} dated TODAY.

    Written by hooks/session-end-reconcile.py for sessions whose statusLine never rendered, so the
    authoritative ledger has no line for them. They live in their OWN directory precisely so no
    reader of ~/.claude/cost-ledger can mistake them for a .cost.total_cost_usd.

    They are preferred over re-deriving from the transcript for the same reason the ledger is:
    a permanent record survives the transcript's deletion or rotation, and a derived figure does
    not. They are NOT authoritative — the label in the reported wording is the whole point of
    keeping them separate."""
    out = {}
    try:
        names = os.listdir(RECON_DIR)
    except OSError:
        return out
    floor = datetime.fromisoformat(TODAY + "T00:00:00+00:00").timestamp()
    for name in names:
        if name.endswith(".tmp"):
            continue
        try:
            # 0.40.0: the ledger reader's floor — a file last written before UTC midnight cannot
            # hold a today line, and each open costs ~10 ms under the endpoint scanner (116 files).
            if os.path.getmtime(os.path.join(RECON_DIR, name)) < floor:
                continue
            with open(os.path.join(RECON_DIR, name), errors="ignore") as fh:
                parts = fh.read().split()
        except OSError:
            continue
        # Two fields, deliberately not the ledger's 3/5: "<utc-date> <reconstructed-cost>". A line
        # that does not parse is ignored rather than guessed at.
        if len(parts) != 2 or parts[0] != TODAY:
            continue
        try:
            out[name] = float(parts[1])
        except ValueError:
            continue
    return out


def _ledger_cum(sid):
    """Return the latest cumulative cost for `sid` from its ledger file, or None."""
    path = os.path.join(LEDGER_DIR, sid)
    try:
        if not os.path.isfile(path):
            return None
        parts = open(path, "r", errors="ignore").read().split()
        if len(parts) < 2:
            return None
        return float(parts[1])
    except (OSError, ValueError):
        return None


def _ledger_first_cum(sid):
    """Return the FIRST cumulative cost ever recorded for `sid` in the history log, or None."""
    # The history log sits beside the ledger dir: ~/.claude/cost-ledger-history.log.
    hist_path = os.path.join(os.path.dirname(LEDGER_DIR), "cost-ledger-history.log")
    try:
        with open(hist_path, "r", errors="ignore") as f:
            for line in f:
                parts = line.strip().split()
                if len(parts) >= 4 and parts[1] == sid:
                    return float(parts[3])
    except OSError:
        pass
    return None


def _pairs_from_marker_files(paths):
    """[(parent, child), ...] from the FIRST continued-in record of each file."""
    pairs = []
    for fpath in paths:
        try:
            with open(fpath, "r", errors="ignore") as f:
                for line in f:
                    if "continuedInSessionId" in line:
                        d = json.loads(line)
                        parent = d.get("sessionId")
                        child = d.get("continuedInSessionId")
                        if parent and child:
                            pairs.append((parent, child))
                        break
        except (OSError, json.JSONDecodeError):
            continue
    return pairs


def _find_continued_in_pairs(candidate_sids=None):
    """Scan transcript files for `continued-in` records, returning [(parent, child), ...].

    With `candidate_sids`, only transcripts of those sessions are probed. The sole caller
    (_dedupe_rewind_pairs) keeps a pair only when BOTH ends are in its ledger-today set, and
    the file holding a continued-in record always belongs to one end of the pair — so the
    restriction loses nothing. 2026-12-13: the unrestricted walk read every transcript under
    PROJECTS_DIR (~3 GB / 3,150 files) and cost ~22 s of the SessionStart hook's 25 s.
    0.39.4: the candidate-restricted walk still read every candidate transcript to EOF in
    python (5.7 s cold / 3.4 s warm of compute() at load ~12 — today's transcripts are the
    big ones). The probe is now ONE `grep -l` at C speed; only matching files are parsed.
    grep rc 1 means no marker anywhere; rc 2 (a real error) or an unspawnable grep falls
    back to the original python walk.
    shortcut: grep matches BYTES, so a UTF-16 transcript (NULs between the letters) is missed
    where the old errors="ignore" text read would match; Claude Code transcripts are UTF-8 JSONL,
    so upgrade only if a real UTF-16 transcript ever shows up."""
    wanted = set(candidate_sids) if candidate_sids is not None else None
    if _SCAN_CACHE is not None:
        # Hook run: the shared (cached) listing, and each file's marker from its incremental scan.
        pairs = []
        for fpath in transcript_paths():
            if wanted is not None and _session_id_of(fpath) not in wanted:
                continue
            try:
                st = os.stat(fpath)
            except OSError:
                continue
            m = _scan(fpath, st)["marker"]
            if m:
                pairs.append((m[0], m[1]))
        return pairs
    paths = []
    for root, _dirs, files in os.walk(PROJECTS_DIR):
        for fname in files:
            if not fname.endswith(".jsonl"):
                continue
            fpath = os.path.join(root, fname)
            if wanted is not None and _session_id_of(fpath) not in wanted:
                continue
            paths.append(fpath)
    if paths:
        import subprocess
        matches = None
        try:
            found = []
            failed = False
            # chunked: the unrestricted mode can hand grep thousands of paths
            for i in range(0, len(paths), 400):
                r = subprocess.run(["grep", "-l", "--", "continuedInSessionId",
                                    *paths[i:i + 400]],
                                   capture_output=True, timeout=60)
                if r.returncode == 0:
                    # NOT str.splitlines(): it also splits on U+2028/2029/0085 and VT/FF/RS, which grep
                    # prints raw inside a path; fsdecode keeps non-UTF-8 name bytes openable.
                    # shortcut: a path holding a literal "\n" still splits (inherent to `grep -l`
                    # line output; `-Z` would fix it) - upgrade only if a real transcript path has one.
                    found.extend(os.fsdecode(p) for p in r.stdout.split(b"\n") if p)
                elif r.returncode != 1:
                    failed = True
                    break
            if not failed:
                matches = found
        except (OSError, subprocess.SubprocessError):
            matches = None
        if matches is not None:
            return _pairs_from_marker_files(matches)
    return _pairs_from_marker_files(paths)


def current_session_path():
    """Deterministically locate the running session's own transcript file,
    the same way ~/.claude/scripts/compact_session.py's is_likely_current_session()
    does: CLAUDE_CODE_SESSION_ID (or legacy CLAUDE_SESSION_ID) is the session's
    UUID, and its transcript is named exactly that under the cwd-slug project
    dir. Returns None if the env var isn't set or the file doesn't exist yet
    (e.g. at SessionStart, before the current session has written anything)."""
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID")
    if not session_id:
        return None
    cwd_slug = os.getcwd().replace("/", "-")
    candidate = os.path.join(PROJECTS_DIR, cwd_slug, f"{session_id}.jsonl")
    return candidate if os.path.isfile(candidate) else None


TRANSCRIPT_WALK_MODES = ("walk", "glob")
_GLOB_PATHS_FLAG = False   # set by the --glob-paths CLI flag


def _transcript_mode(mode):
    """The listing strategy: an explicit `mode` argument, else --glob-paths, else the
    BUDGET_TALLY_TRANSCRIPT_WALK env var, else "walk". A value that is SET but invalid raises, naming it:
    an explicit override never silently falls through to the default."""
    if mode is not None:
        if mode not in TRANSCRIPT_WALK_MODES:
            raise ValueError("transcript_paths mode must be one of %s, got %r" % (TRANSCRIPT_WALK_MODES, mode))
        return mode
    if _GLOB_PATHS_FLAG:
        return "glob"
    env = os.environ.get("BUDGET_TALLY_TRANSCRIPT_WALK")
    if env is None or env == "":
        return "walk"
    if env not in TRANSCRIPT_WALK_MODES:
        raise ValueError("BUDGET_TALLY_TRANSCRIPT_WALK must be one of %s, got %r" % (TRANSCRIPT_WALK_MODES, env))
    return env


_COWORK_RE = re.compile(r"^(?:[^./][^/]*/)*\.claude/projects/(?:[^./][^/]*/)*[^./][^/]*\.jsonl$")


def _walk_jsonl(root, cowork=False):
    """Every *.jsonl under `root` in ONE os.scandir pass per directory, with glob's `**/*.jsonl`
    semantics (the test oracle is glob.glob itself): dot-directories and dot-files are skipped and a
    symlinked directory is followed. The glob scans each directory about three times, which on a machine
    whose directory metadata is cold cost 10.5 s of a 19.3 s SessionStart run (2026-12-22 profile).
    A symlink that points at an ancestor or at itself would loop forever, so it is skipped.
    shortcut: a DIRECTORY named like x.jsonl is descended, not listed (glob would list it); none exists."""
    out = []
    followed = set()
    stack = [root]
    while stack:
        d = stack.pop()
        entries = _listing(d)
        if entries is None:
            continue
        in_dot_claude = os.path.basename(d) == ".claude"
        for name, is_dir, is_link in entries:
            # cowork: glob's `**/.claude/projects/**` descends the literal `.claude`, and inside it
            # only `projects` (the result is filtered by _COWORK_RE); otherwise dot-names are skipped.
            if cowork and in_dot_claude and name != "projects":
                continue
            if name.startswith(".") and not (cowork and is_dir and name == ".claude"):
                continue
            path = os.path.join(d, name)
            if is_dir:
                if is_link:
                    real = os.path.realpath(path)
                    here = os.path.realpath(d)
                    if real in followed or here == real or here.startswith(real + os.sep):
                        continue
                    followed.add(real)
                stack.append(path)
            else:
                out.append(path)
    return out


def transcript_paths(mode=None):
    """Every transcript this machine holds: ~/.claude/projects (terminal + desktop Code tab)
    plus the Cowork host trees. A missing Cowork root adds nothing; COST_TRACKER_COWORK_DIR set
    to something that is not a directory raises, naming it (an explicit override never falls
    through to the default).

    `mode` picks how ~/.claude/projects is listed: "walk" (default: one scandir pass) or "glob" (the
    original recursive glob, kept as an opt-in alternative: `--glob-paths`, or BUDGET_TALLY_TRANSCRIPT_WALK=glob).
    shortcut: the Cowork trees are always listed with glob (their two-`**` pattern is not worth
    re-implementing, and that root is absent on most machines)."""
    mode = _transcript_mode(mode)
    override = os.environ.get("COST_TRACKER_COWORK_DIR")
    if override and not os.path.isdir(override):
        raise ValueError("COST_TRACKER_COWORK_DIR is not a directory: " + override)
    cowork = override or COWORK_DIR
    # One walk per process: paths_for_day() asks once per DAY, and the walk was 35 of 64 s of a
    # 7-day report (2026-12-15). Keyed on the roots, which cost-tracker and tests rebind.
    key = (PROJECTS_DIR, cowork, mode)
    hit = _PATHS_MEMO.get(key)
    if hit is not None:
        return list(hit)
    if mode == "walk":
        out = _walk_jsonl(PROJECTS_DIR)
    else:
        out = glob.glob(os.path.join(PROJECTS_DIR, "**", "*.jsonl"), recursive=True)
    if os.path.isdir(cowork):
        if _SCAN_CACHE is not None:
            # hook run: the cached walk (the glob cost 10.4 s of a 26 s warm run, 2026-12-22)
            found = [p for p in _walk_jsonl(cowork, cowork=True)
                     if _COWORK_RE.match(os.path.relpath(p, cowork))]
        else:
            found = glob.glob(os.path.join(cowork, "**", ".claude", "projects", "**",
                                           "*.jsonl"), recursive=True)
        out += [p for p in found if os.path.basename(p) != "audit.jsonl"]
    _PATHS_MEMO[key] = tuple(out)
    return out


_PATHS_MEMO = {}
_CLASSIFIER_MEMO = {}


def _clear_scan_memos():
    """Forget the per-process walk and classifier events (tests; a long-lived caller)."""
    _PATHS_MEMO.clear()
    _CLASSIFIER_MEMO.clear()


def files_modified_today():
    """Pre-filter by mtime (UTC date) to bound how many files tally() has to open.
    Widened to include yesterday's mtime too — a file can still be mid-write (mtime
    lagging) or hold a mix of yesterday's and today's records across a midnight-crossing
    session; tally() re-filters by each record's own timestamp, so this is just an
    inclusive candidate set, not the actual cutoff."""
    out = []
    for path in transcript_paths():
        try:
            mtime = datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc).date().isoformat()
        except OSError:
            continue
        if mtime in (TODAY, YESTERDAY):
            out.append(path)
    # Belt-and-suspenders: the running session's own transcript should already
    # be caught by the mtime scan above (it's actively being written to), but
    # explicitly folding it in via CLAUDE_CODE_SESSION_ID removes any reliance
    # on mtime timing/clock-skew for the one file we can name with certainty.
    cur = current_session_path()
    if cur and cur not in out:
        out.append(cur)
    return out


def _record_is_today(d, day=None):
    day_of = _record_day(d)
    return day_of is not None and day_of == (day or TODAY)


# A response served by LOCAL/free inference carries the id its server minted, not an Anthropic
# one: `chatcmpl-…` (LiteLLM / OpenAI-compatible), a bare 24-hex `msg_<hex>` (Rapid-MLX), or a
# UUID-shaped `msg_<8>-<4>-…`. Real gateway responses are `msg_bdrk_…` (this gateway fronts
# Bedrock) or Anthropic's own `msg_01…`. The model id cannot tell them apart — local sessions
# spoof `claude-opus-5` — so this is the per-MESSAGE lane test. It is needed because a local
# session that never rendered its statusline while local has no history line to mark it:
# 2026-09-23 had four such sessions reconstructing to $3.80 of invented spend.
_LOCAL_ID_RE = re.compile(r"^(chatcmpl-|msg_[0-9a-f]{24}$|msg_[0-9a-f]{8}-[0-9a-f]{4}-)")


def is_local_message_id(mid):
    return bool(mid) and bool(_LOCAL_ID_RE.match(mid))


def _record_in_window(d, window):
    try:
        t = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, AttributeError, ValueError):
        return False
    return window[0] <= t < window[1]


def tally(paths, day=None, skip_sids=None, window=None):
    """Token usage per model for `day`'s records in `paths`.

    `skip_sids` are sessions to leave out entirely — the LOCAL lane, whose transcripts carry
    spoofed cloud model ids (`claude-opus-5`) for free compute. Priced, they invent spend: the
    same session is $0 in the ledger and would be $14 here. `window` = (a, b) epoch seconds keeps
    only records with a <= timestamp < b (one key's period on a switching desktop)."""
    usage = defaultdict(lambda: defaultdict(int))
    unknown_models = set()
    # ONE API RESPONSE, MANY RECORDS. Claude Code writes an assistant record per content
    # block (thinking, text, each tool_use) and every one repeats the response's full
    # `usage`. Summing records therefore multiplies spend by the block count: 865ca06a on
    # 2026-09-26 reconstructed to $22.09 against its authoritative $9.96. Price each
    # message.id once — across ALL files of this call, because Cowork re-adopts a VM session
    # by copying its transcript into a second tree (same ids, two files). Sorted, so when two
    # copies disagree the same one wins on every run.
    seen_ids = set()
    for path in sorted(set(paths)):
        if skip_sids and _session_id_of(path) in skip_sids:
            continue
        for d, model, mid, inp, out, w5, w1, cr in _assistant_rows(path):
            if not _record_is_today(d, day):
                continue
            if is_local_message_id(mid):
                continue
            if mid:
                if mid in seen_ids:
                    continue
                seen_ids.add(mid)
            # After the id is claimed: a response split by a switch is the FIRST record's, once.
            if window and not _record_in_window(d, window):
                continue
            usage[model]["input"] += inp
            usage[model]["output"] += out
            usage[model]["cache_write_5m"] += w5
            usage[model]["cache_write_1h"] += w1
            usage[model]["cache_read"] += cr
            if not is_priced(model) and not is_non_billable(model):
                unknown_models.add(model)
            SEEN_MODELS.add(model)
    return usage, unknown_models


def tally_sliced(paths, starts, day=None, skip_sids=None):
    """tally() for every contiguous window at once, in ONE pass over the records.

    `starts` is ascending with starts[0] == -inf; bucket i covers [starts[i], starts[i+1]) and the
    last is open-ended — so result[i] equals tally(paths, day, skip_sids, window=(starts[i],
    starts[i+1])). A zero-width bucket (a repeated start) stays empty: bisect_right sends a record
    to the LAST start <= its time, so one on a boundary belongs to the later window, as in tally().
    Same order and filters as tally(): the message id is claimed once, globally, BEFORE bucketing.
    _estimate_split used to call tally() once per slice (230 times for one desktop day)."""
    buckets = [(defaultdict(lambda: defaultdict(int)), set()) for _ in starts]
    seen_ids = set()
    for path in sorted(set(paths)):
        if skip_sids and _session_id_of(path) in skip_sids:
            continue
        for d, model, mid, inp, out, w5, w1, cr in _assistant_rows(path):
            if not _record_is_today(d, day):
                continue
            if is_local_message_id(mid):
                continue
            if mid:
                if mid in seen_ids:
                    continue
                seen_ids.add(mid)
            try:
                t = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
            except (KeyError, AttributeError, ValueError):
                continue
            i = bisect.bisect_right(starts, t) - 1
            if i < 0:
                continue
            usage, unknown_models = buckets[i]
            usage[model]["input"] += inp
            usage[model]["output"] += out
            usage[model]["cache_write_5m"] += w5
            usage[model]["cache_write_1h"] += w1
            usage[model]["cache_read"] += cr
            if not is_priced(model) and not is_non_billable(model):
                unknown_models.add(model)
            SEEN_MODELS.add(model)
    return buckets


# ── Persistent scan cache (0.40.0) ─────────────────────────────────────────────────────────
# Under load the SessionStart hook spent its time in SYSCALLS, not parsing: 2026-12-22, load 20+,
# 111 s profile — 3,114 scandir calls 62 s (20 ms each), 1,257 opens 32 s, json 4 s. A directory
# stat cost 0.01 s for all 1,493 directories against 13-26 s to scandir them. So across runs we
# keep (a) each directory's listing keyed by its mtime — an entry added, removed or renamed bumps
# it — and (b) per transcript, what was derived from it up to a byte offset, keyed by
# (inode, size, mtime). An unchanged file is never opened; a grown one is read from its offset,
# after checking that the 64 bytes before it are unchanged (else it is re-read whole).
# Only the hook entry points load it (scan_cache_load); every other caller, tests included, takes
# the plain read paths, which stay the oracle the cached figures are tested against.
SCAN_CACHE_SCHEMA = 1
_SCAN_CACHE = None   # {"path", "dirs", "files", "used_dirs", "used_files"} once loaded
_TAIL_BYTES = 64


def _scan_cache_path():
    """The cache file, or None when BUDGET_TALLY_SCAN_CACHE=off. A set path whose directory
    does not exist raises, naming it (an explicit override never falls through)."""
    v = os.environ.get("BUDGET_TALLY_SCAN_CACHE")
    if v in ("off", "0"):
        return None
    if v:
        if not os.path.isdir(os.path.dirname(os.path.abspath(v))):
            raise ValueError("BUDGET_TALLY_SCAN_CACHE: directory does not exist: " + v)
        return v
    return os.path.join(CONFIG_DIR, "budget-tally-scan-cache.json")


def _scan_cache_stamp():
    # Any edit to this script (an upgrade included) changes size/mtime and so drops the cache:
    # a parse rule that changed can never be served from data the old rule derived.
    st = os.stat(os.path.realpath(__file__))
    return [SCAN_CACHE_SCHEMA, st.st_size, st.st_mtime_ns]


def scan_cache_load():
    """Turn the persistent cache on for this process. A missing, unreadable or stale file
    starts an empty cache."""
    global _SCAN_CACHE
    path = _scan_cache_path()
    if path is None:
        return
    dirs, files, registry = {}, {}, {}
    try:
        with open(path) as f:
            data = json.load(f)
        if data.get("stamp") == _scan_cache_stamp():
            dirs, files, registry = data["dirs"], data["files"], data["registry"]
            for e in files.values():
                e["cls"]["seen"] = {k: set(v) for k, v in e["cls"]["seen"].items()}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        dirs, files, registry = {}, {}, {}
    # key_identity's registry memo ({path: [mtime_ns, size, row]}) persists with the rest
    _SCAN_CACHE = {"path": path, "dirs": dirs, "files": files, "registry": registry,
                   "used_dirs": set(), "used_files": set()}
    try:
        setattr(_load_key_identity(), "REGISTRY_MEMO", registry)
    except Exception:
        pass   # fail-open: without the module the desktop key split is unknown anyway


def scan_cache_save():
    """Write what THIS run used (the rest is pruned) atomically; never raises."""
    c = _SCAN_CACHE
    if c is None:
        return
    tmp = "%s.%d.tmp" % (c["path"], os.getpid())   # per-pid: concurrent hooks never share a tmp
    try:
        files = {p: dict(e, cls=dict(e["cls"], seen={k: list(v) for k, v in e["cls"]["seen"].items()}))
                 for p, e in c["files"].items() if p in c["used_files"]}
        dirs = {d: v for d, v in c["dirs"].items() if d in c["used_dirs"]}
        os.makedirs(os.path.dirname(os.path.abspath(c["path"])), exist_ok=True)
        with open(tmp, "w") as f:
            # dumps, not dump: dump streams through the pure-python encoder (1.8 s for 6.8 MB)
            f.write(json.dumps({"stamp": _scan_cache_stamp(), "dirs": dirs, "files": files,
                                "registry": c["registry"]}, separators=(",", ":")))
        os.replace(tmp, c["path"])
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _scandir_entries(d):
    """[[name, is_dir, is_symlink], …] of `d` (dot-names skipped except `.claude`, which the
    Cowork walk descends; only directories and *.jsonl kept), or None when `d` cannot be listed."""
    try:
        it = os.scandir(d)
    except OSError:
        return None
    out = []
    with it:
        for e in it:
            if e.name.startswith(".") and e.name != ".claude":
                continue
            try:
                is_dir = e.is_dir()
            except OSError:
                continue
            if is_dir:
                out.append([e.name, True, e.is_symlink()])
            elif e.name.endswith(".jsonl"):
                out.append([e.name, False, False])
    return out


def _listing(d):
    """_scandir_entries(d), served from the cache while d's mtime is unchanged.
    shortcut: a symlinked dir whose TARGET changes type without the link itself changing keeps its
    cached kind until the parent dir changes; transcript trees hold no such links."""
    c = _SCAN_CACHE
    if c is None:
        return _scandir_entries(d)
    try:
        mt = os.stat(d).st_mtime_ns      # BEFORE the scandir: a change in between re-lists next run
    except OSError:
        return None
    c["used_dirs"].add(d)
    hit = c["dirs"].get(d)
    if hit is not None and hit[0] == mt:
        return hit[1]
    ent = _scandir_entries(d)
    if ent is not None:
        c["dirs"][d] = [mt, ent]
    return ent


def _prompt_of(d):
    """(entrypoint, text) of a user record, or None for any other record."""
    if d.get("type") != "user":
        return None
    c = (d.get("message") or {}).get("content")
    if isinstance(c, list):
        c = " ".join(b.get("text", "") for b in c if isinstance(b, dict))
    return d.get("entrypoint"), c if isinstance(c, str) else ""


def _new_entry(sig):
    return {"st": sig, "off": 0, "tail": "", "n": 0, "rows": [], "cls": _cls_state(),
            "surface": None, "prompt": None, "marker": None}


def _scan(path, st):
    """Everything the tally derives from one transcript, brought up to date with only the bytes
    appended since the last run. `marker` is None (no continued-in record yet), [] (first one had
    no pair / did not parse) or [parent, child]; `surface` and `prompt` stay None until found."""
    c = _SCAN_CACHE
    assert c is not None
    c["used_files"].add(path)
    sig = [st.st_ino, st.st_size, st.st_mtime_ns]
    e = c["files"].get(path)
    if e is not None and e["st"] == sig:
        return e
    if e is not None and (e["st"][0] != st.st_ino or st.st_size < e["off"]):
        e = None                         # replaced or truncated: start over
    try:
        f = open(path, "rb")
    except OSError:
        return _new_entry(sig)
    with f:
        tail = b""
        if e is not None:
            tail = bytes.fromhex(e["tail"])
            f.seek(e["off"] - len(tail))
            if f.read(len(tail)) != tail:
                e, tail = None, b""      # rewritten, not appended: start over
        if e is None:
            e = _new_entry(sig)
            f.seek(0)
        data = f.read()
    cut = data.rfind(b"\n") + 1
    lines = data[:cut].split(b"\n")[:-1]
    rest = data[cut:]
    if rest.strip():
        # A last line with no newline yet counts once it parses — the plain read counts it too.
        try:
            json.loads(rest)
            lines.append(rest)
            cut = len(data)
        except ValueError:
            pass
    for raw in lines:
        s = raw.decode("utf-8", "ignore")
        _cls_feed(e["cls"], s)
        try:
            d = json.loads(s)
        except ValueError:
            d = None
        if not isinstance(d, dict):
            d = None
        if d is not None:
            row = _row_of(d)
            if row is not None:
                e["rows"].append(row)
            if e["prompt"] is None:
                p = _prompt_of(d)
                if p is not None:
                    e["prompt"] = list(p)
        if e["surface"] is None and e["n"] < 50 and d is not None:
            ep = d.get("entrypoint")
            if ep:
                e["surface"] = "desktop" if ep in DESKTOP_ENTRYPOINTS else "other"
        if e["marker"] is None and "continuedInSessionId" in s:
            parent = d.get("sessionId") if d else None
            child = d.get("continuedInSessionId") if d else None
            e["marker"] = [parent, child] if parent and child else []
        e["n"] += 1
    e["tail"] = (tail + data[:cut])[-_TAIL_BYTES:].hex()
    e["off"] += cut
    e["st"] = sig
    c["files"][path] = e
    return e


_ROWS_CACHE = {}


def _assistant_rows(path):
    """The priced-candidate rows of one transcript, parsed ONCE per process: _estimate_split
    calls tally() once per key-period slice, and re-parsing every transcript per slice cost
    ~3.4 s of the SessionStart hook's 10 s budget (2026-12-14). Keyed by mtime+size so a file
    that changes is re-read. Each row keeps only {"timestamp"} of the record (all the date and
    window filters read) plus the usage fields, so the cache stays small."""
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (path, st.st_mtime_ns, st.st_size)
    rows = _ROWS_CACHE.get(key)
    if rows is not None:
        return rows
    if _SCAN_CACHE is not None:
        rows = [({"timestamp": r[0]}, *r[1:]) for r in _scan(path, st)["rows"]]
        _ROWS_CACHE[key] = rows
        return rows
    rows = []
    try:
        f = open(path, "r", errors="ignore")
    except OSError:
        return rows
    with f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            row = _row_of(d)
            if row is not None:
                rows.append(({"timestamp": row[0]}, *row[1:]))
    _ROWS_CACHE[key] = rows
    return rows


def _row_of(d):
    """[timestamp, model, id, input, output, cache_write_5m, cache_write_1h, cache_read] of one
    assistant record, or None. Shared by the plain read and the persistent scan (_scan)."""
    if d.get("type") != "assistant":
        return None
    msg = d.get("message") or {}
    model = msg.get("model")
    u = msg.get("usage") or {}
    if not model or not u:
        return None
    cc = u.get("cache_creation") or {}
    w1 = cc.get("ephemeral_1h_input_tokens", 0) or 0
    # The flat total is the 5m+1h SUM and the breakdown merely splits it; an
    # older/SDK record can carry a breakdown that is all zero while the total is
    # large, so the total minus the 1h part wins whenever it is the larger read.
    w5 = max((u.get("cache_creation_input_tokens", 0) or 0) - w1,
             cc.get("ephemeral_5m_input_tokens", 0) or 0)
    return [d.get("timestamp"), model, msg.get("id"),
            u.get("input_tokens", 0) or 0, u.get("output_tokens", 0) or 0,
            w5, w1, u.get("cache_read_input_tokens", 0) or 0]


def _price(usage):
    total = 0.0
    priced_any = False
    unknown_models = set()
    for model, u in usage.items():
        rates = rate_for(model)
        if rates is None:
            if not is_non_billable(model):
                unknown_models.add(model)
            continue
        priced_any = True
        total += u["input"] * rates["input"]
        total += u["output"] * rates["output"]
        total += u["cache_write_5m"] * rates["cache_write_5m"]
        total += u["cache_write_1h"] * rates["cache_write_1h"]
        total += u["cache_read"] * rates["cache_read"]
    return total, priced_any, unknown_models


HISTORY_PATH = os.environ.get(
    "COST_TRACKER_HISTORY", os.path.join(os.path.dirname(LEDGER_DIR), "cost-ledger-history.log"))


def local_lane_sessions(day=None):
    """Sessions that rendered LOCAL on `day`: the capture wrapper zeroed the cost (field 4 = 0)
    while Claude Code reported a phantom (field 6 > 0). One pass over the history log.

    This is a LANE marker only. The phantom it keys on is what free compute would have cost at
    cloud prices — it is never spend (the premise of the reverted 2026-09-26 change)."""
    day = day or TODAY
    out = set()
    try:
        with open(HISTORY_PATH, "r", errors="ignore") as f:
            for line in f:
                p = line.split()
                if len(p) < 6 or p[2] != day:
                    continue
                try:
                    if float(p[3]) == 0.0 and float(p[5]) > 0.0:
                        out.add(p[1])
                except ValueError:
                    continue
    except OSError:
        pass
    return out


# --- auto-mode classifier estimate --------------------------------------------------------
# In `auto` permission mode Claude Code asks a SECOND model — `claude-sonnet-5[1m]` on the same
# gateway key — whether each non-read-only tool call is safe. That side request never reaches
# the transcript as a message and is NOT in total_cost_usd, so the ledger cannot see it. Its size
# is visible only when it fails (auto-mode-classifier-error.txt): 60-97k tokens per call on the
# sessions measured 2026-09-20..26, i.e. a large slice of the main-loop context.
#
# It is therefore ESTIMATED, never reported as authoritative: a flat USD per gateway classifier
# call (one per non-read-only tool_use in an `auto`-mode turn). Flat, not context-scaled, because
# the classifier sends a condensed transcript that grows far slower than the main loop (0.17-0.56
# of main-loop tokens across 20 dumps), and a context-weighted model fitted WORSE (rms $3.49 vs
# $2.85). $0.0265/call is the least-squares fit over 9 capped days, 2026-09-15..26: the gateway's
# `Current cost` at its first refusal minus our ledger + reconstruction. 2026-09-25 is excluded —
# its ledger alone EXCEEDS the gateway figure (an open overcount, not a classifier question).
# Residual rms $2.85/day. Override with COST_TRACKER_CLASSIFIER_USD_PER_CALL (0 disables).
#
# LOCAL / free-API lanes are excluded: every classifier failure recorded from them is the free
# provider's error (the spoof list maps claude-sonnet-5 there), never a gateway refusal. A
# successful call leaves no record, so that is the evidence so far, not a proof.
READ_ONLY_TOOLS = frozenset({
    "Read", "Grep", "Glob", "LS", "NotebookRead", "TodoWrite", "TodoRead", "Skill",
    "AskUserQuestion", "ToolSearch", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet",
    "TaskOutput", "BashOutput", "WebSearch", "ExitPlanMode", "EnterPlanMode",
})


def classifier_usd_per_call():
    raw = os.environ.get("COST_TRACKER_CLASSIFIER_USD_PER_CALL")
    if raw is not None:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return 0.0265


def _record_day(d):
    """The UTC day of a transcript record, or None (no or bad timestamp) — _record_is_today's rule."""
    ts = d.get("timestamp")
    if not ts:
        return None
    try:
        # Transcript timestamps are ISO-8601 UTC with a "Z" suffix.
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


def _classifier_events(path):
    """{UTC day: (n_calls, weighted_context_tokens)} for one transcript, parsed ONCE per process
    (keyed by mtime+size like _ROWS_CACHE, so a file that changes is read again). The permission
    mode carries across records whatever their day; the tool-call dedupe is kept PER DAY, so
    each day's figure equals the old one-pass-per-day result."""
    try:
        st = os.stat(path)
    except OSError:
        return {}
    key = (path, st.st_mtime_ns, st.st_size)
    hit = _CLASSIFIER_MEMO.get(key)
    if hit is not None:
        return hit
    if _SCAN_CACHE is not None:
        out = _cls_view(_scan(path, st)["cls"]["out"])
        _CLASSIFIER_MEMO[key] = out
        return out
    state = _cls_state()
    try:
        f = open(path, "r", errors="ignore")
    except OSError:
        return {}
    with f:
        for line in f:
            _cls_feed(state, line)
    out = _cls_view(state["out"])
    _CLASSIFIER_MEMO[key] = out
    return out


def _cls_state():
    return {"mode": None, "seen": {}, "out": {}}


def _cls_feed(state, line):
    """Fold one transcript line into classifier `state` ({mode, seen: {day: set(tool ids)},
    out: {day: {model: [n, weighted]}}}). The permission mode carries across lines. Counts are
    kept PER MODEL and the price filter is applied by _cls_view at read time, so a persisted
    state never bakes in a price table that a later sync changes."""
    if '"permissionMode"' not in line and '"assistant"' not in line:
        return
    try:
        d = json.loads(line)
    except json.JSONDecodeError:
        return
    pm = d.get("permissionMode")
    if pm:
        state["mode"] = pm
    if d.get("type") != "assistant" or state["mode"] != "auto":
        return
    day = _record_day(d)
    if day is None:
        return
    msg = d.get("message") or {}
    model = msg.get("model") or ""
    if is_local_message_id(msg.get("id")):
        return  # local/spoofed/synthetic — not a gateway turn
    u = msg.get("usage") or {}
    # A tool_use block can be repeated across records of one response; its own
    # id is the unit, so each call is counted once (per day, as before).
    day_seen = state["seen"].setdefault(day, set())
    tools = 0
    for c in msg.get("content") or []:
        if (isinstance(c, dict) and c.get("type") == "tool_use"
                and c.get("name") not in READ_ONLY_TOOLS):
            bid = c.get("id")
            if bid and bid in day_seen:
                continue
            if bid:
                day_seen.add(bid)
            tools += 1
    if not tools:
        return
    ctx = ((u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
           + (u.get("cache_creation_input_tokens") or 0))
    nw = state["out"].setdefault(day, {}).setdefault(model, [0, 0])
    nw[0] += tools
    nw[1] += tools * ctx


def _cls_view(out):
    """{day: (n_calls, weighted)} over the models that have a gateway rate NOW."""
    view = {}
    for day, by_model in out.items():
        n = w = 0
        for model, (mn, mw) in by_model.items():
            if rate_for(model) is not None:
                n += mn
                w += mw
        if n:
            view[day] = (n, w)
    return view


def classifier_calls(paths, day=None, skip_sids=None):
    """(n_calls, weighted_context_tokens) for auto-mode, non-read-only tool calls on `day`."""
    want = day or TODAY
    n = 0
    weighted = 0
    for path in set(paths):
        if skip_sids and _session_id_of(path) in skip_sids:
            continue
        c, w = _classifier_events(path).get(want, (0, 0))
        n += c
        weighted += w
    return n, weighted


def estimate_classifier_usd(paths, day=None, skip_sids=None):
    """(estimated_usd, n_calls) for the gateway classifier calls on `day`."""
    per_call = classifier_usd_per_call()
    if not per_call:
        return 0.0, 0
    n, _weighted = classifier_calls(paths, day, skip_sids)
    return n * per_call, n


def paths_for_day(day):
    """Transcripts that can hold records for `day` (mtime on `day` or later)."""
    out = []
    for path in transcript_paths():
        try:
            mtime = datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc).date().isoformat()
        except OSError:
            continue
        if mtime >= day:
            out.append(path)
    return out


# ── Spend by processes OUTSIDE the interactive session ─────────────────────────────────────────
# Measured 2026-10-07: ledger $34.63, gateway refusal $40.02, and the OTel sink matched the ledger
# to the cent — the gap was other processes on the same key. Each one is named here so the tally
# can say WHICH, not just "reconstructed". Two kinds:
#   * a transcript exists (an Agent-SDK session): it is already inside `uncovered_usd`; matching
#     its first prompt only LABELS that slice — `transcript_prompt` entries.
#   * no transcript at all: the spend is invisible to every other figure here and is ADDED as a
#     new component — `log` entries, read from the spender's own log.
SIDE_SPENDERS = (
    {"id": "security-guidance-sdk", "label": "security-guidance (sdk reviews)",
     "kind": "transcript_prompt",
     "prompt_prefix": "Review this change for security vulnerabilities."},
    {"id": "security-guidance-stop", "label": "security-guidance (stop-hook reviews, est.)",
     "kind": "log"},
    {"id": "remember", "label": "remember (logged)", "kind": "log"},
)
_SIDE_LABEL = {s["id"]: s["label"] for s in SIDE_SPENDERS}
LAST_BY_SOURCE = {}   # set by compute(); read by format_line
LAST_RECON_LINES = {}   # set by compute(); permanent reconstructed lines, read by format_line


def _remember_dirs():
    raw = os.environ.get("COST_TRACKER_REMEMBER_DIRS")
    if raw:
        return [d for d in raw.split(":") if d]
    home = os.path.expanduser("~")
    return ([os.path.join(home, ".remember")]
            + sorted(glob.glob(os.path.join(home, "ClaudeWorkspace", "*", ".remember"))))


def _sg_log_paths():
    base = os.environ.get("COST_TRACKER_SG_LOG") or os.path.join(
        os.environ.get("SECURITY_WARNINGS_STATE_DIR") or os.path.expanduser("~/.claude/security"),
        "log.txt")
    return [base + ".1", base]   # rotated copy first: it holds the older lines


def _local_to_utc_day(local_date, hms):
    """Both plugin logs stamp LOCAL wall time; the tally's day is UTC."""
    try:
        t = datetime.strptime(f"{local_date} {hms}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return t.astimezone(timezone.utc).date().isoformat()   # naive -> system local tz


_REMEMBER_COST_RE = re.compile(r"^(\d\d:\d\d:\d\d) .*\(\$([0-9]+(?:\.[0-9]+)?)\)")


def remember_logged(day):
    """(usd, calls) remember priced itself for UTC `day`, from `memory-YYYY-MM-DD.log`.

    Every `claude -p` it runs logs one `($x)` line — successes as `tokens:`, failed calls as
    `call exited 1 after spending tokens:` (still billed). Lines are LOCAL time under the file's
    date, so a UTC day spans two files."""
    usd, calls = 0.0, 0
    d = date.fromisoformat(day)
    names = {f"memory-{(d + timedelta(days=k)).isoformat()}.log" for k in (-1, 0, 1)}
    for root in _remember_dirs():
        for name in names:
            path = os.path.join(root, "logs", name)
            try:
                f = open(path, "r", errors="replace")
            except OSError:
                continue
            with f:
                for line in f:
                    m = _REMEMBER_COST_RE.match(line)
                    if m and _local_to_utc_day(name[7:17], m.group(1)) == day:
                        usd += float(m.group(2))
                        calls += 1
    return usd, calls


_SG_STOP_RE = re.compile(r"^\[(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)\.\d+\] Stop hook: reviewing ")
_SG_HOOK_RE = re.compile(r"^\[[^\]]+\] Hook called with args:")
_SG_API_ERROR_RE = re.compile(r"^\[[^\]]+\] API error: ")


def security_stop_reviews(day):
    """Count of security-guidance Stop-hook LLM reviews on UTC `day`. These call the API by
    direct HTTP: no transcript, no OTel, and the plugin keeps its cost in memory only — so the
    count is all there is, and the dollar figure is an estimate.

    A review whose block (from its 'reviewing' line to the next hook invocation) holds an
    'API error:' line is NOT counted: inside a free session the local proxy 400s every model the
    plugin tries in ~0.1s, so nothing reaches the gateway. Measured 2026-10-06: 33 of 37 logged
    reviews were such rejections, and 10-07 (the day the default rate was fitted on) had no others."""
    n = 0
    for path in _sg_log_paths():
        try:
            f = open(path, "r", errors="replace")
        except OSError:
            continue
        pending = None   # is the open review block on `day`, and has it failed?
        with f:
            for line in f:
                m = _SG_STOP_RE.match(line)
                if m or _SG_HOOK_RE.match(line):
                    if pending is not None and not pending["failed"]:
                        n += 1
                    pending = None
                    if m and _local_to_utc_day(m.group(1), m.group(2)) == day:
                        pending = {"failed": False}
                elif pending is not None and _SG_API_ERROR_RE.match(line):
                    pending["failed"] = True
        if pending is not None and not pending["failed"]:
            n += 1
    return n


def _first_user_prompt(path):
    """(entrypoint, text) of a transcript's first user record, or (None, '')."""
    if _SCAN_CACHE is not None:
        try:
            p = _scan(path, os.stat(path))["prompt"]
        except OSError:
            p = None
        return (p[0], p[1]) if p else (None, "")
    try:
        with open(path, "r", errors="ignore") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                p = _prompt_of(d)
                if p is not None:
                    return p
    except OSError:
        pass
    return None, ""


def classify_session(path):
    """The SIDE_SPENDERS id a transcript belongs to, or None. SDK sessions only — the entrypoint
    alone would label every headless run, so the opening prompt must match too."""
    entry, text = _first_user_prompt(path)
    if not (entry or "").startswith("sdk"):
        return None
    for s in SIDE_SPENDERS:
        if s["kind"] == "transcript_prompt" and text.startswith(s["prompt_prefix"]):
            return s["id"]
    return None


def _outside_sources(day, uncovered_paths, local):
    """by_source dict for `day`. Transcript-backed entries are subsets of uncovered_usd; log
    entries are new spend."""
    out = {}
    groups = defaultdict(list)
    for p in uncovered_paths:
        sid = _session_id_of(p)
        if sid in local:
            continue
        # a subagent file inherits its parent's classification
        parent = p if os.path.basename(os.path.dirname(p)) != "subagents" else os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(p))), sid + ".jsonl")
        sp = classify_session(parent)
        if sp:
            groups[sp].append(p)
    for sp, paths in groups.items():
        per_session = defaultdict(float)
        for p in paths:
            per_session[_session_id_of(p)] += _price(tally([p], day=day)[0])[0]
        spent = {s: u for s, u in per_session.items() if u > 0}   # a file touched today ≠ spend today
        if spent:
            out[sp] = {"label": _SIDE_LABEL[sp], "usd": round(sum(spent.values()), 4),
                       "sessions": sorted(spent), "basis": "transcript", "in_uncovered": True}

    n_stop = security_stop_reviews(day)
    if n_stop:
        # ONE direct HTTP request per review (Opus, ~30k-token prompt, thinking) — not comparable
        # to an agentic SDK review (6-9 requests). The $0.31 default is UNCALIBRATED: it was fitted
        # on 2026-10-07 as $3.13 over "10 stop reviews", but all 10 were endpoint rejections (see
        # security_stop_reviews), so that $3.13 was some other gap. Kept as an order-of-magnitude
        # guess for one ~30k-token Opus call until a refusal day has enough real reviews to fit.
        per = float(os.environ.get("COST_TRACKER_SG_STOP_USD", "0.31"))
        out["security-guidance-stop"] = {"label": _SIDE_LABEL["security-guidance-stop"],
                                         "usd": round(n_stop * per, 4), "calls": n_stop,
                                         "basis": f"count × ${per:.2f} (COST_TRACKER_SG_STOP_USD)",
                                         "in_uncovered": False}
    r_usd, r_calls = remember_logged(day)
    if r_calls:
        out["remember"] = {"label": _SIDE_LABEL["remember"], "usd": round(r_usd, 4),
                           "calls": r_calls, "basis": "its own log", "in_uncovered": False}
    return out


def outside_usd(by_source):
    """Spend in by_source that is NOT already inside uncovered_usd."""
    return round(sum(v["usd"] for v in by_source.values() if not v.get("in_uncovered")), 4)


def side_spend_note(by_source):
    """'; side: <label> $x, …' for the tally line, or '' when there is none."""
    parts = [f"{v['label']} ${v['usd']:.2f}"
             for _id, v in sorted(by_source.items()) if v.get("usd", 0) > 0]
    return f"; side: {', '.join(parts)}" if parts else ""


# ── Which key pays for an estimated transcript ─────────────────────────────────────────────
# Desktop surfaces (Code tab, Cowork) write no ledger line, so their spend exists only as a
# transcript estimate. They all bill the ONE key Claude Desktop is configured with, which
# key_identity.probe_desktop() resolves. Anything else (SDK, a terminal session that never
# rendered) has no known key and stays unattributed — never guessed onto one.
DESKTOP_ENTRYPOINTS = ("claude-desktop-3p", "local-agent")
_DESKTOP_PERIODS = []       # one-slot per-process cache: [periods]
_DESKTOP_STARTS = []        # one-slot per-process cache: [{session_id: [process starts]}]
_DESKTOP_APP_STARTS = []    # one-slot per-process cache: [[desktop process starts, any session]]


def surface_of(path):
    """"desktop" when the transcript's first `entrypoint` (within 50 lines) is a desktop one."""
    if _SCAN_CACHE is not None:
        try:
            return _scan(path, os.stat(path))["surface"] or "other"
        except OSError:
            return "other"
    try:
        with open(path, "r", errors="ignore") as f:
            for i, line in enumerate(f):
                if i >= 50:
                    break
                try:
                    ep = json.loads(line).get("entrypoint")
                except (ValueError, AttributeError):
                    continue
                if ep:
                    return "desktop" if ep in DESKTOP_ENTRYPOINTS else "other"
    except OSError:
        pass
    return "other"


def desktop_key_periods():
    """[(since_epoch, hint|None), …] ascending: which key Claude Desktop billed with from when.
    A static key holds all day ([(-inf, hint)]); a key-switch helper gives one row per logged
    switch. [] = no key known. Never raises."""
    if not _DESKTOP_PERIODS:
        periods = []
        try:
            probe = _load_key_identity().probe_desktop() or {}
            if probe.get("hint"):
                periods = list(probe.get("periods") or [(float("-inf"), probe["hint"])])
        except Exception:
            periods = []
        _DESKTOP_PERIODS.append(periods)
    return _DESKTOP_PERIODS[0]


def desktop_process_starts():
    """{session_id: [process start epochs]} — when each desktop session's `claude` process was
    spawned (key_identity's log + Claude Code's live registry). {} when unknown. Never raises."""
    if not _DESKTOP_STARTS:
        try:
            ki = _load_key_identity()
            ki.record_process_starts(CONFIG_DIR)
            starts = ki.process_starts(CONFIG_DIR)
        except Exception:
            starts = {}
        _DESKTOP_STARTS.append(starts)
    return _DESKTOP_STARTS[0]


def desktop_app_starts():
    """[epoch, …] of every logged DESKTOP process start, any session (each refetched the app's
    key), including sessions with nothing in today's estimate. [] when unknown. Never raises."""
    if not _DESKTOP_APP_STARTS:
        desktop_process_starts()          # records the live registry into the log first
        try:
            starts = _load_key_identity().desktop_app_starts(CONFIG_DIR)
        except Exception:
            starts = []
        _DESKTOP_APP_STARTS.append(starts)
    return _DESKTOP_APP_STARTS[0]


def _period_hint(periods, t):
    hint = None
    for since, h in periods:
        if since <= t:
            hint = h
    return hint


def _estimate_split(paths, day=None, skip_sids=None):
    """(by_hint, unattributed_usd, unknown_models, priced_any) for `paths` — the ONE place an
    uncovered estimate is priced, so the per-key split always sums to the total."""
    groups = {"desktop": [], "other": []}
    for p in paths:
        groups[surface_of(p)].append(p)
    periods = desktop_key_periods() if groups["desktop"] else []
    inf = float("inf")
    by_period = []
    if periods:
        starts = [(-inf, None)] + list(periods)            # before the first known switch: no key
        by_period = [(t, starts[i + 1][0] if i + 1 < len(starts) else inf, h)
                     for i, (t, h) in enumerate(starts)]
    # A desktop record bills the APP's key: the app refetches it whenever it spawns ANY session's
    # process, and a running process never re-reads it on a switch (2026-12-14: 29/29 named gateway
    # refusals matched the key at the latest desktop start of any session; the session's own start
    # matched 27). So every desktop transcript is sliced on the same desktop starts. Before the first
    # one the key is unknown: the process then running was never logged.
    proc = desktop_process_starts() if periods else {}
    app = sorted(set(desktop_app_starts() if periods else ())
                 | {t for p in groups["desktop"] for t in proc.get(_session_id_of(p), ())})
    jobs = [(groups["other"], [(-inf, inf, None)])]
    if app:
        jobs.append((groups["desktop"], [(-inf, app[0], None)] + [
            (t, app[i + 1] if i + 1 < len(app) else inf, _period_hint(periods, t))
            for i, t in enumerate(app)]))
    else:   # no start known at all: the key active at each record's own time
        jobs.append((groups["desktop"], by_period or [(-inf, inf, None)]))
    by_hint, unattributed, unknown, priced_any = {}, 0.0, set(), False
    for ps, slices in jobs:
        if not ps:
            continue
        # The slices are contiguous by construction; tally_sliced buckets them in ONE pass. A job
        # that is not (first start -inf, each end == the next start, last end inf) keeps the
        # per-window tally() so a malformed table can never mis-bucket.
        contiguous = (slices[0][0] == -inf and slices[-1][1] == inf
                      and all(slices[i][1] == slices[i + 1][0] for i in range(len(slices) - 1))
                      and all(slices[i][0] <= slices[i + 1][0] for i in range(len(slices) - 1)))
        sliced = tally_sliced(ps, [a for a, _b, _h in slices], day=day, skip_sids=skip_sids) \
            if contiguous else None
        for n, (a, b, hint) in enumerate(slices):
            if a >= b:
                continue
            usage, unk = sliced[n] if sliced is not None else \
                tally(ps, day=day, skip_sids=skip_sids, window=(a, b))
            usd, priced, unpriced = _price(usage)
            unknown |= unk | unpriced
            priced_any = priced_any or priced
            if hint:
                by_hint[hint] = round(by_hint.get(hint, 0.0) + usd, 4)
            else:
                unattributed += usd
    return by_hint, round(unattributed, 4), unknown, priced_any


def estimate_by_key(paths, day=None, skip_sids=None):
    """(by_hint: {hint: usd}, unattributed_usd) of the transcript estimate for `paths`."""
    by_hint, unattributed, _unk, _priced = _estimate_split(paths, day, skip_sids)
    return by_hint, unattributed


def estimate_day(day, covered_sids):
    """The spend the ledger cannot see for UTC `day`, split by cause. For cost-tracker.

    covered_sids: sessions the ledger already has an authoritative figure for on `day`.
    Returns {"uncovered_usd", "uncovered_sessions", "classifier_usd", "classifier_calls",
             "classifier_usd_per_call", "unknown_models", "by_source", "outside_usd"} — every
    figure list-price, never marked up. `by_source` names the spender behind each slice;
    `outside_usd` is the part of it no transcript holds (so it is NOT in uncovered_usd)."""
    paths = paths_for_day(day)
    local = local_lane_sessions(day)
    uncovered = [p for p in paths if _session_id_of(p) not in covered_sids]
    by_hint, unattributed, unknown, _priced = _estimate_split(uncovered, day=day, skip_sids=local)
    cls_usd, n_calls = estimate_classifier_usd(paths, day=day, skip_sids=local)
    by_source = _outside_sources(day, uncovered, local)
    return {
        "uncovered_usd": round(sum(by_hint.values()) + unattributed, 4),
        "uncovered_by_key": by_hint,
        "uncovered_unattributed_usd": unattributed,
        "uncovered_sessions": sorted({_session_id_of(p) for p in uncovered} - local),
        "classifier_usd": round(cls_usd, 4),
        "classifier_calls": n_calls,
        "classifier_usd_per_call": classifier_usd_per_call(),
        "unknown_models": sorted(unknown),
        "by_source": by_source,
        "outside_usd": outside_usd(by_source),
    }


def compute():
    """Returns (total, pct, remaining, unknown_models, priced_any,
    current_session_total, ledger_total, recon_total).

    Spend is the authoritative cost-ledger sum (per-session .cost.total_cost_usd
    captured by the statusLine wrapper) PLUS token reconstruction for only those
    sessions the ledger doesn't cover — so we never double-count and never drop a
    session. ledger_total / recon_total are split out for the reported wording.

    current_session_total isolates the running session's own contribution to
    today's total (prefers its authoritative ledger value; falls back to
    reconstruction; 0.0 if it has no usage yet, e.g. at SessionStart before it's
    written anything)."""
    ledger = read_ledger_today()
    ledger_total = sum(ledger.values())

    paths = files_modified_today()
    # Reconstruct spend ONLY for sessions the ledger doesn't already cover
    # authoritatively — avoids double-counting a session both ways.
    # A session with a PERMANENT reconstructed line is covered too, and by the better source: the
    # line survives its transcript's deletion or rotation and re-deriving does not.
    recon_lines = read_reconstructed_today()
    # Drop any session the LEDGER already covers authoritatively. A session can hold both (it
    # rendered once, then a later SessionEnd hook ran anyway): keeping its reconstructed line would
    # double-count it AND let the wording name a session whose cost is already authoritative.
    recon_lines = {sid: v for sid, v in recon_lines.items() if sid not in ledger}
    # ...and a line yields to its LIVE transcript: the line exists to survive the transcript's
    # deletion, but a resumed session (desktop) keeps running after its SessionEnd snapshot, and
    # the line carries no key — the transcript is current and lands on the paying key (2026-12-11).
    live = {_session_id_of(p) for p in paths}
    recon_lines = {sid: v for sid, v in recon_lines.items() if sid not in live}
    uncovered = [p for p in paths
                 if _session_id_of(p) not in ledger and _session_id_of(p) not in recon_lines]
    # LOCAL-lane sessions are skipped: their transcripts carry spoofed cloud ids for free
    # compute. Before this, a local session with no ledger entry for today reconstructed at
    # Opus rates ($20.80 of invented spend on 2026-09-26).
    local = local_lane_sessions()
    global LAST_EST_BY_KEY
    LAST_EST_BY_KEY, est_unattributed, unknown_models, recon_priced = _estimate_split(
        uncovered, skip_sids=local)
    recon_total = sum(LAST_EST_BY_KEY.values()) + est_unattributed
    # The classifier estimate joins the reconstructed bucket: both are figures WE derived,
    # as opposed to the authoritative ledger, and format_line labels that split.
    cls_usd, _ = estimate_classifier_usd(paths, skip_sids=local)
    recon_total += cls_usd
    # Outside-process spend: transcript-backed slices are already in recon_total (only labelled);
    # log-backed ones are new. format_line names every slice via LAST_BY_SOURCE.
    global LAST_BY_SOURCE
    LAST_BY_SOURCE = _outside_sources(TODAY, uncovered, local)
    recon_total += outside_usd(LAST_BY_SOURCE)

    # The permanent reconstructed lines: real spend from sessions that never rendered, recorded by
    # the SessionEnd hook rather than re-derived here. Labelled, never authoritative.
    global LAST_RECON_LINES
    LAST_RECON_LINES = recon_lines
    recon_lines_total = sum(recon_lines.values())
    recon_total += recon_lines_total

    total = ledger_total + recon_total
    priced_any = recon_priced or bool(ledger)
    # 0.25.2: on a gateway the cap is PER KEY, so measure it against this session's key
    # slice (LAST_BY_KEY from the merged records' k= attribution), never against every
    # key's sum — that produced false >100% alarms (2026-11-28). With no hinted rows
    # at all, the aggregate keeps the old meaning.
    global LAST_CAP_TOTAL
    LAST_CAP_TOTAL = total
    key_slice_found = False
    if CAP_IS_PER_KEY and (LAST_BY_KEY or LAST_EST_BY_KEY):
        # the key's ledger slice PLUS its desktop transcript estimate (0.29.0): both are on
        # the key the gateway caps. Its inferred part is a guess — shown, never judged (2026-12-11).
        LAST_CAP_TOTAL = (LAST_BY_KEY.get(CURRENT_KEY_HINT, 0.0)
                          - LAST_INFERRED_BY_KEY.get(CURRENT_KEY_HINT, 0.0)
                          + LAST_EST_BY_KEY.get(CURRENT_KEY_HINT, 0.0))
        key_slice_found = True
    global LAST_GATEWAY_BASED, LAST_GATEWAY_FIGURE
    LAST_GATEWAY_BASED = False
    LAST_GATEWAY_FIGURE = None
    if key_slice_found and CURRENT_KEY_HINT and CONNECTION.get("kind") == "gateway":
        # 0.35.4: the GATEWAY's own figure for this key beats the local ledger+recon slice —
        # observed 2026-12-14: local $194.87 vs the gateway's $202.40 across 5 keys. The
        # figure is already on the gateway axis, so it compares against CAP_USD, never
        # against the list-price-adjusted EFFECTIVE_CAP_USD.
        try:
            gw = _load_gateway_spend().key_spend(today_reset_after=TODAY + "T23:59:59+00:00")
            v = gw.get(CURRENT_KEY_HINT)
            if isinstance(v, (int, float)) and v >= 0:
                LAST_CAP_TOTAL = float(v)
                LAST_GATEWAY_BASED = True
                LAST_GATEWAY_FIGURE = float(v)
        except Exception:
            pass
    if CAP_KIND_IS_PER_KEY and not key_slice_found:
        # Per-key cap but no spend attributed to ANY key today (2026-12-14: hint known,
        # zero hinted rows — e.g. a multi-key gateway whose rows carry no k= token, where
        # the aggregate spans OTHER keys and was judged against this key's $40 cap,
        # printing '$194.87 of $40 cap, ~$0.00 left'). The aggregate is not this key's
        # verdict: no denominator, like the key-unknown rule (2026-11-29). The no-hint
        # case lands here too — without a hint there is no per-key cap to judge at all.
        pct = None
        remaining = None
    else:
        cap_axis = CAP_USD if LAST_GATEWAY_BASED else EFFECTIVE_CAP_USD
        pct = LAST_CAP_TOTAL / cap_axis if cap_axis else 0.0
        remaining = (cap_axis - LAST_CAP_TOTAL) if cap_axis else None

    current_session_total = 0.0
    cur = current_session_path()
    if cur:
        sid = _session_id_of(cur)
        if sid in ledger:
            # Authoritative even on a free lane: a session that moved from the gateway onto a
            # free lane carries real gateway spend, and blanking it would lose that.
            current_session_total = ledger[sid]
        elif sid not in local and not is_free_session():
            # 0.16.0: the reconstruction path was OUTSIDE the local-lane skip that protects the
            # aggregate, so a headless free session with no ledger entry reconstructed at cloud
            # rates and printed `this session ≈ $X` for a session that costs $0. `local` only
            # knows sessions that rendered a statusline (local_lane_sessions reads the capture
            # history log), so a HEADLESS free session is invisible to it — and the per-message
            # id heuristic misses a free lane whose proxy mints gateway-shaped ids
            # (`msg_bdrk_…`). is_free_session() needs neither.
            cur_usage, _ = tally([cur])
            current_session_total, _, _ = _price(cur_usage)

    return total, pct, remaining, unknown_models, priced_any, current_session_total, ledger_total, recon_total


# Warning bands (fractions of the cap). Warn once per band per day, so a missed/invisible lower
# band still lets higher bands alert. WARN_PCT is the lowest band. (Replaced the old once-per-day
# stamp, which silenced the whole day after a single — sometimes invisible — fire.)
BANDS = sorted({WARN_PCT, 0.90, 1.00})


def bands_fired_today():
    """Set of band-floats already warned for TODAY, per the dated stamp `YYYY-MM-DD:0.75,0.9`.
    Any missing / stale-date / old-bare-date / corrupt stamp → empty set. Safe default: at worst we
    re-warn once; we never wrongly SUPPRESS a warning. partition() tolerates stray colons; the
    (OSError, ValueError) guard tolerates a non-float payload (validator-flagged edge case)."""
    try:
        with open(STAMP_PATH) as f:
            content = f.read().strip()
        date_part, sep, bands_part = content.partition(":")
        if date_part != TODAY or not sep or not bands_part:
            return set()  # stale date, or the legacy bare-date format → nothing fired today
        return {float(s) for s in bands_part.split(",") if s.strip()}
    except (OSError, ValueError):
        return set()


def record_bands_today(bands_iterable):
    try:
        with open(STAMP_PATH, "w") as f:
            f.write(f"{TODAY}:" + ",".join(str(b) for b in sorted(bands_iterable)))
    except OSError:
        pass  # non-fatal — worst case a band warning repeats once more


def is_free_session():
    """True when THIS session runs on free compute — local inference or a remote free-API proxy,
    both reached through a localhost ANTHROPIC_BASE_URL. Same endpoint gate as
    cost-ledger-capture.sh (never CLAUDE_IS_LOCAL, which leaks into later gateway sessions). Its
    own turns cost $0, so a "% of daily cap used" alarm here reads as "this session is burning
    budget" when it isn't; the tally stays informative, only the warning is dropped."""
    url = os.environ.get("ANTHROPIC_BASE_URL", "")
    if not url.startswith(("http://localhost", "http://127.0.0.1",
                           "https://localhost", "https://127.0.0.1")):
        return False
    # a loopback PROXY to a paid gateway (live llm-proxies/<port>.json) is real spend, not a free lane
    return not _load_connection()._local_proxy_upstream(url, os.environ)


def _basis_wording(ledger_total, recon_total, recon_lines):
    """How today's figure was arrived at, naming the permanent-recorded slice when there is one.

    The slice is named whenever it exists, not only when an authoritative ledger does too: a day
    with no ledger at all is exactly the day the reconstructed axis carries everything, so hiding
    the label there would mislabel the whole figure as derived-this-moment."""
    perm = sum(recon_lines.values())
    perm_note = ""
    if perm > 0:
        perm_note = (f", ${perm:.2f} permanent-recorded from {len(recon_lines)} "
                     "session(s) that never rendered")
    if ledger_total > 0 and recon_total > 0:
        return f"${ledger_total:.2f} authoritative + ${recon_total:.2f} reconstructed{perm_note}"
    if ledger_total > 0:
        return f"${ledger_total:.2f} authoritative"
    return f"${recon_total:.2f} reconstructed{perm_note}"


def _format_free_lane(total, unknown_models, ledger_total, recon_total):
    """A free lane prints the GATEWAY's day, and says whose money it is.

    This session's own turns cost $0, so a bare dollar figure reads as "I am spending money" when
    every cent of it belongs to other sessions on the gateway. The figure stays — priced on the
    axis the gateway itself bills (0.16.0: the markup is resolved from the gateway's learned price
    table, not from this session's localhost endpoint, which is what made the two disagree) — but
    ownership is stated FIRST and the cap is named as context, because a free lane does not draw
    against it.

    The phantom "saved with free agents" axis is deliberately absent here: it is a DIFFERENT axis,
    owned by statusline-render.sh, and summing it into a spend line would add two numbers that must
    never be added.
    """
    note = ""
    if unknown_models:
        note = f" (unpriced model(s) excluded: {', '.join(sorted(unknown_models))})"
    billed = total * MARKUP
    fee = f" at fee ×{MARKUP:.2f}" if MARKUP != 1.0 else ""
    basis = _basis_wording(ledger_total, recon_total, LAST_RECON_LINES) + _ledger_source_note()
    side = side_spend_note(LAST_BY_SOURCE)
    cap = ""
    if CAP_USD:
        cap = f" of ${CAP_USD:.0f} cap (~${max(0.0, CAP_USD - billed):.2f} left)"
    # 0.35.5: with a fresh gateway cache, the free-lane line shows the GATEWAY's own all-keys
    # figure against the COMBINED per-key caps — never the aggregate against one key's $40
    # (observed 2026-12-14: '$194.90 of $40 cap' on a 5-key gateway).
    gw_all, gw_cap, gw_n = _gateway_all_keys_today()
    if gw_all is not None:
        return (f"budget-tally: free lane — this session costs $0; today's gateway spend "
                f"(other sessions) ≈ ${gw_all:.2f} on the gateway's own books of "
                f"${gw_cap:.0f} combined ({gw_n} key{'s' if gw_n != 1 else ''} × per-key cap) — {basis}{side}{fee}{note}")
    return (f"budget-tally: free lane — this session costs $0; today's gateway spend "
            f"(other sessions) ≈ ${billed:.2f}{cap} — {basis}{side}{fee}{note}")


def format_line(total, pct, remaining, unknown_models, session_scope,
                current_session_total, ledger_total, recon_total, warn=True, free=False):
    if free:
        return _format_free_lane(total, unknown_models, ledger_total, recon_total)
    note = ""
    if unknown_models:
        note = f" (unpriced model(s) excluded: {', '.join(sorted(unknown_models))})"
    key_note = ""
    if CAP_IS_PER_KEY and (LAST_BY_KEY or LAST_EST_BY_KEY):
        # The figure is THIS key's slice (compute()), so the label says so — never the callers'
        # all-sessions wording (live 2026-12-13: "all sessions …" over k4vA's slice).
        session_scope = f"key {_hint_display(CURRENT_KEY_HINT)}"
        # Each key's ledger slice PLUS its desktop estimate, as in its cap figure; a $0 other key
        # is noise and dropped, the current key always shown.
        per_key = {h: LAST_BY_KEY.get(h, 0.0) + LAST_EST_BY_KEY.get(h, 0.0)
                   for h in set(LAST_BY_KEY) | set(LAST_EST_BY_KEY)}
        # the inferred part is named, as on the status line: it is in the key's figure, not its cap verdict
        rows = [f"{_hint_display(h)} ${amt:.2f}"
                + (f" (≈${LAST_INFERRED_BY_KEY[h]:.2f} inferred)" if LAST_INFERRED_BY_KEY.get(h, 0) > 0.005 else "")
                for h, amt in sorted(per_key.items(), key=lambda kv: -kv[1])
                if amt > 0.005 or h == CURRENT_KEY_HINT]
        if LAST_UNATTRIBUTED > 0:
            rows.append(f"unattributed ${LAST_UNATTRIBUTED:.2f}")
        key_note = " — keys today: " + ", ".join(rows)
    if current_session_total > 0:
        session_scope = f"{session_scope}, this session ≈ ${current_session_total:.2f}"
    # Report the basis honestly: authoritative ledger vs token reconstruction
    # (reconstruction over-counts, so flag when any is mixed in).
    basis = _basis_wording(ledger_total, recon_total, LAST_RECON_LINES) + _ledger_source_note()
    kind = CONNECTION.get("kind") or ""
    if not CAP_USD:
        # No dollar cap applies to this connection (subscription windows, a Console key's
        # monthly cap, a cloud provider's console) — print the spend with no denominator rather
        # than an invented one, and say what the figure is.
        what = {"subscription": "API-equivalent, not billed — your limit is the 5h/weekly window",
                "first-party": "list price; no daily cap applies",
                "api-key": "list price; Console keys have a MONTHLY tier cap, no daily one",
                "cloud-provider": "list price; spend limits live in your cloud console",
                "local": "free lane"}.get(kind, "no cap known")
        fee_note = f", fee ×{MARKUP:.2f}" if MARKUP != 1.0 else ""
        return (f"budget-tally: today's spend ({session_scope}) ≈ ${total * MARKUP:.2f} "
                f"({what}{fee_note}; {basis}{side_spend_note(LAST_BY_SOURCE)}){note}")
    if pct is None:
        # Per-key cap but no cap verdict is possible: either this session's key could not be
        # resolved (e.g. an unprobeable Desktop 3P credential helper) -> "key unknown", or the
        # key IS known but no spend today is attributed to any key (2026-12-14), so the
        # aggregate may span other keys. Either way: no denominator, no % (the statusline's
        # rule, 2026-11-29: a denominator is only ever said of the key known to be in use).
        why = ("key unknown" if not CURRENT_KEY_HINT
               else "per-key cap but no spend attributed to any key today")
        fee_note = f", fee ×{MARKUP:.2f}" if MARKUP != 1.0 else ""
        return (f"budget-tally: today's spend ({session_scope}) ≈ ${total * MARKUP:.2f} — "
                f"{why}, no cap verdict ({basis}{side_spend_note(LAST_BY_SOURCE)}{fee_note}{note})")
    if LAST_GATEWAY_BASED and LAST_GATEWAY_FIGURE is not None:
        # 0.35.4: the headline IS the gateway's own figure for this key — already on the
        # gateway axis, so no fee/gap steps apply; the local ledger stays as the named basis.
        pct_g = (LAST_GATEWAY_FIGURE / CAP_USD) if CAP_USD else 0.0
        prefix = (f"⚠️ WARNING — {pct_g * 100:.0f}% of daily cap used: "
                  if warn and pct_g >= WARN_PCT else "budget-tally: ")
        headline = (f"{prefix}key {_hint_display(CURRENT_KEY_HINT)}: ${LAST_GATEWAY_FIGURE:.2f} on the "
                    f"gateway's own books of ${CAP_USD:.0f} cap "
                    f"(~${max(0.0, CAP_USD - LAST_GATEWAY_FIGURE):.2f} left)")
        return (f"{headline} — local ledger: {basis}{side_spend_note(LAST_BY_SOURCE)}{note}{key_note}")
    prefix = (f"⚠️ WARNING — {pct * 100:.0f}% of daily cap used: "
              if warn and pct is not None and pct >= WARN_PCT else "budget-tally: ")
    # Both figures on the GATEWAY axis when a fee applies: the user is measured against the
    # gateway's cap and its refusal message quotes that number. The FEE is published and
    # deterministic; the GAP is measured and unexplained, so it is named separately and its
    # projection is shown beside the billed figure, never in place of it.
    # 0.13.0 (user decision 2026-10-13): the HEADLINE is the best estimate of the gateway's own
    # `Current cost` — list x fee x gap — the same figure the statusline shows. The breakdown
    # follows it, one named step per factor, and only for the factors that apply.
    billed = total * MARKUP
    projected = billed * (GAP or 1.0)
    headline = (f"{prefix}today's spend ({session_scope}) ≈ ${projected:.2f} of ${CAP_USD:.0f} cap "
                f"(~${CAP_USD - projected:.2f} left)")
    if MARKUP == 1.0 and not GAP:
        return f"{headline} — {basis}{side_spend_note(LAST_BY_SOURCE)}{note}{key_note}"
    provider = CONNECTION.get("provider") or "gateway"
    steps = [f"calculated ${total:.2f} at list price ({basis}{side_spend_note(LAST_BY_SOURCE)})"]
    if MARKUP != 1.0:
        # The registry's citation is a URL plus a quote — right for `report`, too long here.
        src = CONNECTION.get("fee_source") or ""
        src = "published markup" if not src or "http" in src else src
        steps.append(f"× {provider} fee {MARKUP:.2f} ({src}) = ${billed:.2f}")
    if GAP:
        n = CONNECTION.get("gap_n_days")
        cal = f", calibrated on {n} refusal day(s)" if n else ""
        steps.append(f"× measured gap {GAP:.3f} (cause unknown{cal}) = ${projected:.2f}")
    return f"{headline} — " + " ".join(steps) + note + key_note


def spawn_proxy_price_refresh():
    """Re-learn the gateway's own price table in the background when the cached copy is older
    than its TTL (bin/proxy_prices.py). A no-op off a gateway; never waits on the network."""
    try:
        mod = sys.modules.get("proxy_prices")
        if mod is None:
            from importlib.machinery import SourceFileLoader
            import importlib.util
            loader = SourceFileLoader("proxy_prices", os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "proxy_prices.py"))
            spec = importlib.util.spec_from_loader(loader.name, loader)
            if spec is None:
                return
            mod = importlib.util.module_from_spec(spec)
            sys.modules[loader.name] = mod
            loader.exec_module(mod)
        mod.spawn_refresh(os.environ)
    except Exception:
        pass


WINDOW_NAMES = {"five_hour": "5h", "seven_day": "7d", "spend_limit": "spend"}


def saved_windows(now=None):
    """The rolling windows the last status-line payload carried (claude.ai subscription 5h/7d,
    apps-gateway spend_limit; resets_at = epoch seconds), minus any that already reset. Saved
    by cost-tracker's status-line render in <config>/rate-limits.json; {} when none."""
    now = time.time() if now is None else now
    try:
        with open(os.path.join(CONFIG_DIR, "rate-limits.json")) as f:
            rl = json.load(f).get("rate_limits") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    return {w: v for w, v in rl.items() if w in WINDOW_NAMES and isinstance(v, dict)
            and isinstance(v.get("resets_at"), (int, float)) and v["resets_at"] > now}


def _reset_label(epoch_s, now=None):
    now = time.time() if now is None else now
    fmt = "%a %H:%M" if epoch_s - now > 18 * 3600 else "%H:%M"
    return time.strftime(fmt, time.localtime(epoch_s))


def windows_text(windows):
    parts = []
    for w, v in windows.items():
        p = v.get("used_percentage")
        parts.append(f"{WINDOW_NAMES[w]}{'' if p is None else f' {round(p)}%'} "
                     f"(resets {_reset_label(v['resets_at'])})")
    return " · ".join(parts)


def window_check():
    """Stop-hook warning for rolling windows: once per window INSTANCE (its resets_at) and band,
    since a 5-hour window renews many times a day — a per-UTC-day stamp would miss them."""
    windows = saved_windows()
    path = os.path.join(CONFIG_DIR, "window-bands.json")
    try:
        with open(path) as f:
            fired = json.load(f)
        fired = fired if isinstance(fired, dict) else {}
    except (OSError, ValueError):
        fired = {}
    msgs, changed = [], False
    for w, v in windows.items():
        pct = (v.get("used_percentage") or 0) / 100
        reached = [b for b in BANDS if pct >= b]
        key = f"{w}@{int(v['resets_at'])}"
        if reached and max(reached) not in fired.get(key, []):
            msgs.append(f"{WINDOW_NAMES[w]} window {round(v['used_percentage'])}% used · "
                        f"resets {_reset_label(v['resets_at'])}")
            fired[key] = sorted(set(fired.get(key, [])) | set(reached))
            changed = True
    if msgs:
        print(json.dumps({"systemMessage": "⚠️ WARNING — " + "; ".join(msgs)}))
    if changed:
        now = time.time()
        fired = {k: b for k, b in fired.items() if float(k.rsplit("@", 1)[1]) > now - 86400}
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(path, "w") as f:
                json.dump(fired, f)
        except OSError:
            pass


def main_session_start():
    spawn_proxy_price_refresh()
    total, pct, remaining, unknown_models, priced_any, current_session_total, ledger_total, recon_total = compute()
    windows = saved_windows() if CAP_USD is None else {}
    if windows:
        # (C) no daily dollar cap: the limit is the rolling window and its reset time
        print(f"budget-tally: {windows_text(windows)} — today's spend ≈ ${total * MARKUP:.2f} "
              "API-equivalent, not billed")
        spawn_price_sync(SEEN_MODELS)
        return
    if not priced_any:
        spawn_price_sync(SEEN_MODELS)
        return  # nothing billable found for today yet — stay silent
    # NOT "prior sessions": the label must describe what the number aggregates, not assume the
    # current session is absent. A session that has been running since an earlier day already has a
    # ledger entry the statusline wrapper keeps updating, so it IS in this total. Labelling it
    # "prior sessions" under-counted by ~$14 in a real long-running session (2026-08-10).
    print(format_line(LAST_CAP_TOTAL if LAST_CAP_TOTAL is not None else total,
                      pct, remaining, unknown_models, "all sessions with an entry today",
                      current_session_total, ledger_total, recon_total,
                      warn=not is_free_session(), free=is_free_session()))
    spawn_price_sync(SEEN_MODELS)


def main_check():
    """Stop hook (fires after every assistant turn): recompute today's tally including the current
    session so far, and warn when a NEW threshold band is crossed today. Delivery: a Claude Code Stop
    hook ignores plain stdout, but surfaces a user-visible notice for `{"systemMessage": "..."}` — so
    emit that JSON, not a bare print (the old bare print fired invisibly). Per-band dedupe means a
    missed 75% still alerts at 90%/100%. A free session stays silent and records NO band, so a
    cloud session later the same day still gets its warning."""
    if is_free_session():
        return
    if CAP_USD is None and saved_windows():
        window_check()      # (C) a subscription has no daily dollar cap to warn against
        return
    total, pct, remaining, unknown_models, priced_any, current_session_total, ledger_total, recon_total = compute()
    if not priced_any:
        return
    if pct is None:
        return  # per-key cap, key unknown: no cap verdict, so no band can fire
    reached = [b for b in BANDS if pct >= b]
    if not reached:
        return
    already = bands_fired_today()
    if all(b in already for b in reached):
        return  # already warned for the highest band reached today
    line = format_line(LAST_CAP_TOTAL if LAST_CAP_TOTAL is not None else total,
                       pct, remaining, unknown_models, "all sessions",
                       current_session_total, ledger_total, recon_total)
    print(json.dumps({"systemMessage": line}))
    record_bands_today(reached)


USAGE = """budget-tally.py — tally today's Claude Code API spend against the daily cap.

Runs as a SessionStart and Stop hook, and is safe to run by hand.

Usage:
  budget-tally.py            SessionStart mode: print today's tally so far, across every
                             session with a ledger entry today. Always prints.
  budget-tally.py --check    Stop mode: recompute including the current session's turns.
                             Silent unless a warning threshold is newly crossed today.
  budget-tally.py --sync-prices [MODEL ...]
                             Look up rates for claude-* ids the built-in table does not know
                             (from LiteLLM's public price table) and save them to
                             <config dir>/prices.json. Only ids never saved before, or saved
                             as an assumption >24h ago, are fetched; with nothing to look up it
                             touches no network. SessionStart runs this in the background for
                             any unknown claude-* id it meets. With no MODEL, prints the saved
                             table. Until a lookup lands, an unknown id is priced as the newest
                             known version of its family (opus/sonnet/haiku/fable).
  budget-tally.py --glob-paths [--check]
                             List the transcript tree with the original recursive glob instead of
                             the default single-pass scandir walk (same files, 2-3x the directory
                             reads: slower when the filesystem cache is cold). Escape hatch only.
  budget-tally.py --help     This text.

Every figure printed is on the GATEWAY axis — the markup is applied, so the total and the
cap are both the numbers the gateway's own refusal message quotes. The ledger on disk stays
at list price; it is the canonical record and is never rewritten.

Environment:
  COST_TRACKER_CAP_USD / BUDGET_TALLY_CAP_USD   override the daily cap (USD)
  COST_TRACKER_FEE (alias COST_TRACKER_MARKUP)  override the gateway FEE factor
  COST_TRACKER_APPLY_GAP=0                      do not project the measured gap in warnings
  BUDGET_TALLY_TRANSCRIPT_WALK=walk|glob        how the transcript tree is listed (default walk;
                                                glob = --glob-paths); any other value is an error
  BUDGET_TALLY_SCAN_CACHE=<path>|off            the hook's persistent scan cache (directory listings
                                                + per-transcript partial results up to a byte offset;
                                                default <config dir>/budget-tally-scan-cache.json);
                                                off = re-read everything; a path in a missing dir is an error
  COST_TRACKER_LEDGER_DIR                      ledger directory (default ~/.claude/cost-ledger)
  COST_TRACKER_CONFIG_DIR                       config dir holding the learned cap and markup
  COST_TRACKER_HISTORY                          history log path
  BUDGET_TALLY_PROJECTS_DIR                     transcripts dir used for reconstruction
                                                (--help previously named COST_TRACKER_PROJECTS_DIR,
                                                which this script never read; the documented name
                                                silently fell back to ~/.claude/projects)
  COST_TRACKER_PRICES_URL                       price table to sync unknown models from
  COST_TRACKER_OFFICIAL_PRICES                  official price JSON (default config/anthropic-prices.json)
  COST_TRACKER_PROXY_PRICES_URL                 gateway price-table URL (default <base>/model/info); off = never probe
  COST_TRACKER_NO_PRICE_SYNC                    1 = never start the background price lookup
  COST_TRACKER_REMEMBER_DIRS                    colon-separated remember dirs whose logs/ are summed
                                                (default ~/.remember + ~/ClaudeWorkspace/*/.remember)
  COST_TRACKER_SG_LOG                           security-guidance log (default ~/.claude/security/log.txt)
  COST_TRACKER_SG_STOP_USD                      est. $ per security-guidance Stop-hook review (default 0.31)
  ANTHROPIC_BASE_URL                            a localhost value marks a FREE session (local or
                                                free-API): the tally prints without the ⚠️ cap
                                                WARNING, and --check stays silent. Since 0.16.0 the
                                                fee is NOT taken from this endpoint — a free lane
                                                reports the day's gateway spend at the markup the
                                                gateway itself publishes, learned from
                                                proxy-prices.json, so its figure agrees with the
                                                gateway's own refusal instead of reading 10% low

Exit status is 0 even on an internal error: this must never break a hook."""


def main_help():
    print(USAGE)


if __name__ == "__main__":
    # Parse BEFORE doing any work. Reaching the tally on an unrecognised flag would mean a
    # user probing this script with --help triggers a real run and reads the output as help.
    args = sys.argv[1:]
    if "--help" in args or "-h" in args:
        main_help()
        sys.exit(0)
    unknown = [a for a in args if a.startswith("-") and a not in ("--check", "--sync-prices", "--glob-paths")]
    if unknown:
        print("budget-tally.py: unrecognised option: %s" % " ".join(unknown), file=sys.stderr)
        print("Try 'budget-tally.py --help'.", file=sys.stderr)
        sys.exit(2)
    if "--glob-paths" in args:
        _GLOB_PATHS_FLAG = True
    if "--sync-prices" in args:
        models = [a for a in args if not a.startswith("-")]
        if models:
            for m, src in sorted(sync_prices(models).items()):
                print(f"{m}: {src}")
        else:
            print(json.dumps(_saved_prices(), indent=2, sort_keys=True))
        sys.exit(0)
    try:
        scan_cache_load()
        if "--check" in args:
            main_check()
        else:
            main_session_start()
    except Exception as e:  # never break a hook over a tallying bug
        print(f"budget-tally: skipped ({e})", file=sys.stderr)
    finally:
        sys.stdout.flush()   # the line is out before the cache write
        scan_cache_save()
