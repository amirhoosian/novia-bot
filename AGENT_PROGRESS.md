# AGENT_PROGRESS.md

Repository: `~/Documents/projects/novia-bot`

Progress tracker for the NOVIA recovery + feature implementation session.

## Status

- **Branch:** `main` (tracking `origin/main`)
- **Git state:** Existing user changes preserved; the current admin-permission
  repair is uncommitted and includes unrelated pre-existing untracked files.
- **Session outcome:** Admin permission defaults, owner overrides, payment
  review authorization, and owner-only boundaries repaired and verified.
- **Last verified:** Session 13 — 571 relevant tests passed; Django checks and
  migration drift checks passed with the existing Bale-disabled warning.

## Session 8 Prompt Store Hardening

### Changes to `apps/adminpanel/admin_panel.py`

**1. File-backed prompt store with POSIX file locking (`flock`)**
- Replaced in-memory `_PROMPTS` dict with Django's `FileBasedCache` + POSIX `fcntl.flock` for atomic cross-worker `_take_prompt()`
- Lock directory: `PROMPT_CACHE_DIR/.locks/` (created automatically with mode 0o700)
- Lock acquisition with 5-second timeout, exponential backoff
- Lock files named by SHA-256 hash of cache key (avoids filesystem issues)

**2. Comprehensive logging for cache operations**
- `_arm_prompt`: logs success at DEBUG, raises + logs exception on failure
- `_take_prompt`: logs consume at DEBUG, lock failure at WARNING, cache errors at ERROR
- `has_prompt`: returns `False` on cache errors, logs WARNING
- `clear_all`: logs WARNING on cleanup failure
- `_get_prompt_token`: logs WARNING on peek failure

**3. Error handling**
- Write operations (`_arm_prompt`, `_take_prompt` delete) raise on cache failure — caller sees the error
- Read operations (`has_prompt`, `_get_prompt_token`, `_take_prompt` get) return `False`/`None` gracefully on failure, log WARNING
- Lock acquisition failures return `None`/`False` and log WARNING

**4. Directory initialization**
- `_ensure_dirs()` creates cache and lock dirs with mode 0o700 on module load
- `clear_all()` recreates dirs with secure permissions

**5. Documentation of limitations**
- Added explicit comment: file locking provides best-effort atomicity on local filesystems; on NFS/network FS, flock may not be reliable; for strict atomicity, use Redis/database backend

**6. Bug 1 fix preserved**
- `handle_callback`: `if not token.startswith("users") and not token.startswith("u:"):` — prevents wrong "search cancelled" message when navigating within user section

### Changes to `tests/test_admin_apanel.py`

**New regression tests (5):**
1. `test_take_prompt_atomicity_across_processes` — 10 workers race to consume one prompt; exactly 1 succeeds
2. `test_prompt_store_rearms_after_validation_error_ai` — validates AI enable flow re-arm after validation error
3. `test_prompt_store_rearms_after_validation_error_file` — validates file enable flow re-arm after validation error
4. `test_prompt_store_handles_cache_permission_failure_gracefully` — read-only cache dir: write raises, reads return gracefully
5. `test_prompt_lock_prevents_concurrent_consumption` — barrier-synchronized 10-worker race; exactly 1 gets token

**Existing regression tests updated:**
- `test_prompt_rearmed_after_ai_enable_validation_error` / `..._file` — use new `_get_prompt_token()` helper

### Tests

All tests passing:
```
tests/test_admin_apanel.py:       37 passed (5 new hardening tests)
tests/test_admin_domain.py:       33 passed
tests/test_special_ai.py:         13 passed
tests/test_file_limits.py:         8 passed
tests/test_admin_auth.py:         15 passed
Full regression suite:           1624 passed, 1 skipped
```

Django System Checks: PASSED (1 warning: nodia.W001.platforms-disabled)

### Concurrency Guarantee

