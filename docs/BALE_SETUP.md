# Bale Bot Setup — nodia-bot v1

> **Target:** Bale Messenger only.  
> **Endpoint:** `POST /api/v1/bridge/webhooks/bale/`  
> **Health check:** `GET /api/v1/bridge/healthz/`

---

## 1. Prerequisites

| Requirement | Version / Note |
|---|---|
| Python | 3.11+ (tested on 3.13) |
| Django | 5.2+ |
| Bale bot token | From @BotFather on Bale |
| Public HTTPS URL | For webhook registration (ngrok, Cloudflare Tunnel, or real domain) |

---

## 2. Create the Bale Bot

1. Open Bale and search for **@BotFather**.
2. Send `/newbot` and follow the prompts.
3. Copy the **bot token** (format: `123456789:AbCdEfGhIjKlMnOpQrStUvWxYz`).
4. (Optional) Set commands via `/setcommands` so they appear in the Bale UI:
   ```
   start - شروع کار و راهنمای کوتاه
   help - لیست دستورات
   ask - پرسش از هوش مصنوعی
   reset - پاک کردن تاریخچه چت
   about - اطلاعات ربات
   ```

---

## 3. Environment Variables

Add to your `.env` (or server environment):

```bash
# Required
DJANGO_SECRET_KEY=your-strong-random-secret
BALE_BOT_TOKEN=123456789:AbCdEfGhIjKlMnOpQrStUvWxYz

# Optional but recommended for production
BALE_WEBHOOK_SECRET=your-webhook-shared-secret
DJANGO_DEBUG=False
DJANGO_ALLOWED_HOSTS=your.domain.com

# AI provider (Objective 6)
AI_PROVIDER=deepseek
AI_API_KEY=your-deepseek-or-glm-api-key
AI_API_BASE=https://api.deepseek.com
AI_MODEL=deepseek-chat
```

See `.env.example` for the full list.

---

## 4. Run Locally (Development)

```bash
# 1. Create venv & install deps
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt

# 2. Apply migrations (SQLite for dev)
.venv/bin/python manage.py migrate

# 3. Run the dev server
.venv/bin/python manage.py runserver 0.0.0.0:8000
```

The bot is now listening on `http://localhost:8000/api/v1/bridge/webhooks/bale/`.

---

## 5. Expose Localhost for Webhook Registration

Bale requires a **public HTTPS URL**. Use one of:

### ngrok (easiest)
```bash
ngrok http 8000
# Copy the https://xxxx.ngrok-free.app URL
```

### Cloudflare Tunnel (more stable)
```bash
cloudflared tunnel --url http://localhost:8000
```

### Your own domain (production)
Configure nginx + gunicorn + systemd (see §8).

---

## 6. Register the Webhook with Bale

```bash
# Replace with your public HTTPS URL + /api/v1/bridge/webhooks/bale/
WEBHOOK_URL="https://xxxx.ngrok-free.app/api/v1/bridge/webhooks/bale/"

curl -X POST "https://tapi.bale.ai/bot<BALE_BOT_TOKEN>/setWebhook" \
  -H "Content-Type: application/json" \
  -d "{\"url\": \"$WEBHOOK_URL\"}"
```

Success response:
```json
{"ok":true,"result":true,"description":"Webhook was set"}
```

**Verify:**
```bash
curl "https://tapi.bale.ai/bot<BALE_BOT_TOKEN>/getWebhookInfo"
```

Should show your URL and `"has_custom_certificate":false`.

---

## 7. Test the Bot

1. Open Bale, search for your bot's username, click **Start**.
2. Send `/start` → you should receive the Persian welcome message.
3. Send `/help` → command list.
4. Send `/ask چطور برنامه‌نویسی یاد بگیرم؟` → AI answer (after Objective 6).
5. Send `/reset` → history cleared confirmation.
6. Send `/about` → bot info.

**Health check (for load balancers / monitoring):**
```bash
curl https://your.domain.com/api/v1/bridge/healthz/
# {"status":"ok","service":"nodia-bot","platform":"bale"}
```

---

## 8. Production Deployment (nginx + gunicorn + systemd)

### 8.1 Gunicorn config (`/etc/gunicorn/nodia-bot.conf.py`)
```python
bind = "127.0.0.1:8000"
workers = 3
worker_class = "sync"
worker_connections = 1000
timeout = 60
keepalive = 5
max_requests = 1000
max_requests_jitter = 100
preload_app = True
accesslog = "/var/log/gunicorn/nodia-bot-access.log"
errorlog = "/var/log/gunicorn/nodia-bot-error.log"
loglevel = "info"
```

