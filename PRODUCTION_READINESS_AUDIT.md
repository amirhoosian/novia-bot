# NOVIA Bot Production Readiness Audit

**Audit date:** 2026-11-03 (Asia/Tehran)
**Repository state examined:** `main`, commit `6765a3d`
**Decision:** **NO-GO for unrestricted production operation**

## 1. Executive summary

NOVIA Bot has a substantial implemented feature set and several useful controls,
including signed Telegram WebApp authentication, idempotency checks in parts of
the payment flow, focused tests for wallets and WebApp behavior, and file-size
checks for ordinary uploads/downloads. The available evidence is not sufficient
for a production approval, however.

The decision is **NO-GO** because there are security and integrity defects that
can affect externally reachable functionality, and because several required
production properties cannot be verified from this workspace. The most serious
verified blockers are:

1. Platform webhook authentication succeeds when the configured secret is
   absent (`apps/bridge/views.py:134-140`).
2. Gateway top-up settlement changes the top-up to `PAID` before wallet credit;
   the two operations are not enclosed in one transaction
   (`apps/payments/topup.py:410-435`). A credit failure can therefore leave a
   paid request without its wallet balance.
3. ZIP extraction reads every member fully into memory without total expanded
   size, member-count, or per-member limits (`apps/files/projects.py:280-285`).
4. URL downloading follows redirects before validating the destination at each
   hop (`apps/files/remote.py:214-226`), so a redirect to an internal address
   can be contacted before the final URL is rejected.
5. Production settings leave `ALLOWED_HOSTS` defaulting to `*` and use a
   fallback Django secret key (`config/settings/base.py:13-15`); the production
   settings file only sets `DEBUG = False` (`config/settings/prod.py:1-3`).
6. The deployment script treats Certbot failure as a warning and reports HTTPS
   configured even when it is not (`scripts/deploy.sh:114-122`).
7. Declared dependencies do not include `openpyxl` or `python-pptx`, although
   the converter implementation imports them for XLSX/PPTX support. OCR also
   needs an unavailable system Tesseract binary and language data in this
   environment.
8. Production infrastructure, backups, monitoring, TLS, firewall rules,
   service supervision, and recovery procedures could not be verified because
   no production target or privileged service access was available.

The audit did not modify application code, migrations, production state,
feature flags, services, or remote systems. Existing worktree changes were
preserved.

## 2. Scope and method

### In scope

- Django configuration and deployment scripts.
- Platform webhooks and Telegram WebApp authentication.
- Accounts, authorization, admin surfaces, wallet and payment settlement.
- AI gateway, quotas, rate limits, file handling, archive extraction, OCR, and
  remote URL retrieval.
- Dependency declarations, migrations, focused tests, full tests, lint/type
  checks, and dependency vulnerability scanning.
- Operational scenarios covering abuse, failure, replay, concurrency, deploy,
  and recovery.

### Evidence sources

- Source inspection with file/line references in this report.
- Django system checks and migration consistency checks.
- Focused and full pytest runs in an isolated audit environment.
- Ruff, Black, isort, mypy, and pip-audit results.
- Local migration plan and repository status.

### Explicit limitations

The following were **NOT VERIFIED** because no production host, database,
service manager, or privileged access was available:

- Live deployment revision and environment variables.
- Nginx configuration, systemd/Celery process state, firewall, and exposed
  ports.
- MySQL/Redis availability, TLS certificate, DNS, Telegram webhook state, and
  live endpoint behavior.
- Backup schedules, backup encryption, restore tests, log retention, alerting,
  dashboards, and incident runbooks.
- Production migration status and production data integrity.

These are evidence gaps, not findings that the controls definitely do not
exist.

## 3. Readiness decision by area

