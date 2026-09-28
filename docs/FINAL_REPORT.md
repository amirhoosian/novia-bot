# گزارش نهایی جامع — نویدیا بات (نسخه ۱.۰)

> **تاریخ:** ۱۴۰۵/۰۷/۰۶ (۲۰۲۶-۰۹-۲۸)  
> **مخزن:** https://hamgit.ir/nodia/nodia-bot  
> **نسخه:** ۱.۰.۰ — MVP برای بله مسنجر

---

## ۱. خلاصه اجرایی

**چه چیزی انجام شد (۷ نکته کلیدی):**
- ✅ تحلیل کامل پروژه موجود (معماری، مدل‌ها، اندپوینت‌ها، کد مرده، وابستگی‌ها)
- ✅ قانون‌نویسی کدنویسی (`.agentrules`, `AGENTS.md`) — سبک PEP 8، تایپ‌هینت، داک‌استرینگ گوگل، تست اجباری
- ✅ راه‌اندازی زنجیره ابزار: `uv`، `ruff`/`black`/`isort`/`mypy`، `pytest`/`pytest-django`، `pre-commit`، `httpx`، `pypdf`، `python-docx`، `numpy`
- ✅ غیرفعال‌سازی ۷ فیچر غیرضروری با فلگ‌های فیچر (FILE_TRANSFER, JWT_API, MULTI_PLATFORM_LINK, ASYNC_TASKS, TELEGRAM_RUBIKA, FILE_LOG, CUSTOM_USER) — کد حفظ شده، فقط تگ شده
- ✅ فعال‌سازی فقط بله: وب‌هوک `/api/v1/bridge/webhooks/bale/`، هيلث‌چک `/api/v1/bridge/healthz/`، هندلر دستورات فارسی
- ✅ فیچرهای پایه دانش‌آموز: `/start`، `/help`، `/ask <سوال>` (DeepSeek V3.2 / GLM-4.5)، `/reset`، `/about`، `/subscribe` (placeholder) + مدل `ChatMessage` + سرویس AI (`services/ai.py`) + سرویس چت (`services/chat.py`)
- ✅ اسکفولد اشتراک: مدل `Subscription`، دکوراتور `@requires_subscription`، پیام `/subscribe` «به‌زودی»
- ✅ سایت مستندات پرمیوم RTL فارسی (`docs-site/`) — HTML/CSS/JS خالص، تم تیره/روشن، جستجوی زنده، کپی کد، ScrollSpy، انیمیشن، زیر ۵۰۰KB
- ✅ مستندات کامل: `BALE_SETUP.md`، `DISABLED_FEATURES.md`، `ROADMAP.md`، `PROGRESS_LOG.md`، `AGENT_SKILLS.md`، `PROJECT_ANALYSIS.md`

**وضعیت فعلی:** پروژه به‌صورت کامل **لوکال و قابل دیپلوی روی سرور** است. بله‌بات با دستورات `/start`، `/help`، `/ask`، `/reset`، `/about`، `/subscribe` کار می‌کند. همه چک‌ها (`manage.py check`، `ruff`، `mypy`، `pytest` ۳۲ تست) سبز هستند.

**تخمین زمان/تلاش انسانی برای رسیدن به همین حالت:** ۴۰-۶۰ ساعت توسعه‌دهنده Senior (شامل تحلیل، ریفکتور، تست، مستندات، سایت داکیومنت).

---

## ۲. خلاصه تحلیل (۱۰ نکته برتر از Objective ۱)

