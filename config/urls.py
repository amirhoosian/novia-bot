from django.contrib import admin
from django.urls import include, path

from apps.adminpanel import admin_api, settings_api
from apps.ai import views as ai_views
from apps.analytics import views as analytics_views
from apps.billing import views as billing_views
from apps.bridge.views import health_check
from apps.bridge.webapp_views import (
    WebAppConvertView,
    WebAppPageView,
    WebAppStateView,
    WebAppVerifyView,
    webapp_admin_overview,
    webapp_ask,
    webapp_set_role,
    webapp_topup,
    webapp_topup_list,
    webapp_topup_receipt,
    webapp_wallet,
)
from apps.logs import views as logs_views
from apps.payments.views import TopUpGatewayCallbackView
from config.feature_flags import FEATURE_FLAGS

urlpatterns = [
    path("admin/", admin.site.urls),
    # Tunnel health checks (Pinggy) probe the root path — no auth, no DB.
    # Both spellings are registered so a trailing-slash probe still gets 200.
    path("health", health_check, name="health"),
    path("health/", health_check, name="health-trailing-slash"),
    path("healthz/", health_check, name="healthz"),
    # [DISABLED:JWT_API] /api/v1/accounts/ is unreachable while JWT auth is disabled.
    # Re-enable: FEATURE_JWT_API=true
    *(
        [path("api/v1/accounts/", include("apps.accounts.urls"))]
        if FEATURE_FLAGS["JWT_API"]
        else []
    ),
    # Telegram Mini App. Mounted at the site root so the public URLs are
    # https://<host>/webapp/ and /api/v1/webapp/verify/ (Telegram requires the
    # Mini App URL to be a top-level https origin).
    path("webapp/", WebAppPageView.as_view(), name="webapp"),
    path("api/v1/webapp/verify/", WebAppVerifyView.as_view(), name="webapp-verify"),
    # [DISABLED:WEBAPP] the Mini App's JSON API (dashboard, wallet, tools,
    # admin). Re-enable: FEATURE_WEBAPP=true
    *(
        [
            path("api/v1/webapp/state/", WebAppStateView.as_view(), name="webapp-state"),
            path(
                "api/v1/webapp/tools/convert/",
                WebAppConvertView.as_view(),
                name="webapp-tools-convert",
            ),
            path("api/v1/webapp/wallet/", webapp_wallet, name="webapp-wallet"),
            path("api/v1/webapp/topup/", webapp_topup, name="webapp-topup"),
            path("api/v1/webapp/topup/list/", webapp_topup_list, name="webapp-topup-list"),
            path(
                "api/v1/webapp/topup/receipt/",
                webapp_topup_receipt,
                name="webapp-topup-receipt",
            ),
            path("api/v1/webapp/ask/", webapp_ask, name="webapp-ask"),
            path(
                "api/v1/webapp/admin/overview/",
                webapp_admin_overview,
                name="webapp-admin-overview",
            ),
            path("api/v1/webapp/admin/role/", webapp_set_role, name="webapp-admin-role"),
            # The unified Admin API — shared with the Telegram ``/apanel``.
            path(
                "api/v1/webapp/admin/permissions/",
                admin_api.webapp_admin_permissions,
                name="webapp-admin-permissions",
            ),
            path(
                "api/v1/webapp/admin/users/",
                admin_api.webapp_admin_users,
                name="webapp-admin-users",
            ),
            path(
                "api/v1/webapp/admin/users/<str:user_id>/",
                admin_api.webapp_admin_user,
                name="webapp-admin-user",
            ),
            path(
                "api/v1/webapp/admin/wallet/",
                admin_api.webapp_admin_wallet,
                name="webapp-admin-wallet",
            ),
            path(
                "api/v1/webapp/admin/ban/",
                admin_api.webapp_admin_ban,
                name="webapp-admin-ban",
            ),
            path(
                "api/v1/webapp/admin/special/",
                admin_api.webapp_admin_special,
                name="webapp-admin-special",
            ),
            path(
                "api/v1/webapp/admin/stats/",
                admin_api.webapp_admin_stats,
                name="webapp-admin-stats",
            ),
            path(
                "api/v1/webapp/admin/sales/",
                admin_api.webapp_admin_sales,
                name="webapp-admin-sales",
            ),
            path(
                "api/v1/webapp/admin/admins/",
                admin_api.webapp_admin_admins,
                name="webapp-admin-admins",
            ),
            path(
                "api/v1/webapp/admin/admins/<str:user_id>/",
                admin_api.webapp_admin_admin_detail,
                name="webapp-admin-admin-detail",
            ),
        ]
        if FEATURE_FLAGS["WEBAPP"]
        else []
    ),
    # Bank redirect target. Registered unconditionally: a payment started
    # before a flag flip must still be able to settle.
    path(
        "api/v1/payments/topup/callback/",
        TopUpGatewayCallbackView.as_view(),
        name="topup-callback",
    ),
    # Super-admin commercial panel: plan/coupon CRUD, user CRM overrides,
    # live gateway/limits/cards config. Every route is owner-only — a
    # sub-admin gets an immediate 403 from the shared guard.
    *(
        [
            path("api/v1/admin/plans/", billing_views.admin_plans, name="admin-plans"),
            path(
                "api/v1/admin/plans/update/",
                billing_views.admin_plan_update,
                name="admin-plans-update",
            ),
            path(
                "api/v1/admin/plans/state/",
                billing_views.admin_plan_state,
                name="admin-plans-state",
            ),
            path("api/v1/admin/coupons/", billing_views.admin_coupons, name="admin-coupons"),
            path(
                "api/v1/admin/coupons/state/",
                billing_views.admin_coupon_state,
                name="admin-coupons-state",
            ),
            path(
                "api/v1/admin/users/search/",
                billing_views.admin_user_search,
                name="admin-users-search",
            ),
            # WebApp mirror of the owner's switches: both surfaces read and
            # write the same bot_settings store, so they cannot drift.
            path(
                "api/v1/admin/settings/",
                settings_api.admin_settings,
                name="admin-settings",
            ),
            path(
                "api/v1/admin/settings/update/",
                settings_api.admin_settings_update,
                name="admin-settings-update",
            ),
            path(
                "api/v1/admin/broadcast/",
                settings_api.admin_broadcast_send,
                name="admin-broadcast",
            ),
            path(
                "api/v1/admin/history/purge/",
                settings_api.admin_history_purge,
                name="admin-history-purge",
            ),
            path(
                "api/v1/admin/users/balance/",
                billing_views.admin_user_balance,
                name="admin-users-balance",
            ),
            path(
                "api/v1/admin/users/gift/",
                billing_views.admin_user_gift,
                name="admin-users-gift",
            ),
            path("api/v1/admin/config/", billing_views.admin_config, name="admin-config"),
            path(
                "api/v1/admin/config/gateway/",
                billing_views.admin_config_gateway,
                name="admin-config-gateway",
            ),
            path(
                "api/v1/admin/config/limits/",
                billing_views.admin_config_limits,
                name="admin-config-limits",
            ),
            path("api/v1/admin/cards/", billing_views.admin_cards, name="admin-cards"),
            path(
                "api/v1/admin/cards/update/",
                billing_views.admin_card_update,
                name="admin-cards-update",
            ),
        ]
        if FEATURE_FLAGS["BILLING"]
        else []
    ),
    # Log-channel configuration (event log feature): owner-only toggle +
    # channel id, mirrored live into the Mini App's config tab.
    *(
        [
            path(
                "api/v1/admin/config/logs/",
                logs_views.admin_config_logs,
                name="admin-config-logs",
            ),
        ]
        if FEATURE_FLAGS["LOGS"]
        else []
    ),
    # AI gateway key rotation (multi-key /ask): owner-only CRUD, masked rows.
    *(
        [
            path(
                "api/v1/admin/ai/keys/",
                ai_views.admin_ai_keys,
                name="admin-ai-keys",
            ),
            path(
                "api/v1/admin/ai/keys/update/",
                ai_views.admin_ai_key_update,
                name="admin-ai-keys-update",
            ),
        ]
        if FEATURE_FLAGS["AI_GATEWAY"]
        else []
    ),
    # Revenue/consumption dashboards and CSV export (read-only, owner-only).
    *(
        [
            path(
                "api/v1/admin/analytics/",
                analytics_views.admin_analytics,
                name="admin-analytics",
            ),
            path(
                "api/v1/admin/analytics/export/",
                analytics_views.admin_analytics_export,
                name="admin-analytics-export",
            ),
        ]
        if FEATURE_FLAGS["ANALYTICS"]
        else []
    ),
    path("api/v1/bridge/", include("apps.bridge.urls")),
]
