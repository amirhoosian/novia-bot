# Project Analysis — nodia-bot (novia-bot)

> **Generated:** 2026-09-27 — Objective 1 (Deep Project Analysis)
> **Method:** static analysis of the working tree, no code was modified.
> Anything that could not be proven from source is marked `UNKNOWN — needs verification`.

---

## 1. Directory tree (top 3 levels)

```
novia-bot/
├── .env                       # local secrets (not committed to analysis, gitignored? see §9)
├── .env.example               # documented env template
├── .vscode/
│   └── settings.json          # editor env-manager settings
├── apps/
│   ├── __init__.py
│   ├── accounts/              # custom user + identity linking
│   │   ├── admin.py
│   │   ├── apps.py
│   │   ├── models.py
│   │   ├── serializers.py
│   │   ├── urls.py
│   │   ├── views.py
│   │   └── migrations/        # 0001_initial, 0002_userlinktoken_externalidentity, 0003_alter
│   ├── bridge/                # file relay + webhooks + command registry
│   │   ├── admin.py
│   │   ├── apps.py
│   │   ├── commands.py        # command handler registry (224 lines, largest file)
│   │   ├── constants.py
│   │   ├── exceptions.py
│   │   ├── models.py
│   │   ├── responses.py
│   │   ├── serializers.py
│   │   ├── services.py
│   │   ├── tasks.py           # Celery task
│   │   ├── urls.py
│   │   ├── utils.py
│   │   ├── views.py
│   │   └── migrations/        # 0001..0003
│   └── platforms/             # messenger connectors (not a Django app, plain package)
│       ├── base.py
│       ├── registry.py
│       ├── bale.py
│       ├── telegram.py
│       └── rubika.py
├── config/
│   ├── asgi.py
│   ├── celery.py
│   ├── settings/
│   │   ├── base.py
│   │   ├── dev.py             # DEBUG = True
│   │   └── prod.py            # DEBUG = False
│   ├── urls.py
│   └── wsgi.py
├── docs/                      # created in this session (objectives)
├── مثال مینی اپ بله/           # Bale mini-app demo (index.html/css/js, not part of Django)
├── bot_guide.py               # standalone CLI helper (webhook setup/testing)
├── test_connectors.py         # standalone mock test script (not pytest)
├── manage.py
├── requirements.txt
├── README.md                  # 833 lines, legacy docs
├── PROJECT_STRUCTURE.md       # refactoring checklist
├── REFACTORING.md
├── TEST_REPORT.md
├── doc.bale.md                # Bale Bot API reference (Persian, 1538 lines)
└── doc.rubika.md              # Rubika Bot API reference (Persian, 1381 lines)
```

No `tests/` package, no `pytest` config, no CI config, no `Dockerfile`, no `docker-compose`, no `.pre-commit-config.yaml` at time of analysis.

---

## 2. Django apps and responsibilities

| App | Type | Responsibility |
|---|---|---|
| `apps.accounts` | Django app (installed) | Custom `User` model (email/phone), JWT login/register, one-time link tokens, `ExternalIdentity` platform-identity mapping. |
| `apps.bridge` | Django app (installed) | File-transfer orchestration (`BridgeTransfer`), DRF relay/list endpoints, 3 platform webhook endpoints, command handler registry, Celery task. |
| `apps.platforms` | Plain Python package (**not** in `INSTALLED_APPS`) | `PlatformConnector` base class + Telegram/Bale/Rubika implementations + `get_connector()` registry. |
| `config` | Project package | Settings (base/dev/prod), root URLconf, Celery app, WSGI/ASGI. |

---

## 3. Models

### `apps.accounts`

| Model | Table | Field | Type / notes |
|---|---|---|---|
| **User** (`AbstractBaseUser` + `PermissionsMixin`) | `users` | `email` | `EmailField`, unique, null |
| | | `phone_number` | `CharField(20)`, unique, null |
| | | `first_name`, `last_name` | `CharField(100)`, blank |
| | | `is_staff`, `is_active` | booleans |
| | | `date_joined` | datetime |
| | | `password` | from `AbstractBaseUser` |
| | | `USERNAME_FIELD` | `"email"` |
| **UserLinkToken** | `user_link_tokens` | `user` | FK → User (`link_tokens`) |
| | | `token_hash` | `CharField(64)`, unique |
| | | `expires_at`, `used_at`, `created_at` | datetime |
| **ExternalIdentity** | `external_identities` | `user` | FK → User (`external_identities`) |
| | | `platform` | `CharField(50)` |
| | | `external_user_id` | `CharField(191)` |
| | | `external_username` | `CharField(255)`, blank |
| | | `linked_at`, `last_seen_at` | datetime |
| | | **unique** | `(platform, external_user_id)` and `(user, platform)` |

