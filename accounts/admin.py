"""Admin customizations for the accounts module.

Adds bulk actions to approve pending users (sets ``is_active=True``) and assign
their access level (Administrativo / Advogado) on the default ``UserAdmin``
from ``django.contrib.auth``.
"""

from __future__ import annotations

import logging
from typing import Any

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import UserChangeForm, UserCreationForm
from django.db.models import QuerySet
from django.http import HttpRequest

from .permissions import (
    GRUPO_ADMINISTRATIVO,
    GRUPO_ADVOGADO,
    GRUPOS_NIVEIS,
    NIVEL_ADMIN,
    NIVEL_ADMINISTRATIVO,
    NIVEL_ADVOGADO,
    definir_nivel,
    get_nivel,
    get_nivel_label,
)

logger = logging.getLogger(__name__)

User = get_user_model()

NIVEL_CHOICES = [
    (NIVEL_ADMINISTRATIVO, "Administrativo (vê, cria, edita processos e distribuição)"),
    (NIVEL_ADVOGADO, "Advogado (somente leitura e relatórios)"),
    (NIVEL_ADMIN, "Admin (acesso total: cadastros, sincronização e auditoria)"),
]


class CustomUserChangeForm(UserChangeForm):
    nivel_acesso = forms.ChoiceField(
        label="Nível de acesso",
        choices=NIVEL_CHOICES,
        required=False,
        help_text="Define as permissões no sistema. Admin dá acesso a Cadastros/Auditoria/Sincronização.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            nivel = get_nivel(self.instance)
            if nivel:
                self.fields["nivel_acesso"].initial = nivel

    def save(self, commit: bool = True):
        user = super().save(commit=commit)
        nivel = self.cleaned_data.get("nivel_acesso")
        if nivel == NIVEL_ADMIN:
            user.is_staff = True
            if commit:
                user.save(update_fields=["is_staff"])
                outros = user.groups.filter(name__in=GRUPOS_NIVEIS)
                user.groups.remove(*outros)
        elif nivel == NIVEL_ADMINISTRATIVO:
            if not user.is_superuser:
                user.is_staff = False
            if commit:
                user.save(update_fields=["is_staff"])
                definir_nivel(user, GRUPO_ADMINISTRATIVO)
        elif nivel == NIVEL_ADVOGADO:
            if not user.is_superuser:
                user.is_staff = False
            if commit:
                user.save(update_fields=["is_staff"])
                definir_nivel(user, GRUPO_ADVOGADO)
        return user


class CustomUserCreationForm(UserCreationForm):
    nivel_acesso = forms.ChoiceField(
        label="Nível de acesso",
        choices=NIVEL_CHOICES,
        initial=NIVEL_ADMINISTRATIVO,
        required=True,
    )

    def save(self, commit: bool = True):
        user = super().save(commit=commit)
        nivel = self.cleaned_data.get("nivel_acesso")
        if nivel == NIVEL_ADMIN:
            user.is_staff = True
            if commit:
                user.save()
        elif nivel == NIVEL_ADMINISTRATIVO:
            if commit:
                definir_nivel(user, GRUPO_ADMINISTRATIVO)
        elif nivel == NIVEL_ADVOGADO:
            if commit:
                definir_nivel(user, GRUPO_ADVOGADO)
        return user


def _aprovar_com_nivel(
    request: HttpRequest, queryset: QuerySet[Any], grupo_nome: str
) -> None:
    """Ativa os usuários e define o nível (substitui o nível anterior)."""

    count = 0
    for user in queryset:
        if not user.is_active:
            user.is_active = True
            user.save(update_fields=["is_active"])
        definir_nivel(user, grupo_nome)
        count += 1
        logger.info(
            "user approved with access level",
            extra={
                "user_id": user.pk,
                "username": user.get_username(),
                "nivel": grupo_nome,
                "approved_by_id": request.user.pk,
            },
        )
    messages.success(
        request, f"{count} usuário(s) ativado(s) com nível {grupo_nome}."
    )


@admin.action(description="Aprovar / definir nível: Administrativo")
def aprovar_como_administrativo(
    modeladmin: admin.ModelAdmin,
    request: HttpRequest,
    queryset: QuerySet[Any],
) -> None:
    _aprovar_com_nivel(request, queryset, GRUPO_ADMINISTRATIVO)


@admin.action(description="Aprovar / definir nível: Advogado")
def aprovar_como_advogado(
    modeladmin: admin.ModelAdmin,
    request: HttpRequest,
    queryset: QuerySet[Any],
) -> None:
    _aprovar_com_nivel(request, queryset, GRUPO_ADVOGADO)


class NivelFilter(admin.SimpleListFilter):
    title = "nível de acesso"
    parameter_name = "nivel"

    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin):
        return (
            ("admin", "Admin"),
            ("administrativo", "Administrativo"),
            ("advogado", "Advogado"),
            ("sem", "Sem nível"),
        )

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]):
        value = self.value()
        if value == "admin":
            return queryset.filter(is_staff=True) | queryset.filter(is_superuser=True)
        non_admin = queryset.filter(is_staff=False, is_superuser=False)
        if value == "administrativo":
            return non_admin.filter(groups__name=GRUPO_ADMINISTRATIVO).distinct()
        if value == "advogado":
            return non_admin.filter(groups__name=GRUPO_ADVOGADO).distinct()
        if value == "sem":
            return non_admin.exclude(groups__name__in=GRUPOS_NIVEIS)
        return queryset


class PendingUserFilter(admin.SimpleListFilter):
    title = "aprovação"
    parameter_name = "aprovacao"

    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin):
        return (
            ("pendentes", "Pendentes (inativos)"),
            ("ativos", "Ativos"),
        )

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]):
        if self.value() == "pendentes":
            return queryset.filter(is_active=False)
        if self.value() == "ativos":
            return queryset.filter(is_active=True)
        return queryset


class CustomUserAdmin(UserAdmin):
    form = CustomUserChangeForm
    add_form = CustomUserCreationForm

    actions = (*UserAdmin.actions, aprovar_como_administrativo, aprovar_como_advogado)
    list_filter = (PendingUserFilter, NivelFilter, *UserAdmin.list_filter)
    list_display = (
        "username",
        "email",
        "first_name",
        "last_name",
        "nivel_acesso",
        "is_active",
        "is_staff",
        "date_joined",
    )

    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Informações pessoais", {"fields": ("first_name", "last_name", "email")}),
        (
            "Nível e Permissões",
            {
                "fields": (
                    "nivel_acesso",
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                ),
            },
        ),
        ("Datas importantes", {"fields": ("last_login", "date_joined")}),
    )

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "username",
                    "nivel_acesso",
                    "password1",
                    "password2",
                ),
            },
        ),
    )

    def get_queryset(self, request: HttpRequest):
        return super().get_queryset(request).prefetch_related("groups")

    @admin.display(description="Nível")
    def nivel_acesso(self, obj: Any) -> str:
        if not obj.is_active:
            return "Pendente"
        obj._nivel_grupos_cache = frozenset(g.name for g in obj.groups.all())
        return get_nivel_label(obj)


admin.site.unregister(User)
admin.site.register(User, CustomUserAdmin)

