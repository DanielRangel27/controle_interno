"""Template context processors for the core app."""

from __future__ import annotations

from django.http import HttpRequest

VALID_THEMES = {"light", "dark", "auto"}
THEME_COOKIE = "controle_interno_theme"
DEFAULT_THEME = "auto"


def theme(request: HttpRequest) -> dict[str, str]:
    """Inject the current theme preference into every template."""

    raw = request.COOKIES.get(THEME_COOKIE, DEFAULT_THEME)
    current = raw if raw in VALID_THEMES else DEFAULT_THEME
    return {"theme": current}


def sync_status(request: HttpRequest) -> dict[str, object]:
    """Expose lightweight sync status (node + pending conflicts) to templates."""

    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or not user.is_staff:
        return {}

    from .services.sync_git import get_sync_status
    from .services.sync_supabase import get_supabase_sync_status

    return {
        "sync_status": get_sync_status(),
        "supabase_sync_status": get_supabase_sync_status(),
    }
