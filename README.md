# Bot Integration Backend (Django + DRF)

Production-ready Django backend for website clients and multiple bot platforms on a single shared database.

## Features
- Custom user model with email/phone authentication.
- JWT login for API access.
- One-time short-lived link token flow for connecting platform identities to one account.
- Modular bot connectors (Telegram, Bale, Rubika) outside API layer.
- Bidirectional file relay between supported platforms.
- Persistent transfer logs in database.
- Command handler registry for platform-specific bot commands.

## Project Structure
```
apps/
├── accounts/              # User authentication and account linking
│   ├── models.py         # User, ExternalIdentity models
│   ├── serializers.py    # Account-related serializers
│   └── views.py          # User and auth endpoints
├── bridge/               # File transfer orchestration
│   ├── models.py         # BridgeTransfer model
│   ├── views.py          # API endpoints (Generic relay + Webhook handlers)
│   ├── serializers.py    # Transfer serializers
│   ├── services.py       # File relay business logic
│   ├── tasks.py          # Celery tasks
│   ├── commands.py       # Command handler registry (NEW)
│   ├── utils.py          # Utility functions (NEW)
│   ├── exceptions.py     # Custom exceptions (NEW)
│   ├── responses.py      # Standard response envelopes (NEW)
│   ├── constants.py      # Shared constants (NEW)
│   └── urls.py           # URL routing
└── platforms/            # Platform connector implementations
    ├── base.py           # Base connector + HTTP helpers
    ├── registry.py       # Connector registry
    ├── telegram.py       # Telegram API integration
    ├── bale.py           # Bale API integration
    └── rubika.py         # Rubika API integration
config/                   # Django configuration
└── settings/
    ├── base.py          # Common settings
    ├── dev.py           # Development settings
    └── prod.py          # Production settings
```

## Architecture

### Platform Connectors (Refactored)
- **Base Class**: `PlatformConnector` provides HTTP helper methods to avoid duplication
- **Shared Methods**: `_validate_json_response()`, `_extract_filename()`, `_get_mime_type_from_response()`
- **Each Connector** (Telegram, Bale, Rubika) implements:
  - `download_file()`: Download file from platform
  - `upload_file()`: Upload file to platform
  
**Benefits of refactoring**:
- Eliminated 70%+ code duplication across connectors
- Standardized error handling
- Consistent response validation

### API Endpoints

#### Generic File Relay (Authenticated)
```
POST /api/bridge/relay/
```
User initiates file transfer between two platforms.

#### Platform Webhooks
```
POST /api/bridge/webhook/telegram/
POST /api/bridge/webhook/bale/
POST /api/bridge/webhook/rubika/
```
Webhook handlers for each platform with command support.

### Command Handlers
- **Location**: `apps/bridge/commands.py`
- **Features**: Registry pattern for extensible bot commands
- **Platforms**: Bale (with Farsi messages) + Telegram + Rubika (extensible)

### Utilities
- **Idempotency Check**: `check_duplicate_transfer()` - Single source of truth
- **Response Formatting**: `format_transfer_response()` - Consistent response structure

## Technology Stack
- **Backend**: Django 5.1+, Django REST Framework 3.15+
- **Authentication**: JWT (djangorestframework-simplejwt)
- **Database**: MySQL 8.0 (via PyMySQL)
- **Cache/Message Broker**: Redis 7.0
- **Task Queue**: Celery 5.4+
- **WSGI Server**: Gunicorn
- **Reverse Proxy**: Nginx
- **Process Manager**: systemd

## API Endpoints

### Authentication and Account Linking

#### Register
```http
POST /api/v1/accounts/register/
Content-Type: application/json

{
    "email": "user@example.com",
    "password": "securepassword",
    "password_confirm": "securepassword"
}
```

Alternative registration with phone:
```json
{
    "phone_number": "+989123456789",
    "password": "securepassword",
    "password_confirm": "securepassword"
}
```

#### Login
```http
POST /api/v1/accounts/login/
Content-Type: application/json

{
    "login": "user@example.com",  // email or phone_number
    "password": "securepassword"
}
```

Response:
```json
{
    "access": "eyJ0eXAiOiJKV1QiLCJhbGci...",
    "refresh": "eyJ0eXAiOiJKV1QiLCJhbGci..."
}
```

