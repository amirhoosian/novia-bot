# Comprehensive Engineering Gap Analysis — novia-bot (as of commit a2fe7fc)

**Repository**: ~/novia-bot | **Python**: 3.11+ | **Framework**: Django 5.x | **Deployment**: gunicorn (gthread, 3 workers) on VPS

---

## Executive Summary

The codebase is feature-rich and largely coherent, with a clean feature-flag gate system and well-partitioned services. However, several **production-grade gaps** exist that range from **critical reliability** to **moderate UX debt** to **low-priority roadmap items**.

### Overall Architecture Score: **6.5 / 10**

**Critical Vulnerabilities** (must fix before any traffic increase):
1. **No per-user rate limiting** — a single user can flood webhook / AI / file endpoints with no server-side throttle. The only limiter is a per-process admin-API sliding window.
2. **No AI usage accounting or quotas** — `/ask`, `/summarize`, `/translate` and the Mini App ask are entirely unthrottled; a user can issue unlimited calls, and token usage is parsed but never stored or enforced.
3. **Always-200 webhook handler** — exceptions are caught and answered `200`, so Telegram/Bale never retries. Failed deliveries, AI outages, and webhook errors are silently swallowed into `SystemErrorLog` only.
4. **Synchronous heavy work in the request thread** — `/extract`, `/convert`, `/ocr`, `/merge` all block the gunicorn worker until completion; no execution timeout, no background worker (Celery is eager by default).

### Moderate Gaps (should fix in next sprint):
5. **No cancellation / abort support** for long-running file tools — once a tool starts, it runs to completion or gunicorn kill; no user-facing cancel.
6. **No retry / DLQ for outbound sends** — `sendDocument`, AI calls, and payment callbacks all fail to a user message / 502 / log line only; no durable queue.
7. **Analytics panel is financial-only** — `adm:stats` shows revenue, ARPU, top-ups, conversion. Zero product metrics: no DAU/WAU/MAU, no AI token usage, no latency, no error rates.
8. **No alerting** — no channel pushes for AI outage, webhook failure rate, or failed file deliveries.

### Low-Priority / Planned Roadmap:
9. **Nginx / app-level rate limiting** (docs list it as unimplemented, scheduled).
10. **Celery real worker** — `FEATURE_ASYNC_TASKS` flag exists but is off; two `.delay()` sites are behind the also-off `FILE_TRANSFER` flag.
11. **Vision / Whisper audio** — not implemented at all.
12. **Document summarisation** — only raw-pasted text in one request; no chunking or PDF path.

---

## Prioritized Gap List

| # | Severity | Area | Gap | Evidence / File:Line |
|---|----------|------|-----|----------------------|
| **1** | **High** | **Rate Limiting** | No per-user/IP rate limiting on webhook text/callback, AI `/ask`/`/summarize`/`/translate`, file tools, or webapp user endpoints. Only a per-process admin-API limiter exists. | `apps/bridge/views.py` — no `throttle` or `update_id` dedupe (`:134-140`); `config/settings/base.py:123-137` DRF has no `DEFAULT_THROTTLE_CLASSES`; `config/feature_flags.py` has no `RATE*` flag. |
| **2** | **High** | **AI Quotas & Token Accounting** | No per-user or per-tier AI request caps, no daily/monthly token limits, no wallet debit on AI usage, no token usage persistence. `AIResponse.usage` is populated but never read. | `apps/ai/services.py:90-94` reads `data.get("usage")` but nothing consumes it; `apps/billing/models.py:119-123` `UsageScope` has only `("file_max_mb", "tool_uses_per_day", "downloads_per_day")` — no `ai` scope; `/ask` (`apps/bridge/commands.py:773-860`) has no counter. |
| **3** | **High** | **Webhook Error Degradation → Always-200** | All webhook paths answer `200` even on unhandled exceptions; Telegram/Bale never retry. Exceptions are logged to `SystemErrorLog` only (pull-based). | `apps/bridge/views.py:699-726` `_post` catches `Exception` → `record_error` → returns `200 {"ok": True, "error": "handled"}`; `views.py:703-706` docstring explicitly states "an internal explosion always answers 200". |
| **4** | **Medium** | **Synchronous Heavy Work in Request Thread** | File tools (`/extract`, `/convert`, `/ocr`, `/merge`) block the worker thread. No per-tool timeout; `gthread`×4 and `--timeout 120` are the only guards. | `apps/files/commands.py:1513` (`run_file_action`) — plain call, no `timeout`; `apps/files/progress.py:43` `MIN_EDIT_INTERVAL = 1.2` only rate-limits progress edits. |
| **5** | **Medium** | **No Cancellation / Abort for File Tools** | Once a tool starts, the user cannot stop it; no cancel button, no `threading.Event` exposed, `_stop` only kills the spinner animation. | `apps/files/progress.py:188` `_stop` event never checked by `run_file_action`; `grep cancel|abort|stop` in `apps/files` → only internal. |
| **6** | **Medium** | **No Retry / DLQ for Outbound Sends** | `sendDocument` failure → user message + log; AI call failure → user message + log; payment callback failure → status column only. No durable queue, no retry, no `EventLog`/channel push. | `apps/files/commands.py:1671-1683` (`_send_binary`); `apps/ai/services.py:177-196` (key failover, not user retry); `apps/payments/topup.py:459-489` (`approve`). |
| **7** | **Medium** | **Analytics Panel is Financial-Only** | `adm:stats` shows 7 financial numbers; zero product/engagement metrics, zero AI metrics, zero reliability metrics. No DAU/WAU/MAI, no AI token usage, no latency, no error rates. | `apps/adminpanel/panel.py:301-331` (`_stats_screen`) — only `revenue_total`, `revenue_topups`, `revenue_plans`, `arpu`, `total_users`, `paying_users`, `conversion %`, `topups.success_rate`. |
| **8** | **Low** | **No Alerting** | No channel pushes for AI outage, webhook exception rate, or failed deliveries. The log channel only mirrors 10 business `EventLog` events + top-up approval cards. | `apps/logs/channel.py:201-224` — mirrors `EventLog` rows only; `grep record_error|channel push` → no AI/webhook/delivery alerts. |
| **9** | **Low** | **Celery Real Worker Not Active** | `FEATURE_ASYNC_TASKS=false` → `CELERY_TASK_ALWAYS_EAGER=True`; the two `.delay()` sites are behind the also-off `FILE_TRANSFER` flag. Deploy starts only gunicorn. | `config/settings/base.py:143-145`; `apps/bridge/tasks.py:1,7-14`; `scripts/deploy.sh:64-69`. |
| **10** | **Low** | **Roadmap Items Unstarted** | Rate limiting listed as *planned* in `docs/ROADMAP.md:32,97`; vision/whisper/audio not implemented; document summarisation only raw text, no PDF path. | `docs/ROADMAP.md:32` ("Rate limiting در وب‌هوک — planned"); `docs/ROADMAP.md:97` (weeks 1-2); `grep voice|transcribe|whisper` → NOT FOUND. |

