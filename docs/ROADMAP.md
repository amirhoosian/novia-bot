# Roadmap — nodia-bot (Persian)

> نقشه‌راه توسعه ربات نویدیا (نسخه ۱ و आगे)

---

## ✅ نسخه ۱.۰ — MVP (جاری / تکمیل شده)

| ویژگی | وضعیت | توضیحات |
|---|---|---|
| پلتفرم بله | ✅ تکمیل | تنها پلتفرم فعال در v1 |
| `/start` | ✅ تکمیل | پیام خوش‌آمدگویی فارسی |
| `/help` | ✅ تکمیل | راهنمای دستورات |
| `/ask <سوال>` | ✅ تکمیل | پرسش از هوش مصنوعی (DeepSeek/GLM) + ذخیره تاریخچه |
| `/reset` | ✅ تکمیل | پاک کردن تاریخچه چت کاربر |
| `/about` | ✅ تکمیل | اطلاعات ربات |
| `/subscribe` | ✅ تکمیل | placeholder (خارج از پردازش پرداخت) |
| Health check `/healthz/` | ✅ تکمیل | برای مانیتورینگ و لود بالانسر |
| مدل `ChatMessage` | ✅ تکمیل | تاریخچه چت به تفکیک پلتفرم/کاربر |
| سرویس AI (`services/ai.py`) | ✅ تکمیل | httpx-based، DeepSeek/GLM compatible |
| سرویس چت (`services/chat.py`) | ✅ تکمیل | مدیریت تاریخچه (append/get/clear) |
| Feature flags | ✅ تکمیل | ۹ فلگ برای فعال/غیرفعال کردن ماژولار |
| تست‌ها | ✅ ۳۲ تست | smoke، feature flags، commands، chat service |

---

## 🔜 نسخه ۱.۱ — بهبودهای کوتاه‌مدت (۱-۲ هفته)

| اولویت | ویژگی | تلاش | وابستگی |
|---|---|---|---|
| بالا | استریمینگ پاسخ AI (Server-Sent Events / chunked) | M | AI provider support |
| بالا | Rate limiting در وب‌هوک (per user/IP) | S | — |
| بالا | لاگ ساختاری (JSON) + correlation IDs | S | — |
| متوسط | 캐ش کردن پاسخ‌های تکراری AI (Redis) | M | Redis |
| متوسط | دکمه‌های Inline Keyboard برای `/help` و `/subscribe` | S | Bale API |
| متوسط | Telemetry / متریک‌های Prometheus | M | prometheus-client |
| پایین | Markdown rendering در پیام‌های Bale | S | — |

---

## 💳 نسخه ۲.۰ — اشتراک‌ها و پرداخت (۴-۶ هفته)

| ویژگی | تلاش | جزئیات |
|---|---|---|
| مدل `Subscription` + اندیس‌ها | ✅ scaffold شده | در `apps/chat/models.py` |
| `@requires_subscription` decorator | ✅ scaffold شده | در `services/subscription.py` |
| درگاه پرداخت (زarinpal / idpay / bitpin) | L | وب‌هوک verify + callback |
| پلن‌ها: Free / Basic / Pro / Yearly | M | کوپن، دوره آزمایشی، انقضا |
| مدیریت اشتراک در `/subscribe` | M | نمایش پلن، خرید، تمدید، انصراف |
| وب‌هوک подтверждение پرداخت | M | امن، idempotent |
| پنل ادمین اشتراک‌ها | M | Django Admin + فیلترها |
| Metering (تعداد توکن، درخواست/روز) | M | برای بیلینگ usage-based |

---

## 🤖 نسخه ۲.۵ — قابلیت‌های هوش مصنوعی پیشرفته (۶-۸ هفته)

| ویژگی | تلاش | جزئیات |
|---|---|---|
| RAG (Retrieval-Augmented Generation) | L | آپلود PDF/DOCX → chunk → embed → vector store |
| خلاصه‌سازی متن طولانی | M | Map-reduce summarization |
| تولید کارت‌های فلش (Anki/Quizlet) | M | از متن کتاب/مقاله |
| تست‌سازی خودکار (چهارگزینه‌ای، بله/خیر) | M | از متن درسی |
| جستجوی وب (SerpAPI / Brave Search) | M | برای پاسخ‌های به‌روز |
| تشخیص زبان خودکار + ترجمه | S | — |
| Function calling / Tool use | L | محاسبه، تقویم، یادآوری |