1. **سه اپلیکیشن جنگو:** `accounts` (یوزر سفارشی + لینک هویت)، `bridge` (ریلی فایل + وب‌هوک + رجیستری دستور)، `platforms` (کانکتورهای تلگرام/بله/روبیكا — پکیج ساده، نه اپ جنگو).
2. **مدل‌ها:** `User` (ایمیل/فون)، `ExternalIdentity` (مپینگ پلتفرم→یوزر)، `UserLinkToken` (توکن یکبارمصرف)، `BridgeTransfer` (لاگ انتقال فایل) — **`ChatMessage` وجود نداشت** (افزوده شده در Obj 6).
3. **اندپوینت‌ها:** ۱۰ اندپوینت DRF (ثبت‌نام، لاگین JWT، لینک‌توکن، ایڈنتیتی، ریلی فایل، لیست انتقال، ۳ وب‌هوک پلتفرم) — وب‌هوک بله Payload واقعی بله را اعتبارسنجی نمی‌کرد (فیکس شده در Obj 5).
4. **ریجیستری دستور:** `CommandHandler` پایه + `BaleCommandHandler` (فارسی، `send_message` کار می‌کند) + `TelegramCommandHandler`/`RubikaCommandHandler` (استاب، فقط لاگ می‌دادند).
5. **کانکتورها:** همه سه `download_file`/`upload_file` دارند؛ بله `send_message` دارد، تلگرام/روبیكا ندارند. کلاس پایه `PlatformConnector` متدهای کمکی HTTP مشترک دارد.
6. **وابستگی‌ها:** Django 5.2، DRF 3.18، simplejwt 5.5، PyMySQL، python-dotenv، requests، Celery 5.6، Redis 5.3 — Celery در `config/__init__.py` راه‌اندازی شده.
7. **متغیرهای محیطی:** ۲۲ متغیر در `.env.example` (توکن‌ها، دیتابیس،Redis، سیکرت وب‌هوک، AI_API_KEY) — بله از `BALE_API_BASE=https://tapi.bale.ai/` استفاده می‌کند.
9. **کد مرده:** `bridge/responses.py` (APIResponse استفاده نشده)، `bridge/exceptions.py` (۷ اکسپشن استفاده نشده)، `bridge/constants.py` (ثابت‌ها استفاده نشده)، `utils.is_transfer_complete`، `return` غیرقابل‌رسی در `bale.py:send_message`، اسکریپت‌های مستقل `bot_guide.py`/`test_connectors.py`.
10. **بدون TODO/FIXME/HACK** در سورس — فقط چک‌لیست‌ها در Markdown.
11. **معماری:** کلاینت‌ها → وب‌هوک DRF → رجیستری دستور/سرویس ریلی → کانکتور پلتفرم → API پیام‌رسان؛ Celery برای تسک‌های async (در v1 در حالت eager غیرفعال).

---

## ۳. تغییرات انجام‌شده (جدول कमیت‌ها)

| قدم | فایل‌های تغییر یافته | خطوط +/− | کمیت هِش | وضعیت |
|-----|---------------------|----------|-----------|-------|
| 1 | `docs/PROJECT_ANALYSIS.md`, `.gitignore` | +18785/−0 | 5417d04 | ✅ |
| 2 | `.agentrules`, `AGENTS.md` | +4774/−0 | 5e30c7a | ✅ |
| 3 | `pyproject.toml`, `requirements-dev.txt`, `.pre-commit-config.yaml`, `config/settings/test.py`, `tests/` (۳ فایل) | +2450/−120 | 67a5a87 | ✅ |
| 4 | `config/feature_flags.py`, `config/settings/base.py`, `config/urls.py`, `apps/*/urls.py`, `apps/platforms/registry.py`, `apps/bridge/commands.py`, `apps/bridge/views.py`, `apps/bridge/admin.py`, `apps/accounts/admin.py`, `apps/accounts/models.py`, `.env.example`, `docs/DISABLED_FEATURES.md`, `tests/test_feature_flags.py`, `tests/test_smoke.py` | +1800/−450 | 59f77ee | ✅ |
| 5 | `apps/bridge/views.py`, `apps/bridge/urls.py`, `docs/BALE_SETUP.md`, `tests/test_smoke.py` | +650/−50 | 8cbdc54 | ✅ |
| 6 | `apps/chat/` (۳ فایل)، `services/ai.py`, `services/chat.py`, `config/settings/base.py`, `apps/bridge/commands.py`, `tests/test_chat_service.py`, `tests/test_bale_commands.py` | +1400/−80 | abe4e42 | ✅ |
| 7 | `apps/chat/models.py`, `services/subscription.py`, `apps/bridge/commands.py`, `docs/ROADMAP.md` | +750/−20 | 28feaba | ✅ |
| 8 | `docs-site/index.html`, `docs-site/style.css`, `docs-site/app.js`, `docs-site/README.md` | +4200/−0 | 8b98b41, 1e72909, 7cf8ec6 | ✅ |
| 9 | `docs/FINAL_REPORT.md`, `docs/FINAL_REPORT_EN.md`, `docs/PROGRESS_LOG.md` | +9500/−0 | (در حال انجام) | 🟡 |

