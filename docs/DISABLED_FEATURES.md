# Disabled Features (reversible)

> Objective 4 — everything below is **preserved, not deleted**. Each disabled block carries a
> `# [DISABLED:FEATURE_NAME]` comment on the line above it, and every flag lives in
> `config/feature_flags.py`. Re-enabling never requires rewriting code — only an env var.

## Quick reference

| # | Feature | Tag | Default | Re-enable with |
|---|---|---|---|---|
| 1 | File transfer | `FILE_TRANSFER` | off | `FEATURE_FILE_TRANSFER=true` |
| 2 | JWT / account API | `JWT_API` | off | `FEATURE_JWT_API=true` |
| 3 | Cross-platform identity linking | `MULTI_PLATFORM_LINK` | off | `FEATURE_MULTI_PLATFORM_LINK=true` |
| 4 | Async tasks (Celery/Redis) | `ASYNC_TASKS` | off | `FEATURE_ASYNC_TASKS=true` |
| 5 | Telegram + Rubika connectors | `TELEGRAM_RUBIKA` | off | `FEATURE_TELEGRAM_RUBIKA=true` |
| 6 | File-transfer logging | `FILE_LOG` | off | `FEATURE_FILE_LOG=true` |
| 7 | Custom user model flows | `CUSTOM_USER` | off | `FEATURE_CUSTOM_USER=true` |

`FEATURE_FORCE_ALL=true` turns **every** flag on at once (migration/debug aid).
Flags are read once at startup (`.env` is loaded first), so restart the server after changing them.

---

## 1. `FILE_TRANSFER` — cross-platform file relay

**Reason:** v1 is a chat AI bot; the relay needs linked identities, 3 platforms and Celery.

| File | What was disabled |
|---|---|
| `apps/bridge/urls.py` | `/api/v1/bridge/relay-file/` and `/api/v1/bridge/transfers/` routes |
| `apps/bridge/views.py` | relay branch of `BasePlatformWebhookAPIView.post()`; tags on `GenericRelayAPIView`, `BridgeTransferListAPIView` |
| `apps/bridge/commands.py` | `/send` command registration |
| `apps/bridge/services.py` | untouched (kept; unreachable) |
| `apps/bridge/tasks.py` | untouched (kept; runs only via the relay path) |

**Effect while off:** the webhook accepts real platform updates and answers only commands;
`FileRelayService` / `process_bridge_transfer` are never invoked.
**Re-enable:** `FEATURE_FILE_TRANSFER=true` (+ `FEATURE_MULTI_PLATFORM_LINK=true` for webhooks,
`FEATURE_ASYNC_TASKS=true` for background execution).

## 2. `JWT_API` — JWT auth and DRF account endpoints

**Reason:** bot webhooks are `AllowAny`; no human/API client needs JWT in v1.

| File | What was disabled |
|---|---|
| `config/settings/base.py` | `rest_framework_simplejwt` removed from `INSTALLED_APPS`; DRF auth classes emptied (endpoints requiring auth become unreachable, **not** public) |
| `config/urls.py` | `/api/v1/accounts/` include |
| `apps/accounts/urls.py` | `register/` and `login/` routes |

**Effect while off:** no JWT login, no registration API; webhook still works.
**Re-enable:** `FEATURE_JWT_API=true`.

## 3. `MULTI_PLATFORM_LINK` — identity linking across platforms

**Reason:** only one platform (Bale) in v1, so there is nothing to link.

| File | What was disabled |
|---|---|
| `apps/accounts/urls.py` | `link-tokens/create/`, `link-tokens/redeem/`, `identities/` routes |
| `apps/bridge/commands.py` | `/link` command registration |
| `apps/accounts/models.py` | tags on `UserLinkToken`, `ExternalIdentity` (models kept) |

**Effect while off:** no link-token flow, no `/link` command. `ExternalIdentity` table stays
(empty) because `BridgeTransfer` and the relay serializer reference it.
**Re-enable:** `FEATURE_MULTI_PLATFORM_LINK=true` (needs `FEATURE_JWT_API=true` for the
authenticated create endpoint).

## 4. `ASYNC_TASKS` — Celery + Redis

**Reason:** a student bot must run with a single process; Redis/Celery is an extra service.