| Area | Status | Basis |
|---|---|---|
| Application startup and Django checks | LIMITED GO | Checks passed with the existing platform-disabled warning; deployment runtime was not reachable. |
| Database schema consistency | LIMITED GO | Local `makemigrations --check --dry-run` reported no changes and the local migration plan was applied; production status is unverified. |
| Webhook authentication | NO-GO | Secret verification fails open when the secret is unset. |
| Telegram WebApp authentication | NO-GO | HMAC is checked, but freshness is not; rejected signed payloads are logged verbatim. |
| Authorization and admin controls | LIMITED GO | Focused RBAC/admin tests passed; production routing and role API availability are unverified. |
| Wallet and online payments | NO-GO | Paid state can persist when wallet credit fails; manual approval is not transactionally locked. |
| File processing | NO-GO | ZIP expansion is unbounded; office dependencies are undeclared; OCR system dependencies are absent here. |
| Remote URL retrieval | NO-GO | Redirect hops are not validated before they are followed. |
| Rate limiting and quotas | LIMITED GO | Controls exist but are process-local and quota checks are not reservations. |
| Deployment and TLS | NO-GO | HTTPS failure is non-fatal in the deployment script; live TLS and proxy state are unverified. |
| Observability and recovery | NOT VERIFIED | No production monitoring, backup, restore, or incident evidence was accessible. |

## 4. Verified findings

Severity convention:

- **P0:** Immediate stop-ship or active compromise/data-loss risk.
- **P1:** High-risk defect requiring remediation before general production use.
- **P2:** Material reliability, abuse, or operational weakness.
- **P3:** Hygiene, maintainability, or documentation improvement.

### F-01 — Webhook secret authentication is fail-open — P0

**Evidence:** `apps/bridge/views.py:134-140` reads the expected secret from
the environment and returns `True` when it is empty. The concrete Telegram,
Bale, and Rubika handlers set environment variable names later in the same
module, but an unset variable therefore authorizes requests.

**Impact:** An attacker who can reach a webhook endpoint can submit forged
updates when the deployment secret is missing or misconfigured. Depending on
the platform handler, this can create users, trigger commands, invoke paid or
resource-consuming operations, or reach administrative dispatch paths.

**Required evidence for closure:** Missing-secret startup failure or an
explicit deny-by-default path, negative tests for every platform, and a
deployment check that refuses to register/serve a webhook without the secret.

### F-02 — Telegram WebApp `initData` has no freshness/expiry check — P1

**Evidence:** `apps/bridge/miniapp.py:110-144` verifies the HMAC and parses the
user, but does not validate Telegram's `auth_date` age. The WebApp request
authentication delegates to this verifier in
`apps/bridge/webapp_views.py:141-143`.

**Impact:** A captured valid `initData` value can be replayed after its normal
short-lived session window. The exact impact depends on which authenticated
WebApp operation is called, but the credential is not bounded by time.

**Required evidence for closure:** A configurable maximum age, rejection of
missing/invalid/future timestamps, and tests for expired, future, and replayed
payloads.

### F-03 — Rejected WebApp authentication payloads are logged verbatim — P1

**Evidence:** `apps/bridge/webapp_views.py:163-169` logs the complete
`init_data` string when validation fails.

**Impact:** Telegram-signed user identifiers and authentication material may be
written to application logs. Any log reader, retained log archive, support
export, or log aggregation system can become an additional exposure path.

**Required evidence for closure:** Log only a request correlation id, reason,
and non-sensitive metadata; redact or hash the payload; add a regression test
that rejects raw `initData` in the log record.

### F-04 — Gateway settlement can lose a wallet credit — P0

**Evidence:** `apps/payments/topup.py:410-422` atomically changes the row to
`PAID`, then `apps/payments/topup.py:427-435` calls `WalletService.deposit`
outside an encompassing transaction. A failure after the update leaves the
top-up paid and the wallet uncredited.

**Impact:** Financial discrepancy, manual reconciliation burden, and possible
customer loss. A retry can also be suppressed by the already-paid status.

**Required evidence for closure:** One database transaction covering state
transition and ledger entry, a durable retry/reconciliation path, and tests
injecting a deposit failure after the state transition.

### F-05 — Manual card approval is race-prone and can partially complete — P1

**Evidence:** `apps/payments/card.py:278-300` reads a pending object, checks
`is_pending`, calls `obj.approve`, then separately activates the subscription
and consumes a coupon. There is no visible `select_for_update()` or enclosing
transaction in this workflow.

**Impact:** Concurrent approval callbacks can both pass the pending check;
failures between approval, subscription activation, and coupon consumption can
leave inconsistent state. Idempotency of downstream services was not assumed
without a transaction around this operation.

