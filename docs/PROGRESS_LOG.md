# Progress Log (append-only)

> One entry per objective/step. Newest entries at the bottom.
> Commit convention for this session: `chore(step-N): …` / `feat(step-N): …` etc.

---

## Step 1 — Objective 1: Deep Project Analysis (2026-09-27)

**Actions**
- Cloned working tree inspected as-is (single `Initial commit` from `git@hamgit.ir:amirdeveloper/novia-bot.git`).
- Created isolated environment: `uv venv --python 3.13 .venv` (system Python is 3.14; project
  bytecode cache shows 3.13) and `uv pip install -r requirements.txt`.
- Read every Python module under `apps/` and `config/`, all Markdown docs, `.env`/`.env.example`.
- Wrote `docs/PROJECT_ANALYSIS.md` (tree, apps, models, endpoints, commands, connectors, deps,
  env vars, webhooks, requirements, dead code, Mermaid architecture diagram).

**Verification**
- `python manage.py check` → `System check identified no issues (0 silenced).` ✅

**Findings (headline)**
- Bale webhook currently validates a *file-relay* payload before command handling → real Bale
  `/start` updates would 400/404 (Objective 5 must add an update parser).
- Dead code: `bridge/responses.py`, `bridge/exceptions.py`, `bridge/constants.py`,
  `utils.is_transfer_complete`, unreachable `return` in `bale.py`.
- No `ChatMessage` model and no AI integration exist yet.
- Zero TODO/FIXME/HACK comments in source.

**Assumptions recorded**
1. Assumption on ordering: the instructions say *check → commit → log*; to keep each step's
   documentation inside its own commit I run *check → write docs → append this log → commit*.
2. `.env` exists locally and is tracked-by-default in this repo; it is never modified except to
   append non-secret new keys (all secrets stay env-driven).
3. For Objective 4 `CUSTOM_USER`: the custom user model is **kept** (migrations exist and
   `BridgeTransfer.user` FK depends on it). "Disable" will mean disabling the account/JWT/linking
   *endpoints*, not dropping the model — documented as the simplest safe interpretation.
4. Test database: MySQL service is installed but inactive on this machine → Objective 3 will use a
   dedicated pytest settings module with SQLite for tests only, so `pytest` can run without a DBA.

---

## Step 2 — Objective 2: Agent Coding Rules (2026-09-27)

**Actions**
- Created `.agentrules` (canonical, 11 sections): language/style, naming, Django layering,
  secrets, feature flags, types & docstrings, tests, commits, dependencies, v1 scope, docs.
- Created `AGENTS.md` with the critical subset + repo layout, pointing at `.agentrules`.

**Verification**
- `python manage.py check` → 0 issues ✅

**Assumptions recorded**
5. To avoid two drifting copies of the rules, `.agentrules` is canonical and `AGENTS.md`
   contains a summary that links to it (both files exist at the repo root as required).
