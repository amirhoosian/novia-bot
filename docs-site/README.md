# نویدیا بات — سایت مستندات (docs-site)

سایت مستندات استاتیک، خودمختار، RTL فارسی برای پروژه نویدیا بات.
بدون بیلد، بدون فریم‌ورک — فقط فایل‌های HTML/CSS/JS خالص.

## فایل‌ها
| فایل | توضیح |
|------|-------|
| `index.html` | ساختار اصلی، Hero، Header، Sidebar، Footer |
| `style.css` | طراحی مدرن، تیره-ابتدا، RTL، متغیرهای CSS، انیمیشن‌ها |
| `app.js` | تمام تعاملات: تم، پیشرفت اسکرول، کپی، جستجو، ScrollSpy، انیمیشن |

## ویژگی‌ها
- **تم تیره/روشن** با ذخیره در `localStorage` و میانبر `Ctrl+Shift+L`
- **نوار پیشرفت اسکرول** در بالای صفحه
- **دکمه بازگشت به بالا** (پدیدار بعد از ۳۰۰px اسکرول)
- **منوی موبایل** با Overlay و بستن با Escape/کلیک
- **انیمیشن Fade-in** با IntersectionObserver
- **ScrollSpy** — هایلایت لینک فعال در سایدبار
- **اسکرول نرم** برای لینک‌های داخلی
- **دکمه کپی** روی هر بلاک کد با بازخورد «کپی شد»
- **جستجوی زنده** با هایلایت تطبیق و میانبر `Ctrl+K`
- **Syntax Highlighting** با highlight.js (Python, Bash, JSON, YAML, Dockerfile, Nginx, SQL)
- **Responsive** — موبایل / تبلت / دسکتاپ
- **Print-friendly** — استایل مخصوص چاپ
- **Accessible** — Skip link، ARIA، Focus visible، RTL صحیح

## اجرا
```bash
# روش ۱: باز کردن مستقیم در مرورگر
open docs-site/index.html

# روش ۲: سرور لوکال (توصیه شده برای جستجو و fetch)
cd docs-site
python -m http.server 8080
# بعد در مرورگر: http://localhost:8080
```

## فونت‌ها و CDN
- **Vazirmatn** (Google Fonts) — متن فارسی
- **JetBrains Mono** (Google Fonts) — کد
- **highlight.js** (cdnjs) — هایلایت سینتکس
- همه بقیه inline/local — بدون وابستگی خارجی در Runtime

## طراحی
- پالت: `#0b1020` (نوی)، `#7c5cff` (بنفش اصلی)، `#ffb347` (نارنجی تاکید)، `#3ddc84` (سبز موفقیت)
- گوشه‌های گرد، سایه‌های لایه‌ای، حاشیه گرادیان
- کارت‌ها، Calloutها (Info/Warn/Success/Danger)، جداول، درخت فایل، مراحل

## لایسنس
مجوز MIT — پروژه نویدیا بات.