#### Create Link Token
Generate a one-time short-lived token to link an external platform identity.

```http
POST /api/v1/accounts/link-tokens/create/
Authorization: Bearer <access_token>
Content-Type: application/json

{
    "ttl_seconds": 300  // optional, default 300
}
```

Response:
```json
{
    "link_token": "abc123def456...",
    "expires_at": "2026-04-27T01:30:00Z"
}
```

#### Redeem Link Token
Link an external platform identity using a previously generated token.

```http
POST /api/v1/accounts/link-tokens/redeem/
Content-Type: application/json

{
    "link_token": "abc123def456...",
    "platform": "telegram",
    "external_user_id": "123456789",
    "external_username": "johndoe"  // optional
}
```

Supported platforms: `telegram`, `bale`, `rubika`

#### List Linked Identities
```http
GET /api/v1/accounts/identities/
Authorization: Bearer <access_token>
```

Response:
```json
[
    {
        "platform": "telegram",
        "external_user_id": "123456789",
        "external_username": "johndoe",
        "linked_at": "2026-04-27T00:30:00Z"
    }
]
```

### Bridge - File Transfer

#### Relay File
Transfer a file between platforms.

```http
POST /api/v1/bridge/relay-file/
Authorization: Bearer <access_token>
Content-Type: application/json

{
    "source_platform": "telegram",
    "target_platform": "bale",
    "source_file_ref": "file_id_12345",
    "target_chat_ref": "chat_id_67890",
    "caption": "Check this file",  // optional
    "idempotency_key": "unique-key-001"  // optional, prevents duplicate transfers
}
```

Response:
```json
{
    "transfer_id": 42,
    "status": "pending",
    "message": "Transfer queued successfully"
}
```

#### List Transfers
View transfer history.

```http
GET /api/v1/bridge/transfers/
Authorization: Bearer <access_token>
```

Optional query parameters:
```
?status=pending,completed
&source_platform=telegram
&target_platform=bale
&page=1
&limit=20
```

Response:
```json
{
    "count": 150,
    "next": "http://example.com/api/v1/bridge/transfers/?page=2",
    "previous": null,
    "results": [
        {
            "id": 42,
            "source_platform": "telegram",
            "target_platform": "bale",
            "source_file_ref": "file_id_12345",
            "target_file_ref": "bale_file_id_67890",
            "status": "completed",
            "created_at": "2026-04-27T00:15:00Z",
            "completed_at": "2026-04-27T00:15:02Z"
        }
    ]
}
```

### Webhooks for Platform Input
These endpoints accept file relay requests directly from bot platforms.

#### Telegram Webhook
```http
POST /api/v1/bridge/webhooks/telegram/
Content-Type: application/json
X-Webhook-Secret: <webhook_secret>  // optional

{
    "source_user_id": "123456789",
    "target_platform": "bale",
    "source_file_ref": "file_id_from_telegram",
    "target_chat_ref": "chat_id_67890",
    "caption": "Forwarded from Telegram",  // optional
    "idempotency_key": "unique-key-002"  // optional
}
```

#### Bale Webhook
```http
POST /api/v1/bridge/webhooks/bale/
Content-Type: application/json
X-Webhook-Secret: <webhook_secret>
```

#### Rubika Webhook
```http
POST /api/v1/bridge/webhooks/rubika/
Content-Type: application/json
X-Webhook-Secret: <webhook_secret>
```

## Environment Variables
Create `.env` from `.env.example`:
```bash
cp .env.example .env
```

Edit `.env` with your actual values. Never commit `.env` to version control.

### Required Configuration

#### Django & MySQL
```env
DJANGO_SECRET_KEY=your-secret-key-here
DJANGO_DEBUG=False
DJANGO_ALLOWED_HOSTS=chat.nodia.ir,localhost,127.0.0.1

MYSQL_DATABASE=bot
MYSQL_USER=bot_user
MYSQL_PASSWORD=your-mysql-password
MYSQL_HOST=localhost
MYSQL_PORT=3306
```

#### Telegram Bot
```env
TELEGRAM_BOT_TOKEN=123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11
TELEGRAM_API_BASE=https://api.telegram.org
TELEGRAM_WEBHOOK_SECRET=optional-webhook-secret
```