### 8.2 Nginx config (`/etc/nginx/sites-available/nodia-bot`)
```nginx
server {
    listen 80;
    server_name bot.yourdomain.com;
    return 301 https://$server_name$request_uri;
}

server {
    listen 443 ssl http2;
    server_name bot.yourdomain.com;

    ssl_certificate     /etc/letsencrypt/live/bot.yourdomain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/bot.yourdomain.com/privkey.pem;

    client_max_body_size 20M;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 60s;
        proxy_send_timeout 60s;
    }

    # Static files (if any)
    location /static/ {
        alias /path/to/nodia-bot/staticfiles/;
        expires 30d;
    }
}
```

### 8.3 Systemd service (`/etc/systemd/system/nodia-bot.service`)
```ini
[Unit]
Description=nodia-bot (Bale AI bot)
After=network.target

[Service]
Type=notify
User=www-data
Group=www-data
WorkingDirectory=/opt/nodia-bot
EnvironmentFile=/opt/nodia-bot/.env
ExecStart=/opt/nodia-bot/.venv/bin/gunicorn -c /etc/gunicorn/nodia-bot.conf.py config.wsgi:application
ExecReload=/bin/kill -s HUP $MAINPID
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

### 8.4 Deploy steps
```bash
# On server
sudo mkdir -p /opt/nodia-bot
cd /opt/nodia-bot
git clone https://hamgit.ir/nodia/nodia-bot.git .
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env   # edit with production values
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput

sudo systemctl daemon-reload
sudo systemctl enable --now nodia-bot
sudo nginx -t && sudo systemctl reload nginx

# Register webhook with production URL
WEBHOOK_URL="https://bot.yourdomain.com/api/v1/bridge/webhooks/bale/"
curl -X POST "https://tapi.bale.ai/bot$BALE_BOT_TOKEN/setWebhook" \
  -H "Content-Type: application/json" \
  -d "{\"url\": \"$WEBHOOK_URL\"}"
```

---

## 9. Webhook Payload Format (Bale)

Bale sends Telegram-compatible `Update` objects:

```json
{
  "update_id": 123456789,
  "message": {
    "message_id": 42,
    "from": {"id": 987654321, "is_bot": false, "first_name": "Ali"},
    "chat": {"id": 987654321, "type": "private"},
    "date": 1727452800,
    "text": "/start"
  }
}
```

The webhook extracts `(chat_id, user_id, text)` and routes commands via the registry.

---

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| 404 on webhook | URL path wrong | Must be exactly `/api/v1/bridge/webhooks/bale/` |
| 401 Unauthorized | `BALE_WEBHOOK_SECRET` set but header missing | Either unset the secret or send `X-Webhook-Secret` header |
| Bot doesn't reply | Webhook not registered / wrong token | Verify with `getWebhookInfo`; check token in `.env` |
| `manage.py check` fails | Missing deps / settings | Run `uv pip install -r requirements.txt`; check `.env` |
| AI not answering | `AI_API_KEY` missing / provider down | Set `AI_API_KEY`; check provider status |

---

## 11. Security Notes

- **Always use HTTPS** for webhook URL (Bale requires it).
- **Set `BALE_WEBHOOK_SECRET`** in production — the webhook verifies `X-Webhook-Secret` header.
- **Never commit `.env`** — it's in `.gitignore`.
- **Rotate tokens** if leaked: revoke in @BotFather and update `.env`.
- **Run as non-root** (systemd `User=www-data`).

---

## 12. Files Touched in This Setup

| File | Purpose |
|---|---|
| `apps/bridge/views.py` | `HealthCheckAPIView`, `BasePlatformWebhookAPIView._extract_update_text` |
| `apps/bridge/urls.py` | `/healthz/`, `/webhooks/bale/` routes |
| `apps/platforms/bale.py` | `BaleConnector` (reads `BALE_BOT_TOKEN`, `BALE_API_BASE`) |
| `apps/bridge/commands.py` | `BaleCommandHandler` (Persian `/start`, `/help`) |
| `config/feature_flags.py` | `BALE_CONNECTOR=true`, `AI_ASK=true` |
| `.env.example` | Documents all required variables |

---

## 13. Next Steps (Objectives 6–9)

- **Objective 6:** Implement `/ask`, `/reset`, `/about` + `ChatMessage` model + AI service.
- **Objective 7:** `Subscription` model stub + `@requires_subscription` decorator + `/subscribe`.
- **Objective 8:** Premium Persian docs site at `docs-site/`.
- **Objective 9:** Final reports (Persian + English).