**Achieved:** Best-effort atomic consume via POSIX `fcntl.flock` on local filesystems.
- **Tested:** 10-worker concurrent take on pre-armed prompt → exactly 1 success
- **Tested:** 10-worker barrier-synchronized race → exactly 1 success
- **Limitation:** On NFS or network filesystems where `flock` is not reliable, atomicity is not guaranteed. For production deployments requiring strict atomicity, a Redis or database-backed store is recommended.

### Files Modified This Session

- `apps/adminpanel/admin_panel.py` — File-backed prompt store with locking, logging, error handling
- `tests/test_admin_apanel.py` — 5 new hardening tests, 2 updated regression tests

### Final Git Status

```
 M apps/adminpanel/admin_panel.py
 M tests/test_admin_apanel.py
?? AGENT_PROGRESS.md
?? apps/ai/usage.py.backup
?? temp_fix_domain2.py
```

- Modified: 2 tracked files (admin panel hardening + regression tests)
- Unrelated untracked: 3 files preserved (progress doc, backup, temp file)
- No migrations, deployments, or destructive operations

## Session 9 — Web App loading-stuck + admin-role debugging

**Confirmed root cause (production `a.qentrixx.shop`):** nginx site config
`/etc/nginx/sites-available/a.qentrixx.shop` had **no `location /api/`** block
(only `/webapp/`, `/static/`, `/media/`). Every SPA call to
`/api/v1/webapp/...` returned nginx **404** and never reached Django.
- Loading stuck → `refreshState()` POST `/state/` → 404 → early return →
  `paintHeader()` never ran → header stayed "در حال بارگذاری…".
- Admin wrong → `loadAdminPermissions()` GET `/permissions/` → 404 → fell
  back to `{role:"free", is_owner:false}`.
- Verified Django was healthy: direct-to-gunicorn (`127.0.0.1:8001`) returned
  proper JSON; owner resolved to `role:"owner"`, `is_owner:true`,
  `is_staff:true`. Sibling domains use `location /` (which is why they worked).

**Changes made (local repo, verified):**
- `apps/bridge/templates/bridge/webapp_js.html`: bootstrap now has a 15s
  AbortController deadline, `.catch()`, and `showBootError()` that renders a
  recoverable error card with a `[تلاش مجدد]` retry button (re-runs `boot()`),
  so the shell never hangs on the loading skeleton.
- `tests/test_webapp_bootstrap.py` (new): 8 regression tests for loading-state
  wiring, initData auth, owner/staff role resolution, and ordinary-user
  admin-API restriction.

**Verification:** `tests/test_webapp_bootstrap.py` 8 passed; webapp+admin
regression (`test_webapp_app`, `test_webapp_and_userinfo`, `test_webapp`,
`test_admin_frontend`, `test_admin_webapp`) all passed; `manage.py check`
clean (pre-existing platform-disabled warning only); `makemigrations --check`
no changes; ruff/black/isort clean; `node --check` on the extracted SPA JS OK.

**Blocked / next action:** the nginx fix needs sudo (password) which the
non-interactive SSH session cannot supply. A ready, verified config is staged
at `/home/amir/a.qentrixx.shop.fixed` on the server (adds only
`location /api/ { proxy_pass http://127.0.0.1:8001; ... }`, mirroring
`/webapp/`). Next action: as root, back up the current file, install the
staged one, `nginx -t`, then `systemctl reload nginx`, and confirm
`https://a.qentrixx.shop/api/v1/webapp/state/` no longer returns 404.
The frontend fix also needs a deploy (bot service restart) to reach
production, which requires explicit authorization.

## Session 10 — Production readiness audit

**Completed:** Created `PRODUCTION_READINESS_AUDIT.md` as an evidence-based
audit deliverable. No application code, migrations, production state, services,
feature flags, commits, or remote systems were changed.

**Decision:** **NO-GO for unrestricted production operation.** Key blockers
documented in the report include fail-open webhook authentication, non-atomic
gateway settlement, unbounded ZIP expansion, redirect-time SSRF exposure,
unsafe production defaults, non-fail-closed HTTPS deployment, undeclared office
converter dependencies, and unavailable OCR system dependencies.