### `apps.bridge`

| Model | Table | Field | Type / notes |
|---|---|---|---|
| **TransferStatus** (`TextChoices`) | — | `pending` / `success` / `failed` | status enum |
| **BridgeTransfer** | `bridge_transfers` | `user` | FK → User (`bridge_transfers`) |
| | | `source_platform`, `target_platform` | `CharField(50)` |
| | | `source_file_ref` | `CharField(255)` |
| | | `target_chat_ref` | `CharField(191)` |
| | | `caption` | `CharField(1024)`, blank |
| | | `idempotency_key` | `CharField(128)`, null |
| | | `trigger_source` | `CharField(30)`, default `api` |
| | | `status` | choices, default `pending` |
| | | `upstream_response` | `JSONField` |
| | | `error_message` | `TextField` |
| | | `created_at`, `updated_at`, `completed_at` | datetime |
| | | **unique** | `(user, idempotency_key)`; indexes on `(user,status)`, `(src,tgt)`, `(user,idem)` |
| | | **methods** | `mark_success(payload)`, `mark_failed(msg)` |

**Relationships:** `User 1—N ExternalIdentity`, `User 1—N UserLinkToken`, `User 1—N BridgeTransfer`.
**No model stores chat history today** — `ChatMessage` does **not** exist yet (to be created in Objective 6).

---

## 4. URL endpoints

Root URLconf: `config/urls.py`.

| Path | Method | View | Purpose | Auth |
|---|---|---|---|---|
| `/admin/` | GET/POST | `django.contrib.admin` | Django admin | session/staff |
| `/api/v1/accounts/register/` | POST | `accounts.views.RegisterAPIView` | Create account | AllowAny |
| `/api/v1/accounts/login/` | POST | `accounts.views.LoginAPIView` | JWT pair (email or phone + password) | AllowAny |
| `/api/v1/accounts/link-tokens/create/` | POST | `accounts.views.LinkTokenCreateAPIView` | Issue one-time link token | IsAuthenticated (JWT) |
| `/api/v1/accounts/link-tokens/redeem/` | POST | `accounts.views.LinkTokenRedeemAPIView` | Redeem token → link platform identity | AllowAny |
| `/api/v1/accounts/identities/` | GET | `accounts.views.ExternalIdentityListAPIView` | List own linked identities | IsAuthenticated (JWT) |
| `/api/v1/bridge/relay-file/` | POST | `bridge.views.GenericRelayAPIView` | Create file relay job (API-triggered) | IsAuthenticated (JWT) |
| `/api/v1/bridge/transfers/` | GET | `bridge.views.BridgeTransferListAPIView` | List own transfers | IsAuthenticated (JWT) |
| `/api/v1/bridge/webhooks/telegram/` | POST | `bridge.views.TelegramWebhookAPIView` | Telegram webhook (file relay only) | `X-Webhook-Secret` optional |
| `/api/v1/bridge/webhooks/bale/` | POST | `bridge.views.BaleWebhookAPIView` | Bale webhook (commands + relay) | `X-Webhook-Secret` optional |
| `/api/v1/bridge/webhooks/rubika/` | POST | `bridge.views.RubikaWebhookAPIView` | Rubika webhook (file relay only) | `X-Webhook-Secret` optional |

> ⚠️ **Critical finding:** the webhook base view validates `PlatformWebhookRelaySerializer`
> (`source_user_id`, `target_platform`, `source_file_ref`, `target_chat_ref`, …) **before** handling
> commands, and returns 404 if no `ExternalIdentity` is linked. A real Bale `Update` payload
> (`update_id`, `message.text`, …) therefore **does not match** the current serializer — i.e. a real
> `/start` sent to `/api/v1/bridge/webhooks/bale/` will currently fail validation.
> `UNKNOWN — needs verification` against a live Bale call, but certain from static reading.
> Objective 5 must add a proper Bale update parser.