#### Bale Bot
```env
BALE_BOT_TOKEN=1234567890:YOUR_BALE_BOT_TOKEN
BALE_API_BASE=https://tapi.bale.ai/
BALE_DOWNLOAD_URL_TEMPLATE=https://tapi.bale.ai/file/{file_ref}
BALE_UPLOAD_URL=https://tapi.bale.ai/sendDocument
BALE_WEBHOOK_SECRET=optional-webhook-secret
```

#### Rubika Bot
```env
RUBIKA_BOT_TOKEN=YOUR_RUBIKA_BOT_TOKEN
RUBIKA_API_BASE=https://botapi.rubika.ir/v3/
RUBIKA_DOWNLOAD_URL_TEMPLATE=https://botapi.rubika.ir/v3/file/{file_ref}
RUBIKA_UPLOAD_URL=https://botapi.rubika.ir/v3/sendFile
RUBIKA_WEBHOOK_SECRET=optional-webhook-secret
```

#### Celery & Redis
```env
CELERY_BROKER_URL=redis://127.0.0.1:6379/0
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/0
CELERY_TASK_ALWAYS_EAGER=False
CELERY_TASK_TIME_LIMIT=300
```

## Local Development Setup

### Prerequisites
- Python 3.10+
- MySQL 8.0
- Redis 7.0

### 1) Create virtual environment and install dependencies
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2) Configure environment
```bash
cp .env.example .env
nano .env  # Edit with your local configuration
```

### 3) Create MySQL database
```bash
mysql -u root -p
```
```sql
CREATE DATABASE bot CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'bot_user'@'localhost' IDENTIFIED BY 'your_password';
GRANT ALL PRIVILEGES ON bot.* TO 'bot_user'@'localhost';
FLUSH PRIVILEGES;
EXIT;
```

### 4) Run migrations
```bash
python3 manage.py makemigrations
python3 manage.py migrate
```

### 5) Create superuser (for Django admin)
```bash
python3 manage.py createsuperuser
```

### 6) Run development server
```bash
python3 manage.py runserver 0.0.0.0:8000
```

### 7) Run Celery worker (in another terminal)
```bash
source .venv/bin/activate
celery -A config worker --loglevel=INFO
```

## Production Deployment (Ubuntu 24.04)

### Server Requirements
- Ubuntu 24.04 LTS
- Python 3.12
- Nginx 1.24+
- MySQL 8.0
- Redis 7.0

### 1) Install system packages
```bash
sudo apt update
sudo apt install -y python3 python3-pip python3-venv nginx mysql-server redis-server
```

If you encounter apt mirror issues (402 Payment Required), update repositories:
```bash
sudo nano /etc/apt/sources.list
```

Replace with official Ubuntu mirrors:
```
deb http://archive.ubuntu.com/ubuntu/ noble main restricted universe multiverse
deb http://archive.ubuntu.com/ubuntu/ noble-updates main restricted universe multiverse
deb http://archive.ubuntu.com/ubuntu/ noble-backports main restricted universe multiverse
deb http://security.ubuntu.com/ubuntu/ noble-security main restricted universe multiverse
```

Then run:
```bash
sudo apt update
sudo apt install -y python3 python3-pip python3-venv nginx mysql-server redis-server
```

### 2) Project setup
```bash
# Clone repository
cd /opt
git clone <your-repo-url> bot-bale2

# Set permissions
sudo chown -R $USER:$USER /opt/bot-bale2

# Install Python dependencies
cd /opt/bot-bale2
pip install -r requirements.txt --break-system-packages
```

> **Note**: We use `--break-system-packages` because we're installing globally. For stricter isolation, consider using a virtual environment.

If PyPI is unavailable, use an alternative mirror:
```bash
export PIP_INDEX_URL=https://pypi.org/simple/
# or Iranian mirrors:
export PIP_INDEX_URL=https://package-mirror.liara.ir/repository/pypi/simple
```

### 3) Configure MySQL
```bash
# Secure MySQL installation (if not done)
sudo mysql_secure_installation

# Create database and user
sudo mysql -u root
```
```sql
CREATE DATABASE bot CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'www-data'@'localhost' IDENTIFIED BY 'your_secure_password';
GRANT ALL PRIVILEGES ON bot.* TO 'www-data'@'localhost';
FLUSH PRIVILEGES;
```