**Required evidence for closure:** Row lock or conditional state transition,
transactional approval/activation/coupon handling, and concurrent approval and
failure-injection tests.

### F-06 — ZIP extraction has no decompression/resource bounds — P1

**Evidence:** `apps/files/projects.py:280-285` iterates over every non-directory
member and calls `archive.read()` for each one, storing all resulting bytes in
`members`. The function then sums the expanded bytes at lines 315-316, after
the memory has already been allocated.

**Impact:** A small compressed archive with many files or a high expansion ratio
can consume worker memory, cause timeouts, or terminate the service. The
existing ordinary upload limit does not by itself bound decompressed output.

**Required evidence for closure:** Limits on member count, compressed input,
per-member expanded size, total expanded size, and extraction time, enforced
before accumulating all output; tests for zip bombs and oversized member sets.

### F-07 — Redirected URL downloads validate too late — P1

**Evidence:** `apps/files/remote.py:214-226` calls the HTTP client with
`allow_redirects=True`, then validates only `response.url`, after the client
has followed redirects. The initial URL is validated at line 211.

**Impact:** A public URL can redirect to a private, loopback, link-local, or
cloud metadata address and cause an internal request before the final
destination is rejected. The final validation is useful but does not prevent
the first unsafe hop.

**Required evidence for closure:** Disable automatic redirects and validate
every `Location` target, including DNS resolution and IP class, before each
request; add tests for public-to-private, multi-hop, DNS rebinding, IPv4, and
IPv6 cases.

### F-08 — Production security defaults are unsafe — P1

**Evidence:** `config/settings/base.py:13-15` uses `DJANGO_SECRET_KEY` with a
`change-me` fallback and defaults `DJANGO_ALLOWED_HOSTS` to `*`. The production
settings file contains only `DEBUG = False` (`config/settings/prod.py:1-3`).
No production secure-cookie, HSTS, or related settings were found in the
configuration search.

**Impact:** A missing environment variable can result in a predictable Django
secret key or unrestricted host header acceptance. TLS cookie/HSTS behavior is
left to an unverified external proxy configuration.

**Required evidence for closure:** Fail-fast required secrets and host list,
explicit production security settings appropriate to the proxy topology, and
deployment validation before service start.

### F-09 — Deployment does not fail closed on HTTPS setup — P1

**Evidence:** `scripts/deploy.sh:116-122` warns when Certbot fails or is absent,
then prints that HTTPS is configured. The script continues to webhook
registration and the final health check.

**Impact:** A deployment can be reported successful while serving without TLS,
exposing credentials and signed request material or causing webhook failure.

**Required evidence for closure:** Make certificate issuance/validation a hard
failure for production, verify the certificate and HTTPS redirect explicitly,
and provide a tested rollback path.

### F-10 — Office converter dependencies are absent from the runtime manifest — P1

**Evidence:** `apps/files/converters.py` documents XLSX/PPTX support through
`openpyxl` and `python-pptx`; `requirements.txt:1-27` contains neither
dependency.

**Impact:** A clean deployment built from the declared requirements cannot
reliably provide advertised XLSX/PPTX conversion and can fail at runtime.

**Required evidence for closure:** Declare pinned compatible dependencies or
remove/disable those features behind an explicit feature flag, then exercise a
clean-install conversion smoke test.

### F-11 — OCR depends on unavailable system components — P1

**Evidence:** `requirements.txt:17-18` declares Pillow and pytesseract, but
pytesseract is only a Python wrapper. The implementation explicitly reports
that the Tesseract engine and language data must be installed
(`apps/files/services.py:1522-1532`). Tesseract was unavailable in the audit
environment.

**Impact:** OCR is not portable from the declared Python requirements alone and
will fail on a clean host without the binary and required language packs.

**Required evidence for closure:** Image/build provisioning for the binary and
language data, startup capability checks, and a production-like OCR smoke
test for the supported languages.

### F-12 — Process-local rate limits scale with worker count — P2

**Evidence:** `apps/core/ratelimit.py:15-19` states that the limiter stores
deques in process-local memory and that the effective ceiling is
`limit × workers`.