---

## 🌐 نسخه ۳.۰ — چندپلتفرم و اکوسیستم (۸-۱۲ هفته)

| ویژگی | تلاش | جزئیات |
|---|---|---|
| فعال‌سازی Telegram (`FEATURE_TELEGRAM_RUBIKA=true`) | M | توکن، وب‌هوک، message parsing |
| فعال‌سازی Rubika | M | توکن، وب‌هوک، فرمت مخصوص |
| Linking هویت跨平台 (MULTI_PLATFORM_LINK) | M | توکن یکبارمصرف، ExternalIdentity |
| انتقال فایل跨平台 (FILE_TRANSFER) | L | BridgeService، Celery، Redis |
| Mini App بله (Web App) | M | React/Vue + Bale Web App SDK |
| وب‌سایت مدیریت کاربران (Dashboard) | L | Django + HTMX/Alpine، JWT |
| API عمومی برای توسعه‌دهندگان | M | DRF + throttling، API keys |

---

## 📊 ارزیابی تلاش (Effort Estimation)

| نشان | معنی | زمان تقریبی |
|---|---|---|
| **S** | Small | ۱-۳ روز |
| **M** | Medium | ۱-۲ هفته |
| **L** | Large | ۳-۶ هفته |
| **XL** | Extra Large | ۲+ ماه |

---

## 🎯 اولویت‌بندی پیشنهادی (Next 3 Months)

1. **هفته ۱-۲**: استریمینگ AI + Rate limiting + Structured logging
2. **هفته ۳-۴**: درگاه پرداخت (زarinpal) + فعال‌سازی `/subscribe` واقعی
3. **هفته ۵-۶**: RAG MVP (آپلود PDF → پرسش از محتوا)
4. **هفته ۷-۸**: Telegram connector + Linking هویت
5. **هفته ۹-۱۲**: Mini App بله + Dashboard وب

---

## 📝 نکات فنی برای توسعه‌دهندگان

- **هر فیچر جدید** باید پشت `FEATURE_*` فلگ باشد (به `config/feature_flags.py` اضافه شود).
- **هیچ کد غیرفعال حذف نمی‌شود** — فقط با `# [DISABLED:FEATURE_NAME]` تگ می‌شود.
- **Type hints + Google docstrings** اجباری برای کد جدید.
- **تست** برای هر endpoint/سرویس جدید (pytest).
- **Secrets** فقط از `.env` — هیچ हारدکد.
- **فضای نام**: سرویس‌های مشترک در `services/`، المنصة-specific در `apps/platforms/`.

---

## 💰 تخمین هزینه ماهانه (نسخه ۱.۰)

| مورد | هزینه (USD) | هزینه (تومان @ ۲۳۳،۰۰۰) |
|---|---|---|
| سرور (VPS ۲vCPU/۴GB RAM) | $۶-۱۲ | ۱.۴-۲.۸ میلیون |
| API هوش مصنوعی (DeepSeek، ~۱۰۰K توکن/روز) | $۱۵-۳۰ | ۳.۵-۷ میلیون |
| دامنه + SSL (Let's Encrypt رایگان) | $۰-۱۵ | ۰-۳.۵ میلیون |
| **مجموع** | **$۲۱-۵۷** | **۴.۹-۱۳.۳ میلیون** |

> نکه: DeepSeek V3.2 ارزان‌تر از GPT-4o است. با بهینه‌سازی prompt و کش، هزینه قابل کاهش است.

---

## 📌 یادآوری‌ها

- مستندات کامل: `docs/BALE_SETUP.md`، `docs/DISABLED_FEATURES.md`
- گزارش نهایی: `docs/FINAL_REPORT.md` (فارسی) + `docs/FINAL_REPORT_EN.md` (انگلیسی)
- سایت مستندات: `docs-site/index.html` (RTL، تم تیره/روشن، جستجو، کپی کد)