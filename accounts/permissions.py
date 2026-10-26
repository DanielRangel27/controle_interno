"""Níveis de acesso dos usuários (Admin, Administrativo, Advogado).

Os níveis são modelados com ``django.contrib.auth.models.Group``:

* **Admin** – ``is_staff`` ou ``is_superuser``: acesso total (inclui
  Sincronização, Auditoria e Cadastros).
* **Administrativo** – grupo ``Administrativo``: vê, cria e edita processos
  (Fazendária e Geral), acessa Distribuição, Início, Busca e Relatórios.
* **Advogado** – grupo ``Advogado``: somente leitura (lista, detalhe e
  exportação de processos), Início, Busca e Relatórios. Não cria nem edita.

Usuários ativos sem nenhum nível não acessam as páginas internas (HTTP 403).
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin

GRUPO_ADMINISTRATIVO = "Administrativo"
GRUPO_ADVOGADO = "Advogado"
GRUPOS_NIVEIS = (GRUPO_ADMINISTRATIVO, GRUPO_ADVOGADO)

NIVEL_ADMIN = "admin"
NIVEL_ADMINISTRATIVO = "administrativo"
NIVEL_ADVOGADO = "advogado"

NIVEL_LABELS = {
    NIVEL_ADMIN: "Admin",
    NIVEL_ADMINISTRATIVO: "Administrativo",
    NIVEL_ADVOGADO: "Advogado",
}

_CACHE_ATTR = "_nivel_grupos_cache"


def _grupos(user: Any) -> frozenset[str]:
    """Nomes dos grupos do usuário (cacheado no próprio objeto por request)."""

    cached = getattr(user, _CACHE_ATTR, None)
    if cached is None:
        cached = frozenset(user.groups.values_list("name", flat=True))
        setattr(user, _CACHE_ATTR, cached)
    return cached


def get_nivel(user: Any) -> str | None:
    """Retorna o nível do usuário (``admin``/``administrativo``/``advogado``)."""

    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if not user.is_active:
        return None
    if user.is_superuser or user.is_staff:
        return NIVEL_ADMIN
    grupos = _grupos(user)
    if GRUPO_ADMINISTRATIVO in grupos:
        return NIVEL_ADMINISTRATIVO
    if GRUPO_ADVOGADO in grupos:
        return NIVEL_ADVOGADO
    return None


def get_nivel_label(user: Any) -> str:
    nivel = get_nivel(user)
    return NIVEL_LABELS.get(nivel, "Sem nível") if nivel else "Sem nível"


def pode_ver_processos(user: Any) -> bool:
    """Lista, detalhe, exportação, Início, Busca e Relatórios."""

    return get_nivel(user) is not None


def pode_editar_processos(user: Any) -> bool:
    """Criar e editar processos (Fazendária e Geral)."""

    return get_nivel(user) in {NIVEL_ADMIN, NIVEL_ADMINISTRATIVO}


def pode_distribuir(user: Any) -> bool:
    """Página de Distribuição e geração do PDF."""

    return get_nivel(user) in {NIVEL_ADMIN, NIVEL_ADMINISTRATIVO}


def is_admin(user: Any) -> bool:
    return get_nivel(user) == NIVEL_ADMIN


def definir_nivel(user: Any, grupo_nome: str) -> None:
    """Coloca o usuário no grupo ``grupo_nome`` e remove os outros níveis."""

    from django.contrib.auth.models import Group

    if grupo_nome not in GRUPOS_NIVEIS:
        raise ValueError(f"Nível inválido: {grupo_nome!r}")
    grupo, _ = Group.objects.get_or_create(name=grupo_nome)
    outros = Group.objects.filter(name__in=GRUPOS_NIVEIS).exclude(pk=grupo.pk)
    user.groups.remove(*outros)
    user.groups.add(grupo)
    if hasattr(user, _CACHE_ATTR):
        delattr(user, _CACHE_ATTR)


# --------------------------------------------------------------------------
# Mixins para class-based views
# --------------------------------------------------------------------------


class _NivelMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Anônimo -> redireciona para login; logado sem permissão -> 403."""

    def tem_permissao(self, user: Any) -> bool:  # pragma: no cover - abstrato
        raise NotImplementedError

    def test_func(self) -> bool:
        return self.tem_permissao(self.request.user)


class PodeVerProcessosMixin(_NivelMixin):
    def tem_permissao(self, user: Any) -> bool:
        return pode_ver_processos(user)


class PodeEditarProcessosMixin(_NivelMixin):
    def tem_permissao(self, user: Any) -> bool:
        return pode_editar_processos(user)


class PodeDistribuirMixin(_NivelMixin):
    def tem_permissao(self, user: Any) -> bool:
        return pode_distribuir(user)
