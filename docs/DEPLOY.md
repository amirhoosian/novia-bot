# راه‌اندازی و استقرار — nodia-bot

دو اسکریپت در پوشه `scripts/`:

| فایل | کاربرد |
|---|---|
| `scripts/setup-local.sh` | راه‌اندازی کامل روی کامپیوتر خودتان (idempotent) |
| `scripts/deploy.sh` | استقرار روی سرور لینوکسی با nginx + gunicorn + systemd + certbot |

---

## ۱) راه‌اندازی محلی

```bash
git clone <repo> nodia-bot && cd nodia-bot
./scripts/setup-local.sh
```

اسکریپت به‌ترتیب این کارها را انجام می‌دهد:

1. بررسی نسخه پایتون (۳٫۱۱ یا بالاتر)
2. ساخت محیط مجازی `.venv` (اگر از قبل باشد دست‌نخورده می‌ماند)
3. نصب `requirements.txt` (در صورت نبود pip از `uv` استفاده می‌کند)
4. ساخت `.env` از روی `.env.example` و اجرای `bootstrap_env`
   (تولید خودکار `DJANGO_SECRET_KEY` و `BALE_WEBHOOK_SECRET` — مقادیر موجود هرگز بازنویسی نمی‌شوند)
5. اجرای `migrate`
6. ساخت پلن‌های پیش‌فرض با `seed_plans`
7. ساخت رکورد مدیر اصلی (`BALE_ADMIN_USER_ID`، پیش‌فرض `259162804`) با `create_admin`
8. اجرای `manage.py check`

اجرای دوباره‌ی اسکریپت بی‌خطر است: پلن‌ها و رکورد مدیر دوباره ساخته نمی‌شوند.

### بعد از راه‌اندازی

در فایل `.env` این سه مقدار را وارد کنید:

```bash
BALE_BOT_TOKEN=...        # توکن ربات از @BotFather
BALE_PROVIDER_TOKEN=...   # توکن کیف پول بله (فقط روش پرداخت پشتیبانی‌شده)
AI_API_KEY=...            # اختیاری: تا وقتی خالی باشد /ask پیام «در حال راه‌اندازی» می‌دهد
```

سپس سرور را اجرا کنید:

```bash
.venv/bin/python manage.py runserver 0.0.0.0:8000
```

بررسی سلامت:

```bash
curl http://127.0.0.1:8000/api/v1/bridge/healthz/
```

---

## ۲) استقرار روی سرور

```bash
sudo ./scripts/deploy.sh your-domain.com
```

مراحل:

1. نصب `gunicorn`
2. ساخت `.env` (در صورت نبود) و `bootstrap_env`
3. `migrate` + `seed_plans` + `create_admin` + `collectstatic`
4. ساخت سرویس `systemd` روی `127.0.0.1:8000`
5. پیکربندی `nginx` (با `X-Webhook-Secret` و محدودیت ۲۵ مگابایت برای آپلود فایل)
6. صدور گواهی HTTPS با `certbot` (در صورت نصب بودن)
7. ثبت وب‌هوک در بله: `https://your-domain.com/api/v1/bridge/webhooks/bale/`

دستورهای مفید:

```bash
systemctl status nodia-bot
journalctl -u nodia-bot -f
curl https://your-domain.com/api/v1/bridge/healthz/
```

---

## ۳) نکات عملیاتی

- **بدون کلید، ربات کرش نمی‌کند.** هر دستوری که به کلید نیاز دارد پیام
  «🚧 … در حال راه‌اندازی است.» می‌دهد. وضعیت همیشه با `/status` قابل بررسی است.
- **حالت سندباکس پرداخت:** تا وقتی `BALE_PROVIDER_TOKEN` تنظیم نشود و
  `PAYMENT_SANDBOX=true` باشد، از توکن آزمایشی `WALLET-TEST-1111111111111111`
  استفاده می‌شود (پول واقعی جابه‌جا نمی‌شود).
- **پایگاه داده:** پیش‌فرض SQLite است و نیازی به MySQL ندارد. برای MySQL کافی است
  `DB_ENGINE`, `DB_NAME`, `MYSQL_USER`, `MYSQL_PASSWORD`, `MYSQL_HOST`, `MYSQL_PORT`
  را در `.env` تنظیم کنید.
- **OCR:** برای `/ocr` باید موتور Tesseract نصب باشد → `docs/INSTALL_OCR.md`.
