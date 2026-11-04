# NOVIA — راهنمای کامل پروژه

این سند مرجع رسمی معماری و وضعیت پروژه است و بر اساس کد واقعی مخزن نوشته
شده است. هر عبارت اینجا یا «پیاده‌سازی شده» است یا صراحتاً به عنوان
«محدودیت شناخته‌شده» علامت خورده است. قابلیت برنامه‌ریزی‌شده هرگز به عنوان
قابلیت موجود مستند نمی‌شود.

---

## ۱. هدف پروژه و وضعیت فعلی

NOVIA یک ربات تلگرام بر پایه Django 5.2 + Django REST Framework است که
ابزارهای آفلاین فایل (PDF، تصویر، آرشیو، تبدیل فرمت)، هوش مصنوعی، کیف پول،
اشتراک و فروش، و یک پنل مدیریت یکپارچه بین ربات و مینی‌اپ تلگرام فراهم
می‌کند.

پلتفرم فعال: **تلگرام** (``ACTIVE_PLATFORM=telegram``). بله موقتاً غیرفعال
است (``BALE_ENABLED=false``) و ربکا پیاده‌سازی نشده است.

وضعیت: هسته اصلی (ابزارهای فایل، کیف پول، پرداخت، مدیریت یکپارچه،
مینی‌اپ) پیاده‌سازی و تست شده است. محدودیت‌های شناخته‌شده در بخش ۱۱ آمده
است.

---

## ۲. معماری اجرایی و چرخه عمر درخواست

```
Telegram update
      │
      ▼
POST /api/v1/bridge/webhooks/telegram/     apps/bridge/views.py
      │  BasePlatformWebhookAPIView._dispatch
      ├─ احراز هویت وب‌هوک (secret token)
      ├─ دروازه‌ها: maintenance / ban / عضویت اجباری
      ├─ throttle لغزنده به ازای هر کاربر
      ├─ successful_payment / pre_checkout_query
      ├─ callback_query → ثبت‌کننده‌های پرچنده (dispatch_callback)
      ├─ document/photo → apps/payments (رسید) یا apps/files (ابزار)
      └─ text → support → منو → AI → ابزار فایل
                    │
                    ▼
            apps/bridge/commands.py  (CommandHandler بودن نازک)
                    │
                    ▼
            apps/<app>/services.py   (منطق کسب‌وکار)
                    │
                    ▼
            Django ORM → SQLite (dev/test) / MySQL (prod)
                    │
                    ▼
            کانکتور پلتفرم: apps/platforms/telegram.py
```

**قاعده معماری:** کانکتورها فقط ترجمه به/از API پلتفرم می‌کنند؛ منطق
کسب‌وکار در ``services.py`` هر اپ زندگی می‌کند؛ ویوها و هندلرها نازک‌اند.

استقرار تولید: ``gunicorn`` با ۳ ورکر و رشته‌های ``gthread``، بدون کش
مشترک (``ASYNC_TASKS`` غیرفعال است، پس ``LocMemCache`` خصوص هر پروسه است).
به همین دلیل **وضعیت در دیتابیس نگه داشته می‌شود، نه در کش**.

---

## ۳. اپ‌ها و مسئولیت‌ها

| اپ | مسئولیت |
|---|---|
| ``apps/accounts`` | مدل ``User`` سفارشی و پیوند هویت بین پلتفرم‌ها |
| ``apps/bridge`` | وب‌هوک‌ها، رجیستری دستورات، کیبوردها، ناوبری، مینی‌اپ، داشبورد کاربر |
| ``apps/platforms`` | کانکتور تلگرام/بله/ربکا + رجیستری + ``build_inline_markup`` |
| ``apps/core`` | مجوزها/نقش‌ها، ``bot_settings``، ``system_config``، محدودسازی نرخ، خطاها، وضعیت سرویس |
| ``apps/users`` | ``UserProfile`` (نقش، نام، آخرین فعالیت، ban) |
| ``apps/files`` | ابزارهای آفلاین فایل + وضعیت ``PendingState`` + تحویل |
| ``apps/adminpanel`` | هویت/مجوز یکپارچه (``auth``)، سرویس‌های دامنه (``domain``)، پنل ادمین ربات، API ادمین وب‌اپ، CRM، محدودیت‌ها، صداگذاری |
| ``apps/payments`` | ``Payment`` (کیف پول بله)، ``PaymentRequest``، ``TopUp``، ``Product``، ``PaymentMethod``، ``Card``، ``Gateway``، ``Order``، ``PurchasePayment`` |
| ``apps/subscriptions`` | ``Plan``، ``Subscription``، ``Discount``، ``Exemption`` |
| ``apps/wallet`` | ``Wallet`` + ``WalletTransaction`` (چیدمان دفتری) |
| ``apps/billing`` | ``PlanService``، ``CouponService``، ``QuotaService`` + API تجاری مالک |
| ``apps/support`` | تیکت کاربر ↔ ادمین |
| ``apps/logs`` | ``EventLog`` + کانال لاگ تلگرام + تایید شارژ اینلاین |
| ``apps/ai`` | گیت‌وی چندکلیده AI + سهمیه توکن |
| ``apps/analytics`` | داشبورد درآمد/مصرف + خروجی CSV |