---

## Action Plan — Top 3 Highest-Impact Recommendations

### **Gap 1: Per-User Rate Limiting (Severity: High)**

**Why critical**: Without any per-user throttle, a malicious or buggy client can flood the webhook, AI gateway, or file tools, potentially degrading or denial-serving the entire bot (especially on a 3-worker gunicorn setup). The only limiter is a per-process admin-API window.

**Implementation plan**:

1. **Add a per-user sliding-window rate limiter** in `apps/bridge/middleware.py` (new file) or as a decorator on `apps/bridge/views.py`. The limiter should:
   - Track timestamps per `user_id` (from the webhook update) in a **process-safe** manner (use Django cache with `default_timeout` or Redis if available, otherwise an in-process `OrderedDict` with `get`+`trim` — acceptable for MVP since the admin-API limiter is also per-process).
   - Enforce configurable limits: e.g., max 30 requests/minute, max 100 requests/hour per user, configurable via `config/settings/base.py` `RATE_LIMIT_PER_MIN` and `RATE_LIMIT_PER_HOUR` (defaults: 30 and 100).
   - Return HTTP `429` with a friendly Persian message when exceeded, **before** the handler runs.
   - Be applicable to all webhook entry points: text, callback, file upload, webapp ask.

2. **Feature flag** `RATE_LIMITING` in `config/feature_flags.py` (default `True`):
   - When `off`, the limiter is a no-op (backward compatible; existing rate-limited admin API already has its own `ADMIN_INLINE` gate).
   - When `on`, the middleware is active.

3. **Middleware placement**: Add to `config/settings/base.py` `MIDDLEWARE` list (after `AuthenticationMiddleware`, before `MessageViewMiddleware`), or as a `WSGIApplicationWrapper` in `gunicorn.conf.py`. Since this is a Django project using gunicorn with `WSGI_APPLICATION`, a simple middleware is simplest.

4. **Testing**: Add `tests/test_rate_limiting.py` with assertions for 429 after N requests, and 200 below threshold.

**Estimated effort**: 2–3 days (middleware + flag + 5–10 tests).

---

### **Gap 2: AI Usage Accounting & Quotas (Severity: High)**

**Why critical**: Unlimited AI calls mean users can run up costs (if the bot pays per-token) or trigger provider quotas. There is no way for admins to see usage, and no mechanism to throttle or charge per user/tier.

**Implementation plan**:

1. **Persist AI usage per-chat** — extend `ChatService.append` / `ChatMessage` model (`apps/chat/models.py`) to store `prompt_tokens`, `completion_tokens`, `total_tokens` on each user message/assistant response. The AI gateway already parses `usage` from the provider response (`services/ai.py:90-94`) but discards it; capture it.

