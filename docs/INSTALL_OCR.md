# نصب و راه‌اندازی OCR (تایپ نوری)

دستور `/ocr` برای تبدیل متنِ داخل تصویر به متن، از کتابخانه‌های
`pytesseract` و `Pillow` استفاده می‌کند. برخلاف بقیه ابزارهای فایل، این دستور
به یک **موتور سیستمی (Tesseract)** نیاز دارد.

> اگر Tesseract نصب نباشد، ربات خطا نمی‌دهد؛ کاربر پیام
> «موتور Tesseract در دسترس نیست» می‌گیرد و بقیه ابزارها کار می‌کنند.

---

## ۱. لینوکس (اوبونتو / دبیان)

```bash
sudo apt update
sudo apt install -y tesseract-ocr tesseract-ocr-fas tesseract-ocr-eng
tesseract --version
```

## ۲. مک (macOS)

```bash
brew install tesseract tesseract-lang
```

## ۳. ویندوز

1. از [UB Mannheim Tesseract](https://github.com/UB-Mannheim/tesseract/wiki) نصب کنید.
2. مسیر `Tesseract-OCR` را به متغیر محیطی `PATH` اضافه کنید، یا در کد مسیر را
   صریح بدهید:

```python
import pytesseract
pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
```

## ۴. بسته‌های پایتون

این پروژه در `requirements.txt` آن‌ها را دارد؛ برای نصب دستی:

```bash
uv pip install pytesseract pillow
# یا
pip install pytesseract pillow
```

---

## بررسی نصب

```bash
python -c "import pytesseract; print(pytesseract.get_tesseract_version())"
```

اگر نسخه چاپ شد، `/ocr` آماده است. در غیر این صورت پیام زیر را ببینید:

```
🔍 متن تصویر استخراج شد — 0 کلمه
```

و برای بررسی از داخل ربات:

```
/ocr
```

---

## زبان‌ها

به‌صورت پیش‌فرض `fas+eng` استفاده می‌شود (فارسی + انگلیسی). برای زبان دیگری،
بسته‌ی زبان آن را نصب کنید و کد را در `apps/files/services.py` → تابع
`ocr_image` تغییر دهید:

```python
def ocr_image(data: bytes, language: str = "fas+eng") -> FileResult:
```

فهرست زبان‌های نصب‌شده:

```bash
tesseract --list-langs
```