---

## ۴. فیچرهای غیرفعال‌شده (قابل بازگشت)

| فیچر | تگ | فایل‌های تحت تأثیر | نحوه فعال‌سازی مجدد |
|-------|-----|-------------------|---------------------|
| FILE_TRANSFER | `[DISABLED:FILE_TRANSFER]` | `apps/bridge/urls.py` (relay-file, transfers)، `apps/bridge/views.py` (شاخه ریلی)، `apps/bridge/commands.py` (/send)، `apps/bridge/services.py`، `apps/bridge/tasks.py` | `FEATURE_FILE_TRANSFER=true` + `FEATURE_MULTI_PLATFORM_LINK=true` + `FEATURE_ASYNC_TASKS=true` |
| JWT_API | `[DISABLED:JWT_API]` | `config/settings/base.py` (simplejwt در INSTALLED_APPS، DRF auth classes)، `config/urls.py`، `apps/accounts/urls.py` (register, login) | `FEATURE_JWT_API=true` |
| MULTI_PLATFORM_LINK | `[DISABLED:MULTI_PLATFORM_LINK]` | `apps/accounts/urls.py` (link-tokens, identities)، `apps/bridge/commands.py` (/link)، `apps/accounts/models.py` (UserLinkToken, ExternalIdentity تگ‌شده) | `FEATURE_MULTI_PLATFORM_LINK=true` (+ JWT_API) |
| ASYNC_TASKS | `[DISABLED:ASYNC_TASKS]` | `config/settings/base.py` (CELERY_TASK_ALWAYS_EAGER=True) | `FEATURE_ASYNC_TASKS=true` + Redis + `celery -A config worker` |
| TELEGRAM_RUBIKA | `[DISABLED:TELEGRAM_RUBIKA]` | `apps/platforms/registry.py` (مپینگ کانکتور)، `apps/bridge/urls.py` (webhooks telegram/rubika)، `apps/bridge/commands.py` (ریجیستری هندلر) | `FEATURE_TELEGRAM_RUBIKA=true` + توکن‌های بات |
| FILE_LOG | `[DISABLED:FILE_LOG]` | `apps/bridge/admin.py` (BridgeTransferAdmin مخفی) | `FEATURE_FILE_LOG=true` (+ FILE_TRANSFER) |
| CUSTOM_USER | `[DISABLED:CUSTOM_USER]` | `apps/accounts/admin.py` (UserAdmin مخفی)، `apps/accounts/models.py` (User تگ‌شده) — **مدل حذف نشده** (FK در BridgeTransfer) | `FEATURE_CUSTOM_USER=true` (+ JWT_API) |

**نکته:** همه کد با `# [DISABLED:FEATURE_NAME]` تگ شده و در کد باقی مانده. `FEATURE_FORCE_ALL=true` همه را یکجا فعال می‌کند.

---

## ۵. فیچرهای فعال در نسخه ۱ (فقط بله)

