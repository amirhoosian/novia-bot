# Telegram Mini App

## No domain purchase needed

The Mini App is served from the deployment host itself:

```
https://198-105-112-24.nip.io/webapp/
```

`nip.io` resolves an IP to a hostname and Let's Encrypt issues a real
certificate for it, so Telegram's requirement — a public HTTPS origin — is met
without buying a domain. Two conditions must hold:

1. Port 443 must serve this Django app, and the certificate must be valid.
2. The URL must not redirect to a non-HTTPS scheme, and must not sit behind
   HTTP Basic auth.

Set the origin in one place:

```bash
WEBAPP_BASE_URL=https://198-105-112-24.nip.io
```

## How the signature check works

Telegram does not tell the server who the user is. It hands the page a signed
`initData` string, and the page posts that string to the server. The server
recomputes the signature and only then trusts the identity — the browser is
treated as untrusted throughout.

The algorithm (documented by Telegram, implemented in
`apps/bridge/miniapp.py::verify_init_data`):

1. Take every field of `initData` **except** `hash` and `signature`.
2. Sort the keys, and join `key=value` pairs with `\n`. Crucially these are the
   **raw, still URL-encoded** values, not decoded ones.
3. Derive a secret key:

   ```
   secret = HMAC_SHA256(key = "WebAppData", msg = bot_token)
   ```

4. Compute `hash = HMAC_SHA256(key = secret, msg = check_string)`.
5. Compare against the received `hash` with `hmac.compare_digest`
   (constant time, so the check does not leak the signature by timing).

If the comparison fails — or the token is unset, the hash is missing, or the
`user` blob is malformed — the endpoint returns **403** and no user data.
Nothing is read from the database before the signature passes, so a forged
request cannot even probe for account existence.

Values are decoded with `unquote_plus` (not `unquote`): `urlencode` writes a
space as `+`, and a plain `unquote` would leave that `+` in place, making the
JSON parse fail and turning a malformed payload into a 500 instead of a 403.

## Endpoints

| Path | Method | Purpose |
|---|---|---|
| `/webapp/` | GET | The Mini App page (loads `telegram-web-app.js`) |
| `/api/v1/webapp/verify/` | POST | Verifies `initData`, returns the user's account facts |

Both are unauthenticated by design — the signature *is* the authentication.
Both are mounted at the site root in `config/urls.py` so the public paths are
exactly as documented.

The verify response contains: name, username, id, join date, message count,
subscription and its expiry, wallet balance, purchase count, total paid, and
processed file count.

## Publishing the menu button

```bash
python manage.py telegram_doctor     # confirm the API is reachable first
/setup_webapp                        # as the main admin, in chat
```

`/setup_webapp` calls `setChatMenuButton`, so the 🚀 Mini App button appears in
the chat menu for every user. It is restricted to the main admin
(`TELEGRAM_ADMIN_USER_ID`) and reports a clear Persian error if the Telegram API
rejects the call.

## Testing it

Automated — signature handling, including the rejection paths:

```bash
pytest tests/test_webapp_and_userinfo.py -q
```

This covers a valid signature, a tampered hash, a signature made with a
different token, and an empty `init_data`.

Manually, from a real client:

1. Start the bot and send `/start` so the bot can message you.
2. Run `/setup_webapp` as the main admin.
3. Open the chat, tap the 🚀 Mini App button in the menu.
4. The page should show a ✅ line and a card per field.
5. Resending a request with an edited `init_data` must return 403:

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' \
     -X POST https://198-105-112-24.nip.io/api/v1/webapp/verify/ \
     -H 'Content-Type: application/json' -d '{"init_data": "hash=deadbeef"}'
   # expect: 403
   ```
