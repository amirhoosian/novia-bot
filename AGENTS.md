# AGENTS.md

**Canonical agent rules live in [`.agentrules`](.agentrules) — read that file first.**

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

## Layout

- `apps/accounts` — user model, identity linking
- `apps/bridge` — relay logic, webhooks, command registry
- `apps/platforms` — Bale / Telegram / Rubika connectors
- `config` — settings (`base`, `dev`, `prod`), urls, celery
- `docs/` — all Markdown documentation
- `docs-site/` — static Persian documentation website (no build step)
