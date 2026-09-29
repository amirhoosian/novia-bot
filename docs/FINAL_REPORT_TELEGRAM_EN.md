# Final Report — Bale → Telegram migration

**Status:** complete · **Tests:** 572 passing

## 1. Feature parity

| Feature | Bale | Telegram | Status |
|---|---|---|---|
| Text messages | ✅ | ✅ | ✅ |
| Inline (glass) keyboards | ✅ | ✅ | ✅ |
| Reply (hard) keyboards | ✅ | ✅ | ✅ |
| Edit-in-place progress bar | ✅ | ✅ | ✅ |
| File download (getFile) | ✅ | ✅ | ✅ |
| File/photo upload | ✅ | ✅ | ✅ |
| Callback buttons | ✅ | ✅ | ✅ |
| 12 offline file tools | ✅ | ✅ | ✅ |
| OCR + preprocessing | ✅ | ✅ | ✅ |
| Result cache | ✅ | ✅ | ✅ |
| 20MB size limit | ✅ | ✅ | ✅ |
| Admin panel + sub-admins | ✅ | ✅ | ✅ |
| [Approve]/[Reject] flow | ✅ | ✅ | ✅ |
| Mini App (web_app) | ✅ | ✅ | ✅ |
| Webhook | ✅ | ✅ | ✅ |
| Bale-wallet payments | ✅ (disabled) | — | 🚫 replaced |
| Card-to-card + admin approval | — | ✅ | ✅ new |

30 parity tests run each scenario on both platforms and compare the output.

## 2. Getting a Telegram token

1. Open [@BotFather](https://t.me/BotFather) → `/newbot`.
2. Put the token in `.env`:
   `TELEGRAM_BOT_TOKEN=123456:AA...` and `TELEGRAM_ADMIN_USER_ID=1008962574`.
3. Your numeric id: [@userinfobot](https://t.me/userinfobot) → `/start` → `Id`.

## 3. Registering the webhook

Telegram only accepts **HTTPS**.

```bash
python manage.py register_telegram_webhook https://your-domain.com
python manage.py register_telegram_webhook --status
python manage.py register_telegram_webhook <url> --drop-pending
python manage.py register_telegram_webhook --delete
```

## 4. Testing locally

Telegram cannot reach localhost, so use a tunnel:

```bash
cloudflared tunnel --url http://localhost:8000
.venv/bin/python manage.py runserver 0.0.0.0:8000
.venv/bin/python manage.py register_telegram_webhook https://<tunnel-url>
```

Offline simulation of 20 commands: `python scripts/manual/simulate_telegram.py`

## 5. Card payments

`/subscribe <plan>` → bot shows card details → user sends the receipt photo →
admin receives `[✅ تایید] [❌ رد]` → decision activates the subscription.
Only the main admin of the platform may approve. `/admin_setcard` rotates the card.

## 6. Security note

`.env` was found to be **tracked in git**, which leaked a real bot token into the
repository history. It is now untracked and ignored, but **the token must be
revoked via @BotFather and replaced** — that is the part only you can do.

## 7. Re-enabling Bale

```bash
BALE_ENABLED=true
```

See `docs/DISABLED_FEATURES.md`.