There is **no** `/healthz/` endpoint yet (Objective 5).

---

## 5. Command registry (`apps/bridge/commands.py`)

| Command | Handler method | Message source | Bale text | Telegram/Rubika |
|---|---|---|---|---|
| `/start` | `handle_start` | `get_welcome_message(user_id)` | Persian, file-transfer intro | default English |
| `/help` | `handle_help` | `get_help_message()` | Persian | default English |
| `/link` | `handle_link` | `get_link_message(user_id)` | Persian, prints user id | default English |
| `/send` | `handle_send` | `get_send_message()` | Persian, file instructions | default English |
| *(anything else)* | `handle_unknown_command` | inline f-string | Persian-ish English mix | same |

Registry mechanics: module-level dict `_COMMAND_HANDLERS`, lazily filled by
`get_command_handler(platform)` which registers Bale/Telegram/Rubika handlers on first call.
Public entry point: `handle_command(platform, chat_id, user_id, command) -> bool`.

**Platforms:** `BaleCommandHandler` (works — uses `BaleConnector.send_message`),
`TelegramCommandHandler` and `RubikaCommandHandler` (**stubs** — `send_message()` only logs a warning).

> Note: `/ask`, `/reset`, `/about`, `/subscribe` do **not exist yet** (Objectives 6–7).

---

## 6. Platform connectors and status

| Connector | File | Registered in `get_connector` | `download_file` | `upload_file` | `send_message` | Status |
|---|---|---|---|---|---|---|
| `BaleConnector` | `apps/platforms/bale.py` | ✅ `bale` | ✅ getFile + file URL | ✅ sendDocument | ✅ | **Working (v1 target)** |
| `TelegramConnector` | `apps/platforms/telegram.py` | ✅ `telegram` | ✅ | ✅ | ❌ missing | Keep file, disable (Obj 4) |
| `RubikaConnector` | `apps/platforms/rubika.py` | ✅ `rubika` | ✅ | ✅ (3-step) | ❌ missing | Keep file, disable (Obj 4) |

Base class `PlatformConnector` (`base.py`) provides `_validate_json_response`, `_extract_filename`,
`_get_mime_type_from_response`; `download_file/upload_file` raise `NotImplementedError`.
All connectors use synchronous `requests` (30 s timeout) and read tokens from env in `__init__`
(raising `PlatformConnectorError` when the token is missing).

**Bug found:** `apps/platforms/bale.py` `send_message()` has an unreachable duplicate
`return payload.get("result", {})` (dead line).

---

## 7. External service dependencies

| Dependency | Required at boot? | Used by | Notes |
|---|---|---|---|
| MySQL 8.0 | yes (DB access) | Django ORM | `django.db.backends.mysql` via **PyMySQL** shim (`pymysql.install_as_MySQLdb()` in `config/__init__.py`) |
| Redis | only if Celery runs async | Celery broker/result | can be bypassed with `CELERY_TASK_ALWAYS_EAGER=True` |
| Celery | imported always | `apps/bridge/tasks.py`, `config/celery.py` | `.delay()` calls in `views.py` |
| DRF | yes | all API views | `rest_framework` in `INSTALLED_APPS` |
| simplejwt | yes | login + default auth | `JWTAuthentication` is DRF default |
| `requests` | yes | all connectors | sync HTTP |
| `python-dotenv` | yes | `config/settings/base.py` (`load_dotenv()`) | |
| Bale API (`tapi.bale.ai`) | runtime only | `BaleConnector` | base URL from `BALE_API_BASE` |
| AI API (DeepSeek / GLM) | **not yet** | — | to be added in Objective 6 |

Installed versions (`.venv`, Python 3.13.15): Django 5.2.17, DRF 3.18.1, simplejwt 5.5.1,
PyMySQL 1.2.3, python-dotenv 1.2.3, requests 2.34.2, celery 5.6.3, redis 5.3.1, PyJWT 2.15.0.

---

## 8. Environment variables read from settings / code

