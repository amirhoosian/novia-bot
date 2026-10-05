# منوی نسخه ۲ (MENU_V2) — ساختار صفحه‌ها و نگاشت دقیق دکمه به command

این فایل مرجع **دکمه ↔ command** برای منوی نسخه ۲ است: هر دکمهٔ شیشه‌ای (inline)،
`callback_data` دقیق آن و commandی که در نهایت اجرا می‌شود، مستقیماً از کد خوانده
شده و در همین ترتیب رندر می‌شوند.

| مرجع کد | فایل |
|---|---|
| ساخت کیبورد هر صفحه | `apps/bridge/keyboards.py` |
| متن هر صفحه | `apps/bridge/nav.py` → `_SCREEN_TEXT` |
| `act:` → command | `apps/bridge/nav.py` → `ACTION_COMMANDS` |
| `nav:` (صفحه‌های داده‌ای) → command | `apps/bridge/nav.py` → `SCREEN_COMMANDS` |
| برچسب کیبورد پاسخ → صفحه | `apps/bridge/menu.py` → `SCREEN_LABELS` |

## چگونه یک دکمه به command می‌رسد

پیشوند `callback_data` رفتار دکمه را تعیین می‌کند:

| پیشوند | رفتار |
|---|---|
| `act:<action>` | از `ACTION_COMMANDS` command می‌گیرد؛ نبود → اگر `<action>` با `f:` شروع شود و یک `FileAction` معتبر باشد، `/<action>` اجرا می‌شود. پیش از اجرا، پیامِ دکمه با `retire_message` بازنشسته می‌شود (حذف با `PANEL_LIFECYCLE`، در غیر این صورت فقط حذف دکمه‌ها). |
| `nav:<screen>` | پیام را **درجا** ویرایش می‌کند و همان صفحه را می‌شاند — مگر صفحهٔ داده‌ای (`HISTORY`، `PLANS`، `MY_SUB`، `STATUS`) که command خودش را اجرا می‌کند. |
| `user:close` | اکشن سراسری `❌ بستن` (پشت `FEATURE_PANEL_LIFECYCLE`) |

---

## صفحه ابزارها (TOOLS)

- **شناسه صفحه:** `tools` — **متن:** `_SCREEN_TEXT[K.TOOLS]`
- **کیبورد:** `tools_ikb(user_id, platform)`
- **مسیر ورود:** کلید پاسخ `🛠️ ابزارهای هوش مصنوعی و فایل` (به `kb.TOOLS`)، یا دکمهٔ
  `🔙 بازگشت به انتخاب ابزارها` از هر زیرصفحه.

| ردیف | دکمه | `callback_data` | سرانجام |
|---|---|---|---|
| 1 | 🤖 ابزارها و دستیار هوش مصنوعی | `nav:ai_tools` | رفتن به صفحهٔ AI Studio |
| 2 | 📁 ابزارها و پردازش فایل | `nav:file_tools` | رفتن به دسته‌بندی فایل |
| 3 | ❌ بستن | `user:close` | اکشن بستن |

> ردیف ۱ فقط زمانی رندر می‌شود که سرویس AI روشن باشد (`AI_ENABLED` از پنل مالک،
> پشت `FEATURE_SERVICE_TOGGLES`) و با `FEATURE_FREE_TIER=true` هرگز رندر نمی‌شود.

---

## صفحه ابزارها و دستیار هوش مصنوعی (AI Studio)

- **شناسه صفحه:** `ai_tools` — **متن:** `_SCREEN_TEXT[K.AI_TOOLS]`
- **کیبورد:** `ai_tools_ikb(user_id, platform)`
- **مسیر ورود:** دکمهٔ `🤖 ابزارها و دستیار هوش مصنوعی` روی صفحهٔ TOOLS
  (`nav:ai_tools`).

متن صفحه:

```text
🤖 ابزارها و دستیار هوش مصنوعی
━━━━━━━━━━━━━━━━━
• 💬 چت و گفتگو — سؤالتان را بپرسید
• 📷 استخراج متن / دیداری — عکس یا تصویر را رونویسی کنید
```

### نگاشت دکمه → command

| ردیف | دکمه | `callback_data` | command اجراشده | از کجا |
|---|---|---|---|---|
| 1 | 💬 چت و گفتگو با هوش مصنوعی | `act:ai:ask` | **`/ask`** | `ACTION_COMMANDS["ai:ask"]` |
| 2 | 📷 استخراج متن / دیداری (Vision) | `act:f:ocr` | **`/ocr`** | شاخهٔ `f:` → `FileAction.OCR` → `/ocr` |
| 3 | 🔙 بازگشت به انتخاب ابزارها | `nav:tools` | — (ناوبری) | `show_screen(TOOLS)` |

نکات رفتاری این صفحه:

- این صفحه ردیف `❌ بستن` ندارد (ساخت آن فقط از `prune_inline` می‌گذرد، نه از
  `with_close`)؛ بازگشت فقط از ردیف 🔙 انجام می‌شود.
- هر دو دکمهٔ command-دار پیش از اجرا، پیامِ دکمه را بازنشسته می‌کنند
  (Zero-Clutter: منوی والد پشت command جا نمی‌ماند).
