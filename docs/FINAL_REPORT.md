# گزارش نهایی — nodia-bot (دستیار دانشجویی بله)

**نسخه:** 2.0 · **تاریخ:** ۱۴۰۵/۰۷/۰۷ · **پلتفرم:** بله (Bale) · **زبان:** فارسی

---

## ۱) چه چیزی ساخته شد

یک ربات کامل برای بله با معماری «مدل چاق، منطق در سرویس» که با **فقط python + pip + git** بالا می‌آید.

### اپ‌های جدید

| اپ | مسئولیت |
|---|---|
| `apps/wallet` | کیف پول و تراکنش‌ها (`Wallet`, `WalletTransaction`) |
| `apps/payments` | پرداخت کیف پول بله (`BalePaymentService`) |
| `apps/subscriptions` | `Plan`, `Subscription`, `Discount`, `Exemption` |
| `apps/adminpanel` | `AdminUser`, `PendingApproval` + پنل مدیریت |
| `apps/files` | ۱۲ ابزار آفلاین فایل + `UploadedFile` |

### دستورها

| گروه | دستورها |
|---|---|
| پایه | `/start` `/help` `/about` `/reset` `/status` |
| هوش مصنوعی | `/ask` `/summarize` `/translate` |
| اشتراک | `/plans` `/subscribe` `/my_subscription` `/cancel_subscription` |
| کیف پول | `/wallet` `/history` `/deposit` |
| فایل (آفلاین) | `/files` `/extract` `/wordcount` `/convert` `/ocr` `/merge` `/split` `/compress` `/upper` `/lower` `/trim` `/count` `/dedupe` |
| مدیریت | `/admin` `/admin_add` `/admin_remove` `/admin_perms` `/admin_toggle_subscription` `/admin_broadcast` `/admin_plan_create` `/admin_plan_edit` `/admin_plan_delete` `/admin_discount` `/admin_user_info` `/admin_grant` `/admin_approvals` `/admin_wallet` `/admin_delete_user` |

---

## ۲) جدول وضعیت قابلیت‌ها

| قابلیت | وضعیت | نیازمند |
|---|---|---|
| `/start` `/help` `/about` `/reset` `/status` | ✅ فعال | — |
| `/extract` `/convert` `/ocr` `/wordcount` | ✅ فعال | Tesseract برای `/ocr` |
| `/merge` `/split` `/compress` | ✅ فعال | — |
| `/upper` `/lower` `/trim` `/count` `/dedupe` | ✅ فعال | — |
| `/wallet` `/history` | ✅ فعال | — |
| `/plans` `/my_subscription` `/cancel_subscription` | ✅ فعال | — |
| `/subscribe` | 🚧 تا تنظیم توکن | `BALE_PROVIDER_TOKEN` |
| `/ask` `/summarize` `/translate` | 🚧 تا تنظیم کلید | `AI_API_KEY` |
| `/admin` + مدیران فرعی + تاییدیه | ✅ فعال | `BALE_ADMIN_USER_ID=259162804` |

> هیچ کلیدی نباشد ربات **کرش نمی‌کند**؛ پیام «🚧 … در حال راه‌اندازی است.» می‌دهد.

---

## ۳) مدیریت و سلسله‌مراتب

- **مدیر اصلی:** `259162804` (از `BALE_ADMIN_USER_ID`) — دسترسی کامل.
- **مدیر فرعی:** فقط دسترسی‌های تخصیص‌یافته؛ منوی محدود.
- **عملیات حساس** (ویرایش کیف پول، حذف کاربر، تغییر اشتراک، ساخت/ویرایش/حذف پلن، افزودن/حذف/تغییر دسترسی مدیر) تا زمانی که مدیر اصلی دکمه‌های **«✅ تایید» / «❌ رد»** را نزند اجرا نمی‌شوند.
- منوی مدیریت: آمار | کاربران | کیف پول | اشتراک | تخفیف | پلن | ادمین | پیام | تنظیمات

---

## ۴) متغیرهای محیطی

همه در `.env.example` مستند شده‌اند و با `manage.py bootstrap_env` خودکار ساخته می‌شوند:

```bash
DJANGO_SECRET_KEY=      # خودکار
DJANGO_DEBUG=           # True
DJANGO_ALLOWED_HOSTS=   # *
DB_ENGINE=              # django.db.backends.sqlite3
DB_NAME=                # db.sqlite3
BALE_BOT_TOKEN=         # از @BotFather
BALE_PROVIDER_TOKEN=    # توکن کیف پول بله
BALE_WEBHOOK_SECRET=    # خودکار
BALE_ADMIN_USER_ID=     # 259162804
AI_API_KEY=             # اختیاری
AI_PROVIDER=            # deepseek
PAYMENT_CURRENCY=       # IRR
PAYMENT_SANDBOX=        # true
SUBSCRIPTION_ENABLED=   # true
FEATURE_AI_GATEWAY=true         # چرخش خودکار کلیدهای AI (apps/ai) — بدون کلید دیتابیس از AI_API_KEY
FEATURE_FILE_PV_DELIVERY=true   # تحویل فایل خروجی وب‌اپ در پی‌وی تلگرام (بدون لینک دانلود خام)
FEATURE_ADMIN_INLINE=true       # پنل اینلاین دکمه‌ای /admin برای مدیر اصلی
FEATURE_MENU_V2=true            # کیبورد نقش‌محور منوی اصلی: ۵ دکمه کاربر + ردیف ⚙️ برای ادمین
FEATURE_USER_DASHBOARDS=true    # داشبوردهای کاربر: 💳 کیف پول، 📦 پلن‌ها و تسویه، 📩 پشتیبانی
FEATURE_PANEL_LIFECYCLE=true    # پنل واحد: ثبت آخرین پیام اینلاین، ❌ بستن، حذف منوی والد
FEATURE_FREE_TIER=false         # حالت پایه رایگان: هیچ دکمه‌ای از AI (چت/خلاصه/ترجمه/OCR) در هیچ منویی رندر نمی‌شود
```

توکن آزمایشی سندباکس: `WALLET-TEST-1111111111111111` (بدون جابه‌جایی پول واقعی).

---

## ۵) راه‌اندازی

```bash
./scripts/setup-local.sh          # python → venv → install → bootstrap → migrate → seed → admin
sudo ./scripts/deploy.sh example.com   # nginx + gunicorn + systemd + certbot + webhook
```

---

## ۶) کیفیت و تست

| بررسی | نتیجه |
|---|---|
| `manage.py check` | بدون خطا |
| `ruff check .` | همه پاس |
| `black --check .` | همه پاس |
| `pytest` | **۳۲۸ تست، همه سبز** |
| شبیه‌سازی وب‌هوک | ۳۳ دستور، همه HTTP 200 |

پوشش تست: کیف پول ۲۸ · پرداخت و اشتراک ۴۵ · مدیریت ۶۵ · فایل ۴۶ · هوش مصنوعی ۲۶ · وب‌هوک ۴۹ · متفرقه ۶۹

**۶ باگ واقعی** با تست‌ها و شبیه‌سازی پیدا و رفع شد:
منوی مدیر اصلی · `successful_payment` تودرتو · ثبت‌نشدن دکمه‌های تایید · شناسه فرستنده در آپلود فایل · خطای ۵۰۰ هنگام قطعی API · بی‌اعتنایی `/count` به عبارت موردنظر.

---

## ۷) ویژگی‌های غیرفعال

`FILE_TRANSFER` · `JWT_API` · `MULTI_PLATFORM_LINK` · `ASYNC_TASKS` · `TELEGRAM_RUBIKA` · `FILE_LOG` · `CUSTOM_USER`
با `FEATURE_<NAME>=true` در `.env` فعال می‌شوند (کد حذف نشده است).

---

## ۸) برآورد هزینه

| مورد | هزینه ماهانه | معادل تومان |
|---|---|---|
| سرور ۱ vCPU / ۱GB | ~۵ دلار | ~۵۰۰ هزار |
| دامنه (.ir) | ~۱ دلار | ~۱۰۰ هزار |
| گواهی SSL (Let’s Encrypt) | ۰ | ۰ |
| DeepSeek API (۱۰ هزار درخواست) | ~۱۰ دلار | ~۱ میلیون |
| **جمع حداقلی** | **~۱۶ دلار** | **~۱٫۶ میلیون** |
| **جمع بدون AI** | **~۶ دلار** | **~۶۰۰ هزار** |

---

## ۹) نقشه راه

1. فعال‌سازی `/ocr` با نصب Tesseract روی سرور
2. پشتیبانی از چند زبان ترجمه و ذخیره تاریخچه بلندمدت
3. گزارش‌های دوره‌ای مالی و آمار تبدیل
4. داشبورد وب برای مدیر اصلی
5. پشتیبانی چندزبانه و پیوست صوتی/ویدیو
