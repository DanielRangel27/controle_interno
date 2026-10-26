"""Cria os grupos de nível de acesso e migra os usuários ativos existentes.

Todo usuário ativo que não é admin (``is_staff``/``is_superuser``) e ainda não
possui nível passa a ser **Administrativo**, preservando o acesso que tinha.
"""

from __future__ import annotations

from django.db import migrations

GRUPO_ADMINISTRATIVO = "Administrativo"
GRUPO_ADVOGADO = "Advogado"


def criar_grupos_e_migrar_usuarios(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    User = apps.get_model("auth", "User")

    administrativo, _ = Group.objects.get_or_create(name=GRUPO_ADMINISTRATIVO)
    advogado, _ = Group.objects.get_or_create(name=GRUPO_ADVOGADO)

    usuarios = (
        User.objects.filter(is_active=True, is_staff=False, is_superuser=False)
        .exclude(groups__in=[administrativo, advogado])
        .distinct()
    )
    for user in usuarios:
        user.groups.add(administrativo)


def remover_grupos(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Group.objects.filter(name__in=[GRUPO_ADMINISTRATIVO, GRUPO_ADVOGADO]).delete()


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(criar_grupos_e_migrar_usuarios, remover_grupos),
    ]