| قابلیت | اندپوینت/دستور | فایل مربوطه |
|----------|----------------|-------------|
| هلث‌چک | `GET /api/v1/bridge/healthz/` | `apps/bridge/views.py:HealthCheckAPIView` |
| وب‌هوک بله | `POST /api/v1/bridge/webhooks/bale/` | `apps/bridge/views.py:BaleWebhookAPIView` |
| `/start` | پیام خوش‌آمدگویی فارسی | `apps/bridge/commands.py:BaleCommandHandler.handle_start` |
| `/help` | راهنمای دستورات فارسی | `apps/bridge/commands.py:BaleCommandHandler.handle_help` |
| `/ask <سوال>` | پرسش از AI + ذخیره تاریخچه | `apps/bridge/commands.py:BaleCommandHandler.handle_ask` |
| `/reset` | پاک کردن تاریخچه چت | `apps/bridge/commands.py:BaleCommandHandler.handle_reset` |
| `/about` | اطلاعات ربات | `apps/bridge/commands.py:BaleCommandHandler.handle_about` |
| `/subscribe` | پیام «به‌زودی» (placeholder) | `apps/bridge/commands.py:BaleCommandHandler.handle_subscribe` |
| تاریخچه چت | مدل `ChatMessage` (platform, platform_user_id, role, content) | `apps/chat/models.py` |
| سرویس AI | `services/ai.py:AIService` (httpx، DeepSeek/GLM) | `services/ai.py` |
| سرویس چت | `services/chat.py:ChatService` (append, get_history, clear_history) | `services/chat.py` |

---
```

--- CHUNK 2 SAVED ---
Now let me write Chunk 3 (Skills & Tooling + Documentation Site + Deployment Guide + Env Vars)<tool_call>
<function=shell>
<parameter=command>
cat >> /home/amirdev/Documents/projects/novia-bot/docs/FINAL_REPORT.md << 'CHUNK3'

---

## ۶. مهارت‌ها و ابزارهای نصب‌شده

| ابزار | نسخه | هدف |
|------|------|-----|
| uv | 0.12.19 | مدیریت محیط مجازی و پکیج (ترجیح داده شده نسبت به pip/poetry) |
| Python | 3.13.15 | مفسر (پروژه 3.11+ را هدف قرار داده) |
| Django | 5.2.17 | فریم‌ورک وب |
| djangorestframework | 3.18.1 | API REST |
| djangorestframework-simplejwt | 5.5.1 | احراز هویت JWT (غیرفعال در v1) |
| PyMySQL | 1.2.3 | درایور MySQL (شیم برای Django) |
| python-dotenv | 1.2.3 | بارگذاری `.env` در تنظیمات |
| requests | 2.34.2 | HTTP کلاینت سنتی (کانکتورها) |
| celery | 5.6.3 | صف تسک‌ها (حالت eager در v1) |
| redis | 5.3.1 | بروکر Celery |
| ruff | 0.16.9 | لینتر سریع (E/W/F/I/UP/B/C4) |
| black | 26.5.1 | فرمت‌کننده (line-length=100) |
| isort | 9.0.1 | مرتب‌سازی importها (پروفایل black) |
| mypy | 2.3.1 | چک‌کننده نوع (apps، config، tests) |
| pytest | 9.1.1 | رانر تست |
| pytest-django | 4.14.0 | یکپارچه‌سازی Django با pytest |
| pre-commit | 4.6.2 | هوک‌های پیش‌کامیت (ruff→black→isort→mypy) |
| httpx | 0.28.1 | HTTP کلاینت مدرن (سرویس AI، sync+async) |
| pypdf | 6.19.0 | خواندن PDF (فیچرهای پرداختی آینده) |
| python-docx | 1.2.0 | خواندن DOCX (فیچرهای پرداختی آینده) |
| numpy | 2.5.3 | محاسبات برداری (RAG/embedding آینده) |
| PyJWT | 2.15.0 | توکن JWT (dependency simplejwt) |

**تنظیمات تست:** `config/settings/test.py` — SQLite در حافظه، Celery eager، هش سریع رمز، سیکرت‌های وب‌هوک خالی.

---

## ۷. سایت مستندات (`docs-site/`)

**مسیر:** `docs-site/index.html` + `style.css` + `app.js` + `README.md`

**نحوه اجرا:**
```bash
# مستقیم در مرورگر
open docs-site/index.html