- `/ask` چندمرحله‌ای است: اگر command بدون متن اجرا شود، state بعدی فعال می‌شود و
  پیام بعدی کاربر به‌عنوان پرسش خوانده می‌شود.

---

## صفحه هوش مصنوعی (AI)

- **شناسه صفحه:** `ai` — **متن:** `_SCREEN_TEXT[K.AI]`
- **کیبورد:** `ai_ikb()`
- **مسیر ورود:** دکمهٔ `🤖 هوش مصنوعی` روی منوی اصلی (`nav:ai`)؛ برچسب‌های قدیمی
  کیبورد پاسخ `🤖 هوش مصنوعی` و `🤖 ابزارهای هوش مصنوعی` نیز به همین صفحه می‌روند
  (`SCREEN_LABELS` در `apps/bridge/menu.py`).

### نگاشت دکمه → command

| ردیف | دکمه | `callback_data` | command اجراشده | از کجا |
|---|---|---|---|---|
| 1 | 💬 پرسش از هوش مصنوعی | `act:ai:ask` | **`/ask`** | `ACTION_COMMANDS["ai:ask"]` |
| 1 | 📝 خلاصه‌سازی | `act:ai:summarize` | **`/summarize`** | `ACTION_COMMANDS["ai:summarize"]` |
| 2 | 🌐 ترجمه | `act:ai:translate` | **`/translate`** | `ACTION_COMMANDS["ai:translate"]` |
| 2 | ♻️ پاک کردن چت | `act:ai:reset` | **`/reset`** | `ACTION_COMMANDS["ai:reset"]` |
| 3 | 🩺 وضعیت سرویس‌ها | `nav:status` | **`/status`** | `SCREEN_COMMANDS["status"]` (صفحهٔ داده‌ای → command خودش) |
| 4 | 🏠 منوی اصلی | `nav:home` | — (ناوبری) | `show_screen(HOME)` |
| 5 | ❌ بستن | `user:close` | اکشن بستن | `FEATURE_PANEL_LIFECYCLE` |

کیبوردِ پاسخ به هر پاسخ AI هم `ai_answer_ikb()` است:

| ردیف | دکمه | `callback_data` | command |
|---|---|---|---|
| 1 | ♻️ پاک کردن چت | `act:ai:reset` | `/reset` |
| 2 | 🏠 منوی اصلی | `nav:home` | — |
| 3 | ❌ بستن | `user:close` | اکشن بستن |

---

## پنهان‌سازی دکمه‌های AI با `FEATURE_FREE_TIER`

پرچم `FEATURE_FREE_TIER` (پیش‌فرض `false` در `config/feature_flags.py`) وضعیت
«پایهٔ رایگان» است: **هیچ دکمهٔ AI در هیچ منویی رندر نمی‌شود** — نه برای کاربر، نه
برای مالک. خود commandها (`/ask`، `/summarize`، `/translate`، `/ocr`) دست‌نخورده
می‌مانند؛ فقط دکمه‌ها حذف می‌شوند.

پیشوندهایی که «دکمهٔ AI» شمرده می‌شوند (`_AI_CALLBACK_PREFIXES` در
`apps/bridge/keyboards.py`):

```python
("act:ai:", "nav:ai", "act:f:ocr")
```

یعنی چت/خلاصه/ترجمه/پاک‌کردن، هر دو صفحهٔ AI (`nav:ai` و `nav:ai_tools`) و ابزارهای
دیداری/OCR (که از مسیر ابزارهای فایل می‌روند اما فراخوانی AI هستند).

| سطح | تابعی که حذف را انجام می‌دهد | نتیجه |
|---|---|---|
| کیبوردهای inline | `prune_inline()` ← `drop_ai_buttons()` | دکمهٔ AI از هر صفحه‌ای که `prune_inline` می‌کشد حذف می‌شود (`main_menu_ikb`، `ai_tools_ikb`، `account_ikb`، `ai_ikb`، `ai_answer_ikb`) |
| کیبوردهای بدون prune | `drop_ai_buttons()` مستقیم | `files_ikb`، `file_convert_ikb` (دکمهٔ OCR) |
| ردیف دسته‌بندی | `_service_shown()` | ردیف `🤖 ابزارها و دستیار هوش مصنوعی` از صفحهٔ TOOLS حذف می‌شود |
| کیبورد پاسخ | `_service_of()` | ردیف ترکیبی `🛠️ ابزارهای هوش مصنوعی و فایل` دیگر مالک AI نیست و فقط به سرویس فایل وابسته می‌شود |

نکته: `FREE_TIER` بر خلاف سوییچ‌های زمان اجرا (`AI_ENABLED` و …) **معافیت مالک
ندارد** و به `FEATURE_SERVICE_TOGGLES` وابسته نیست؛ هر دو حالت با
`tests/test_free_tier_menus.py` پوشش داده شده‌اند.

> در `MENU_V2` کیبورد پاسخ هیچ برچسبِ خالص AI ندارد؛ تنها ورودیِ ترکیبی همان ردیف
> اول است که در بالا توضیح داده شد. شاخهٔ `MENU_V2=false` (کیبورد قدیمی) طبق
> قرارداد `[DISABLED:MENU_V2]` دست‌نخورده باقی می‌ماند.