Alternative: Using root user
```sql
ALTER USER 'root'@'localhost' IDENTIFIED WITH mysql_native_password BY 'your_password';
FLUSH PRIVILEGES;
```

### 4) Configure environment
```bash
cd /opt/bot-bale2
cp .env.example .env
nano .env  # Fill with production values
```

Secure the .env file:
```bash
chmod 600 /opt/bot-bale2/.env
```

### 5) Run migrations and collect static files
```bash
cd /opt/bot-bale2
python3 manage.py migrate
python3 manage.py collectstatic --noinput
```

### 6) Create superuser
```bash
python3 manage.py createsuperuser
```

### 7) Gunicorn systemd service
Create the service file:
```bash
sudo nano /etc/systemd/system/bot-bale2.service
```

```ini
[Unit]
Description=Bot Bale2 Django Service
After=network.target mysql.service redis-server.service

[Service]
User=www-data
Group=www-data
WorkingDirectory=/opt/bot-bale2
EnvironmentFile=/opt/bot-bale2/.env
ExecStart=/usr/local/bin/gunicorn config.wsgi:application \
    --bind 127.0.0.1:8000 \
    --workers 3 \
    --pid /run/gunicorn-bot-bale2.pid \
    --access-logfile /var/log/bot-bale2/gunicorn-access.log \
    --error-logfile /var/log/bot-bale2/gunicorn-error.log
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Create log directory:
```bash
sudo mkdir -p /var/log/bot-bale2
sudo chown www-data:www-data /var/log/bot-bale2
```

### 8) Celery worker systemd service
```bash
sudo nano /etc/systemd/system/bot-bale2-celery.service
```

```ini
[Unit]
Description=Bot Bale2 Celery Worker
After=network.target redis-server.service

[Service]
User=www-data
Group=www-data
WorkingDirectory=/opt/bot-bale2
EnvironmentFile=/opt/bot-bale2/.env
ExecStart=/usr/local/bin/celery -A config worker \
    --loglevel=INFO \
    --logfile=/var/log/bot-bale2/celery.log
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

### 9) Enable and start services
```bash
sudo systemctl daemon-reload
sudo systemctl enable bot-bale2 bot-bale2-celery
sudo systemctl start bot-bale2 bot-bale2-celery
```

Check status:
```bash
sudo systemctl status bot-bale2 bot-bale2-celery
```

View logs:
```bash
sudo journalctl -u bot-bale2 -n 50 --no-pager
sudo journalctl -u bot-bale2-celery -n 50 --no-pager
sudo tail -f /var/log/bot-bale2/gunicorn-error.log
sudo tail -f /var/log/bot-bale2/celery.log
```

### 10) Nginx reverse proxy configuration
Create Nginx config:
```bash
sudo nano /etc/nginx/sites-available/bot-bale2
```

```nginx
server {
    listen 80;
    server_name chat.nodia.ir;

    # Static files
    location /static/ {
        alias /opt/bot-bale2/staticfiles/;
        expires 30d;
        add_header Cache-Control "public, immutable";
    }

    # Media files (if needed)
    location /media/ {
        alias /opt/bot-bale2/media/;
    }

    # Proxy to Gunicorn
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        
        # Timeout for long file transfers
        proxy_read_timeout 300s;
        proxy_connect_timeout 75s;
        
        # Increase buffer for file uploads
        client_max_body_size 50M;
    }
}
```

Enable the site:
```bash
sudo ln -s /etc/nginx/sites-available/bot-bale2 /etc/nginx/sites-enabled/
```

Remove default site if it conflicts:
```bash
sudo rm /etc/nginx/sites-enabled/default
```

Test and reload Nginx:
```bash
sudo nginx -t
sudo systemctl reload nginx
```

### 11) Firewall configuration (if UFW is enabled)
```bash
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw allow 22/tcp
sudo ufw enable
```

### 12) SSL/TLS with Let's Encrypt
```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d chat.nodia.ir
```

Follow the interactive prompts. Certbot will automatically update your Nginx config to use HTTPS.

Test auto-renewal:
```bash
sudo certbot renew --dry-run
```

### 13) Verify deployment
```bash
# Test endpoints
curl http://localhost/admin/
curl -I https://chat.nodia.ir/admin/

# Check all services
sudo systemctl status bot-bale2 bot-bale2-celery nginx redis-server mysql

# Test Redis
redis-cli ping
```