---

## ۴. مدل‌های مهم و روابط

### هویت و نقش

```
UserProfile (platform, user_id, role, username, first/last_name, is_banned, first/last_seen_at)
AdminUser (platform, user_id, role=main|sub, permissions=[...],
           permission_overrides={permission: bool}|null, is_active)
```

* **مالک (Owner)** = ``<PLATFORM>_ADMIN_USER_ID`` از محیط — تنها مالک؛
  هیچ مسیر ادمینی نمی‌تواند مالک بسازد یا تغییر دهد.
* **ادمین** = سطر فعال ``AdminUser`` با نقش ``sub``.
* **کاربر ویژه (premium)** = ``Subscription`` معتبر. مالکیت ادمین نیست.
* **کاربر عادی** = بقیه.

نقش موثر برای مینی‌اپ توسط
``apps/core/roles.py:RoleService.resolve`` محاسبه می‌شود و مجوزهای خرد
توسط ``apps/adminpanel/auth.py:AdminAuth.resolve``. هر دو از همان رکوردهای
دیتابیس می‌خوانند، بنابراین interface هیچ نقش مستقل ندارد.

### مالی

```
Wallet.balance ──< WalletTransaction.type / amount / balance_after
Plan ──< Subscription ──< PurchasePayment / TopUp / PaymentRequest
Product ──< Plan ; Product ──< Order ──< PurchasePayment
PaymentMethod(card_to_card|online_gateway) ──< Card
Gateway(zarinpal|idpay) با config رمزنگاری‌شده
```

``WalletService`` تنها مسیر تغییر موجودی است: ``deposit``، ``adjust`` و
``withdraw`` همگی یک ``WalletTransaction`` می‌نویسند. هیچ هندلری مستقیماً
``balance`` را نمی‌نویسد.

### وضعیت ابزارهای فایل

```
PendingState (platform, user_id) unique  → اقدام/مرحله/فایل + merge_parts
UploadedFile → receipt و تاریخچه عملیات
ProcessedFile → کش نتیجه (TTL یک ساعت)
TempFile → کپی پارک‌شده دانلود، بلافاصله بعد از آپلود حذف می‌شود
```

---

## ۵. معماری هویت، نقش، مجوز و احراز اختیار

**یک منبع authoritative:** دیتابیس. هر دو interface از یک رجیستری
مشترک استفاده می‌کنند:

```
Telegram: apps/adminpanel/admin_panel.py  (callback اpan:)
WebApp:   apps/adminpanel/admin_api.py    (/api/v1/webapp/admin/*)
                 │
                 ▼
        apps/adminpanel/auth.py    → Identity (role, permissions)
                 │
                 ▼
        apps/adminpanel/domain.py  → AdminService (موتور عملیات)
                 │
                 ▼
        AdminAuditLog + notify_owner + WalletService
```

### نردبان نقش‌ها

``owner → admin → premium → free``

### مجوزهای خرد ادمین

ادمین عادی در نبود تصمیم صریح مالک، همهٔ مجوزهای عملیاتی کاتالوگ را به‌صورت
پیش‌فرض دریافت می‌کند. ``permission_overrides = null`` یعنی «تصمیمی ثبت نشده»؛
نقشهٔ بولی، انتخاب صریح مالک را نگه می‌دارد و ``false`` را پس از راه‌اندازی
مجدد یا ویرایش پروفایل دوباره فعال نمی‌کند. انتخاب صریح خالی نیز یک محدودیت
معتبر است. همین پیش‌فرض برای رکوردهای قدیمی بدون تصمیم ثبت‌شده و
``admin_added``های تاریخی با فهرست خالی اعمال می‌شود.

