# Progress Log (append-only)

> One entry per objective/step. Newest entries at the bottom.
> Commit convention for this session: `chore(step-N): …` / `feat(step-N): …` etc.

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

---

## Step 3 — Objective 3: Skills & Tooling (2026-09-28)

**Actions**
- Virtualenv `.venv` (CPython 3.13.15) via `uv 0.12.19`.
- Installed tooling: `ruff 0.16.9`, `black 26.5.1`, `isort 9.0.1`, `mypy 2.3.1`,
  `pytest 9.1.1`, `pytest-django 4.14.0`, `pre-commit 4.6.2`.
- Installed future-use libraries: `httpx 0.28.1`, `pypdf 6.19.0`, `python-docx 1.2.0`,
  `numpy 2.5.3`.
- Created `pyproject.toml` (black/isort/ruff/mypy/pytest config), `requirements-dev.txt`,
  `.pre-commit-config.yaml`, `config/settings/test.py` (SQLite + eager Celery for tests),
  `tests/` with smoke + command-registry tests (9 tests).
- Formatted the existing codebase with `black` + `isort` and applied ruff auto-fixes
  (trailing whitespace, import order, `typing.Dict/Optional` modernization, unused `Dict/Any`
  imports in `apps/platforms/base.py`). **No logic changed** — tests + system checks stayed green.
- Fixed 3 mypy errors with type annotations only (`responses.error_code`,
  `User.REQUIRED_FIELDS`, `RubikaConnector._call_api`).
- `pre-commit run --all-files` → ruff/black/isort/mypy all **Passed** (hook tags verified to
  exist upstream before pinning).
- Wrote `docs/AGENT_SKILLS.md`.

**Verification (all green)**
- `manage.py check` → 0 issues ✅
- `ruff check .` ✅ · `black --check .` ✅ · `isort --check-only .` ✅
- `mypy apps config tests` → Success (41 files) ✅
- `pytest` → 9 passed ✅
- `pre-commit run --all-files` → 4/4 Passed ✅

**Assumptions recorded**
6. The Django mypy plugin (`django-stubs`) is intentionally **not** installed — keeping the
   student-bot toolchain minimal; enable instructions are commented in `pyproject.toml`.
7. New HTTP code will use `httpx`; existing connectors keep `requests` untouched (breaking
   them is forbidden by the brief).
8. Repo-wide reformatting was done as part of this step so that the formatting gates can be
   enforced from now on; it changes formatting only, never string contents.

---

## Step 4 — Objective 4: Disable Non-Essential Features (2026-09-28)

**Actions**
- Created `config/feature_flags.py` with 9 flags (defaults set for v1: only Bale + AI on).
- Wired flags into `config/settings/base.py`: conditional `INSTALLED_APPS` (simplejwt), DRF
  auth/permission classes, `CELERY_TASK_ALWAYS_EAGER` forced `True`.
- Conditional URL routing in `config/urls.py`, `apps/accounts/urls.py`, `apps/bridge/urls.py`
  — disabled endpoints return 404, not public.
- Connector registry (`apps/platforms/registry.py`) returns `PlatformConnectorError` for
  telegram/rubika when `TELEGRAM_RUBIKA=false` (avoids reading their tokens at boot).
- Command registry (`apps/bridge/commands.py`) registers only `/start`, `/help` for Bale;
  `/link`, `/send` gated behind `MULTI_PLATFORM_LINK` and `FILE_TRANSFER`.
- Webhook base view (`apps/bridge/views.py`) skips the relay serializer when
  `FILE_TRANSFER=false` so real Bale updates are parsed for commands.
- Admin registrations hidden behind flags (`FILE_LOG`, `CUSTOM_USER`).
- Tagged every disabled block with `# [DISABLED:FEATURE_NAME]`.
- Added `.env.example` entries for all `FEATURE_*` + AI config keys.
- Wrote `docs/DISABLED_FEATURES.md` with feature table, file list, re-enable instructions.
- Added `tests/test_feature_flags.py` and extended `tests/test_smoke.py` to assert routing.

**Verification (all green)**
- `manage.py check` → 0 issues ✅
- `ruff check .` ✅ · `black --check .` ✅ · `isort --check-only .` ✅
- `mypy apps config tests` → Success (43 files) ✅
- `pytest` → 19 passed ✅
- Both default flags and `FEATURE_FORCE_ALL=true` boot cleanly.

**Assumptions recorded**
9. `CUSTOM_USER` is not deleted — the custom user model and its migrations are kept because
   `AUTH_USER_MODEL` and `BridgeTransfer.user` FK depend on them. Disabling means the admin
   and account API surface are off; v1 identifies users by `platform_user_id` instead.
10. `FILE_LOG` (BridgeTransfer admin) stays in migrations; only the admin UI is hidden.
11. `ASYNC_TASKS=false` forces eager execution but keeps Celery installed so imports don't break.

---

## Step 5 — Objective 5: Activate Bale Only (2026-09-28)

**Actions**
- Added `HealthCheckAPIView` at `GET /api/v1/bridge/healthz/` (returns JSON `{"status":"ok",...}`).
- Implemented `BasePlatformWebhookAPIView._extract_update_text()` to parse Bale/Telegram
  `Update` payloads (`message.text`, `message.chat.id`, `message.from.id`).
- Modified webhook `post()` to **skip the relay serializer** when `FILE_TRANSFER=false`,
  so real Bale updates (`/start`, `/help`, …) are accepted and routed to the command registry.
- Confirmed `BaleConnector` reads `BALE_BOT_TOKEN` / `BALE_API_BASE` from env.
- Confirmed `BaleCommandHandler` provides Persian `/start` and `/help` messages.
- Wrote `docs/BALE_SETUP.md` covering: bot creation, env vars, local run, ngrok/Cloudflare
  tunnel, webhook registration (`setWebhook`), testing commands, production deployment
  (nginx + gunicorn + systemd configs), webhook payload format, troubleshooting, security.
- Added `tests/test_smoke.py::test_healthz_endpoint` (GET 200 + JSON body).

**Verification (all green)**
- `manage.py check` → 0 issues ✅
- `ruff check .` ✅ · `black --check .` ✅ · `isort --check-only .` ✅
- `mypy apps config tests` → Success (43 files) ✅
- `pytest` → 20 passed ✅
- Health check endpoint responds correctly.

**Assumptions recorded**
12. The webhook secret (`BALE_WEBHOOK_SECRET`) is optional — when unset, any caller is
    accepted. Production should set it and Bale will send the `X-Webhook-Secret` header
    (Bale supports custom headers via webhook config).
13. Bale uses Telegram-compatible `Update` format; the extractor handles both `from` and
    `sender` keys for user id.
14. The health check is unauthenticated (`AllowAny`) — suitable for load balancer probes.

---

## Step 6 — Objective 6: Base Student Features (2026-09-28)

**Actions**
- Created `apps.chat` with `ChatMessage` model (no dependency on `accounts.User`; identified by
  `platform` + `platform_user_id`).
- Created `services/ai.py` with `AIService` (httpx-based, supports DeepSeek V3.2 / GLM-4.5),
  `AIMessage`, `AIResponse`, and `ask_ai()` convenience function.
- Created `services/chat.py` with `ChatService` (`append`, `get_history`, `clear_history`,
  `count_messages`).
- Extended `BaleCommandHandler` with Persian implementations:
  - `handle_ask(chat_id, user_id, "/ask <question>")` — saves user message, fetches
    history, calls AI with system prompt + context, saves assistant reply, sends answer
    (split if >4000 chars).
  - `handle_reset(chat_id, user_id)` — clears history via `ChatService.clear_history`.
  - `handle_about(chat_id, user_id)` — sends static about message.
- Updated base `CommandHandler` to pass full command text to handlers (so `handle_ask`
  can parse arguments) and register `/ask`, `/reset`, `/about` when `AI_ASK=true`.
