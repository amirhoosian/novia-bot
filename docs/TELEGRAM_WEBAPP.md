# اپلیکیشن کوچک تلگرام (Mini App)

ربات یک **اپلیکیشن کوچک (Mini App)** دارد که فهرست پلن‌های اشتراک را
داخل مرورگر داخلی تلگرام نشان می‌دهد.

- آدرس صفحه: `https://<your-domain>/api/v1/bridge/mini/`
- دستور ربات: `/mini`
- کد سرور: `apps/bridge/miniapp.py` و `MiniAppView` در `apps/bridge/views.py`

---

## ۱) چطور کار می‌کند؟

1. کاربر `/mini` را می‌زند.
2. ربات یک دکمه با قالب `web_app` می‌فرستد:

```json
{"inline_keyboard": [[{"text": "🚀 باز کردن", "web_app": {"url": "https://..."}}]]}
```

3. تلگرام صفحه را در یک مرورگر داخلی باز می‌کند و `initData` را به آدرس اضافه
   می‌کند — یک رشتهٔ امضاشده با توکن ربات.
4. سرور امضا را بررسی می‌کند (`verify_init_data`) و فقط در صورت معتبر بودن به
   دادهٔ کاربر اعتماد می‌کند.

> ⚠️ **تلگرام فقط آدرس HTTPS قبول می‌کند.** لوکال با `runserver` کار نمی‌کند؛
> برای تست از یک تونل (Cloudflare Tunnel یا ngrok) استفاده کنید.

---

## ۲) راه‌اندازی

### گام ۱: دامنه و HTTPS

یک دامنه با گواهی معتبر لازم است (مثلاً Let's Encrypt).

### گام ۲: آدرس را به ربات بدهید

```bash
# در فایل .env
MINIAPP_URL=https://your-domain.com/api/v1/bridge/mini/
```

### گام ۳: در BotFather تنظیم کنید

```
/newapp  →  یک اپ بسازید
/setmenubutton  →  آدرس Mini App را بدهید
```

### گام ۴: تست

```bash
python manage.py register_telegram_webhook https://your-domain.com
# بعد در ربات: /mini
```

---

## ۳) دریافت داده از اپ (initData)

تلگرام `initData` را به‌صورت این query string می‌فرستد:

```
user=%7B%22id%22%3A123%2C%22first_name%22%3A%22amir%22%7D&auth_date=1700000000&hash=...
```

امضا با این الگوریتم ساخته می‌شود:

```
secret_key = HMAC_SHA256(key = "WebAppData", message = bot_token)
hash       = HMAC_SHA256(key = secret_key,  message = check_string)
check_string = خطوط "key=value" برای همهٔ فیلدها (به جز hash و signature)
               که بر اساس نام کلید مرتب شده‌اند
```

**مهم:** مقادیر باید همان‌طور که در URL آمده‌اند (خام و هنوز URL-encoded) استفاده
شوند، نه نسخهٔ decode‌شده.

در پایتون:

```python
from apps.bridge.miniapp import verify_init_data

user = verify_init_data(request.GET["initData"], settings.TELEGRAM_BOT_TOKEN)
print(user["id"], user["first_name"])
```

اگر امضا نادرست باشد `MiniAppError` پرتاب می‌شود و هیچ داده‌ای پذیرفته
نمی‌شود (حتی خود صفحه هم داده کاربر را نمایش نمی‌دهد).

---

## ۴) از داخل اپ به ربات داده فرستادن

اگر می‌خواهید اپ بتواند به ربات پیام بدهد (مثلاً «پرداخت کردم»):

```javascript
const tg = window.Telegram.WebApp;
tg.ready();
tg.sendData(JSON.stringify({ action: "subscribe", plan: "pro" }));
```

در وب‌هوک، این داده در فیلد `web_app_data` از همان آپدیت پیام می‌آید.

---

## ۵) عیب‌یابی

| مشکل | علت | راه‌حل |
|------|-----|--------|
| دکمه باز نمی‌شود | آدرس HTTP است | حتماً HTTPS باشد |
| «امضای داده معتبر نیست» | `initData` دستکاری شده یا توکن اشتباه است | توکن `@BotFather` را بررسی کنید |
| صفحه خالی است | پلنی در دیتابیس نیست | `python manage.py seed_plans` |
| دکمه در نسخه قدیمی تلگرام کار نمی‌کند | کلاینت قدیمی | در تست‌ها `callback_query_id` را بررسی کنید |