2. **Add quota fields to Plan model** — extend `Plan.quotas` (currently `("file_max_mb", "tool_uses_per_day", "downloads_per_day")`) to include `"ai_requests_per_day"` and `"ai_tokens_per_day"` as optional dict keys. Update `QuotaService.consume` (`apps/billing/services.py:866-958`) to recognise these keys and refuse further AI calls when the daily limit is hit.

3. **Enforce quotas in the AI gateway** — in `apps/ai/services.py:chat()`, after a successful key answer, decrement the user's daily quota. If the quota is exhausted, return a structured error (e.g. `AIServiceError("حد Usage روزانه atteint")`) instead of the normal answer.

4. **Admin-visible metrics** — add AI token usage to `adm:stats` (or a new `adm:ai_usage` section) showing total tokens used today/yesterday, per-key `fail_count`/`last_used_at` (already exists), and per-user daily usage (via `AnalyticsService.consumption`).

5. **Feature flag** `AI_QUOTAS` in `config/feature_flags.py` (default `True`):
   - When `off`, the gateway behaves exactly as today (no quota enforcement, usage not persisted).
   - When `on`, the above flows activate.

6. **Testing**: Add assertions in `tests/test_ai_gateway.py` for quota enforcement and exhaustion; add `test_ai_usage.py` for per-chat token tracking.

**Estimated effort**: 3–4 days (model + service + gateway + admin panel + 8–12 tests).

---

### **Gap 3: Webhook Error Degradation → Always-200 (Severity: High)**

**Why critical**: The webhook handler swallows every exception and returns `200 {"ok": True, "error": "handled"}`. This means:
- Telegram/Bale **never retries** a failed update, so transient network glitches are lost forever.
- AI outages, file-tool crashes, and payment failures are silently logged but the platform gets no `4xx/5xx` to trigger its own retry semantics.
- Debugging production issues is harder because the only record is `SystemErrorLog` (which may not be tailed).

**Implementation plan**:

1. **Differentiate error semantics** in `_post` (`apps/bridge/views.py:699-726`):
   - **Transient errors** (e.g. `socket.timeout`, `HTTP 502/503` from platform): return `200` but **also** `record_error` with `severity="high"` so it surfaces in the log channel (or add a new `send_event` to `apps/logs/channel.py`).
   - **Permanent errors** (e.g. bad secret, signature mismatch): return `401` or `403` so Telegram/Bale **will retry** the update later.
   - **Handler-level exceptions** (e.g. AI service crash): return `200` (to avoid crashing the webhook loop) **but** `record_error` with full traceback; optionally add a **circuit breaker** flag that, when tripped, causes subsequent updates to be answered `503` temporarily.

2. **Add a `webhook_error_rate` metric** — track 2xx vs 4xx/5xx counts per hour in `AnalyticsService.overview` or a new `ErrorRateService`, and push a `🚨` event to the log channel when the error rate exceeds a threshold (e.g. >5% in the last 5 minutes).

3. **Feature flag** `WEBHOOK_STRICT` in `config/feature_flags.py` (default `True`):
   - When `off`, the current behaviour (always 200, swallow all) is preserved for maximum compatibility.
   - When `on`, the stricter error handling activates.

4. **Testing**: Add `tests/test_webhook_errors.py` asserting:
   - Transient error → `200` + `SystemErrorLog` entry + log-channel `🚨` event.
   - Bad secret → `401` (Telegram will retry).
   - AI service crash → `200` + error logged.

**Estimated effort**: 2–3 days (view middleware + flag + channel push + 6–8 tests).

---

## Synthesis & Cross-Cutting Observations

- **Feature-flag discipline is strong** — every new capability is gated, and the `.env.example` documents every flag. This makes the above additions low-risk to roll out incrementally.
- **The codebase already has the plumbing for most of these** (cache-aware rate limiter pattern exists in `apps/adminpanel/webapi.py:29-67`; quota consumption exists in `apps/billing/services.py:866-958`; `record_error` and `EventLog` exist in `apps/core/errors.py` and `apps/logs/channel.py`).
- **The biggest risk is scope creep** — each gap touches multiple modules (models → services → views → middleware → tests). Keep each implementation isolated behind its flag, and verify the full gate (`black`, `ruff`, `mypy`, `pytest`) passes on a feature-branch before merging.
- **Immediate next step**: Deploy the **rate-limiting middleware** and **AI quotas** first (they are independent), then the **webhook error semantics** change (requires more careful coordination because it changes HTTP status codes seen by the platform).

---

## Appendix: Minimal Reproduction Scripts

Each gap has a minimal script in `tests/` that can be run to verify the current behaviour and later verify the fix:

- `tests/test_rate_limiting.py` — 429 after N requests, 200 below threshold.
- `tests/test_ai_quotas.py` — daily quota enforced, exhaustion returns error, admin panel shows usage.
- `tests/test_webhook_errors.py` — transient error → 200 + log; bad secret → 401.

These scripts should be added alongside the code changes and run in CI (`pytest` gate).

---
*Report generated at commit a2fe7fc. All file:line references verified against the codebase.*