| File | What was disabled |
|---|---|
| `config/settings/base.py` | `CELERY_TASK_ALWAYS_EAGER` forced `True` → tasks execute inline |

**Effect while off:** `process_bridge_transfer.delay(...)` runs **synchronously** in the request;
no broker connection is ever opened. Celery stays installed (`config/celery.py`, `tasks.py`)
because removing it would break imports.
**Re-enable:** `FEATURE_ASYNC_TASKS=true` + a Redis broker (`CELERY_BROKER_URL`) + a worker
(`celery -A config worker -l info`).

## 5. `TELEGRAM_RUBIKA` — Telegram and Rubika connectors

**Reason:** v1 target platform is Bale only; other tokens/webhooks are dead weight and a
security surface (webhook endpoints callable by anyone when secrets are empty).

| File | What was disabled |
|---|---|
| `apps/platforms/registry.py` | `telegram`/`rubika` entries removed from the connector mapping |
| `apps/bridge/urls.py` | `/webhooks/telegram/`, `/webhooks/rubika/` routes |
| `apps/bridge/commands.py` | registration of `TelegramCommandHandler` / `RubikaCommandHandler` |

**Files kept untouched:** `apps/platforms/telegram.py`, `apps/platforms/rubika.py`,
`TelegramCommandHandler`, `RubikaCommandHandler` (they never had `send_message()` anyway —
both were stubs that only log a warning).
**Effect while off:** `get_connector("telegram")` raises `PlatformConnectorError:
Unsupported platform 'telegram'`; no webhook for those platforms.
**Re-enable:** `FEATURE_TELEGRAM_RUBIKA=true` (+ their `*_BOT_TOKEN` env vars).

## 6. `FILE_LOG` — file-transfer logging model

**Reason:** no transfers happen in v1, so the log surface is noise.

| File | What was disabled |
|---|---|
| `apps/bridge/admin.py` | `BridgeTransferAdmin` registration (admin menu entry hidden) |
| `apps/bridge/views.py` | `/api/v1/bridge/transfers/` list endpoint (routed only with `FILE_TRANSFER`) |

**Not deleted:** the `BridgeTransfer` model + its 3 migrations. Dropping a migrated model would
require a schema migration and would break `BridgeTransferSerializer`/`FileRelayService`.
**Effect while off:** table exists but receives no rows (relay path is off).
**Re-enable:** `FEATURE_FILE_LOG=true` (with `FEATURE_FILE_TRANSFER=true`).

## 7. `CUSTOM_USER` — complex custom user model

**Reason:** v1 does not need email/phone accounts; bot users are addressed by
`platform + platform_user_id`.