**Verification recorded:** Django checks passed with the existing
`nodia.W001.platforms-disabled` warning; local migration checks were clean;
focused tests passed; the isolated full suite had 21 failures and 1 error;
Ruff/Black/isort/mypy and pip-audit findings are recorded with their limits.
Production infrastructure, backups, monitoring, TLS, and recovery remain
**NOT VERIFIED** because no production target or privileged access was
available.

## Session 11 — Admin/Owner and card-payment repair

**Completed:** Refactored the shared admin/payment boundaries and fixed the
card-to-card receipt workflow without migrations or production actions.

**Admin/Owner changes:** Owner-only admin management is enforced through the
shared authorization/domain services; admin changes are audited; queued approval
callbacks are platform-scoped, owner-authorized, locked, and leave requests
pending when execution fails. Payment commands/callbacks now use granular
server-side permissions, with platform-scoped request reads and safe malformed
callback handling.

**Payment changes:** Telegram photos and image documents retain pending state
until download/persistence succeeds. Wallet and plan receipts are persisted
before notification, actual attachments are sent to owner/authorized admins,
notification failures are logged with retryable pending state, user messages do
not falsely claim administrator delivery, and approval/credit paths are atomic
and single-winner. Receipt timestamps, request IDs, amounts, user details, and
approve/reject actions are included in notices.

**Verification:** Focused and affected broader suites passed. The full suite has
one environment-specific failure: a cache permission test cannot observe mode
`0555` denial while running as root. Temporary audit-environment dependencies
for XLSX/PPTX and Tesseract were installed outside the repository for broader
verification. No deploy, restart, real Telegram message, payment, migration,
commit, or push was performed.

## Session 12 — Free file processing and upload limits

**Completed:** Basic offline file processing is available to ordinary users
without premium subscriptions, Special User status, AI access, or manual admin
approval. Existing authentication, service toggles, and per-user rate limits
remain active.

**File limits:** The centralized basic limit is 10 MiB by default and is
owner-configurable through the existing `service_limits.max_file_bytes_free`
setting/API. Premium/elevated ceilings remain separate. Telegram declared-size
metadata is validated safely, downloaded bytes are rechecked before temporary
parking, and Telegram streaming stops at the configured ceiling when supported.
Oversize messages include Persian and English maximum-size wording.

**Verification:** File-limit, file-command, cleanup, Telegram connector, WebApp,
and broader file tests passed during this session. The full suite retains the
pre-existing root-only cache-permission failure documented above. No migration,
deployment, restart, production change, commit, or push was performed.

## Session 13 — Admin permission audit and repair (2026-11-04)

**Permission model:** Centralized the ordinary permission catalog and
owner-only actions. New and existing admins without an owner decision receive
the operational defaults. Nullable `AdminUser.permission_overrides` records
explicit true/false owner choices; migration `0003_permission_overrides`
backfills historical decisions from admin audit rows and leaves unspecified
records on defaults. Owner identity remains tied to the configured platform
owner id.

**Boundary repairs:** Admin management, global settings/status, channel and
platform controls, global sales, broadcast, audit activity, and tool history
are owner-only at server-side entry points. Basic permitted stats remain
available to ordinary admins, but `top_tools` is omitted. Owner-only commands
deny incomplete/manual invocations before returning usage or global state.
Payment review uses `payments.manage` at command and service layers, retains
atomic state/credit handling, and scopes decisions to the active platform.