| Variable | Read in | Default |
|---|---|---|
| `DJANGO_SECRET_KEY` | `settings/base.py` | `"change-me"` |
| `DJANGO_DEBUG` | `settings/base.py` | `"False"` (dev.py forces `True`) |
| `DJANGO_ALLOWED_HOSTS` | `settings/base.py` | `*` |
| `MYSQL_DATABASE` / `MYSQL_USER` / `MYSQL_PASSWORD` / `MYSQL_HOST` / `MYSQL_PORT` | `settings/base.py` | `bot_backend` / `root` / `root` / `127.0.0.1` / `3306` |
| `CELERY_BROKER_URL` | `settings/base.py` | `redis://127.0.0.1:6379/0` |
| `CELERY_RESULT_BACKEND` | `settings/base.py` | = broker URL |
| `CELERY_TASK_ALWAYS_EAGER` | `settings/base.py` | `"False"` |
| `CELERY_TASK_TIME_LIMIT` | `settings/base.py` | `300` |
| `DJANGO_SETTINGS_MODULE` | `manage.py`, `config/celery.py`, `config/wsgi.py`, `config/asgi.py` | `config.settings.dev` |
| `BALE_BOT_TOKEN`, `BALE_API_BASE` | `apps/platforms/bale.py` | `""` / `https://tapi.bale.ai/` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_API_BASE` | `apps/platforms/telegram.py` | `""` / `https://api.telegram.org` |
| `RUBIKA_BOT_TOKEN`, `RUBIKA_API_BASE` | `apps/platforms/rubika.py` | `""` / `https://botapi.rubika.ir/v3/` |
| `BALE_WEBHOOK_SECRET`, `TELEGRAM_WEBHOOK_SECRET`, `RUBIKA_WEBHOOK_SECRET` | `bridge/views.py` | `""` → auth **disabled** when empty |
| `AI_API_KEY`, `AI_API_BASE`, `AI_MODEL` | — | **not read anywhere yet** (Objective 6) |

`.env.example` also documents `BALE_DOWNLOAD_URL_TEMPLATE` / `BALE_UPLOAD_URL` /
`RUBIKA_*` templates which **no code reads** (stale documentation — code uses `BALE_API_BASE`).

---

## 9. Webhook endpoints and paths

| Platform | Path | Secret env | Payload handling |
|---|---|---|---|
| Telegram | `/api/v1/bridge/webhooks/telegram/` | `TELEGRAM_WEBHOOK_SECRET` | relay-serializer only, **no command support**, requires linked identity |
| Bale | `/api/v1/bridge/webhooks/bale/` | `BALE_WEBHOOK_SECRET` | commands *attempted* after serializer validation — see §4 warning |
| Rubika | `/api/v1/bridge/webhooks/rubika/` | `RUBIKA_WEBHOOK_SECRET` | relay-serializer only |

Shared secret check: header `X-Webhook-Secret`; if the env var is empty, **any caller is accepted**.

---

## 10. `requirements.txt` (as committed → resolved)

| Requirement | Constraint | Resolved |
|---|---|---|
| Django | `>=5.1,<6.0` | 5.2.17 |
| djangorestframework | `>=3.15,<4.0` | 3.18.1 |
| djangorestframework-simplejwt | `>=5.3,<6.0` | 5.5.1 |
| PyMySQL | `>=1.1,<2.0` | 1.2.3 |
| python-dotenv | `>=1.0,<2.0` | 1.2.3 |
| requests | `>=2.32,<3.0` | 2.34.2 |
| celery | `>=5.4,<6.0` | 5.6.3 |
| redis | `>=5.0,<6.0` | 5.3.1 |

No lock file, no dev/test extras, no tool config (black/isort/ruff/mypy/pytest) — added in Objective 3.

---

## 11. TODO / FIXME / HACK comments

`grep -rn "TODO|FIXME|HACK|XXX" --include=*.py --include=*.md` → **no matches** in source.
(Only prose checklists exist inside `PROJECT_STRUCTURE.md` / `README.md`.)

---

## 12. Dead code & unused imports detected

