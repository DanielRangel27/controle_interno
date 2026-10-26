"""Tests for the accounts (signup with admin approval) module."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


User = get_user_model()


class SignupViewTests(TestCase):
    """Public signup creates an inactive user pending admin approval."""

    def test_get_signup_page(self) -> None:
        response = self.client.get(reverse("accounts:signup"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Solicitar acesso")

    def test_signup_creates_inactive_user(self) -> None:
        response = self.client.post(
            reverse("accounts:signup"),
            {
                "username": "joao",
                "first_name": "João",
                "last_name": "Silva",
                "email": "joao@example.com",
                "password1": "Senha-muito-forte-123",
                "password2": "Senha-muito-forte-123",
            },
        )
        self.assertRedirects(response, reverse("accounts:signup_pendente"))
        user = User.objects.get(username="joao")
        self.assertFalse(user.is_active, "Novo usuário deveria nascer inativo.")
        self.assertEqual(user.email, "joao@example.com")

    def test_signup_rejects_duplicate_email(self) -> None:
        User.objects.create_user(
            username="existente",
            email="existe@example.com",
            password="x",
        )
        response = self.client.post(
            reverse("accounts:signup"),
            {
                "username": "outro",
                "email": "Existe@example.com",
                "password1": "Senha-muito-forte-123",
                "password2": "Senha-muito-forte-123",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Já existe um usuário com este e-mail.")
        self.assertFalse(User.objects.filter(username="outro").exists())


class InactiveUserCannotLoginTests(TestCase):
    def test_inactive_user_login_is_rejected(self) -> None:
        user = User.objects.create_user(
            username="pendente",
            password="Senha-muito-forte-123",
            email="p@example.com",
        )
        user.is_active = False
        user.save()

        ok = self.client.login(username="pendente", password="Senha-muito-forte-123")
        self.assertFalse(ok, "Usuário inativo não pode autenticar.")


class NiveisDeAcessoTests(TestCase):
    """Matriz de acesso: Admin, Administrativo, Advogado e sem nível."""

    @classmethod
    def setUpTestData(cls) -> None:
        from accounts.permissions import (
            GRUPO_ADMINISTRATIVO,
            GRUPO_ADVOGADO,
            definir_nivel,
        )

        cls.admin = User.objects.create_user(username="adm", password="x", is_staff=True)
        cls.administrativo = User.objects.create_user(username="adm2", password="x")
        definir_nivel(cls.administrativo, GRUPO_ADMINISTRATIVO)
        cls.advogado = User.objects.create_user(username="adv", password="x")
        definir_nivel(cls.advogado, GRUPO_ADVOGADO)
        cls.sem_nivel = User.objects.create_user(username="sem", password="x")

    def _status(self, username: str, url: str) -> int:
        self.client.logout()
        self.client.login(username=username, password="x")
        return self.client.get(url).status_code

    def test_matriz_de_acesso(self) -> None:
        leitura = [
            reverse("core:dashboard"),
            reverse("core:busca"),
            reverse("core:relatorio_fazendaria"),
            reverse("core:relatorio_geral"),
            reverse("fazendaria:lista"),
            reverse("geral:lista"),
            reverse("fazendaria:exportar", kwargs={"formato": "csv"}),
            reverse("geral:exportar", kwargs={"formato": "csv"}),
        ]
        escrita = [
            reverse("fazendaria:criar"),
            reverse("geral:criar"),
            reverse("core:distribuicao"),
        ]
        staff_only = [reverse("core:sincronizacao"), reverse("auditoria:lista")]

        for url in leitura:
            with self.subTest(url=url):
                self.assertEqual(self._status("adm", url), 200)
                self.assertEqual(self._status("adm2", url), 200)
                self.assertEqual(self._status("adv", url), 200)
                self.assertEqual(self._status("sem", url), 403)

        for url in escrita:
            with self.subTest(url=url):
                self.assertEqual(self._status("adm", url), 200)
                self.assertEqual(self._status("adm2", url), 200)
                self.assertEqual(self._status("adv", url), 403)
                self.assertEqual(self._status("sem", url), 403)

        for url in staff_only:
            with self.subTest(url=url):
                self.assertEqual(self._status("adm", url), 200)
                self.assertEqual(self._status("adm2", url), 403)
                self.assertEqual(self._status("adv", url), 403)

    def test_advogado_nao_ve_botao_novo_processo(self) -> None:
        self.client.login(username="adv", password="x")
        resp = self.client.get(reverse("fazendaria:lista"))
        self.assertNotContains(resp, reverse("fazendaria:criar"))
        self.assertNotContains(resp, reverse("core:distribuicao"))

    def test_administrativo_ve_botao_novo_processo(self) -> None:
        self.client.login(username="adm2", password="x")
        resp = self.client.get(reverse("fazendaria:lista"))
        self.assertContains(resp, reverse("fazendaria:criar"))
        self.assertContains(resp, reverse("core:distribuicao"))

    def test_anonimo_redireciona_para_login(self) -> None:
        resp = self.client.get(reverse("fazendaria:lista"))
        self.assertEqual(resp.status_code, 302)


class AdminAprovarComNivelTests(TestCase):
    def test_aprovar_como_advogado_troca_nivel(self) -> None:
        from accounts.permissions import (
            GRUPO_ADMINISTRATIVO,
            NIVEL_ADVOGADO,
            definir_nivel,
            get_nivel,
        )

        admin_user = User.objects.create_superuser("root", "r@example.com", "x")
        pendente = User.objects.create_user(username="novo", password="x", is_active=False)
        definir_nivel(pendente, GRUPO_ADMINISTRATIVO)

        self.client.login(username="root", password="x")
        resp = self.client.post(
            reverse("admin:auth_user_changelist"),
            {"action": "aprovar_como_advogado", "_selected_action": [pendente.pk]},
        )
        self.assertEqual(resp.status_code, 302)
        pendente = User.objects.get(pk=pendente.pk)
        self.assertTrue(pendente.is_active)
        self.assertEqual(get_nivel(pendente), NIVEL_ADVOGADO)
        self.assertEqual(
            list(pendente.groups.values_list("name", flat=True)), ["Advogado"]
        )
        self.assertNotEqual(admin_user.pk, pendente.pk)