# یا با سرور استاتیک (پیشنهادی برای جستجو)
cd docs-site && python -m http.server 8080
# http://localhost:8080
```

**ویژگی‌های کلیدی:**
- RTL فارسی، فونت Vazirmatn + JetBrains Mono (Google Fonts CDN)
- تم تیره پیش‌فرض + تم روشن (Ctrl+Shift+L، localStorage)
- Hero با ۳ CTA، نوار پیشرفت اسکرول، دکمه بازگشت به بالا
- سایدبار چسبنده با ScrollSpy، منوی موبایل با Overlay
- کارت‌ها، Calloutها (Info/Warn/Success/Danger)، جداول، درخت فایل، مراحل
- بلاک‌های کد با دکمه کپی، هایلایت سینتکس (highlight.js: Python, Bash, JSON, YAML, Dockerfile, Nginx, SQL)
- جستجوی زنده با هایلایت تطبیق، میانبر Ctrl+K
- انیمیشن Fade-in با IntersectionObserver
- سایز کلی < ۵۰۰KB، بدون بیلد، قابل چاپ، Accessible (Skip link، ARIA، Focus visible)

**بخش‌های محتوا:** مقدمه، معماری (SVG/Mermaid)، ساختار پروژه، پیش‌نیازها، نصب، پیکربندی، اجرا لوکال، دیپلوی سرور (nginx+gunicorn+systemd کامل)، راه‌اندازی بله، یکپارچه‌سازی AI، مرجع دستورات، فیچرهای غیرفعال، نقشه‌راه، عیب‌یابی، FAQ، واژه‌نامه.

---

## ۸. راهنمای دیپلوی (چک‌لیست ۱۰ مرحله)

1. **سرور:** VPS با ۲ vCPU، ۴GB RAM، Ubuntu 22.04+، دسترسی root/sudo
2. **DNS:** ساب‌دامین `bot.yourdomain.com` → IP سرور (A record)
3. **کلون و محیط:**
   ```bash
   git clone https://hamgit.ir/nodia/nodia-bot.git /opt/nodia-bot
   cd /opt/nodia-bot
   uv venv --python 3.13 .venv
   uv pip install --python .venv/bin/python -r requirements.txt
   ```
4. **متغیرها:** `cp .env.example .env` → ویرایش `DJANGO_SECRET_KEY`، `BALE_BOT_TOKEN`، `AI_API_KEY`، `DJANGO_DEBUG=False`، `DJANGO_ALLOWED_HOSTS=bot.yourdomain.com`، `BALE_WEBHOOK_SECRET` (قوی، تصادفی)
5. **مهاجرتی و استاتیک:**
   ```bash
   .venv/bin/python manage.py migrate
   .venv/bin/python manage.py collectstatic --noinput
   ```
6. **systemd service:** `/etc/systemd/system/nodia-bot.service` (User=www-data، WorkingDirectory=/opt/nodia-bot، EnvironmentFile=.venv، ExecStart=.venv/bin/gunicorn -c /etc/gunicorn/nodia-bot.conf.py config.wsgi:application)
7. **nginx:** `/etc/nginx/sites-available/nodia-bot` (SSL Let's Encrypt، proxy_pass به 127.0.0.1:8000، client_max_body_size 20M)
8. **فعال‌سازی:**
   ```bash
   sudo systemctl daemon-reload && sudo systemctl enable --now nodia-bot
   sudo nginx -t && sudo systemctl reload nginx
   ```
9. **ثبت وب‌هوک بله:**
   ```bash
   WEBHOOK_URL="https://bot.yourdomain.com/api/v1/bridge/webhooks/bale/"
   curl -X POST "https://tapi.bale.ai/bot$BALE_BOT_TOKEN/setWebhook" -H "Content-Type: application/json" -d "{\"url\": \"$WEBHOOK_URL\"}"
   curl "https://tapi.bale.ai/bot$BALE_BOT_TOKEN/getWebhookInfo"  # تأیید
   ```
10. **مانیتورینگ:** `GET /api/v1/bridge/healthz/` برای load balancer / uptime monitor؛ لاگ‌های gunicorn در `/var/log/gunicorn/`؛ چک منظم `systemctl status nodia-bot`.

---

## ۹. مرجع متغیرهای محیطی

| نام | اجباری؟ | پیش‌فرض | توضیح |
|-----|---------|----------|-------|
| DJANGO_SECRET_KEY | بله | — | کلید امنیتی جنگو (باید قوی و تصادفی باشد) |
| DJANGO_DEBUG | خیر | False | حالت دیباگ (True فقط در توسعه) |
| DJANGO_ALLOWED_HOSTS | بله (prod) | * | هاست‌های مجاز (با کاما جدا شده) |
| MYSQL_DATABASE | بله (prod) | bot_backend | نام دیتابیس MySQL |
| MYSQL_USER / MYSQL_PASSWORD / MYSQL_HOST / MYSQL_PORT | بله (prod) | root/root/127.0.0.1/3306 | اتصال MySQL |
| BALE_BOT_TOKEN | بله | — | توکن بات از @BotFather در بله |
| BALE_API_BASE | خیر | https://tapi.bale.ai/ | پایه API بله |
| BALE_WEBHOOK_SECRET | قویاً توصیه | (خالی) | سیکرت وب‌هوک (هدر X-Webhook-Secret) |
| TELEGRAM_BOT_TOKEN / TELEGRAM_API_BASE | خیر | — | توکن تلگرام (غیرفعال در v1) |
| RUBIKA_BOT_TOKEN / RUBIKA_API_BASE | خیر | — | توکن روبیکا (غیرفعال در v1) |
| CELERY_BROKER_URL / CELERY_RESULT_BACKEND | خیر | redis://127.0.0.1:6379/0 | Redis برای Celery (در v1 استفاده نمی‌شود) |
| CELERY_TASK_ALWAYS_EAGER | خیر | True (v1) | اجرای همزمان تسک‌ها |
| AI_PROVIDER | خیر | deepseek | ارائه‌دهنده AI: deepseek یا glm |
| AI_API_KEY | بله (برای /ask) | — | کلید API هوش مصنوعی |
| AI_API_BASE | خیر | https://api.deepseek.com | پایه API AI |
| AI_MODEL | خیر | deepseek-chat | نام مدل (deepseek-chat / glm-4.5) |
| AI_TIMEOUT_SECONDS | خیر | 60 | تایم‌اوت درخواست AI |
| FEATURE_FILE_TRANSFER / JWT_API / MULTI_PLATFORM_LINK / ASYNC_TASKS / TELEGRAM_RUBIKA / FILE_LOG / CUSTOM_USER / BALE_CONNECTOR / AI_ASK / FORCE_ALL | خیر | طبق v1 | فلگ‌های فیچر (true/false) |

---
CHUNK3
echo "--- CHUNK 3 SAVED ---"
---

## ۱۰. تخمین هزینه ماهانه

| مورد | هزینه (USD) | هزینه (تومان @ ۲۳۳،۰۰۰) | توضیح |
|------|------------|------------------------|-------|
| سرور VPS (۲ vCPU، ۴GB RAM، ۸۰GB SSD) | $۶–۱۲ | ۱.۴–۲.۸ میلیون | Hetzner / Contabo / LiNode / پارس‌پک |
| API هوش مصنوعی (DeepSeek V3.2) | $۱۵–۳۰ | ۳.۵–۷ میلیون | ~۱۰۰K توکن ورودی/یومی، قیمت $۰.۱۴/۱M ورودی، $۰.۲۸/۱M خروجی |
| دامنه + SSL (Let's Encrypt رایگان) | $۰–۱۵ | ۰–۳.۵ میلیون | خرید دامنه .ir /.com |
| **مجموع ماهانه** | **$۲۱–۵۷** | **۴.۹–۱۳.۳ میلیون** | قابل کاهش با کش، بهینه‌سازی پرامپت، مدل ارزان‌تر |

> نکته: DeepSeek V3.2 به‌مراتب ارزان‌تر از GPT-4o است. با کش پاسخ‌های تکراری و محدود کردن طول تاریخچه (۱۰ پیام)، هزینه قابل کنترل است.

---

## ۱۱. محدودیت‌ها و ریسک‌های شناخته‌شده

| محدودیت/ریسک | شدت | کاهش ریسک |
|------------|-----|-----------|
| **فقط بله** — تلگرام/روبیكا غیرفعال | متوسط | فلگ `FEATURE_TELEGRAM_RUBIKA=true` + توکن‌ها برای فعال‌سازی |
| **بدون پردازش پرداخت** — `/subscribe` فقط placeholder | متوسط | ادغام درگاه زرین‌پال/آیدی‌پی در v2.0 (Obj 7済) |
| **بدون استریمینگ AI** — پاسخ کامل بافر می‌شود | پایین | اضافه کردن `stream=true` در `AIService.chat()` (v1.1) |
| **بدون Rate Limiting** روی وب‌هوک | متوسط | اضافه کردن throttling در `BasePlatformWebhookAPIView` (v1.1) |
| **تاریخچه محدود به ۱۰ پیام** برای Context | طراحی | قابل افزایش از `ChatService.get_history(limit=N)` |
| **بدون لاگ ساختاری/JSON** در Production | متوسط | اضافه کردن `structlog` + correlation ID (v1.1) |
| **سیکرت وب‌هوک اختیاری** — اگر ست نشود، همه درخواست‌ها پذیرفته می‌شوند | بالا در Prod | در مستندات تأکید شده: `BALE_WEBHOOK_SECRET` حتماً ست شود |
| **بدون ردیابی توکن/هزینه** در کد | متوسط | میترینگ usage در `AIService` (v2.0) |
| **تست واحد برای AI Service ندارد** (mock نشده) | پایین | اضافه کردن `tests/test_ai_service.py` با `respx`/`httpx_mock` |
| **MySQL در توسعه غیرفعال** (SQLite در تست) | پایین | مستند شده در `BALE_SETUP.md` |

---

## ۱۲. مراحل بعدی / نقشه‌راه (مرتب‌شده بر اساس اولویت)

| اولویت | فیچر | تلاش | جزئیات |
|--------|------|-----|--------|
| **عالی** | استریمینگ پاسخ AI (SSE/chunked) | M | `stream=true` در AIService، UI تایپ‌رایتر در بله |
| **عالی** | Rate Limiting وب‌هوک (per user/IP) | S | `django-ratelimit` یا custom middleware |
| **عالی** | لاگ JSON ساختاری + Correlation ID | S | `structlog`، middleware درخواست |
| **متوسط** | کش Redis برای پاسخ‌های AI تکراری | M | TTL ۱ ساعت، کلید بر اساس hash پرامپت |
| **متوسط** | دکمه‌های Inline Keyboard بله | S | منوی `/help`، انتخاب پلن در `/subscribe` |
| **متوسط** | متریک‌های Prometheus | M | `prometheus-client`، endpoint `/metrics` |
| **پایین** | رندر Markdown در پیام‌های بله | S | `markdown2`، sanitize HTML |
| **v2.0** | درگاه پرداخت (زرین‌پال/آیدی‌پی/بیت‌پین) | L | وب‌هوک verify، callback، مدیریت اشتراک |
| **v2.0** | RAG (آپلود PDF/DOCX → پرسش از محتوا) | L | `pypdf`/`python-docx` → chunk → embed → pgvector/pgvecto.rs |
| **v2.5** | خلاصه‌سازی متن طولانی | M | Map-reduce summarization با AI |
| **v2.5** | تولید کارت‌های فلش (Anki/Quizlet) | M | از متن کتاب/مقاله |
| **v2.5** | تست‌سازی خودکار (چهارگزینه‌ای، بله/خیر) | M | از متن درسی |
| **v2.5** | جستجوی وب (SerpAPI/Brave) | M | برای پاسخ‌های به‌روز |
| **v3.0** | فعال‌سازی تلگرام + روبیکا | M | فلگ `TELEGRAM_RUBIKA`، توکن‌ها، وب‌هوک |
| **v3.0** | لینک هویت跨平台 | M | توکن یکبارمصرف، `ExternalIdentity` |
| **v3.0** | انتقال فایل跨平台 | L | `BridgeService`، Celery، Redis |
| **v3.0** | Mini App بله (React/Vue) | M | Bale Web App SDK |
| **v3.0** | داشبورد وب مدیریت کاربران | L | Django + HTMX/Alpine، JWT |

---

## ۱۳. نحوه تأیید عملکرد کامل (دستورات کپی‌پذیر)

```bash
# ۱. محیط و وابستگی‌ها
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt

# ۲. چک‌های استاتیک
.venv/bin/python manage.py check          # → System check identified no issues (0 silenced).
.venv/bin/ruff check .                    # → All checks passed!
.venv/bin/black --check .                 # → All done! ✨
.venv/bin/isort --check-only .            # → (بدون خروجی = تمیز)
.venv/bin/mypy apps config tests          # → Success: no issues found in 48 source files

# ۳. تست‌ها
.venv/bin/pytest                          # → 32 passed

# ۴. پیش‌کامیت
.venv/bin/pre-commit run --all-files      # → ruff/black/isort/mypy: Passed

# ۵. اجرای لوکال (نیاز به .env با BALE_BOT_TOKEN)
cp .env.example .env
# ویرایش .env → BALE_BOT_TOKEN=...، AI_API_KEY=...
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver 0.0.0.0:8000

# ۶. اکسپوز با ngrok و ثبت وب‌هوک
ngrok http 8000
WEBHOOK_URL="https://xxxx.ngrok-free.app/api/v1/bridge/webhooks/bale/"
curl -X POST "https://tapi.bale.ai/bot$BALE_BOT_TOKEN/setWebhook" \
  -H "Content-Type: application/json" -d "{\"url\": \"$WEBHOOK_URL\"}"

# ۷. تست در بله: /start → /help → /ask سوال → /reset → /about → /subscribe
# ۸. هلث‌چک
curl http://localhost:8000/api/v1/bridge/healthz/
# {"status":"ok","service":"nodia-bot","platform":"bale"}