**Impact:** The advertised limit is not a deployment-wide limit. A user can
obtain more requests by distributing traffic across workers or processes, and
limits reset on worker restart. This weakens abuse control for webhook, AI,
and file operations.

**Required evidence for closure:** A documented accepted bound, or a shared
Redis/database limiter with atomic increments, TTLs, worker-fanout tests, and
failure behavior defined.

### F-13 — AI quotas are check-then-use rather than reservations — P2

**Evidence:** `apps/ai/services.py:157-184` checks the quota before the provider
call. `apps/ai/usage.py:123-145` computes current usage, while
`apps/ai/usage.py:148-177` records usage only after the call.

**Impact:** Concurrent requests can all pass the same quota check and consume
more than the configured daily/monthly allowance. Provider failures and
process termination between call and recording also complicate accounting.

**Required evidence for closure:** Atomic reservation or locking strategy,
bounded release/settlement for failed calls, and concurrency tests around the
quota boundary.

### F-14 — Legacy Mini App HTML interpolates unescaped values — P2

**Evidence:** `apps/bridge/miniapp.py:156-160` inserts plan `title` and `code`
directly into HTML using f-strings.

**Impact:** A plan value containing HTML/script markup can become stored or
reflected browser-side script execution wherever this legacy renderer is
reachable. The trust boundary for plan data should not rely on admin input
being harmless.

**Required evidence for closure:** Context-appropriate HTML escaping or a safe
template renderer, plus an XSS regression test with hostile title and code
values.

### F-15 — Dependency vulnerability scan requires remediation and triage — P1/P2

**Evidence:** `pip-audit` found 68 known vulnerabilities in the isolated audit
environment, affecting packages including Black, cryptography, Pillow, and
pypdf.

**Impact:** The result includes development tooling as well as runtime packages;
it is not proof that all 68 findings are deployed. It does establish that the
dependency set needs package-by-package triage, especially for runtime
cryptography, image, and PDF processing libraries.

**Required evidence for closure:** A clean production lock/export, severity
triage with reachable-code analysis, upgrades or documented exceptions, and a
repeatable CI vulnerability check.

## 5. Verification results

### Passed or locally consistent

- Django system checks passed with one existing warning:
  `nodia.W001.platforms-disabled`.
- `makemigrations --check --dry-run` reported `No changes detected`.
- The local migration plan showed all migrations applied in the local SQLite
  database.
- Focused wallet/payment, RBAC/admin, WebApp, webhook-error, rate-limit, AI,
  and file-limit tests passed in the relevant runs.
- The repository was inspected without changing tracked application code.

### Failed or incomplete

- Full pytest run: **21 failures and 1 error** in the isolated environment.
  The observed causes included missing `openpyxl` and `python-pptx`, missing
  Tesseract, one admin prompt test affected by running as root, and one
  Telegram webhook prompt test. These results are not all code regressions,
  but they prevent a clean full-suite release signal.
- Ruff: failed on existing lint/import/whitespace findings.
- Black: reported 16 files needing formatting.
- isort: reported import ordering failures.
- mypy: the invocation failed because `services/ai.py` was discovered under
  two module names.
- `pip-audit`: 68 known vulnerabilities in the audit environment; runtime and
  tooling findings require separate triage.

### Not available in this environment

The following binaries or services were unavailable: systemd, listening-port
inspection, Nginx, MySQL, Redis, Tesseract, FFmpeg, and Gunicorn. The existing
repository `.venv` also could not run because its Python symlink points to a
host path unavailable in this container. An isolated environment was used for
the checks above.

## 6. Operational scenario matrix

The matrix distinguishes source-level behavior from production behavior that
could not be exercised.

