# گزارش نهایی مهاجرت — Bale → Telegram

**تاریخ:** ۱۴۰۵/۰۶/۰۷ · **وضعیت:** کامل · **تست‌ها:** ۵۷۲ سبز

---

## ۱) جدول برابری قابلیت‌ها

| قابلیت | بله | تلگرام | وضعیت |
|---|---|---|---|
| ارسال پیام | ✅ | ✅ | ✅ |
| پیام با دکمه شیشه‌ای (inline) | ✅ | ✅ | ✅ |
| کیبورد سخت (منوی مدیر) | ✅ | ✅ | ✅ |
| ویرایش پیام درجا (progress bar) | ✅ | ✅ | ✅ |
| بارگیری فایل (getFile) | ✅ | ✅ | ✅ |
| ارسال فایل (sendDocument / sendPhoto) | ✅ | ✅ | ✅ |
| دکمه‌های شیشه‌ای (callback) | ✅ | ✅ | ✅ |
| ابزارهای آفلاین فایل (۱۲ ابزار) | ✅ | ✅ | ✅ |
| OCR + پیش‌پردازش | ✅ | ✅ | ✅ |
| حافظه موقت نتایج | ✅ | ✅ | ✅ |
| محدودیت ۲۰ مگابایت | ✅ | ✅ | ✅ |
| پنل مدیریت + مدیران فرعی | ✅ | ✅ | ✅ |
| تاییدیه‌های [تایید]/[رد] | ✅ | ✅ | ✅ |
| Mini App (web_app) | ✅ | ✅ | ✅ |
| وب‌هوک | ✅ | ✅ | ✅ |
| پرداخت کیف پول بله | ✅ (غیرفعال) | — | 🚫 جایگزین شد |
| پرداخت کارت‌به‌کارت + تایید مدیر | — | ✅ | ✅ جدید |

**نتیجه:** همه قابلیت‌ها روی تلگرام برابرند. هر ۳۰ تست برابری، هر دو پلتفرم را
با ورودی یکسان اجرا و خروجی را مقایسه می‌کند.

---

## ۲) چطور توکن تلگرام بگیریم؟

1. در تلگرام [@BotFather](https://t.me/BotFather) را باز کنید.
2. `/newbot` → یک نام برای ربات بنویسید.
3. یک یوزرنیم (مثلاً `@AveniqDevBot`) انتخاب کنید.
4. توکنی که BotFather می‌دهد را در `.env` بگذارید:

```bash
TELEGRAM_BOT_TOKEN=123456789:AA...   # توکن ربات
TELEGRAM_ADMIN_USER_ID=1008962574   # شناسه عددی خودتان
```

شناسه عددی خودتان: [@userinfobot](https://t.me/userinfobot) → `/start` → عدد `Id`.

---

## ۳) چطور وب‌هوک را ثبت کنیم؟

تلگرام فقط **HTTPS** قبول می‌کند.

```bash
python manage.py register_telegram_webhook https://your-domain.com
```

خروجی نمونه:

```
Webhook registered: https://your-domain.com/api/v1/bridge/webhooks/telegram/
Current webhook: https://your-domain.com/api/v1/bridge/webhooks/telegram/
Pending updates: 0
```

دستورهای دیگر:

```bash
python manage.py register_telegram_webhook --status              # وضعیت فعلی
python manage.py register_telegram_webhook <url> --drop-pending  # پاک کردن آپدیت‌های معوق
python manage.py register_telegram_webhook --delete              # حذف وب‌هوک
```

---

## ۴) تست محلی

تلگرام به لوکال وصل نمی‌شود؛ برای تست یک تونل لازم است:

```bash
# 1) تونل (مثال Cloudflare Tunnel)
cloudflared tunnel --url http://localhost:8000

# 2) سرور را بالا بیاورید
.venv/bin/python manage.py runserver 0.0.0.0:8000

# 3) وب‌هوک را روی آدرس تونل ثبت کنید
.venv/bin/python manage.py register_telegram_webhook https://<آدرس-تونل>
```

شبیه‌سازی کامل بدون شبکه (۲۰ دستور):

```bash
python scripts/manual/simulate_telegram.py
```

خروجی نمونه:

```
20/20 commands returned HTTP 200
Bale webhook     : 200 {'ok': True, 'note': 'Bale disabled — use Telegram'}
```

---

## ۵) پرداخت کارت‌به‌کارت

جریان کار:

1. `/subscribe <کد پلن>` → ربات شماره کارت، مبلغ و نام صاحب حساب را می‌فرستد.
2. کاربر پول را واریز و **تصویر رسید** را می‌فرستد.
3. یک `PaymentRequest` با وضعیت `pending` ساخته می‌شود و به مدیر اصلی
   رسید + دکمه‌های `[✅ تایید] [❌ رد]` ارسال می‌گردد.
4. مدیر اصلی تایید/رد می‌کند؛ کاربر مطلع می‌شود و در تایید، اشتراک فعال می‌گردد.

تنظیم کارت توسط مدیر:

```bash
/admin_setcard 6037991234567890 علی رضایی ملل
```

فقط مدیر اصلی هر پلتفرم اجازه تایید دارد. مدیران فرعی برای این کار باید از
سازوکار `PendingApproval` استفاده کنند.

---

## ۶) نکته امنیتی مهم

در جریان این مهاجرت مشخص شد فایل `.env` در گیت track شده بود و **توکن واقعی
ربات** در تاریخچهٔ مخزن افتاده بود. اقدامات انجام‌شده:

- `.env` از گیت خارج و به `.gitignore` اضافه شد؛
- **توکن را حتماً در @BotFather باطل کنید و یکی جدید بسازید**، چون در
  تاریخچهٔ قبلی باقی است.

اگر تاریخچه پاک شود، `git filter-repo` یا `BFG` لازم است؛ ولی چون repo منتشر
شده، **باطل کردن توکن مهم‌تر از پاک کردن تاریخچه است**.

---

## ۷) فعال/غیرفعال کردن بله

بله فقط با یک پرچم خاموش شده و کد آن سالم است:

```bash
BALE_ENABLED=true   # برگرداندن بله
```

راهنمای کامل: `docs/DISABLED_FEATURES.md`.
