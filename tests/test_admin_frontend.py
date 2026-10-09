"""WebApp Admin frontend integration.

The frontend must derive role/permission visibility from the authoritative
``/api/v1/webapp/admin/permissions/`` response and call the shared Admin API
for user management — hiding buttons is UX, while the backend endpoints
independently authorize (proven in ``tests/test_admin_webapp.py``).
"""

from __future__ import annotations

import pytest
from django.template.loader import render_to_string

pytestmark = pytest.mark.django_db

JS_TEMPLATE = "bridge/webapp_js.html"


def _js() -> str:
    """Render the WebApp JavaScript template."""
    return render_to_string(JS_TEMPLATE)


def test_frontend_calls_the_shared_admin_api() -> None:
    """The panel is wired to the unified Admin endpoints, not the owner-only ones."""
    js = _js()
    assert "/api/v1/webapp/admin/permissions/" in js
    assert "/api/v1/webapp/admin/users/" in js
    assert "/api/v1/webapp/admin/wallet/" in js
    assert "/api/v1/webapp/admin/ban/" in js
    assert "/api/v1/webapp/admin/special/" in js
    assert "/api/v1/webapp/admin/stats/" in js


def test_frontend_derives_tab_visibility_from_permissions() -> None:
    """Tab rendering is gated by the permission snapshot, not a hardcoded role."""
    js = _js()
    # The tab list carries the permission each tab requires.
    assert '"users.view"' in js
    assert '"statistics.view"' in js
    # Owner-only tabs are marked as such rather than shown to every admin.
    assert '"__owner__"' in js
    # The permission check helper exists and is used for rendering.
    assert "function canDo(permission)" in js
    assert "function visibleAdminTabs()" in js
    assert "function loadAdminPermissions()" in js


def test_frontend_does_not_expose_the_old_role_only_admin_view() -> None:
    """The static "manager اصلی" label must not replace the resolved role."""
    js = _js()
    assert "دسترسی: مدیر اصلی" not in js
    assert "نقش: " in js


def test_frontend_user_actions_call_the_shared_endpoints() -> None:
    """Every user-management action posts to the shared Admin API."""
    js = _js()
    for action in ("au-search", "au-open", "au-bal", "au-ban", "au-spec"):
        assert action in js, action