- Updated welcome/help/about messages in Persian for Bale.
- Added tests: `tests/test_chat_service.py` (5 tests), `tests/test_bale_commands.py` (6 tests).

**Verification (all green)**
- `manage.py check` → 0 issues ✅
- `ruff check .` ✅ · `black --check .` ✅ · `isort --check-only .` ✅
- `mypy apps config tests` → Success (48 files) ✅
- `pytest` → 32 passed ✅

**Assumptions recorded**
15. The AI system prompt is hardcoded in `BaleCommandHandler.handle_ask` for simplicity;
    could be moved to env/config later.
16. Chat history limit is 10 messages for context (to control token usage).
17. Bale message length limit assumed ~4000 chars; long answers are split.
18. No streaming support yet — full response is buffered before sending.
19. `AI_API_KEY`, `AI_API_BASE`, `AI_MODEL`, `AI_TIMEOUT_SECONDS` read from env (see `.env.example`).

---

## Step 7 — Objective 7: Subscription Scaffold (2026-09-28)

**Actions**
- Added `Subscription` model to `apps.chat.models` with fields: `platform`,
  `platform_user_id`, `plan` (FREE/BASIC/PRO/YEARLY), `started_at`, `expires_at`,
  `is_active`. Unique constraint on `(platform, platform_user_id)`.
- Created `services/subscription.py` with `@requires_subscription(min_plan)` decorator
  implementing a plan hierarchy (FREE=0, BASIC=1, PRO=2, YEARLY=3). Not applied to any
  command yet — scaffold only.
- Added `/subscribe` command to `BaleCommandHandler` returning a placeholder Persian
  message listing future paid tiers (Basic/Pro/Yearly).
- Registered `/subscribe` in base `CommandHandler.handlers` (always enabled).
- Updated welcome/help messages in Persian to include `/subscribe`.
- Wrote `docs/ROADMAP.md` with phased plan (v1.0 → v3.0), effort estimates (S/M/L/XL),
  3-month priority list, and monthly cost estimate (USD/IRT).

**Verification (all green)**
- `manage.py check` → 0 issues ✅
- `ruff check .` ✅ · `black --check .` ✅ · `isort --check-only .` ✅
- `mypy apps config tests` → Success (48 files) ✅
- `pytest` → 32 passed ✅

**Assumptions recorded**
20. No payment gateway integration yet — `Subscription` is a stub; decorator logs
    and sends upgrade message but doesn't enforce.
21. Plan hierarchy is hardcoded in decorator; could be moved to model/config later.
22. `/subscribe` is always enabled (not behind a feature flag) since it's informational.
23. Cost estimates use DeepSeek pricing (~$0.14/1M input, $0.28/1M output tokens) and
    a modest VPS; actual cost depends on usage.
- 2026-09-28T11:47:37+03:30 | docs-site/app.js completed and committed
- 2026-09-28T11:47:37+03:30 | FINAL_REPORT.md (Persian) and FINAL_REPORT_EN.md (English) completed and committed

- Task 10: 321 tests (42 new end-to-end webhook tests). Fixed 4 real bugs found by them: main-admin menu, nested successful_payment, unregistered approval callback, sender id on document updates. Commit: test: expand coverage to 321 tests

- Task 11: verification. 328 tests pass; manage.py check clean; ruff + black clean; local webhook simulation (33 commands, all HTTP 200). Fixed 2 bugs found by the simulation: outbound failures caused HTTP 500, and /count ignored its needle. Added scripts/manual/simulate_webhook.py.
- Task 11 complete: FINAL_REPORT.md (fa) + FINAL_REPORT_EN.md (en). 328 tests green, check/ruff/black/makemigrations all clean, 33-command simulation all 200.

- 2026-09-28T22:51:55+03:30 | UI redesign: inline ("glass") keyboards for user-facing commands

- UI redesign: the previously unwired `apps/bridge/keyboards.py` + `apps/bridge/nav.py` are now
  connected end to end. `/start /help /about /status /files /wallet /history /plans
  /my_subscription /cancel_subscription /reset`, unknown commands, AI answers (`/ask`,
  `/summarize`, `/translate`) and every file-tool prompt send an inline keyboard; a press either
  edits the message in place (`nav:<screen>`) or runs a command (`act:<...>`, including dynamic
  `act:buy:<code>` → `/subscribe <code>`). The Bale webhook now forwards `message_id` and routes
  `callback_query` even when payments are disabled; nav callbacks are registered on first use.
  The admin reply keyboard and its approval buttons are untouched.
  Guardrails: `send_screen()` falls back to plain text if the markup path fails, so a UI problem
  can never swallow a reply (covered by `tests/test_inline_keyboards.py`, 21 tests).
  Also fixed while verifying: mypy used to bail on numpy stubs pulled in by pikepdf/PIL (now
  skipped as third-party internals) and the `post()` test helper was annotated `-> "object"`
  (now `HttpResponse`); `isort --check-only .` is clean over `scripts/manual` again.
  Verification: `manage.py check` 0 issues · ruff · black · isort all clean · mypy 114
  pre-existing errors, 0 new · **349 passed** · 33-command local simulation all HTTP 200.

- 2026-09-29T01:40:00+03:30 | /health endpoint + /start error diagnosis

- Task 1 (/health): Pinggy probes the root path /health, which was unregistered (404).
  Added a minimal no-auth `health_check` view (JsonResponse {"status": "ok"}) and
  registered /health, /health/, and /healthz/ at the root in config/urls.py. The
  existing /api/v1/bridge/healthz/ is untouched. Commit: fix(urls): add /health alias
  for tunnel health checks (c503bf3).

- Task 2 (/start error): reproduced locally per the procedure — dev server + curl
  POST /start returned HTTP 200 with no traceback, and the message was delivered to
  Bale (verified via the API, message_id 46). Root cause is NOT in the code: the
  Pinggy tunnel is down (no pinggy process on this machine, the tunnel hostname does
  not resolve), so Bale cannot deliver updates — 21 user updates accumulated
  unprocessed over ~3 hours (visible via getUpdates). The webhook itself is open
  (BALE_WEBHOOK_SECRET empty) and correctly registered.
  Attempted fix: started a cloudflared quick tunnel and re-registered the webhook,
  but Cloudflare is blocked on this network (DNS to argotunnel times out) so the
  tunnel died; the webhook was reverted to the original Pinggy URL.
  To make recovery a one-step operation, added `manage.py register_webhook
  <public_url> [--drop-pending] [--status]` (apps/core/management/commands/
  register_webhook.py) with tests. Recovery: restart Pinggy, then run
  `python manage.py register_webhook <new-tunnel-url> --drop-pending`.
  Verification: manage.py check 0 issues · ruff/black/isort clean · mypy 114
  pre-existing errors, 0 new · 354 passed.

- 2026-09-29 | File tools + OCR completion

  Three improvements, each committed separately after its own verification:

  1. **Live in-place progress** (b512b2b). File ops took 3–15s behind one static
     "⏳ در حال پردازش" line. Added `apps/files/progress.py`: a status message is
     sent once via the new `BaleConnector.send_message_with_id` and then edited in
     place with `editMessageText` at each stage (download → process → cached/done).
     `Progress.fail()` falls back to a real message when editing is impossible, so
     a failure is never silent. Caught a self-inflicted bug while wiring it
     (`real_name` used before assignment) and a test-isolation hole: the reporter
     bypassed the injected handler and hit the live Bale API from unit tests.

  2. **Result cache** (d33fadc). Byte-identical re-processing now skips the slow
     job. `apps/files/cache.py` keys on `(user, sha256(file), command)` with a 1h
     TTL (model `ProcessedFile`); text results live in the DB, binaries under
     `MEDIA_ROOT/file_cache/`. A missing file on disk is treated as a miss and the
     row is dropped. Verified end-to-end: second identical upload reports ⚡ with
     the heavy job executed exactly once.

  3. **OCR preprocessing** (81a7f88). Blackboard photos failed because the raw
     image went straight to Tesseract. Now: EXIF orientation fix, upscale to a
     1000px minimum (Tesseract needs ~300 DPI), `autocontrast`, then OCR over two
     variants (enhanced + binarized) keeping the best-scoring text. Verified on a
     synthetic 420×160 dim photo: prepared to 1000×380 and the binarized variant
     correctly won over the junk result.

  Regression guard: `apps/adminpanel/` is byte-for-byte unchanged (0 diff lines vs
  839de96) — the admin reply keyboard was explicitly out of scope.
  Verification: `manage.py check` 0 issues · makemigrations --check clean ·
  ruff/black/isort clean · **389 tests, all green** (was 354).
  Docs: docs/FILE_TOOLS.md documents progress, cache and OCR behaviour.

