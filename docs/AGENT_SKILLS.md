# Agent Skills & Tooling

> Objective 3 — installed and configured toolchain for the nodia-bot project.
> **Environment:** CPython **3.13.15** in `.venv` (system Python is 3.14; project targets 3.11+),
> package manager **uv 0.12.19**, verified on 2026-09-28.

## 1. Package manager

| Tool | Version | Purpose |
|---|---|---|
| `uv` | 0.12.19 | Creating the virtualenv (`uv venv --python 3.13 .venv`) and installing packages (`uv pip install --python .venv/bin/python -r requirements.txt`). Preferred over `pip`/`poetry` — single binary, no lock-in, fast. |

```bash
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt
```

## 2. Linters & formatters

| Tool | Version | Purpose | Config |
|---|---|---|---|
| `ruff` | 0.16.9 | Linting (pycodestyle `E`/`W`, pyflakes `F`, isort `I`, pyupgrade `UP`, bugbear `B`, comprehensions `C4`) | `pyproject.toml → [tool.ruff]` |
| `black` | 26.5.1 | Formatting, line length **100**, target py311 | `pyproject.toml → [tool.black]` |
| `isort` | 9.0.1 | Import sorting, `black` profile, first-party = `apps`, `config`, `services` | `pyproject.toml → [tool.isort]` |

Baseline: the whole codebase was formatted with black+isort and lint-fixed with ruff in step 3,
so `ruff check .`, `black --check .` and `isort --check-only .` all pass from this commit on.
Legacy standalone scripts (`bot_guide.py`, `test_connectors.py`) are excluded from strict rules
via `[tool.ruff.lint.per-file-ignores]`.

## 3. Type checker

| Tool | Version | Purpose | Config |
|---|---|---|---|
| `mypy` | 2.3.1 | Static type checking (`apps`, `config`, `tests`; migrations and `.venv` excluded) | `pyproject.toml → [tool.mypy]` |

Current status: **`mypy apps config tests` → 114 errors, all pre-existing** (baseline at
`2de8ab3` was 129; the inline-keyboard code adds none, and the `post()` annotation fix
removed 15). Until those legacy errors are cleaned up, compare against the baseline instead
of expecting a zero.

> The Django mypy plugin (`mypy_django_main` / `django-stubs`) is **not** enabled, to keep the
> toolchain minimal. How to enable later is documented in `pyproject.toml`.

## 4. Tests

| Tool | Version | Purpose | Config |
|---|---|---|---|
| `pytest` | 9.1.1 | Test runner | `pyproject.toml → [tool.pytest.ini_options]` |
| `pytest-django` | 4.14.0 | Django integration (fixtures, `django_db`, settings bootstrap) | same |

- Settings module: **`config.settings.test`** — in-memory **SQLite**, eager Celery, fast password
  hashing, empty webhook secrets. Tests never touch MySQL or Redis.
- Test location: `tests/` (`tests/test_smoke.py`, `tests/test_commands.py`, …).
- Run: `pytest` (or `uv run pytest`).
- Current status: **9 passed**.

```bash
.venv/bin/pytest            # all tests
.venv/bin/pytest -v         # verbose
```

## 5. Pre-commit

| Tool | Version | Purpose |
|---|---|---|
| `pre-commit` | 4.6.2 | Runs ruff → black → isort → mypy automatically before every commit |

File: `.pre-commit-config.yaml` (hook revisions pinned to the exact installed versions and
verified to exist upstream).

```bash
.venv/bin/pre-commit install              # once per clone
.venv/bin/pre-commit run --all-files      # full pass (currently: 4/4 Passed)
```

## 6. Environment / HTTP / document libraries

| Tool | Version | Purpose | Status |
|---|---|---|---|
| `python-dotenv` | 1.2.3 | Loads `.env` into `os.environ` in `config/settings/base.py` | installed (runtime) |
| `httpx` | 0.28.1 | Modern HTTP client — **required for all new service code**; sync+async, timeouts, HTTP/2 ready | installed, to be used from Objective 6 on |
| `requests` | 2.34.2 | Legacy HTTP client used by the existing platform connectors | installed (runtime, kept — do not break connectors) |
| `pypdf` | 6.19.0 | PDF reading/extraction for future paid features (upload/RAG) | installed now, used later |
| `python-docx` | 1.2.0 | DOCX reading for future paid features | installed now, used later |
| `numpy` | 2.5.3 | Vector math for future embeddings/RAG | installed now, used later |

## 7. Runtime dependencies (unchanged, resolved versions)

| Package | Version | Purpose |
|---|---|---|
| Django | 5.2.17 | web framework (constraint `>=5.1,<6.0`) |
| djangorestframework | 3.18.1 | API layer |
| djangorestframework-simplejwt | 5.5.1 | JWT auth (will be disabled in Objective 4) |
| PyMySQL | 1.2.3 | MySQL driver shim (`pymysql.install_as_MySQLdb()`) |
| celery | 5.6.3 | async tasks (disabled in Objective 4 → eager) |
| redis | 5.3.1 | Celery broker (disabled in Objective 4) |

## 8. Files created/updated in this step

| File | Purpose |
|---|---|
| `pyproject.toml` | black / isort / ruff / mypy / pytest configuration (no build system — this is not a packaged project) |
| `requirements-dev.txt` | dev/CI tooling pins |
| `.pre-commit-config.yaml` | ruff, black, isort, mypy hooks |
| `config/settings/test.py` | pytest settings (SQLite, eager Celery) |
| `tests/__init__.py`, `tests/test_smoke.py`, `tests/test_commands.py` | first test suite |

## 9. Verification commands (all green)

```bash
.venv/bin/python manage.py check     # System check identified no issues (0 silenced).
.venv/bin/ruff check .               # All checks passed!
.venv/bin/black --check .            # 133 files would be left unchanged
.venv/bin/isort --check-only .       # no changes
.venv/bin/mypy apps config tests     # 114 pre-existing errors, 0 new (see §3)
.venv/bin/pytest                     # 349 passed
.venv/bin/pre-commit run --all-files # ruff/black/isort → Passed
```

## 10. Agent skills (expanded 2026-10-04)

The coding-agent skill layer for this repo (mission requirement: expand the development
skills **before** writing or refactoring any code):

| Skill | Source | Used for |
|---|---|---|
| `find-skills` | built into the agent harness | discovering installable skills from skills.sh |
| `telegram-bot-builder` | `davila7/claude-code-templates` (installed via `npx skills add … -g`) | webhook/inline-keyboard/callback/media/429 patterns for the bot |
| `telegram-webapps` | `yaniv-golan/telegram-webapps-skill` (installed via `npx skills add … -g`) | Mini App initData validation, SPA navigation, UI/API patterns |

- The harness ships **no `retriever:expand_skills` tool**; discovery goes through the
  `find-skills` skill and `npx skills find <query>`. Installs are **user-level**
  (`-g`, `~/.agents/skills/`) so the repository itself stays clean.
- Skills are loaded into the agent's context at the start of the mission (`skill` tool)
  and their guidance informs generated code — e.g. the "always `answerCallbackQuery` to
  clear the spinner" rule and the exact initData HMAC chain used in this pass.

```bash
npx skills find telegram bot python                                   # search
npx skills add davila7/claude-code-templates -s "Telegram Bot Builder" -g -y
npx skills add yaniv-golan/telegram-webapps-skill -g -y
npx skills list -g                                                    # installed
```