## Maintenance & Operations

### Monitoring Logs
```bash
# Application logs
tail -f /var/log/bot-bale2/gunicorn-access.log
tail -f /var/log/bot-bale2/gunicorn-error.log
tail -f /var/log/bot-bale2/celery.log

# Systemd logs
journalctl -u bot-bale2 -f
journalctl -u bot-bale2-celery -f

# Nginx logs
tail -f /var/log/nginx/access.log
tail -f /var/log/nginx/error.log
```

### Restarting Services
```bash
sudo systemctl restart bot-bale2
sudo systemctl restart bot-bale2-celery
sudo systemctl reload nginx
```

### Database Backup
```bash
# Backup MySQL database
mysqldump -u root -p bot > backup_$(date +%Y%m%d_%H%M%S).sql

# Restore
mysql -u root -p bot < backup_20260427_120000.sql
```

### Updating Application
```bash
cd /opt/bot-bale2
git pull origin main

# Install new dependencies if any
pip install -r requirements.txt --break-system-packages

# Run new migrations
python3 manage.py migrate

# Collect static files
python3 manage.py collectstatic --noinput

# Restart services
sudo systemctl restart bot-bale2 bot-bale2-celery
```

### Monitoring Transfer Records
```sql
-- Check failed transfers
SELECT * FROM bridge_bridgetransfer WHERE status = 'failed';

-- Check pending transfers
SELECT * FROM bridge_bridgetransfer WHERE status = 'pending';

-- Transfer statistics by platform
SELECT 
    source_platform,
    target_platform,
    status,
    COUNT(*) as count
FROM bridge_bridgetransfer
GROUP BY source_platform, target_platform, status;
```

## Troubleshooting

### Common Issues

#### 1. pip installation fails with 402 Payment Required
**Solution**: Use a different PyPI mirror:
```bash
pip install -r requirements.txt -i https://pypi.org/simple/
# or
export PIP_INDEX_URL=https://package-mirror.liara.ir/repository/pypi/simple
```

#### 2. MySQL connection refused
**Solution**: Check MySQL service:
```bash
sudo systemctl status mysql
sudo systemctl restart mysql
```
Verify credentials in `.env` match MySQL user/password.

#### 3. ImportError: No module named 'encodings'
**Solution**: Python environment is broken. Recreate virtual environment:
```bash
rm -rf .venv
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

#### 4. mysqlclient installation fails
**Solution**: Use PyMySQL instead. Add to `manage.py`:
```python
import pymysql
pymysql.install_as_MySQLdb()
```
Or install mysqlclient properly:
```bash
sudo apt install -y pkg-config libmysqlclient-dev
pip install mysqlclient
```

#### 5. Static files not loading
**Solution**: Ensure proper Nginx config and collect static:
```bash
python3 manage.py collectstatic --noinput
sudo chown -R www-data:www-data /opt/bot-bale2/staticfiles
sudo systemctl reload nginx
```

#### 6. Celery worker not processing tasks
**Solution**: Check Redis connection and restart worker:
```bash
redis-cli ping
sudo systemctl restart bot-bale2-celery
sudo tail -f /var/log/bot-bale2/celery.log
```

## Security Best Practices

1. **Environment Variables**: Keep `.env` out of version control
2. **Secret Keys**: Use strong, randomly generated keys
3. **HTTPS**: Always use SSL in production
4. **Firewall**: Configure UFW to only allow necessary ports
5. **Webhook Secrets**: Set `X-Webhook-Secret` for all webhook endpoints
6. **Rate Limiting**: Implement at Nginx or application level
7. **Bot Tokens**: Rotate periodically and never commit to VCS
8. **Database**: Use strong passwords and restricted user permissions
9. **Regular Updates**: Keep system packages and Python dependencies updated

## Project Dependencies

```
Django>=5.1,<6.0
djangorestframework>=3.15,<4.0
djangorestframework-simplejwt>=5.3,<6.0
PyMySQL>=1.1,<2.0
python-dotenv>=1.0,<2.0
requests>=2.32,<3.0
celery>=5.4,<6.0
redis>=5.0,<6.0
gunicorn
```

## Support

For issues and feature requests, please create an issue in the repository or contact the development team.
```