| # | Scenario | Result | Evidence / consequence |
|---:|---|---|---|
| 1 | Forged platform webhook with the configured secret absent | **FAIL** | `views.py:136-138` authorizes an empty expected secret. |
| 2 | Forged webhook with a wrong non-empty secret | **PASS locally** | `views.py:139-140` compares the incoming value; live proxy/header behavior is unverified. |
| 3 | Webhook burst across multiple Gunicorn workers | **LIMITED** | Process-local throttles exist, but the effective limit is multiplied by worker count (`ratelimit.py:15-19`). |
| 4 | Replayed valid Telegram WebApp `initData` | **FAIL** | HMAC is checked, but `auth_date` freshness is not enforced (`miniapp.py:110-144`). |
| 5 | Invalid WebApp `initData` and log review | **FAIL** | Complete rejected payload is logged (`webapp_views.py:163-169`). |
| 6 | WebApp request after Nginx/API routing failure | **LIMITED** | Local frontend regression coverage passed, but production proxy routing was not rechecked from this environment; current worktree history records a prior `/api/` routing gap. |
| 7 | Duplicate online gateway callback | **LIMITED** | Paid-state guard and conditional update prevent ordinary duplicate credit, but settlement is not atomic with wallet deposit (`topup.py:374-435`). |
| 8 | Wallet deposit failure after gateway verification | **FAIL** | Top-up is marked paid before `WalletService.deposit`; recovery is not automatic (`topup.py:410-435`). |
| 9 | Concurrent manual card approvals | **FAIL** | No row lock or encompassing transaction is visible (`card.py:266-300`). |
| 10 | ZIP bomb, many-member archive, or large expansion | **FAIL** | All members are read into memory without expansion/member limits (`projects.py:280-285`). |
| 11 | Public URL redirecting to an internal address | **FAIL** | Redirects are followed before final URL validation (`remote.py:214-226`). |
| 12 | Concurrent AI calls at the quota boundary | **LIMITED/FAIL** | Quota is checked before the call and recorded afterward, allowing a race (`services.py:157-184`, `usage.py:123-177`). |
| 13 | Clean install using only `requirements.txt` for XLSX/PPTX/OCR | **FAIL** | Office packages are undeclared; Tesseract binary/language data are system dependencies. |
| 14 | Deployment when Certbot or HTTPS issuance fails | **FAIL** | Deployment warns and continues, then reports HTTPS configured (`deploy.sh:114-122`). |
| 15 | Host outage, restore, monitoring alert, and rollback | **NOT VERIFIED** | No production host, backup evidence, monitoring, or privileged recovery access was available. |

## 7. Infrastructure and operations assessment

### Deployment

The repository documents a Gunicorn/Nginx-style deployment and the script
creates a proxy configuration. The script's HTTPS behavior is not fail-closed,
and the actual production Nginx configuration could not be inspected. A deploy
should not be considered successful until certificate issuance, HTTPS redirect,
health checks, webhook reachability, and the exact running revision are all
verified.

### Database and migrations

Local schema checks are clean, and the local SQLite migration plan is applied.
This does not establish production schema parity, backup safety, or migration
rollback capability. Production migration status is **NOT VERIFIED**.

### Redis, workers, and scheduled work

The repository declares Redis and Celery dependencies, but no reachable Redis,
worker, scheduler, or service manager was available. Queue durability,
retry/backoff, dead-letter handling, and worker resource limits are therefore
**NOT VERIFIED**.

### Backups and recovery

No production backup schedule, retention policy, encryption evidence, restore
test, RPO, RTO, or recovery runbook was accessible. This is a release blocker
for a bot handling wallets, payment records, user data, and uploaded files.

### Observability

Application logging exists, but log destinations, access controls, retention,
redaction, metrics, alert thresholds, and on-call routing were not verifiable.
The verbatim `initData` logging finding makes log access and retention an
immediate security concern.

## 8. Prioritized remediation roadmap

### P0 — before any public production traffic

1. Change all webhook authentication to deny by default when the secret is
   missing; fail startup/deployment validation and add negative tests.
2. Make gateway settlement and wallet ledger credit one atomic, idempotent
   transaction, with durable reconciliation for provider-success/local-failure
   cases.
3. Restrict production settings to required secrets and explicit hosts; reject
   the `change-me` key and wildcard hosts in production.
4. Make deployment fail when TLS is absent or invalid; verify HTTPS and webhook
   reachability before declaring success.

### P1 — before general availability

1. Enforce Telegram `auth_date` age and remove raw `initData` from logs.
2. Lock and transact manual payment approval, subscription activation, and
   coupon consumption.
