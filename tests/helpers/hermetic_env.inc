# tests/helpers/hermetic_env.inc — source this at the top of every shell suite:
#   . "$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)/helpers/hermetic_env.inc"
#
# Scrubs every lane/session env var the code under test reads
# (grep -rn -E 'ANTHROPIC_|CLAUDE_|LA_' bin scripts), so a suite passes identically
# inside a free/local session and from a paid gateway shell. Two measured failures
# motivated it: 2026-11-27 a vestigial CLAUDE_CODE_USE_VERTEX turned 16 checks red,
# and 2026-11-29 test_budget_ledger.sh D4 went red in a free session because an
# ambient ANTHROPIC_API_KEY fell through the explicitly-empty ANTHROPIC_AUTH_TOKEN.
# A test that NEEDS a lane sets the var explicitly at its own call site.
# 2026-11-30: credential-like vars read via settings env_key (bin/shared_costs.py:396)
# fall outside that grep pattern — enumerate them explicitly.
unset ANTHROPIC_BASE_URL \
      ANTHROPIC_AUTH_TOKEN ANTHROPIC_API_KEY CLAUDE_CODE_OAUTH_TOKEN \
      COST_TRACKER_CODEX_TOKEN OPENAI_API_KEY \
      ANTHROPIC_BEDROCK_BASE_URL ANTHROPIC_VERTEX_BASE_URL ANTHROPIC_FOUNDRY_BASE_URL \
      ANTHROPIC_VERTEX_PROJECT_ID CLOUD_ML_REGION \
      CLAUDE_CODE_USE_BEDROCK CLAUDE_CODE_USE_VERTEX CLAUDE_CODE_USE_FOUNDRY \
      CLAUDE_CODE_SKIP_VERTEX_AUTH \
      CLAUDE_CODE_SESSION_ID CLAUDE_SESSION_ID \
      CLAUDE_PLUGINS_DIR CLAUDE_PLUGIN_ROOT \
      LA_REMOTE_PROXY_PORT_MIN LA_REMOTE_PROXY_PORT_MAX \
      LA_IDENTITY_BIN LA_RAM_BIN LA_TOKRATE_BIN LA_SESSION_ID
# 0.29.0: transcripts also come from the Cowork host trees (Claude-3p); an empty dir keeps the
# user's real Cowork sessions out of every estimate (unset would fall back to the real one).
COST_TRACKER_COWORK_DIR="$(mktemp -d)"; export COST_TRACKER_COWORK_DIR
# 0.38.0: saved figures are shown at Sonnet 5.5 prices with caching assumed. Pinned to the stored
# basis (opus, uncached) so every suite keeps asserting the recorded numbers; the tests of the real
# default run `env -u COST_TRACKER_PHANTOM_BASIS -u COST_TRACKER_PHANTOM_CACHE ...` at their call site.
COST_TRACKER_PHANTOM_BASIS=opus; COST_TRACKER_PHANTOM_CACHE=off
export COST_TRACKER_PHANTOM_BASIS COST_TRACKER_PHANTOM_CACHE