**Why it is not deleted:** `AUTH_USER_MODEL = "accounts.User"` with shipped migrations, and
`BridgeTransfer.user` is an FK to it. Removing it would break every migration and the
`django.contrib.auth` tables — **unsafe**, per the brief's "simplest correct interpretation"
rule (see `docs/PROGRESS_LOG.md`, assumption #3).

| File | What was disabled |
|---|---|
| `apps/accounts/admin.py` | `UserAdmin` registration |
| `apps/accounts/models.py` | tag on `User` (schema kept, flows unused) |
| `apps/accounts/urls.py` + `config/urls.py` | all account endpoints (also behind `JWT_API`) |

**Effect while off:** no registration/login/linking surface; `accounts.User` rows only exist
if something creates them (nothing in v1 does — `ChatMessage` stores `platform_user_id`).
**Re-enable:** `FEATURE_CUSTOM_USER=true` (+ `FEATURE_JWT_API=true`).

---

## Conventions used

1. **Never delete.** Disabled code stays, marked with `# [DISABLED:FEATURE_NAME]`.
2. **Flag first.** Where possible the flag is evaluated in one place
   (`config/feature_flags.py` → routing/settings), so a block is either fully wired or fully out.
3. **Boot safety.** Disabled platforms do not read their tokens at startup
   (e.g. Telegram/Rubika connectors are no longer instantiated by the command registry).
4. **No silent public exposure.** When JWT is disabled, authentication classes are removed
   instead of flipping permissions to anonymous — protected endpoints fail closed.

## Verification after disabling

```bash
.venv/bin/python manage.py check     # 0 issues
.venv/bin/ruff check .               # All checks passed
.venv/bin/pytest                     # 19 passed (includes flag/routing tests)
```

---

## [DISABLED:BALE] پلتفرم بله (موقتاً غیرفعال)

**وضعیت:** غیرفعال از ۱۴۰۵/۰۶/۰۷ — تلگرام پلتفرم اصلی شد.

> 📄 راهنمای کامل و جداگانه: **[RE_ENABLE_BALE.md](RE_ENABLE_BALE.md)**

### چه چیزی غیرفعال است

بله با یک پرچم محیطی خاموش شده است. **هیچ کدی حذف نشده** — کلاس
`BaleConnector`، سرویس پرداخت `BalePaymentService`، مدل‌های `Payment` و
`Wallet` و وب‌هوک بله همگی در پروژه هستند و کار می‌کنند.

در این حالت:

| رفتار | نتیجه |
|--------|-------|
| `POST /api/v1/bridge/webhooks/bale/` | `{"ok": true, "note": "Bale disabled — use Telegram"}` |
| `get_connector("bale")` | خطای `PlatformConnectorError` |
| `/start` روی بله | هیچ پاسخی داده نمی‌شود (هندلر ثبت نمی‌شود) |
| وب‌هوک تلگرام | بدون تغییر، کار می‌کند |

### چطور بله را دوباره فعال کنیم

در فایل `.env` این دو خط را برگردانید:

```bash
BALE_ENABLED=true          # پیش‌فرض false است
BALE_BOT_TOKEN=...         # توکن ربات از @BotFather
```

سپس وب‌هوک را دوباره ثبت کنید:

```bash
python manage.py register_webhook https://your-domain.com
```

اگر پرچم پیش‌فرض پلتفرم را هم لازم دارید:

```bash
ACTIVE_PLATFORM=bale
```

و اگر می‌خواهید ربات فقط روی بله کار کند، تلگرام را هم خاموش کنید:

```bash
TELEGRAM_ENABLED=false
```

### چرا غیرفعال شد؟

- پرداخت کیف پول بله برای کاربران ایرانی در دسترس نبود؛
- پرداخت دستی کارت‌به‌کارت جایگزین شد (`PaymentRequest` + تأیید مدیر).

> توجه: پرچم `FEATURE_TELEGRAM_RUBIKA` فقط مربوط به **روبیکا** است و روی بله
> اثری ندارد. بله از طریق `BALE_ENABLED` کنترل می‌شود.

---

## سخت‌سازی کلید خاموش/روشن پلتفرم

کلید هر پلتفرم (`<PLATFORM>_ENABLED`) **ایمن** تنظیم شده است:

| مقدار | نتیجه |
|-------|--------|
| `1` `true` `yes` `on` (با هر حروف بزرگ/کوچک و فاصله) | روشن |
| `0` `false` `no` `off` یا خالی | خاموش |
| هر مقدار ناشناخته مثل `maybe` یا `ture` | **خاموش** + لاگ هشدار |

یعنی اگر اشتباه تایپی رخ دهد، پلتفرمی که عمداً خاموش کرده‌اید **به‌طور
ناخواسته روشن نمی‌شود** (fail-closed). برای خاموش کردن هر پلتفرمی
(از جمله تلگرام) کافی است:

```bash
BALE_ENABLED=false
TELEGRAM_ENABLED=false
```

اگر متغیر اصلاً تنظیم نشده باشد، پلتفرم **روشن** در نظر گرفته می‌شود تا نصب
تازه بدون تنظیم اضافی کار کند.

### بررسی هنگام راه‌اندازی

```bash
python manage.py check
```

اگر پلتفرم فعال خاموش باشد، توکن تلگرام تنظیم نشده باشد، یا پلتفرمی خاموش
باشد، هشدار می‌دهد (اخطار، نه خطا — استقرار را متوقف نمی‌کند):

```
WARNINGS
?: (nodia.W001.active-platform-disabled) ACTIVE_PLATFORM is 'bale' but BALE_ENABLED is off…
```

### وضعیت زنده

```bash
curl https://<your-domain>/api/v1/bridge/telegram_healthz/
```

```json
{"status": "ok", "platform": "telegram", "enabled": true,
 "platforms": {"bale": false, "telegram": true}, ...}
```