| کلید | معنا |
|---|---|
| ``users.view`` | جستجو و دیدن پروفایل |
| ``users.manage`` | مسدودسازی، آزادسازی، اعطای ویژه |
| ``users.message`` | ارسال پیام تکی |
| ``wallet.view`` | دیدن موجودی و تراکنش |
| ``wallet.adjust`` | تغییر موجودی |
| ``payments.view`` / ``payments.manage`` | دیدن / تایید یا رد پرداخت |
| ``products.view`` | دیدن محصولات |

این هشت کلید، کاتالوگ کامل مجوزهای استاندارد فعلی هستند. کلیدهای قدیمی
``AdminUser.permissions`` (``users``، ``wallet``، ``payments``، ``plans``،
``tickets``…) توسط ``expand_legacy`` به مجموعهٔ کلیدهای خرد نگاشت می‌شوند.
مهاجرت ``0003_permission_overrides`` انتخاب‌های ثبت‌شدهٔ مالک را حفظ می‌کند؛
``admin_perms: []`` محدودیت صریح باقی می‌ماند و رکوردهای بدون تصمیم یا
``admin_added: []`` از پیش‌فرض کامل استفاده می‌کنند.

### محافظت‌های فقط-مالک

شامل ``admins.manage``، ``settings.manage``، ``owner.manage``، کنترل وضعیت
سراسری ربات و کانال‌ها، ``activity.view``، ``tools.history``،
``statistics.view``، ``products.manage``، ``sales.manage`` و
``broadcast.send`` است. این‌ها:

* هرگز به ادمین عادی اعطا نمی‌شوند (``AdminAuth.grant_admin`` /
  ``set_permissions`` اعتبارسنجی می‌کنند)؛
* در ``Identity.can`` برای غیرمالک همیشه ``False`` هستند؛
* در لیست مجوزهای بازگشتی به فرانت‌اند ظاهر نمی‌شوند.

مسیرهای مالک: ``rbac.can(user_id, "manage_admins"|"pricing"|"global_settings"|
"delete_user")``، ``MAIN_ONLY_ACTIONS`` در ``apps/adminpanel/rbac.py``.
آمار عملیاتی، تاریخچهٔ فعالیت و ``top_tools`` فقط برای مالک است. شناسهٔ مالک
فقط از شناسهٔ پیکربندی‌شدهٔ همان پلتفرم resolve می‌شود و ادعاهای payload
مانند role، ``is_owner`` یا فهرست مجوزها مبنای دسترسی نیستند.

### جریان‌های پنل ادمین تلگرام

* ``/admin`` → پنل شیشه‌ای **فقط مالک** (``apps/adminpanel/panel.py``،
  پیشوند ``adm:``): آمار، درگاه/کارت، کلیدهای AI، CRM، سلامت، کانال لاگ،
  و سوییچ‌های سراسری.
* ``/apanel`` → پنل عملیاتی **هر ادمین مجاز**
  (``apps/adminpanel/admin_panel.py``، پیشوند ``apan:``): آمار، جستجو و
  مدیریت کاربران و مالی بر اساس مجوزهای ثبت‌شده. پیام همگانی و مدیریت ادمین
  فقط برای مالک است.
* هر دو از همان ``AdminAuth``/``AdminService`` صدا زده می‌شوند.

### WebApp

* **احراز هویت:** ``initData`` تلگرام با HMAC و توکن ربات تأیید می‌شود
  (``apps/bridge/webapp_views.py:_authenticate``).
* **مسیرهای ادمین جدید** (``apps/adminpanel/admin_api.py``):
  ``/permissions/``، ``/users/``، ``/users/<id>/``، ``/wallet/``،
  ``/ban/``، ``/special/``، ``/stats/``، ``/sales/`` و مدیریت ادمین.
* **محرمانگی فرانت‌اند:** تب‌ها از پاسخ ``/permissions/`` مشتق می‌شوند
  (``visibleAdminTabs()``). این فقط UX است؛ هر endpoint مستقل مجوز را
  دوباره بررسی می‌کند. ``top_tools`` از API آمار برای ادمین عادی حذف می‌شود.