- 2026-09-29 | File tools — remaining tasks (no redo of finished work)

  STEP 0 confirmed progress/cache/OCR-preprocessing/compression were already
  committed, and the five remaining gaps were genuinely missing (no asyncio, no
  size guard, no vision fallback, no /ocr options, no HEIF, single test file).

  1. **Size guard** (6a8f06f). The docs claimed a file limit that nothing
     enforced. Added `MAX_FILE_SIZE` (20 MB) + `check_size` + `human_size`; a
     declared `file_size` is refused *before* the download and the real byte
     count is re-checked after, so a 50 MB file is never pulled into memory.

  2. **HEIC/HEIF + /ocr languages** (f979bfa). iPhone photos are very common on
     Bale and Pillow cannot read them, so `open_image()` registers the
     `pillow-heif` decoder and reports a targeted Persian error if it is
     missing. Added `/ocr fa|en|both` (Persian words accepted too) via
     `resolve_ocr_language`; an unknown language falls back silently to the
     default rather than erroring.

  3. **AI vision fallback** (affc284). `apps/files/vision.py` asks a
     vision-capable model to transcribe an image when OCR quality is poor
     (handwriting, diagrams, blur). Entirely optional: requires both
     `AI_API_KEY` and the new `AI_VISION_MODEL`; any failure silently keeps the
     OCR text. Tested that a vision error never loses the OCR result.

  4. **Concurrent OCR** (1fb5a51). The variants ran serially, doubling latency.
     Moved to a `ThreadPoolExecutor` (Tesseract is a slow C call, so threads
     are the right tool). Measured 0.38s vs 0.60s for two 0.3s variants.

  5. **Test split** (010bfec). The 112-test `tests/test_files.py` monolith became
     a `tests/files/` package (9 focused modules + helpers + conftest). Verified
     lossless: 11+14+16+14+15+9+7+16+10 = 112 before and after.

  Notes on my own mistakes this session: I first left a placeholder line that
  would have called `pytesseract.image_to_string(None)`, replaced a working
  patch target with a non-intercepting one, and wrote a test using a bare PNG
  signature instead of a real image. All three were caught by running the suite
  and fixed before committing.

  Verification: `manage.py check` 0 issues · makemigrations --check clean ·
  ruff/black/isort clean · **425 tests, all green** (was 354 at session start).