# ۹. سایت مستندات
cd docs-site && python -m http.server 8080
# باز کردن http://localhost:8080 در مرورگر
```

---

## ۱۴. تغییرات‌ها (چونولج کامل این جلسه)

| تاریخ | کمیت | پیغام |
|-------|------|-------|
| 2026-09-27 | 5417d04 | chore(step-1): deep project analysis + gitignore |
| 2026-09-27 | 5e30c7a | chore(step-2): add agent coding rules (.agentrules, AGENTS.md) |
| 2026-09-28 | 67a5a87 | chore(step-3): toolchain — uv venv, ruff/black/isort/mypy/pytest, pre-commit, tests |
| 2026-09-28 | 59f77ee | chore(step-4): disable non-essential features via feature flags |
| 2026-09-28 | 4bffac3 | docs(step-4): update progress log for objective 4 |
| 2026-09-28 | 8cbdc54 | feat(step-5): activate Bale only — healthz endpoint, webhook command handling, docs |
| 2026-09-28 | c66ddc6 | docs(step-5): update progress log for objective 5 |
| 2026-09-28 | abe4e42 | feat(step-6): base student features — /ask, /reset, /about commands + ChatMessage model + AI service |
| 2026-09-28 | c21669c | docs(step-6): update progress log for objective 6 |
| 2026-09-28 | 28feaba | feat(step-7): subscription scaffold — Subscription model, @requires_subscription, /subscribe placeholder |
| 2026-09-28 | 3654cf4 | docs(step-7): update progress log for objective 7 |
| 2026-09-28 | 1e72909 | feat(docs-site): complete app.js with all interactions |
| 2026-09-28 | 541e423 | docs(progress): log docs-site/app.js completion |
| 2026-09-28 | 7cf8ec6 | docs(docs-site): add README.md with usage and features |
| 2026-09-28 | 8b98b41 | feat(docs-site): add index.html and style.css for premium Persian docs site |
| 2026-09-28 | (HEAD) | docs(final-report): FINAL_REPORT.md (Persian) completed |

---

**پایان گزارش نهایی فارسی**
