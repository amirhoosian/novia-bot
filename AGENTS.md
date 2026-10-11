# AGENTS.md

**Canonical agent rules live in [`AGENT_PROGRESS.md`](AGENT_PROGRESS.md) for progress tracking and [`.agentrules`](.agentrules) for coding rules.**

## Critical rules (summary)

1. Python 3.11+; `black` + `isort` + `ruff` (line length 100), `mypy` for types.
2. Fat models, thin views; business logic in a services layer — never in views or connectors.
3. Platform-specific code stays in `apps/platforms/<platform>.py`; shared code in `apps/common/`.
4. Secrets only from env vars. Never hardcode. Document every env var in `.env.example`.
5. Every new feature behind a feature flag in `config/feature_flags.py`.
6. Disabled features are tagged `# [DISABLED:FEATURE_NAME]` — comment or flag, **never delete**.
7. Type hints + Google-style docstrings on all new code.
8. Tests (`pytest`) required for every new endpoint and service.
9. Commits: `feat|fix|refactor|docs|chore(scope): message`; justify any new dependency.
10. Prefer the standard library; package management with `uv`.

## Progress & Recovery Rules

11. **Always inspect Git status and diffs before edits. Never use destructive Git operations** (`reset`, `checkout`, `restore`, `clean`) to discard work — recover by minimal targeted edits.
12. **Preserve existing user changes** — previous-session incomplete work is recoverable; never overwrite without explicit approval.
13. **Read project instructions before editing** — check `AGENTS.md`, `CLAUDE.md`, `.agentrules`.
14. **Keep every Python source file ≤ 200 total lines** (including blank lines and comments).
15. **Split oversized modules** into cohesive files with clear responsibilities when needed, without breaking imports or public interfaces.
16. **Reuse existing services, models, authorization, billing, subscriptions, wallets, and ledgers** — never build duplicates.
17. **Verify before claiming success** — run targeted syntax checks and focused tests after each change; never weaken tests to manufacture success.
18. **No migrations, no production data changes, no commits, no pushes** without explicit authorization.
19. **Record progress** in this file after meaningful checkpoints.
20. **Resume from verified state after interruptions** — check `git status` and this file before continuing.

## Layout

- `apps/accounts` — user model, identity linking
- `apps/bridge` — relay logic, webhooks, command registry
- `apps/platforms` — Bale / Telegram / Rubika connectors
- `config` — settings (`base`, `dev`, `prod`), urls, celery
- `docs/` — all Markdown documentation
- `docs-site/` — static Persian documentation website (no build step)