| Item | File | Evidence |
|---|---|---|
| Entire `APIResponse` class | `apps/bridge/responses.py` | never imported outside its own file |
| Entire exception hierarchy (7 classes) | `apps/bridge/exceptions.py` | never imported anywhere; `services.py` defines its **own duplicate** `BridgeServiceError` |
| Entire constants module | `apps/bridge/constants.py` | never imported anywhere |
| `is_transfer_complete()` | `apps/bridge/utils.py` | never called |
| Unreachable duplicate `return` | `apps/platforms/bale.py` `send_message()` | second `return` after first |
| `TelegramCommandHandler.send_message` / `RubikaCommandHandler.send_message` | `apps/bridge/commands.py` | stubs that only log a warning |
| `bot_guide.py` (298 lines) | repo root | standalone CLI, never imported by Django |
| `test_connectors.py` | repo root | standalone `unittest`-style script, not collected by pytest |
| `.env.example` `*_DOWNLOAD_URL_TEMPLATE` / `*_UPLOAD_URL` keys | `.env.example` | read by no code |
| `commands.py` `from abc import ABC, abstractmethod` | used ✅ | (no issue) — listed for completeness |

No other unused top-level imports found by manual scan (a `ruff` pass in Objective 3 will confirm).

---

## 13. Architecture diagram (current state)

```mermaid
flowchart TB
    subgraph Clients
        U1[Bale user]
        U2[Telegram user]
        U3[Rubika user]
        WEB[Website / API client]
    end

    subgraph "Django 5.2 (config)"
        subgraph "apps.bridge"
            WH_T["/webhooks/telegram/"]
            WH_B["/webhooks/bale/"]
            WH_R["/webhooks/rubika/"]
            REL["/relay-file/  (JWT)"]
            LIST["/transfers/   (JWT)"]
            CMD["Command registry<br/>commands.py<br/>/start /help /link /send"]
            SVC["FileRelayService"]
            TASK["Celery task<br/>process_bridge_transfer"]
            BT[("BridgeTransfer")]
        end
        subgraph "apps.accounts"
            REG["/register /login (JWT)"]
            LNK["link-tokens create/redeem"]
            IDE["/identities/"]
            U[("User")]
            EI[("ExternalIdentity")]
            ULT[("UserLinkToken")]
        end
        subgraph "apps.platforms"
            REG2["get_connector()"]
            PB[BaleConnector]
            PT[TelegramConnector]
            PR[RubikaConnector]
        end
    end

    subgraph Infra
        MYSQL[(MySQL 8)]
        REDIS[(Redis / Celery worker)]
        BALE_API[tapi.bale.ai]
        TG_API[api.telegram.org]
        RUB_API[botapi.rubika.ir]
    end

    U1 -->|update| WH_B
    U2 -->|update| WH_T
    U3 -->|update| WH_R
    WEB -->|POST JWT| REL
    WH_B --> CMD
    CMD --> PB
    WH_T --> SVC
    WH_R --> SVC
    REL --> TASK
    TASK -.->|delay| REDIS
    REDIS -.-> TASK
    SVC --> REG2
    REG2 --> PB & PT & PR
    PB --> BALE_API
    PT --> TG_API
    PR --> RUB_API
    BT --> MYSQL
    U --> MYSQL
    EI --> MYSQL
    ULT --> MYSQL
```

ASCII fallback:

```
 clients ──► DRF webhooks (/api/v1/bridge/webhooks/*)
                 │  (serializer requires linked ExternalIdentity)
                 ├──► command registry ──► BaleConnector.send_message ──► tapi.bale.ai
                 └──► FileRelayService ──► get_connector() ──► telegram/bale/rubika APIs
 clients ──► DRF API (/api/v1/...) ── JWT ──► accounts models
 relay POST ──► Celery .delay() ──► Redis ──► worker ──► BridgeTransfer rows ──► MySQL
```

---

## 14. Key risks flagged for later objectives

1. **Bale webhook payload mismatch** (§4) — blocks real `/start` end-to-end test (Objective 5).
2. **Celery `.delay()` without broker** — request path fails if Redis is down; Objective 4 sets eager mode.
3. **JWT/DRF default `IsAuthenticated`** — any new endpoint must opt out explicitly.
4. **No `ChatMessage` model, no AI service** — Objective 6 must add both.
5. **Custom `AUTH_USER_MODEL`** — Objective 4's `CUSTOM_USER` simplification is *not* safe to change
   after migrations exist; documented assumption: keep the model, disable only the auth/linking endpoints.
6. **Empty webhook secret ⇒ unauthenticated webhook** — must be documented in deployment docs.
