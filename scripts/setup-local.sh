#!/usr/bin/env bash
# =============================================================================
# راه‌اندازی محلی nodia-bot — بدون نیاز به چیزی جز python و pip
#
#   ./scripts/setup-local.sh
#
# این اسکریپت idempotent است: اجرای دوباره آن چیزی را خراب نمی‌کند.
# مراحل: بررسی python → ساخت venv → نصب وابستگی‌ها → bootstrap_env →
#         migrate → seed پلن‌ها → ساخت مدیر اصلی → چاپ «آماده»
# =============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

VENV_DIR="${VENV_DIR:-.venv}"
MAIN_ADMIN_ID="${TELEGRAM_ADMIN_USER_ID:-1008962574}"
MIN_MAJOR=3
MIN_MINOR=11

info()  { printf '\033[1;34m[info]\033[0m %s\n' "$*"; }
ok()    { printf '\033[1;32m[  ok]\033[0m %s\n' "$*"; }
warn()  { printf '\033[1;33m[warn]\033[0m %s\n' "$*"; }
fail()  { printf '\033[1;31m[fail]\033[0m %s\n' "$*" >&2; exit 1; }

# --- 1) python --------------------------------------------------------------
info "بررسی نسخه Python …"
PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then PYTHON_BIN="$candidate"; break; fi
done
[ -n "$PYTHON_BIN" ] || fail "هیچ مفسری از پایتون پیدا نشد. Python ${MIN_MAJOR}.${MIN_MINOR}+ لازم است."

PY_VERSION="$("$PYTHON_BIN" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
"$PYTHON_BIN" -c "
import sys
if sys.version_info[:2] < (${MIN_MAJOR}, ${MIN_MINOR}):
    sys.exit(1)
" || fail "پایتون ${PY_VERSION} قدیمی است؛ حداقل ${MIN_MAJOR}.${MIN_MINOR} لازم است."
ok "پایتون $PY_VERSION ($PYTHON_BIN)"

# --- 2) venv ----------------------------------------------------------------
if [ ! -d "$VENV_DIR" ]; then
  info "ساخت محیط مجازی در $VENV_DIR …"
  "$PYTHON_BIN" -m venv "$VENV_DIR" || fail "ساخت venv ناموفق بود (بسته python3-venv را نصب کنید)."
  ok "venv ساخته شد."
else
  info "محیط مجازی از قبل وجود دارد: $VENV_DIR"
fi

VPY="$REPO_ROOT/$VENV_DIR/bin/python"
[ -x "$VPY" ] || fail "مفسر $VPY پیدا نشد."

# --- 3) dependencies --------------------------------------------------------
# Some venvs are created by `uv` and ship without pip; make pip available.
PIP_CMD=("$VPY" -m pip)
if ! "$VPY" -m pip --version >/dev/null 2>&1; then
  info "pip در venv نیست؛ تلاش برای فعال‌سازی آن …"
  "$VPY" -m ensurepip --upgrade >/dev/null 2>&1 || true
fi
if ! "$VPY" -m pip --version >/dev/null 2>&1 && command -v uv >/dev/null 2>&1; then
  info "به‌جای pip از uv استفاده می‌شود."
  PIP_CMD=(uv pip install --python "$VPY")
fi
if ! "$VPY" -m pip --version >/dev/null 2>&1 && ! command -v uv >/dev/null 2>&1; then
  fail "نه pip و نه uv در دسترس نیست. بسته python3-venv را نصب کنید: sudo apt install python3-venv"
fi

info "نصب وابستگی‌ها (این مرحله ممکن است چند دقیقه طول بکشد) …"
if [ -f requirements.txt ]; then
  "${PIP_CMD[@]}" install --quiet -r requirements.txt || fail "نصب وابستگی‌ها ناموفق بود."
fi
ok "وابستگی‌ها نصب شدند."

# --- 4) .env + secrets ------------------------------------------------------
info "ساخت/به‌روزرسانی .env و تولید خودکار کلیدها …"
[ -f .env ] || { cp .env.example .env 2>/dev/null || touch .env; ok ".env از روی .env.example ساخته شد."; }
"$VPY" manage.py bootstrap_env || fail "bootstrap_env ناموفق بود."
ok "DJANGO_SECRET_KEY و WEBHOOK_SECRET آماده‌اند."

# --- 5) migrations ----------------------------------------------------------
info "اجرای مهاجرت‌های پایگاه داده …"
"$VPY" manage.py migrate --noinput || fail "migrate ناموفق بود."
ok "پایگاه داده به‌روز است."

# --- 6) seed plans ----------------------------------------------------------
info "ساخت پلن‌های پیش‌فرض (رایگان / حرفه‌ای / ویژه) …"
"$VPY" manage.py seed_plans || warn "ساخت پلن‌ها ناموفق بود (بعداً دوباره تلاش کنید)."

# --- 7) main admin ----------------------------------------------------------
info "ساخت رکورد مدیر اصلی تلگرام ($MAIN_ADMIN_ID) …"
TELEGRAM_ADMIN_USER_ID="$MAIN_ADMIN_ID" ACTIVE_PLATFORM=telegram \
  "$VPY" manage.py create_admin --user-id "$MAIN_ADMIN_ID" --platform telegram \
  || warn "ساخت مدیر اصلی ناموفق بود (بعداً دوباره تلاش کنید)."

# --- 8) final check ---------------------------------------------------------
info "بررسی نهایی تنظیمات …"
"$VPY" manage.py check || fail "manage.py check خطا داد."

echo
ok "════════════════════════════════════════════════════════"
ok " راه‌اندازی کامل شد."
echo
echo "  گام بعدی:"
echo "    1) کلیدها را در .env وارد کنید:"
echo "         TELEGRAM_BOT_TOKEN=…    (توکن ربات از @BotFather)"
echo "         TELEGRAM_ADMIN_USER_ID=…  (شناسه عددی شما در تلگرام)"
echo "         AI_API_KEY=…            (اختیاری — برای /ask)"
echo "    2) سرور را اجرا کنید:"
echo "         $VPY manage.py runserver 0.0.0.0:8000"
echo "    3) وب‌هوک تلگرام را ثبت کنید:"
echo "         $VPY manage.py register_telegram_webhook https://<your-domain>"
echo
ok "════════════════════════════════════════════════════════"