**Verification:** Five focused permission modules passed (28 tests), including
defaults, override persistence/reactivation, historical migration backfill,
crafted API/callback/command denial, payment approval/rejection/duplicate
protection, and cross-platform isolation. The broader related admin, payment,
logging, frontend, and support suites passed (571 tests; 22 existing
multiprocessing deprecation warnings). Django checks passed with the existing
`nodia.W001.platforms-disabled` warning; `makemigrations --check --dry-run`
reported no drift. Focused Ruff, Black, isort, and permission-module mypy
checks passed. Full changed-file Ruff/format checks still report pre-existing
lint/format findings in legacy sections of `domain.py`, `test_admin_apanel.py`,
and `test_admin_webapp.py`; those unrelated sections were not reformatted.
No production migration, deployment, restart, real notification/payment,
commit, or push was performed. Unrelated untracked `apps/ai/usage.py.backup`
and `temp_fix_domain2.py` were preserved.

## Session 14 — Telegram receipts and complete admin defaults

**Permission policy:** The complete existing ordinary-admin catalog is the
eight keys `users.view`, `users.manage`, `users.message`, `wallet.view`,
`wallet.adjust`, `payments.view`, `payments.manage`, and `products.view`.
Statistics were moved out of that catalog and are owner-only. Legacy menu
sections now derive from effective granular permissions, including payments.
Non-empty admin-add payloads that normalize to no standard permission are
refused instead of falling back to full defaults. Existing empty
`admin_added` audit rows still resolve to defaults; `admin_perms: []` remains
an explicit all-disabled override.

**Telegram payments:** `/topup <amount>` now reads the same active card
configuration as the Mini App, validates the card number and holder, displays
the exact amount and transfer directions, and sets receipt-pending state only
after sending the instructions. Receipt downloads use Telegram's incoming
photo/document MIME metadata (not the download response's CDN MIME), enforce
the declared/download size limit, verify the actual image bytes, and accept
JPEG/PNG documents and Telegram photos. Invalid media keeps the request
pending; storing a receipt does not credit the wallet. Authorized reviewers
receive the receipt and approve/reject buttons.

**Migration coverage:** `0003_permission_overrides` forward tests cover
selected legacy permissions, defaults, owner-only statistics, empty
`admin_added`, explicit empty `admin_perms`, and preservation of historical
permission data. A down/up round trip confirms the audit history recreates the
same explicit override; all migration tests use the isolated test database.

**Verification:** Related admin, payment, Telegram, migration, and dashboard
regressions passed: 537 tests. The focused migration/permission/top-up rerun
passed: 95 tests. Django checks passed with the existing
`nodia.W001.platforms-disabled` warning; `makemigrations --check --dry-run`
reported no drift. `git diff --check` and focused Ruff checks passed; focused
format checks passed for permission and top-up modules. A broader changed-file
Ruff/format check still reports pre-existing legacy findings in older sections
of `test_admin_apanel.py`, `test_admin_webapp.py`, and existing modules; those
unrelated sections were left unchanged. No production database was accessed,
migration deployed, service restarted, real message/payment performed, or
commit/push made. Unrelated untracked `apps/ai/usage.py.backup` and
`temp_fix_domain2.py` remain untouched.

## Session 15 — Telegram colored keyboard buttons

Telegram's REST adapter now adds Bot API 9.4 `primary`, `success`, and `danger`
styles based on button action semantics for reply keyboards, inline keyboards,
and keyboard edits. Persian and English labels are supported; unclassified
navigation/informational buttons stay unstyled. Styling is applied to a copy so
platform-neutral definitions and Bale behavior are not mutated. Bale strips
Telegram-only `style` metadata from send and edit payloads.

**Verification:** 51 isolated Telegram connector tests passed with
`python -m pytest --noconftest tests/test_telegram_connector.py -q -k 'not test_get_connector_returns_telegram_connector and not test_registry_gates_on_the_telegram_flag and not test_start_update_produces_send_message'`.
Those three integration tests were excluded because `pymysql`/Django are
unavailable; broader Django-marked tests, `manage.py check`, and migration
drift checks cannot run in this environment. Ruff checks passed for changed
modules. Bale and connector-test formatting checks passed; the Telegram
adapter and `test_telegram_files.py` formatting checks report pre-existing
formatting differences outside this change, which were left untouched.
`py_compile` and `git diff --check` passed.