3. Add ZIP decompression limits and safe streaming/temporary-file handling.
4. Validate every URL redirect hop before connecting and cover private/link-local
   IPv4/IPv6 and DNS-rebinding cases.
5. Make all advertised runtime dependencies reproducible, including XLSX/PPTX,
   and provision/test Tesseract and language data.
6. Triage and remediate runtime dependency vulnerabilities.
7. Escape legacy Mini App plan fields and add an XSS regression test.

### P2 — reliability and abuse hardening

1. Move rate limits to a shared atomic store or explicitly document and test the
   worker-scaled limit.
2. Replace AI check-then-use quota accounting with reservation/settlement and
   concurrency tests.
3. Establish Redis/Celery worker health, retry, queue, and dead-letter checks.
4. Add production-like smoke tests for WebApp, webhook, payment callback,
   archive, remote download, OCR, and office conversion paths.

### P3 — engineering hygiene

1. Resolve Ruff, Black, isort, and mypy findings and make them CI gates.
2. Reconcile historical documentation with the current Telegram-active
   architecture and deployment behavior.
3. Add a release evidence bundle containing commit, dependency lock, migration
   result, test result, TLS check, health check, and rollback reference.

## 9. Release gate

The project should remain **NO-GO** until all P0 findings are closed and the
following evidence is produced from a production-like environment:

- Full test suite passes with all declared and system dependencies installed.
- Security and type/lint checks pass or have approved, tracked exceptions.
- A clean installation exercises XLSX, PPTX, OCR, ZIP, remote download, and
  payment idempotency paths.
- Webhook secrets, Django secret key, allowed hosts, TLS, secure cookies, and
  proxy headers are validated at startup/deploy time.
- Payment failure injection proves no paid-without-credit state, and concurrent
  manual approval is single-winner.
- ZIP bomb and redirect-to-private tests pass.
- Production migration, backup/restore, monitoring, alerting, and rollback
  evidence is reviewed by an operator with access to the target environment.

**Final assessment:** The codebase is not ready for unrestricted production
traffic based on the evidence available on 2026-11-03. A narrowly scoped
internal or isolated test deployment may proceed only after treating all
external webhooks, payments, uploads, and remote downloads as disabled until
the corresponding P0/P1 gates are satisfied.

## 10. Repair addendum — Admin/Owner and card-payment workflow

**Repair scope:** The targeted admin/owner and card-to-card payment repair was
implemented after the original audit findings above. Existing unrelated
worktree changes were preserved; no production actions were performed.

### Findings addressed

- **F-04 addressed in code:** wallet top-up settlement now locks the top-up,
  credits the wallet ledger, and marks the top-up paid in one outer transaction;
  a credit failure leaves the request in its prior pending/receipt state.
- **F-05 addressed in code:** plan-payment approval and rejection use locked,
  transactional state transitions; subscription/coupon failures roll back the
  payment decision.
- **Receipt-delivery defect addressed:** both wallet top-ups and plan payments
  now persist the receipt before notification, send the actual image to the
  configured owner and authorized payment administrators, include request,
  user, amount, and timestamp details, and retain a recoverable pending state
  when transport fails.
- **Admin authorization consistency improved:** Telegram commands, payment
  callbacks, queued approval callbacks, and admin-management mutations use
  shared server-side authorization boundaries. Owner-only admin management is
  enforced regardless of UI visibility; payment-management permissions are
  checked for ordinary admins where applicable.

### Repair verification

- Focused admin/payment suites: **passed**.
- Broader affected webhook/admin/payment suites: **passed**.
- Full suite: one remaining failure in
  `tests/test_admin_apanel.py::test_prompt_store_handles_cache_permission_failure_gracefully`;
  it expects mode `0555` to deny writes, but this container runs as root. The
  failure is environment-specific and unrelated to the repair.
- Missing isolated-test dependencies were provisioned only in the temporary
  audit environment: `openpyxl`, `python-pptx`, and Tesseract with English and
  Persian language data. No repository dependency manifest or production host
  was changed.

The original **NO-GO** decision remains in force because the independent
webhook fail-open, WebApp replay/logging, ZIP/redirect security, production
configuration/TLS, and unverified production operations findings were outside
this targeted repair or remain unresolved.
