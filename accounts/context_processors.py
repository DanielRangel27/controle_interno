"""Expose the current user's access level to templates as ``acesso``."""

from __future__ import annotations

from django.http import HttpRequest

from .permissions import (
    get_nivel,
    get_nivel_label,
    pode_distribuir,
    pode_editar_processos,
    pode_ver_processos,
)


def nivel_acesso(request: HttpRequest) -> dict[str, object]:
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {
        "acesso": {
            "nivel": get_nivel(user),
            "nivel_label": get_nivel_label(user),
            "pode_ver": pode_ver_processos(user),
            "pode_editar": pode_editar_processos(user),
            "pode_distribuir": pode_distribuir(user),
        }
    }