- 2026-09-29 | Migration: Bale → Telegram + card payments

  Telegram is now the primary platform; Bale is disabled but fully intact.

  Key commits: Telegram connector with all 15 methods (bc9e7af) · webhook +
  register command (cf101f7) · full parity (b0c2a51) · Bale disabled
  (a26532a) · card payments (3c41ecf) · Mini App (aeb3242) · help/status
  (24569b1) · tests (a25d899) · scripts (3b29812).

  Real problems found and fixed (not worked around):
  - `main_admin_id()` only read BALE_ADMIN_USER_ID, so enabling Telegram would
    have left the bot with **no admin at all**; it is now per platform, and
    `AdminService.has_permission` had a `platform` argument it never forwarded.
  - 22 service methods defaulted to `platform="bale"`, so Telegram reads would
    have queried the wrong platform's data.
  - `TELEGRAM_API_BASE` in `.env` still pointed at `tapi.bale.ai`.
  - The Telegram secret header is `X-Telegram-Bot-Api-Secret-Token`, not
    `X-Webhook-Secret`; the old header must not authenticate a Telegram call.
  - `_post` coerced a bare `True` result to `{}`, so setWebhook/deleteWebhook
    always reported failure.
  - TelegramCommandHandler was a stub that logged instead of replying; it now
    reuses the whole Bale handler.
  - Mini App initData was verified on decoded values; Telegram signs the raw
    (still URL-encoded) ones.

  **Security:** `.env` was found tracked in git with a **real bot token** in the
  history. It is now untracked and ignored (commit "fix(security): stop tracking
  .env"). The token must be revoked via @BotFather — history rewriting is
  optional, revocation is not.

  Verification: `manage.py check` 0 issues · ruff/black/isort clean · no pending
  migrations · **572 tests green** (was 425) · simulation of 20 commands through
  the real URLconf, all HTTP 200, Bale replying
  `{"ok": true, "note": "Bale disabled — use Telegram"}`.

- 2026-09-29 | Test suite made hermetic (found while verifying the off-switch)

  After untracking `.env`, several tests started failing with
  `Missing TELEGRAM_BOT_TOKEN`. Root cause: **`.env.test` was a dead file** —
  `config/settings/test.py` never loaded it, so the suite silently read the
  developer's `.env` and ambient shell. Tests only passed because a real
  Telegram token happened to be exported in the shell; they would have failed
  in CI (or on any other machine) all along.

  Fix: `config/settings/test.py` now loads `.env.test` with `override=True` and
  forces the platform/token values the suite depends on, so it no longer
  depends on the developer's environment. `.env.test` also carries the new
  Telegram keys.

  Verification: **606 tests, all green** with the shell stripped of secrets ·
  ruff/black clean. This closes the "dead `.env.test`" finding noted earlier.

- 2026-09-29 | docs/RE_ENABLE_BALE.md

  Dedicated guide for switching Bale back on (one env var + token), including
  how to make Bale the primary platform, how to restore Bale-wallet payments
  (`PAYMENT_MODE=bale`), the strict on/off parsing rules, verification steps
  and a troubleshooting table. Linked from DISABLED_FEATURES.md.

- 2026-09-29 | User-facing copy: removed Bale mentions

  Bale is disabled, but its name still leaked into copy the user sees:
  `/start` and `/about` announced the bot as a Bale bot, the wallet and
  subscription screens still promised "payment via the Bale wallet" (that
  flow is off by default and card-to-card replaced it), `/status` listed the
  disabled platform by name, and the admin broadcast error named Bale.

  All eight user-facing spots are now platform-neutral or describe the actual
  card-to-card flow. Deliberately kept: the Bale webhook's
  `{"note": "Bale disabled — use Telegram"}` reply, since that string is the API
  contract seen by Bale callers, and every code-level/docstring reference.

  `/status` now shows only the active platform, with a Persian label
  (`پلتفرم فعال: تلگرام`).

- 2026-09-30 | Fix: reply keyboard vanished on Telegram

  The admin panel's hard buttons were sent to the right endpoint with the right
  shape, but **`is_persistent` was missing**. Telegram hides a custom reply
  keyboard as soon as the user sends any message when that flag is absent, so
  the menu flashed up and disappeared — which reads as "never appeared". Bale
  keeps the keyboard regardless, which is why the same code worked there.

  `send_message_with_keyboard` now sends `is_persistent: true` and accepts
  optional `selective` (show only to that user, useful in groups) and
  `input_field_placeholder`. Added `remove_keyboard()` to hide the menu again.
  Six regression tests cover the flag, the shape, and that a reply keyboard is
  never serialised as an inline one.

- 2026-09-30 | Telegram parity audit — found the real cause

  Reported symptoms: no progress bar, no inline keyboards, no reply keyboard, no
  navigation, no callbacks. Audit result: **every method already exists on the
  Telegram connector** (all 12 named ones plus webhooks, Mini App and
  `remove_keyboard`). Nothing was missing, so the "implement the missing
  methods" theory could not be the cause.

  Three genuine defects were found and fixed:

  1. **`parse_mode` was never sent.** The copy in `nav.py` contains `<b>` tags
     (11 of them), so Telegram rendered them literally — every glass screen
     looked broken. Now sent as `parse_mode=HTML`, with an `escape_html()`
     helper applied to the dynamic text (usernames, plan titles) that is
     interpolated into marked-up messages, so a `<` in a plan name can no
     longer make Telegram reject the whole message.
  2. **API rejections were swallowed.** `send_message` caught every exception,
     so a rejected payload looked exactly like "the keyboard doesn't work".
     The connector now raises `PlatformConnectorError` carrying Telegram's own
     description.
  3. **No way to diagnose it.** Added `manage.py telegram_doctor`, which checks
     the switch, the token, TCP reachability, the TLS handshake, the webhook
     and the admin id — and deliberately separates "TCP open, TLS reset", the
     signature of outbound HTTPS interference.

  Run against this host, the doctor reports the actual problem:
  `tcp: reachable` but `tls: handshake failed` — Telegram's TLS is being reset
  here while Bale is reachable. That alone would produce every reported symptom,
  because nothing can be sent to Telegram at all.

- 2026-10-03 | Seven-task batch: hardening, money and the button-first bot

  1. **Template leak.** Django's `{# … #}` only strips single-line comments, so
     the multi-line one above `webapp.html`'s `json_script` was printed to every
     visitor. Collapsed to one line; `tests/test_webapp_app.py` now asserts the
     rendered page contains no raw `{#`.
  2. **Wallet top-up (new).** `TopUp` model + `TopUpService` in
     `apps/payments/topup.py`, gateways in `apps/payments/gateways.py`
     (ZarinPal v4 / IDPay, selected by `PAYMENT_GATEWAY`, keys in
     `ZARINPAL_MERCHANT_ID` / `IDPAY_API_KEY`, sandbox shared with
     `PAYMENT_SANDBOX`). The redirect target
     `/api/v1/payments/topup/callback/` never trusts the browser: it verifies
     through the gateway's own `verify` call and credits **once** (an optimistic
     `pending|receipt → paid` flip). Card-to-card receipts go through
     `[✅ تایید] / [❌ رد]` buttons (`top:ok:` / `top:no:`) decided by the owner
     or a sub-admin holding `wallet`. New `#/topup` screen in the Mini App,
     `/topup [amount]` in chat (the next photo becomes its receipt), and the
     sales window (`bot_settings.sales_open`) pauses creation.
  3. **Buttons were dead.** `apps/payments/callbacks.py` was never imported, so
     the plan-receipt `pay:ok:` buttons had no handler in production —
     `_handle_callback_query` now imports it alongside admin/files/support.
  4. **File tools + URL downloader** — password-locked PDF/ZIP/DOCX/XLSX/images
     (`pyzipper` container, honest limitation vs Word's ECMA-376), watermark,
     steganography, and `/download <url>` with an SSRF-checked streaming
     fetcher, progress bar and size cap (`apps/files/remote.py`, flag
     `URL_UPLOADER`).
  5. **RBAC / admin security** — `BotSetting` kill switches, restriction commands
     with a mandatory reason plus the owner alert, sub-admins hard-denied on
     pricing/roles/admins/deletes, per-permission toggles (`/perm_toggle`).
  6. **Button-first UX** — raw command dumps replaced with Persian button copy;
     `join_gate.py` enforces mandatory channel membership (`FORCE_JOIN`) with
     join + verify buttons and a fail-open path for platforms without
     `getChatMember`.
  7. **Units.** The Mini App labelled balances تومان while every Python model
     says ریال (`Plan.price help_text="قیمت به ریال"`); the two UI labels now
     say ریال.

  Gates: `black`, `isort`, `ruff` clean; `mypy apps config` 46 errors (baseline
  48 — three connector-method declarations on `PlatformConnector` removed the
  join-gate/webapp-button noise); **948 passed, 1 skipped** (baseline 769).

- 2026-10-04 | Super-admin commercial panel & billing system

  1. **Plans & quotas (new `apps/billing`).** Plan CRUD behind
     `/api/v1/admin/plans/` with dynamic Rial pricing, archive semantics
     (default plan and the last active plan refuse to archive) and JSON
     `quotas`/`features` on `Plan`: `file_max_mb`, `tool_uses_per_day`,
     `downloads_per_day` (0/absent = unlimited, so today's behaviour is
     untouched) plus per-plan feature flags (`url_downloader` gates
     `/download`; absent flag = allowed). Consumption is recorded
     unconditionally in `ToolUsage` and enforced at the WebApp convert view,
     the bot's `_process` (after the size gate, not on cache hits) and
     `/download` — refusals are one shared Persian wording per scope.
  2. **Coupon engine.** `Coupon`/`CouponRedemption` (percent or fixed, expiry,
     max uses, first-time-only, min purchase) with `CouponService` validating
     eligibility in Persian; `SubscriptionService.quote` consults it first
     (legacy `Discount` codes still work, ineligible codes degrade to full
     price instead of aborting). Codes are consumed **at settlement only** —
     `activate_from_payment` and the card `approve` path record one
     idempotent redemption per `(coupon, platform, user)`, so replays can
     never spend a code twice. The card-to-card purchase flow now quotes
     too (`/subscribe plan CODE` and the wallet flow warn and continue
     without a discount when the code is ineligible).
  3. **User CRM** (`apps/adminpanel/crm.py`). One screen by Telegram id or
     `@username`: balance, wallet history, subscription, top-ups, tool usage
     and past audit entries. Manual balance adjustment is signed, never zero,
     **never below zero**, and both it and gift subscriptions require a
     mandatory reason written to the now-immutable `AdminAuditLog`
     (`save()`/`delete()` raise — audit rows are append-only evidence).
  4. **Live configuration** (`apps/core/system_config.py` + `SystemConfig`
     model). Gateway section is DB → env → default: switch ZarinPal ↔ IDPay
     or card-only, rotate merchant/API keys and flip sandbox from the panel —
     effective without touching `.env` or restarting gunicorn. Partial
     updates write only the keys sent, so an untouched `.env` credential is
     never shadowed; the API returns secrets masked (`abcd•••7890`).
     Global limits (free/pro file ceilings, task timeout, API
     throughput) are range-validated and live: `roles.max_file_bytes` and
     the admin API limiter read them per call. Card rows gained a per-card
     `daily_limit` counted from today's non-rejected card top-ups.
  5. **Analytics** (`apps/analytics`). Revenue merged from paid top-ups,
     invoices and approved receipts into daily/weekly/monthly windows, with
     success ratios, ARPU (per user and per payer), live counters
     (subscriptions, pending top-ups/receipts, active coupons) and top tools
     from `ToolUsage` (PDF lock, steganography, remote downloader …), plus
     Excel-friendly CSV export (BOM) for revenue/top-ups/tools.
  6. **Security.** Every `/api/v1/admin/` route is a thin function view
     behind one `superadmin_required` guard: signed initData → owner check
     → sliding-window `api_rate_per_minute` (429) → handler; a sub-admin
     gets a flat 403 before any code runs, so pricing, gateway and role
     surfaces can never be widened by a permission list. New flags
     `FEATURE_BILLING` / `FEATURE_ANALYTICS` (default true, documented in
     `.env.example`).
  7. **Mini App.** `#/admin` became a six-tab panel (overview, plans,
     coupons, users + CRM, config, analytics) in the same vanilla-JS shell;
     every mutation posts its reason and re-renders from the API response.

  Gates: `black`, `isort`, `ruff` clean; `mypy apps config` 46 errors
  (baseline 48); `makemigrations --check` clean; **999 passed, 1 skipped**
  (baseline 948 — 51 new tests covering RBAC 403s, mandatory reasons,
  negative-balance guard, masked secrets, live limits, daily caps,
  rate-limit 429, coupon lifecycle and CSV headers).

- 2026-10-04 | Channel audit log, inline top-up approvals & error monitor

  1. **Event log (`apps/logs`, flag `FEATURE_LOGS`).** Append-only `EventLog`
     records every operational event the mission tracks: user joins and
     referral deep links, plan activation and one-time expiry (new
     `Subscription.expiry_logged`), tool usage with file name and size
     ("… processed 15MB PDF via Watermark"), quota refusals escalated to an
     abuse alert after `ABUSE_THRESHOLD=5` per day, and the financial audit
     trail (top-up attempts, receipts, wallet credits, coupon redemptions).
     Recording is flag-guarded and never raises — observability may not
     break the flow it observes.
  2. **Log channel.** A `log_channel` section of `SystemConfig` (database →
     env `ENABLE_CHANNEL_LOGS`/`LOG_CHANNEL_ID` → off) drives best-effort
     dispatch of severity-prefixed messages (`⚠️`/`🚨`) into the channel.
     The SuperAdmin Mini App `#/admin` config tab flips it and sets the id
     with a mandatory reason (audit action `logs_cfg`), or the owner simply
     forwards any post from the channel to the bot (`forward_origin` and the
     legacy `forward_from_chat` are both read) — answered in chat, owner-only,
     audited as "ثبت خودکار با فوروارد پیام کانال". A bot without posting
     rights degrades to exactly one `channel_error` event (`dispatch=false`)
     instead of a dispatch loop or a broken business flow.
  3. **Inline approvals.** Attaching a card receipt posts an inline glass
     card into the channel — `[✅ تایید و شارژ]` / `[❌ رد درخواست]` — and
     stores the card's `channel_message_id` on the top-up. Settlement from
     the channel *or* the owner's PM shares one `top:ok:`/`top:no:` handler:
     approval credits the exact amount, PM-notifies the user and rewrites the
     card in place to `✅ تایید شد توسط <admin>` / `❌ رد شد توسط <admin>`
     with the buttons removed; rejection marks `REJECTED` and alerts the
     user. Re-presses on a settled request answer with a modal alert
     (`show_alert` added to every connector's `answerCallbackQuery`) and can
     never double-credit. Only the owner or a `wallet`-permission sub-admin
     may decide — anyone else gets `شما دسترسی لازم برای این عملیات را
     ندارید.`
  4. **Error monitor (`apps/core/errors.py`, flag `FEATURE_ERROR_MONITOR`).**
     `SystemErrorLog` is fed by three layers: `ErrorCaptureMiddleware`
     (per-request trace id, stray-exception and unexplained-5xx capture with
     signal/middleware dedupe), the `got_request_exception` receiver (full
     traceback while it is still active), and explicit `record_error` hooks
     in the command router, the callback dispatcher and the webhook safety
     net — the net now wraps `_post` itself, so the Telegram/Bale `post()`
     overrides route through it and a leaked exception is persisted *and*
     still acknowledged with 200. The owner's `/health_errors` (registered
     with the admin commands while the flag is on) answers with the exact
     `✅ تمامی سیستم‌ها پایدار هستند و هیچ خطایی ثبت نشده است.` when nothing
     is recorded, otherwise a concise summary: totals, `Type ×count` groups,
     severity icons, timestamps and `source:endpoint` context.

  Gates: `black`, `isort`, `ruff` clean; `mypy apps config` 46 errors
  (baseline 46); `makemigrations --check` clean (4 new migrations:
  `core/0003_systemerrorlog`, `logs/0001_initial`,
  `payments/0005_topup_channel_message_id`,
  `subscriptions/0003_subscription_expiry_logged`); **1056 passed, 1 skipped**
  (baseline 999 — 57 new tests covering config precedence and validation,
  owner-only RBAC with mandatory reasons and audit rows, forward-to-set in
  both update shapes plus flag-off and non-owner refusals, dispatch and its
  failure degradation, the approval card lifecycle with idempotent re-presses
  and the exact denial string, every event hook, and the error record,
  middleware, signal, report and `/health_errors` paths).

- 2026-10-04 | Skills expansion, WebApp→PV file delivery, AI multi-key gateway & inline super-admin panel

  1. **Agent skills (mission §1).** The harness ships no `retriever:expand_skills`
     tool, so discovery ran through the built-in `find-skills` skill and
     `npx skills find`, which installed two user-level skills —
     `telegram-bot-builder` (webhook/inline-keyboard/media/429 patterns) and
     `telegram-webapps` (Mini App initData chain, navigation, UI) — both loaded
     into context **before any code was written**. Recorded in
     `docs/AGENT_SKILLS.md` §10; installs live in `~/.agents/skills`, not the repo.
  2. **Log-channel enablement repair.** The owner's forward now writes
     `{"channel_id": …, "enabled": True}` in a single step, so
     `ENABLE_CHANNEL_LOGS` flips on automatically (the DB section beats the env
     var) and the confirmation reads "✅ کانال لاگ ثبت و فعال شد". The `#/admin`
     card exposes an explicit switch labelled «ارسال گزارشات به کانال
     (ENABLE_CHANNEL_LOGS)» beside the channel-id input, with a hint that dispatch
     starts immediately after save (audit `detail.enabled` recorded).
  3. **File tools → Telegram PV (flag `FEATURE_FILE_PV_DELIVERY`).**
     `WebAppConvertView` no longer streams an HTTP attachment: binary results are
     pushed into the user's private chat through the connector's `sendDocument`
     port (tool summary as caption) and the browser renders the exact
     «فایل پردازش‌شده به پی‌وی تلگرام شما ارسال شد 📥» — no raw download links.
     A failed send answers a clean `502` with a Persian retry message; the
     flag-off branch keeps the legacy attachment, tagged
     `[DISABLED:FILE_PV_DELIVERY]`. The native bot path was already PV-native
     (`_send_binary → upload_file`), so both surfaces now deliver the same way.
  4. **AI gateway (`apps/ai`, flag `FEATURE_AI_GATEWAY`).** `AIKey` rows
     (provider, masked key, model, `rate_limited_until`, `last_used_at`,
     `fail_count`) feed an LRU failover router: a 429/quota answer cools that key
     for 60 s and the next key answers seamlessly; a dead credential is skipped
     without cooldown and nothing ever auto-deactivates — the admin owns `active`.
     Zero rows falls back to the env `AI_API_KEY`; the flag-off branch is a
     pass-through to legacy `AIService()`. `/ask`, `/summarize`, `/translate` and
     the Mini App ask all route through it, and the gateway never touches
     `ChatService` — conversation context is keyed by user, not by key, so
     rotating keys cannot wipe a thread. CRUD lives in
     `/api/v1/admin/ai/keys[/update]/` (owner-only, mandatory reason, audit
     `ai_key_*`, masked responses only) plus a `🤖 کلیدهای AI` card in `#/admin`.
  5. **Native inline super-admin panel (flag `FEATURE_ADMIN_INLINE`).** `/admin`
     now answers the owner with six glass buttons — 📊 آمار و گزارشات مالی
     (revenue, ARPU, conversions), 💳 مدیریت درگاه‌ها و کارت‌ها (زرین‌پال/آیدی‌پی/قطع
     + کارت به کارت), 🤖 مدیریت کلیدهای AI (masked list, toggle/delete/add via
     prompt), 👥 مدیریت کاربران و CRM (search prompt, ±۵۰٬۰۰۰ شارژ, هدیه ۷ روز),
     🩺 سلامت سیستم و خطاها (`format_health_report` + `[🧹 پاک‌سازی لاگ‌ها]`),
     📢 تنظیمات کانال لاگ (toggle + set-id prompt) — navigation edits the message
     in place and every screen ends with `[◀️ بازگشت]`. Every `adm:` press is
     owner-only (`rbac.DENIED` with `show_alert=True` *before* any routing) and
     every mutation lands in the audit log with a fixed Persian reason; sub-admins
     and flag-off runs keep the byte-identical legacy reply keyboard (two legacy
     tests now pin `ADMIN_INLINE=False`). The three prompts (AI key / user id /
     channel id) are consumed by an owner-only hook in `_handle_webhook_text`.

  Gates: `black`, `isort`, `ruff` clean; `mypy apps config` 47 errors (baseline
  46, cap 48); `makemigrations --check` clean (1 new migration
  `ai/0001_initial`); **1096 passed, 1 skipped** (baseline 1056 — 40 new tests:
  16 gateway/CRUD + context-preservation, 22 panel RBAC/sections/prompts, 2
  WebApp PV-delivery). A pre-existing flake was fixed on the way: the image→PDF
  parity test now normalises the second-granularity `/CreationDate` both renders
  stamp, so a second-boundary race can no longer fail the suite.

- 2026-10-04 | MENU_V2 role keyboards, user dashboards & single-panel lifecycle

  1. **Role-based reply keyboard (flag `FEATURE_MENU_V2`).** `/start` now sends
     the five product keys — 🤖 ابزارهای هوش مصنوعی / 💳 کیف پول من / 📦 خرید
     اشتراک و پلن‌ها / 📩 پشتیبانی و ثبت تیکت / 👤 حساب کاربری — plus a sixth
     `⚙️ پنل مدیریت ارشد` row only for admins (dynamic RBAC through
     `AdminService.is_admin`: main admin or active sub-admin record).
     `menu_keyboard_for` / `menu_intro` pick the layout and text, `menu.py`
     routes every label of **both** keyboard generations so a stale keyboard
     keeps navigating, and the new `is_reply_key_label` (menu labels ∪
     permission-key labels) feeds the retire branch of the text router. Regular
     users never see admin content; ⚙️ always routes to
     `apps.adminpanel.commands.handle_admin` (owner → glass panel, sub-admin →
     the legacy menu).
  2. **User dashboards (flag `FEATURE_USER_DASHBOARDS`, new
     `apps/bridge/dashboard.py`).** 💳 renders balance, the latest transactions
     and quick top-up amounts (100k/200k/500k ریال); 📦 renders subscription
     status, wallet balance and one `user:plan:<code>` button per tier with a
     balance pre-check — enough balance offers «💳 پرداخت از کیف پول» (+ کارت به
     کارت), a short balance offers «⬆️ شارژ کیف پول و خرید» first, a free tier
     offers «✅ فعال‌سازی رایگان». `user:buy:` withdraws and activates inside one
     `transaction.atomic()` (a `WalletError` rolls back — refund-by-rollback),
     the sales gate mirrors `/subscribe`, and 📩 retires the parent menu before
     opening the clean ticket prompt. Flag-off keeps the legacy
     `handle_wallet` / `handle_plans` bodies tagged
     `[DISABLED:USER_DASHBOARDS]`.
  3. **Single-active-panel lifecycle (flag `FEATURE_PANEL_LIFECYCLE`,
     `apps/bridge/uistate.py` + `UIState`, migration `bridge/0004_uistate`).**
     Rule A — a reply-key press deletes `last_active_inline_msg_id` before the
     new screen goes out (retire-on-label branch in `_handle_webhook_text`).
     Rule B — every inline screen ends with `❌ بستن` (`with_close()` in all 14
     screen builders plus the panel's own row): `user:close` / `adm:close`
     answer the press, delete the message and clear the FSM row; a platform
     that cannot delete (Bale) or the flag-off branch falls back to stripping
     the buttons, exactly as before. Rule C — `/ask`, `/summarize` and
     `/translate` show a transient «⏳ در حال پردازش با هوش مصنوعی…» line via
     `send_message_with_id` and remove it in `finally`; screens record into
     `UIState` through `remember_render`, while AI answers (no close button)
     deliberately stay unrecorded. File/convert pickers now *delete* their
     parent menu instead of stripping it.

  Gates: `black`, `isort`, `ruff` clean; `mypy apps config` 47 errors
  (baseline 47, cap 48); `makemigrations --check` clean (1 new migration
  `bridge/0004_uistate`); **1146 passed, 1 skipped** (baseline 1096 — 50 new
  tests: 16 menu-v2 rows/routing/start, 21 dashboard
  wallet/plans/checkout/purchase/top-up/support/flag-off, 13 lifecycle
  record/retire/close/status/fallbacks; 6 pinned tests updated for the new
  delete-instead-of-strip behaviour and the close rows).

---

## Step 8 — Security Core & Universal File Suite (2026-10-05)

**Actions**

Four flags registered in `config/feature_flags.py` (`MENU_V2`, `RATE_LIMITING`,
`AI_QUOTAS`, `WEBHOOK_STRICT`, `FILE_TOOLS_SUITE`) and documented in `.env.example:101-120`
with their tunables.

  1. **Role-based reply keyboard (`MENU_V2`)** — `menu_keyboard_for(user_id, platform)`
     in `apps/bridge/keyboards.py` renders the persistent `ReplyKeyboardMarkup`
     (`resize_keyboard=True`): row 1 `🛠️ ابزارهای هوش مصنوعی و فایل`, row 2
     `💳 کیف پول من` / `📦 خرید اشتراک & پلن‌ها`, row 3 `📩 پشتیبانی و تیکت` /
     `👤 حساب کاربری`. The owner (`<PLATFORM>_ADMIN_USER_ID`) gets the exclusive
     top row `⚙️ پنل مدیریت ارشد`; `menu_labels()` keeps the retired labels so old
     keyboards still navigate and support's `is_navigation` still recognises them.
  2. **Sliding-window rate limiting (`apps/core/ratelimit.py`)** — three scopes
     (`webhook` / `ai` / `file`), each resolved from settings windows
     (`RATE_LIMIT_PER_MIN`, `RATE_LIMIT_PER_HOUR`, `AI_RATE_LIMIT_PER_MIN`,
     `FILE_RATE_LIMIT_PER_MIN`). A refused call answers the single notice
     «⚠️ تعداد درخواست‌های شما بیش از حد مجاز است. لطفاً چند لحظه صبر کنید.»
     de-duplicated by a 60 s cooldown per key; the owner is exempt and payments
     are never throttled. Wired at the webhook (`_throttle`), the AI gateway and
     both file-tool entry points.
  3. **AI token accounting & quotas (`apps/ai/usage.py`, migration
     `ai/0002_aiusage`)** — `record()` persists the provider's exact
     `prompt_tokens` / `completion_tokens` on every gateway call;
     `ensure_quota()` enforces the daily and monthly budget of the subscription
     tier (plan quotas, else `AI_TOKENS_PER_{DAY,MONTH}_{FREE,PAID}`; `0` = unlimited)
     and raises `AIQuotaError`. `admin_stats()` feeds the `#/admin` Stats section.
  4. **Strict webhook errors (`classify_webhook_error` + `_strict_response`)** —
     client errors (bad JSON, `SuspiciousOperation`, `ValidationError`, 4xx DRF)
     answer `400`; transient DB/service failures (`OperationalError`,
     `InterfaceError`, `TimeoutError`, `ConnectionError`, httpx timeouts, 502/503/504)
     answer `503` with `Retry-After` so the platform redelivers instead of dropping
     the update; anything else stays `200` so a bug can never spin the retry loop.
  5. **Universal file suite (`apps/files/converters.py`, `special.py`, `executor.py`)** —
     the converter now spans `docx`/`xlsx`/`pptx`/`txt`/`md`/`csv` plus the image
     (`png`/`jpg`/`webp`) and audio (`mp3`/`ogg`/`wav`) targets; new
     `corrupt` (ابزار خراب‌کننده فایل — rewrites the header so the file is safely
     unopenable) and `repair` (ابزار ترمیم فایل — rebuilds the `%PDF` header,
     trims the trailer, then lets pikepdf/pypdf reconstruct the xref, with a
     `zipfile` re-pack fallback for damaged archives). `executor.run_tool()` runs
     each action in a thread pool with a hard timeout. `pdf_lock` / `pdf_unlock`
     are wired through the existing `NEEDS_ARGUMENT` password prompt, and every
     tool/convert press calls `retire_message()` so the parent inline menu is
     deleted (Zero-Clutter policy).

**Verification**

- `pytest -p no:randomly` → **EXIT=0, 1241 collected, 1 skipped** (baseline 1146 —
  new suites: `tests/test_rate_limiting.py`, `tests/test_ai_quotas.py`,
  `tests/test_webhook_errors.py`, `tests/files/test_file_tools_suite.py`).
- `mypy apps config` → 48 errors, **zero regressions** (baseline 47 measured in a
  `git worktree` of `HEAD`; diffed error-by-error, the extra one is a pre-existing
  error whose line shifted). Fixed the 5 that *were* new: the `_int()` coercion in
  `ai/usage.py`, the `run_tool` return cast in `files/commands.py`, the
  `ZipFile` ignore code in `files/services.py`, and stale `type: ignore` comments
  in `files/converters.py` / `files/special.py`.
- `black --check .` → 295 files unchanged; `ruff check .` → all checks passed.
- `makemigrations --check --dry-run` → `No changes detected` (2 new migrations:
  `ai/0002_aiusage`, `files/0008_alter_uploadedfile_action`).
- Runtime probes (beyond the unit tests): corrupt→repair round-trip verified with
  real `reportlab`/`pypdf` (corrupted file raises `PdfStreamError`, repaired file
  opens again); `pdf`→`docx`/`xlsx`/`pptx`/`txt` conversion verified; the sliding
  window verified for all three scopes; daily and monthly quotas both verified to
  raise `AIQuotaError` at their thresholds; the three-way webhook classifier
  verified against all 8 representative exception types; the owner keyboard row
  verified present for the real owner id and absent for a normal user.

---

## Step 9 — Dynamic Service Toggles & Strict Visibility (2026-10-05)

**Release**: `73e0dda` feat(security) + `125cf5b` feat(ui) — pushed to `origin/main`.

**Actions**

1. **`SERVICE_TOGGLES` — strict visibility policy.** A switched-off service is
   *removed from the rendered markup*, never shown as a dead button and never
   answered with an "access denied" popup. New runtime switches
   `AI_ENABLED` / `FILE_TOOLS_ENABLED` / `PAYMENTS_ENABLED` live in
   `apps/core/bot_settings.py` (default `on`, so a fresh install is unchanged);
   `prune_rows()` / `prune_inline()` in `apps/bridge/keyboards.py` drop the
   affected reply-keyboard rows and inline buttons and discard any row that lost
   every button, so the grid never renders ragged. The combined
   `🛠️ ابزارهای هوش مصنوعی و فایل` row survives while *either* AI or files is on
   and disappears only when both are hidden.
2. **`BOT_ENABLED` — owner-exclusive kill switch.** Rendered in the admin panel
   only for the main owner (`_is_owner` → `is_main_admin`); lower-tier admins
   never have the button rendered. `bot_enabled()` exposes the switch and the
   default maintenance notice is now the wording the spec mandates:
   «⚠️ ربات در حال حاضر جهت به‌روزرسانی سیستم موقتاً از دسترس خارج است.»
   Non-owners receive exactly that notice while the owner keeps full access.
3. **Owner exemption.** `service_visible()` keeps every button visible for the
   owner, otherwise a hidden service could never be restored from the panel. The
   spec layout (3 rows, two paired) is preserved whenever nothing is hidden.
4. **Lightweight processing.** No redundant local OCR engine was added — the
   existing single Tesseract path is unchanged. Vision transcription now routes
   through the core AI gateway (`apps.ai.services.chat`) instead of the legacy
   single-key service, so it shares key rotation, rate limiting and token
   accounting like every other AI call, with a graceful legacy fallback.

**Verification**

- `pytest -p no:randomly` → **EXIT=0, 1264 collected, 1 skipped** (23 new tests
  in `tests/test_service_toggles.py`: switch defaults, reply-keyboard hiding,
  inline hiding, owner exemption, panel switch RBAC, flag-off restoration).
- `mypy apps config` → 49 errors, **zero regressions** (diffed against the
  baseline captured in a `git worktree` of `HEAD`).
- `black --check .` → 296 files unchanged; `ruff check .` → all checks passed.
- `makemigrations --check --dry-run` → `No changes detected`.

## Step 10 — Support Routing, Greetings, Profile & WebApp Sync (2026-10-05)

**Release**: `2b2f1e2` feat(ux) + `9974f34` feat(admin) — pushed to `origin/main`.

**Actions**

1. **Support reply fix (the reported defect).** The `💬 پاسخ` state machine was
   stored in a process-global dict while gunicorn runs **three** workers, so the
   button press was armed in one process and the typed answer arrived in another
   where the state was unknown — the answer silently fell through as ordinary
   chat. The marker is now persisted (`PendingComposer`, migration
   `support/0002`) and shared by every worker; the dict remains only as a
   fallback for an un-migrated table. Verified by clearing the in-memory dict
   and still reading the state back.
2. **Professional acknowledgement** replaces «✅ پیامت به ادمین رسید.» with the
   exact mandated notice.
3. **Targeted routing** behind the `routing_to_specific_admins` switch, **off by
   default** (every ticket reaches the owner). When on, the user picks the owner
   or a specific admin; the typed text is parked in the pending marker so nothing
   written before the choice is lost. `SupportTicket.assigned_to` records it.
4. **Role-based greetings** (`greeting_for`): owner «درود و خوش‌آمدید پادشاه من! 👑»,
   admin «درود و خوش‌آمدید ادمین گرامی 🌹», and a regular-user introduction that
   explains the capabilities through **buttons only** — asserted to contain no
   `/start` or `/help`.
5. **Profile card** (`apps/users/profile.py`): id, username, role, registration
   date, today, active subscription and expiry, wallet balance, redeemed codes,
   loyalty points and monthly tokens — all read live so the bot and WebApp views
   cannot drift. Loyalty points are derived from real coupon redemptions rather
   than invented.
6. **Mandatory channel** (`MANDATORY_CHANNEL_SUBSCRIBE`): the join gate now reads
   its channel from the owner-configurable `mandatory_channel_username` setting
   (`FORCE_JOIN_CHANNELS` stays as a fallback) and the gate refuses to enable
   with no channel configured. Verify button relabelled «🔄 بررسی عضویت».
7. **WebApp history sync** (`apps/bridge/history.py`): «🔄 همگام‌سازی و مشاهده
   تاریخچه چت وب‌اپ» renders the stored history as **one collapsible message**
   with «🗑️ حذف از صفحه» and auto-deletes the preview after 10 minutes. Purging
   removes only the chat message — `purge_user_history()` is the sole function
   that deletes stored rows, reachable solely through the audited admin endpoint.
8. **Admin mirroring + audit**: one broadcast service (`apps/adminpanel/
   broadcast.py`) behind the command, the panel and the WebApp, reaching the
   union of every known user (chat/files/wallet/payments/subscriptions) and
   audited; `/api/v1/admin/settings/` reads and writes the same `bot_settings`
   rows the panel writes. The global bot kill switch is intentionally
   read-only over HTTP — parking the whole bot from a browser tab is too easy to
   do by accident.

**Verification**

- `pytest -p no:randomly` → **EXIT=0, 1292 collected, 1 skipped** (31 new tests
  in `tests/test_ux_features.py`).
- `mypy apps config` → 49 errors, **zero regressions** (baseline 49 measured in a
  `git worktree` of `HEAD`, diffed error-by-error).
- `black --check .` → 302 files unchanged; `ruff check .` → all checks passed.
- `makemigrations --check --dry-run` → `No changes detected`.

**Deployment — blocked again, still no target**

`origin/main` is up to date, but the VPS deployment could not run: the
workspace still contains **no deployment target** (`~/.ssh/known_hosts` holds
only `github.com`, `hamgit.ir` and a pinggy tunnel; no `~/.ssh/config`, no
`root@host` or `DEPLOY_HOST` anywhere; `scripts/deploy.sh` takes a *domain*).
To finish: `./scripts/deploy.sh your-domain.com`, or on the server
`manage.py migrate --noinput && systemctl restart nodia-bot`.

## Step 11 — PDF password state flow, real-file E2E suite & FREE_TIER menus (2026-10-05)

**Actions**

1. **PDF password prompt loop — fixed at the state machine.**
   `NEEDS_ARGUMENT` tools (`pdf_lock`, `pdf_unlock`, `archive_lock`,
   `archive_unlock`, `resize`, the watermarks, the page ranges, `steg_hide`)
   used to ask for their **detail first**. Pressing «🔐 رمزگذاری» with no file
   armed `stage=needle` and asked for a password; the upload that followed was
   popped by `handle_document()` and run with an empty password, the tool
   failed with «رمز عبور را بفرستید», and the state was destroyed — so the next
   typed password was orphaned and the prompt repeated forever. The order is
   now **file → detail → result**, both ways round:
   * **no file yet** → `_file_hint()` asks for the upload, `handle_document()`
     parks it (new `STAGE_ARGUMENT`) and asks for the detail;
   * **file already stored** → the detail is asked immediately and the run
     happens on the next message.
   The new stage also survives a *second* upload arriving in place of the
   password (the old file is replaced and the prompt repeats instead of a
   blind failing run), and a receipt that expired in between re-requests the
   upload rather than running on nothing. Verified by tracing all three steps
   of Scenario A end-to-end: file prompt → password prompt → `protected.pdf`
   delivered, pending store empty, no re-prompt.
2. **Real end-to-end file suite** (`tests/files/test_e2e_real_files.py`).
   Nothing below the platform boundary is mocked: fixtures build genuine files
   on disk with ReportLab/Pillow/python-docx (searchable PDF, PDF encrypted
   with `1234`, multi-page PDF, `.jpg`/`.png` carrying Persian text, `.docx`,
   `.txt`, a real PDF produced by the image pipeline) and drive the **real**
   handlers. Covers both orderings of the password flow, PDF lock/unlock
   asserted on the produced bytes (`PdfReader(...).is_encrypted`), image→PDF
   with no `Stream ended unexpectedly`, Persian OCR returning a UTF-8 `.txt`
   **with BOM** (`\xef\xbb\xbf`), and Merge / Split / Compress / ZIP / Repair /
   Corruptor completing cleanly — every assertion runs against the bytes the
   connector actually received.
3. **`FREE_TIER` flag** (`config/feature_flags.py`, default `false`). While it
   is on, **no AI button renders in any menu, owner included**: chat, summary,
   translate, reset, both AI screens (`nav:ai`, `nav:ai_tools`) and the
   vision/OCR tools (`act:f:ocr`). Implemented once in
   `apps/bridge/keyboards.py` — `_AI_CALLBACK_PREFIXES` + `ai_buttons_hidden()`
   + `drop_ai_buttons()`, applied inside `prune_inline()`, called directly by
   the keyboards that do not otherwise prune (`ai_ikb`, `ai_answer_ikb`,
   `files_ikb`, `file_convert_ikb`), inside `_service_shown()` for the AI
   category row and inside `_service_of()` so the combined reply row stops
   being owned by AI. Unlike the runtime `AI_ENABLED` switch it has **no owner
   exemption** and does **not** depend on `SERVICE_TOGGLES`; the `/ask`-style
   commands themselves are untouched. Documented in `.env.example` and
   `docs/FINAL_REPORT.md`.
4. **`docs/menu-v2.md`** — the button → command reference that was missing:
   the dispatch rules (`act:` / `nav:` / `user:close`), the TOOLS parent, and
   exact row-by-row tables for **both** AI screens («صفحه ابزارها و دستیار
   هوش مصنوعی (AI Studio)» and «صفحه هوش مصنوعی»), each `callback_data`
   mapped to the command it ends up running, plus the `FREE_TIER` hiding table.

**Verification**

- `pytest -p no:randomly` → **EXIT=0, 1413 passed, 1 skipped** (28 new real-file
  tests + 29 new `FREE_TIER` menu tests).
- `mypy apps config` → 50 errors, **zero regressions** (baseline 50 measured by
  stashing this change; the two in `apps/files/commands.py` are the pre-existing
  `FileAction.MERGE` tuple-vs-str notes).
- `black --check .` → 309 files unchanged; `ruff check .` → all checks passed;
  `isort --check-only .` → clean.
- `makemigrations --check --dry-run` → `No changes detected`.

## Step 12 — Admin/Owner and card-payment repair (2026-11-03)

**Actions**

- Unified owner/admin checks for payment commands and callbacks through
  `AdminAuth`; kept admin management owner-only and audited mutations.
- Added platform scoping and transactional locking to queued admin approvals,
  plan payment decisions, and wallet top-up decisions.
- Fixed receipt handling for Telegram photos and image documents: pending state
  is retained through download failures, receipt persistence precedes transport,
  actual receipt attachments reach authorized administrators, and failed
  notifications have retryable pending state.
- Added regression coverage for media variants, actual attachment payloads,
  missing recipients, notification retries, callback authorization, rollback,
  duplicate/concurrent approval, and user/admin outcomes.

**Verification**

- Focused admin/payment/webhook suites passed.
- Full suite completed with one root-permission-specific failure in the
  existing cache permission test; no application regression failures remained.
- Temporary isolated environment received `openpyxl`, `python-pptx`, and
  Tesseract language packages for broader checks; repository and production
dependencies were not changed.

## Step 13 — Free file processing and upload limits (2026-11-03)

**Actions**

- Removed the WebApp's premium-upgrade requirement for basic file processing;
  ordinary users receive the free file-processing path without special status or
  AI entitlement.
- Set the centralized basic upload default to 10 MiB and reused the existing
  owner-managed `service_limits.max_file_bytes_free` configuration/API.
- Added bilingual oversized-file messages, safe handling for invalid declared
  size metadata, pre-download checks, downloaded-byte checks before temporary
  parking, and bounded Telegram streaming.
- Updated WebApp copy and regression tests for ordinary access, exact/over-limit
  sizes, runtime configuration, malformed metadata, connector enforcement, and
  cleanup behavior.

**Verification**

- Focused file, WebApp, Telegram connector, and cleanup suites passed.
- Full-suite status remains one environment-specific root-permission failure in
  `test_prompt_store_handles_cache_permission_failure_gracefully`; no file or
  WebApp regression failures were observed.

## Step 14 — Admin permission defaults and owner boundary (2026-11-04)

**Changes:** Centralized admin permissions and added nullable owner overrides
with migration backfill from recorded admin audit decisions. Ordinary admins
without explicit owner decisions receive the operational permission defaults;
explicit disabled permissions remain disabled through profile edits,
reactivation, and initialization. Owner-only bot/global controls, platform and
channel settings, administrator management, global sales, broadcast, audit
activity, and tool-usage history are denied by server-side checks. Payment
decisions use `payments.manage`, preserve existing transaction workflows, and
are scoped to the active platform.

**Verification:** Focused permission tests: 28 passed. Combined relevant admin,
payment, logging, frontend, and support suites: 571 passed, 22 existing
multiprocessing deprecation warnings. Django `check` passed with the existing
Bale-disabled warning; `makemigrations --check --dry-run` found no drift.
Focused Ruff, Black, isort, and mypy checks passed. Broader Ruff/format checks
still report pre-existing findings in legacy regions of touched files; no
unrelated formatting cleanup was applied. No production migration/deployment,
restart, real notification/payment, commit, or push was performed.