* **مسیرهای فقط-مالک موجود** (``/api/v1/admin/*`` پوشش ``billing_views``،
  ``settings_api``، ``ai_views``، ``analytics_views``، ``logs_views``)
  حفظ شده‌اند و همچنان توسط ``superadmin_required`` محافظت می‌شوند:
  CRUD پلن، کد تخفیف، پیکربندی درگاه/کارت/محدودیتها، کلیدهای AI، کانال
  لاگ، آمار CSV.

---

## ۶. مالک در برابر ادمین

**مالک می‌تواند:** ادمین بسازد/حذف کند، مجوزها را تغییر دهد، کاربران را
مدیریت کند، وضعیت ویژه بدهد، موجودی را تغییر دهد، فروش را باز/بسته کند،
پلن و درگاه و کارت و کانال‌ها و تنظیمات سراسری را مدیریت کند، آمار و لاگ
فعالیت و تاریخچهٔ ابزارها را ببیند، پیام همگانی بفرستد.

**ادمین نمی‌تواند:** ادمین بسازد/حذف/ارتقا دهد، مالک را تغییر دهد، مجوز
مالک‌محور بدهد، به خودش مجوز اضافه کند، یا با صدا زدن مستقیم endpoint/ساخت
callback_data مجوز را دور بزند. بررسی و تایید/رد پرداخت‌های عادی در صورت
داشتن مجوز ``payments.manage`` از مسیر اتمیک و ثبت‌شدهٔ موجود انجام می‌شود؛
تغییر کارت یا تنظیمات پرداخت سراسری فقط برای مالک است.

در شارژ کارت‌به‌کارت تلگرام، شماره کارت و نام دارنده از پیکربندی فعال مشترک
با WebApp خوانده می‌شوند و پیش از ایجاد وضعیت انتظار رسید نمایش داده می‌شوند.
عکس‌های تلگرام و سندهای JPEG/PNG فقط پس از اعتبارسنجی محتوای واقعی ذخیره و به
مدیران مجاز ارسال می‌شوند؛ ثبت رسید به‌تنهایی موجودی را افزایش نمی‌دهد.

**کاربر ویژه ادمین نیست:** ``Identity.is_staff`` برای premium همیشه
``False`` است و هیچ کلید ادمینی به او داده نمی‌شود.

---

## ۷. کیف پول، پرداخت و حسابداری

* ``WalletService.adjust`` اتمیک است: یک ``WalletTransaction`` می‌نویسد و
  اجازه نمی‌دهد موجودی منفی شود. هر مسیر (ربات، وب‌اپ) همین متد را صدا
  می‌زند.
* هر تغییر دستی، ``reason`` اجباری دارد و یک سطر ``AdminAuditLog``
  (``wallet_adjusted``) با ``amount`` و ``balance_after`` می‌نویسد.
* پرداخت درگاه فقط بعد از ``verify`` سمت سرور تأیید می‌شود؛ هرگز به حرف
  کلاینت اعتماد نمی‌شود.
* کارت‌به‌کارت: ``PurchasePayment`` با ماشین وضعیت با ``idempotency_key`` یکتا و
  تأیید/رد اتمیک (یک ``UPDATE`` فیلترشده) — دوبار زدن دکمه دو بار شارژ
  نمی‌کند.
* اسرار درگاه (کد مرچنت، کلید API) با Fernet رمزنگاری می‌شوند
  (``apps/core/system_config.py``). اگر ``SYSTEM_CONFIG_ENCRYPTION_KEY``
  تنظیم نشده باشد و ``DEBUG=False`` باشد، برنامه با ``ConfigError`` بالا
  نمی‌آید.

---

## ۸. ابزارهای فایل و ZIP/UNZIP

### حالت UNZIP (پس از اصلاح)

| تعداد فایل استخراج‌شده | رفتار |
|---|---|
| ۰ | پیام «آرشیو خالی است» |
| ۱ | همان فایل با نام و پسوند اصلی ارسال می‌شود |
| ۲ تا ۱۰ | هر فایل جداگانه با نام واقعی خودش ارسال می‌شود |
| بیش از ۱۰ | **هیچ ZIP ساخته نمی‌شود**؛ پیام فارسی توضیح می‌دهد که ارسال جداگانه ممکن نیست |

ZIP دیگر هرگز به عنوان fallback تحویل تولید نمی‌شود. نام فایل‌ها فقط به
``basename'' تقلیل می‌شوند (هاش کنترل مسیر حفظ می‌شود) و پسوند دست نخورده
می‌ماند. هاست موقت برای لینک دانلود منقضی‌شونده هنوز برنامه‌ریزی نشده و
پیاده نشده است.

### حالت ZIP (ایجاد)

تغییری نکرده: نام و پسوند فایل‌ها حفظ می‌شوند و محتوا فشرده می‌شود.

### امنیت آرشیو

``unzip_archive`` هر عضو را با ``archive.read(info.filename)`` در حافظه
می‌خواند و هرگز روی دیسک نمی‌نویسد، بنابراین ZIP Slip در استخراج ممکن
نیست. در لایه تحویل، ``_delivery_name`` هر مؤلفه مسیری را حذف می‌کند، پس
``../../evil.txt`` هرگز به عنوان مسیر به تلگرام نمی‌رود.

---

## ۹. تسک‌های پس‌زمینه، کش و ماندگاری

* ``CELERY_TASK_ALWAYS_EAGER`` در تولیدی که ``ASYNC_TASKS`` خاموش است اجرای
  همگام می‌شود؛ Redis اختیاری است.
* کش‌های عمدی: ``ProcessedFile`` (نتیجه ابزار، TTL یک ساعت)،
  ``system_config``/``bot_settings`` (دیتابیس، کش نشده — تغییر فوری دیده
  می‌شود)، ``_derived_*`` برای نوع فایل و تعداد صفحات PDF.
* **هیچ کش نقشی وجود ندارد.** ارتقا/تنزل ادمین بلافاصله در هر دو interface
  دیده می‌شود، چون پاسخ از دیتابیس ساخته می‌شود.
* پاک‌سازی فایل‌های موقت: ``cleanup_temp_files`` (کران ساعتی، پشتیبان) +
  حذف فوری پس از آپلود نتیجه.

---

## ۱۰. متغیرهای پیکربندی و راه‌اندازی محلی

متغیرهای اجباری/مهم (فهرست کامل در ``.env.example``):

| متغیر | توضیح |
|---|---|
| ``DJANGO_SECRET_KEY`` | با ``manage.py bootstrap_env`` ساخته می‌شود |
| ``DJANGO_DEBUG`` | در تولید ``False`` |
| ``DJANGO_ALLOWED_HOSTS`` | هاست‌های مجاز |
| ``DB_ENGINE`` / ``DB_NAME`` | SQLite (dev) یا MySQL (prod) |
| ``ACTIVE_PLATFORM`` | ``telegram`` |
| ``TELEGRAM_BOT_TOKEN`` | توکن ربات |
| ``TELEGRAM_ADMIN_USER_ID`` | شناسه مالک تلگرام |
| ``BALE_ADMIN_USER_ID`` | شناسه مالک بله (در حال حاضر غیرفعال) |
| ``SYSTEM_CONFIG_ENCRYPTION_KEY`` | کلید Fernet؛ در تولید الزامی |
| ``PAYMENT_GATEWAY`` / ``ZARINPAL_MERCHANT_ID`` / ``IDPAY_API_KEY`` | درگاه پرداخت |
| ``PAYMENT_SANDBOX`` | ``false`` در تولید |
| ``MINIAPP_URL`` | آدرس مینی‌اپ |
| ``AI_API_KEY`` | اختیاری؛ خالی = AI خاموش |

راه‌اندازی محلی:

```bash
cp .env.example .env
uv sync                                   # یا: uv pip install -r requirements.txt
python manage.py migrate
python manage.py bootstrap_env            # ساخت SECRET_KEY و secretهای وب‌هوک
python manage.py createsuperuser          # اختیاری، برای Django admin
python manage.py runserver
python manage.py register_telegram_webhook https://<your-host>
```

---

## ۱۱. تست‌ها و بررسی‌های کیفیت

```bash
# کل مجموعه
.venv/bin/pytest -q -p no:cacheprovider

# تست‌های متمرکز ادمین
.venv/bin/pytest -q tests/test_admin_auth.py tests/test_admin_domain.py \
  tests/test_admin_webapp.py tests/test_admin_frontend.py

# ابزارهای فایل (شامل تحویل UNZIP)
.venv/bin/pytest -q tests/files

# دروازه‌های کیفیت
.venv/bin/black --check apps tests
.venv/bin/isort --check-only apps tests
.venv/bin/ruff check apps tests
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
git diff --check
```

تنظیمات تست: ``config/settings/test.py`` (SQLite in-memory، توکن‌های
قطعی، ``SYSTEM_CONFIG_ENCRYPTION_KEY`` تست — فقط تست، تولید را تغییر
نمی‌دهد). تست‌ها هرمتیک‌اند و ``.env`` توسعه‌دهنده را نمی‌خوانند.

---

## ۱۲. استقرار و بررسی پس از استقرار

پیش‌نیازها: Ubuntu/Debian، ``nginx``، ``python3-venv``، ``certbot``،
(اختیاری) MySQL و Redis. مراحل در ``docs/DEPLOY.md`` و ``scripts/deploy.sh``.
سرویس systemd در تولید: ``novia-bot.service`` (کاربر ``amir``،
``EnvironmentFile=/home/amir/novia-bot/.env``، gunicorn روی
``127.0.0.1:8001`` با ۳ ورکر).

بررسی پس از استقرار:

```bash
systemctl status novia-bot
journalctl -u novia-bot -n 80 --no-pager
curl -s https://<host>/api/v1/bridge/telegram_healthz/
curl -s "https://api.telegram.org/bot<TOKEN>/getWebhookInfo"
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
```

---

## ۱۳. باگ‌ها، کارهای ناتمام و تصمیم‌های معماری

**تصمیم‌هایی که باید حفظ شوند**

1. وضعیت در دیتابیس، نه کش پرونسه‌محلی (``PendingState``،
   ``PendingTopUpState``، ``PendingPlanState``).
2. یک منبع مجوز مشترک (``AdminAuth``) — بدون RBAC موازی در ربات/وب‌اپ.
3. ``WalletService`` تنها مسیر تغییر موجودی.
4. UNZIP هرگز ZIP fallback نمی‌سازد.
5. باگ‌فیکس‌ها با تگ ``# [DISABLED:FEATURE_NAME]`` علامت‌گذاری و حذف
   نمی‌شوند.

**کارهای ناتمام واقعی**

1. **پیام تکی از وب‌اپ:** دکمه «✉️ پیام» در پنل وب‌اپ پیام را نشان می‌دهد
   که ارسال تکی از مسیر ``/apanel`` تلگرام انجام می‌شود؛ endpoint واقعی
   ارسال تکی در API ادمین اضافه نشده است.
2. **هم‌ارزی کامل قابلیت‌ها:** عملیات پلن/درگاه/کارت/کد تخفیف/کلید AI/
   کانال لاگ/تأییدها همچنان فقط مالک و از مسیر ``/api/v1/admin/*`` و
   پیشوند ``adm:`` در دسترس‌اند؛ نسخه عملیاتی آن‌ها برای ادمین‌های
   فرعی اضافه نشده است (طراحی عمدی، نه نقص).
3. **نام نقش premium:** نام نقش در
   ``RoleService`` مقدار ``premium`` است و همان در فرانت‌اند استفاده
   می‌شود؛ سازگاری تأیید شده است.
4. **تأیید/رد پرداخت از پنل ادمین عملیاتی:** دکمه‌ها هنوز در پنل مالک
   (``top:ok:``/``top:no:``) هستند.

**ریسک‌های شناخته‌شده**

* ``PendingTopUpStore``/``_PENDING`` در پنل مالک پرونسه‌محلی است — با
  ری‌استارت پاک می‌شود (قابلیت مالک، نه مسیر پرداخت).
* بدون کش مشترک، کش‌های مشتق پرونسه‌محلی‌اند؛ درست ولی بهبود کارایی چندورکری
  در آینده ممکن است.
* AI و OCR نیاز به کلید/موتور محلی دارند؛ در نبود آن‌ها مسیرها پیام
  «در حال راه‌اندازی» می‌دهند.

---

## ۱۴. مهاجرت‌ها

هیچ مهاجرت جدیدی در این تغییرات لازم نشد: کد جدید مدل‌های موجود
(``AdminUser``، ``AdminAuditLog``، ``UserProfile``، ``Wallet``،
``Subscription``) را می‌خواند و می‌نویسد. همیشه پس از استقرار:

```bash
.venv/bin/python manage.py migrate
```
