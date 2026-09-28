#!/usr/bin/env bash
# =============================================================================
# استقرار nodia-bot روی سرور لینوکسی (systemd + nginx + gunicorn + certbot)
#
#   sudo ./scripts/deploy.sh your-domain.com
#
# پیش‌نیازها (Ubuntu/Debian): nginx, certbot, python3-venv
# مراحل: gunicorn → systemd unit → nginx (http) → certbot (https) →
#         collectstatic → ثبت وب‌هوک در بله
# =============================================================================
set -euo pipefail

DOMAIN="${1:-}"
SERVICE_NAME="nodia-bot"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER="${APP_USER:-$USER}"
APP_DIR="${APP_DIR:-$REPO_ROOT}"

info() { printf '\033[1;34m[info]\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m[  ok]\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31m[fail]\033[0m %s\n' "$*" >&2; exit 1; }

[ -n "$DOMAIN" ] || fail "نحوه استفاده: sudo $0 your-domain.com"
[ "$(id -u)" -eq 0 ] || fail "این اسکریپت باید با sudo اجرا شود."

[ -d "$APP_DIR" ] || fail "پوشه پروژه پیدا نشد: $APP_DIR"
cd "$APP_DIR"

VPY="$APP_DIR/.venv/bin/python"
[ -x "$VPY" ] || fail "محیط مجازی پیدا نشد. ابتدا: ./scripts/setup-local.sh"

# --- 1) gunicorn ------------------------------------------------------------
info "نصب gunicorn …"
"$VPY" -m pip install --quiet gunicorn || fail "نصب gunicorn ناموفق بود."

# --- 2) env -----------------------------------------------------------------
if [ ! -f .env ]; then
  cp .env.example .env
  ok ".env ساخته شد — حتماً BALE_BOT_TOKEN را وارد کنید."
fi
info "تولید کلیدهای امنیتی …"
"$VPY" manage.py bootstrap_env

# --- 3) database / static ---------------------------------------------------
info "اعمال مهاجرت‌ها …"
"$VPY" manage.py migrate --noinput
"$VPY" manage.py seed_plans || true
"$VPY" manage.py create_admin || true
"$VPY" manage.py collectstatic --noinput || true

# --- 4) systemd -------------------------------------------------------------
info "ساخت سرویس systemd …"
cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<UNIT
[Unit]
Description=Nodia Bale bot (Django + gunicorn)
After=network.target

[Service]
Type=simple
User=${APP_USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=${APP_DIR}/.env
Environment=DJANGO_DEBUG=False
ExecStart=${VPY} -m gunicorn config.wsgi:application \\
    --bind 127.0.0.1:8000 \\
    --workers 3 \\
    --timeout 120 \\
    --access-logfile - \\
    --error-logfile -
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"
ok "سرویس ${SERVICE_NAME} فعال شد."

# --- 5) nginx ---------------------------------------------------------------
info "پیکربندی nginx …"
command -v nginx >/dev/null 2>&1 || { apt-get update -y && apt-get install -y nginx; }

cat > "/etc/nginx/sites-available/${SERVICE_NAME}" <<NGINX
server {
    listen 80;
    server_name ${DOMAIN};

    client_max_body_size 25M;

    location /static/ {
        alias ${APP_DIR}/staticfiles/;
        expires 30d;
    }

    location / {
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header X-Webhook-Secret "\$http_x_webhook_secret";
        proxy_read_timeout 120s;
        proxy_pass http://127.0.0.1:8000;
    }
}
NGINX
ln -sf "/etc/nginx/sites-available/${SERVICE_NAME}" "/etc/nginx/sites-enabled/${SERVICE_NAME}"
rm -f /etc/nginx/sites-enabled/default
nginx -t || fail "پیکربندی nginx نامعتبر است."
systemctl reload nginx
ok "nginx پیکربندی شد."

# --- 6) certbot -------------------------------------------------------------
info "فعال‌سازی HTTPS با certbot …"
if command -v certbot >/dev/null 2>&1; then
  certbot --nginx -d "${DOMAIN}" --non-interactive --agree-tos \
    --redirect --register-unsafely-without-email || warn "certbot ناموفق بود (HTTPS فعال نشد)."
else
  warn "certbot نصب نیست. برای HTTPS: sudo apt install certbot python3-certbot-nginx && sudo certbot --nginx -d ${DOMAIN}"
fi
ok "HTTPS تنظیم شد (در صورت وجود certbot)."

# --- 7) webhook registration -----------------------------------------------
WEBHOOK_URL="https://${DOMAIN}/api/v1/bridge/webhooks/bale/"
info "ثبت وب‌هوک در بله …"
if [ -n "${BALE_BOT_TOKEN:-}" ]; then
  "$VPY" - "$DOMAIN" <<'PY' || warn "ثبت وب‌هوک ناموفق بود؛ دستی انجام دهید."
import os, sys, requests
domain = sys.argv[1]
token = os.environ.get("BALE_BOT_TOKEN", "")
if not token:
    raise SystemExit(0)
url = f"https://tapi.bale.ai/bot{token}/setWebhook"
resp = requests.post(url, json={"url": f"https://{domain}/api/v1/bridge/webhooks/bale/"}, timeout=30)
print(resp.text[:200])
PY
else
  warn "BALE_BOT_TOKEN تنظیم نشده — وب‌هوک را دستی ثبت کنید: $WEBHOOK_URL"
fi

echo
ok "════════════════════════════════════════════════════════"
ok " استقرار کامل شد: https://${DOMAIN}/"
echo "  بررسی سلامت:  curl https://${DOMAIN}/api/v1/bridge/healthz/"
echo "  لاگ سرویس:   journalctl -u ${SERVICE_NAME} -f"
ok "════════════════════════════════════════════════════════"
