"""Views for the core app."""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.views.generic import TemplateView, View

from accounts.permissions import PodeDistribuirMixin, PodeVerProcessosMixin
from core.models import Modulo, Procurador, SyncConflict, SyncResolution
from fazendaria.models import ProcessoFazendaria
from geral.models import ProcessoGeral

from .context_processors import THEME_COOKIE, VALID_THEMES
from .pdf_distribuicao import gerar_pdf_distribuicao
from .services import (
    deliver_processes,
    distribuir_processos,
    fazendaria_report,
    geral_report,
    get_dashboard_summaries,
    get_recent_processes,
    global_search,
)
from .services.sync_git import (
    SyncConfig,
    execute_sync,
    get_sync_status,
    resolve_conflict,
)
from .services.sync_supabase import (
    SupabaseSyncConfig,
    execute_supabase_sync,
    get_supabase_sync_status,
)
from .services.updates import get_update_status

logger = logging.getLogger(__name__)


class DashboardView(PodeVerProcessosMixin, TemplateView):
    template_name = "core/dashboard.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ctx = super().get_context_data(**kwargs)
        ctx["summaries"] = get_dashboard_summaries()
        ctx["recent"] = get_recent_processes(limit=8)
        return ctx


class RelatorioFazendariaView(PodeVerProcessosMixin, TemplateView):
    template_name = "core/relatorio.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ctx = super().get_context_data(**kwargs)
        ctx["report"] = fazendaria_report()
        return ctx


class RelatorioGeralView(PodeVerProcessosMixin, TemplateView):
    template_name = "core/relatorio.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ctx = super().get_context_data(**kwargs)
        ctx["report"] = geral_report()
        return ctx


class BuscaGlobalView(PodeVerProcessosMixin, TemplateView):
    template_name = "core/busca.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ctx = super().get_context_data(**kwargs)
        termo = (self.request.GET.get("q") or "").strip()
        ctx["termo"] = termo
        ctx["resultados"] = global_search(termo) if termo else []
        return ctx


class ToggleThemeView(View):
    """Persist the theme choice in a cookie and redirect back."""

    def post(self, request: HttpRequest) -> HttpResponse:
        choice = request.POST.get("theme", "auto")
        if choice not in VALID_THEMES:
            choice = "auto"

        next_url = request.POST.get("next") or request.headers.get("Referer") or reverse(
            "core:dashboard"
        )
        response = HttpResponseRedirect(next_url)
        response.set_cookie(
            THEME_COOKIE,
            choice,
            max_age=60 * 60 * 24 * 365,
            samesite="Lax",
        )
        return response


TAB_DISTRIBUICAO = "distribuicao"
TAB_ENTREGUES = "entregues"
_TAB_SITUACAO = {TAB_DISTRIBUICAO: "distribuicao", TAB_ENTREGUES: "concluido"}


def _entregues_url() -> str:
    return f"{reverse('core:distribuicao')}?aba={TAB_ENTREGUES}"


class DistribuicaoView(PodeDistribuirMixin, TemplateView):
    """Distribution / delivery page.

    ``?aba=distribuicao`` (default) lists processes awaiting distribution;
    ``?aba=entregues`` lists concluded processes ready to be delivered.
    """

    template_name = "core/distribuicao.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ctx = super().get_context_data(**kwargs)

        aba = self.request.GET.get("aba", TAB_DISTRIBUICAO)
        if aba not in _TAB_SITUACAO:
            aba = TAB_DISTRIBUICAO
        situacao = _TAB_SITUACAO[aba]

        ctx["aba_ativa"] = aba
        ctx["processos_fazendaria"] = (
            ProcessoFazendaria.objects.select_related("procurador")
            .filter(situacao=situacao)
            .order_by("-ano", "numero_processo")
        )
        ctx["processos_geral"] = (
            ProcessoGeral.objects.select_related("responsavel")
            .filter(situacao=situacao)
            .order_by("-ano", "numero_processo")
        )

        ctx["total_distribuicao"] = (
            ProcessoFazendaria.objects.filter(situacao="distribuicao").count()
            + ProcessoGeral.objects.filter(situacao="distribuicao").count()
        )
        ctx["total_entregues"] = (
            ProcessoFazendaria.objects.filter(situacao="concluido").count()
            + ProcessoGeral.objects.filter(situacao="concluido").count()
        )
        ctx["hoje"] = dt.date.today()

        if aba == TAB_DISTRIBUICAO:
            ctx["procuradores"] = Procurador.objects.filter(ativo=True).order_by("nome")

        return ctx


class DeliverProcessesView(PodeDistribuirMixin, View):
    """Mark the selected concluded processes as delivered (no PDF)."""

    def post(self, request: HttpRequest) -> HttpResponse:
        faz_ids = request.POST.getlist("faz")
        ger_ids = request.POST.getlist("ger")

        if not faz_ids and not ger_ids:
            messages.error(request, "Selecione pelo menos um processo.")
            return HttpResponseRedirect(_entregues_url())

        try:
            faz_pks = [int(pk) for pk in faz_ids]
            ger_pks = [int(pk) for pk in ger_ids]
        except (TypeError, ValueError):
            messages.error(request, "Seleção de processos inválida.")
            return HttpResponseRedirect(_entregues_url())

        result = deliver_processes(fazendaria_ids=faz_pks, geral_ids=ger_pks)

        if result.total_updated:
            messages.success(
                request,
                f"{result.total_updated} processo(s) marcado(s) como Entregue em "
                f"{result.delivery_date:%d/%m/%Y} (Fazendária: {result.fazendaria_updated}; "
                f"Geral: {result.geral_updated}).",
            )
        else:
            messages.warning(
                request,
                "Nenhum processo atualizado: os selecionados não estão como Concluído.",
            )

        logger.info(
            "delivery submitted",
            extra={
                "user_id": request.user.pk,
                "fazendaria_updated": result.fazendaria_updated,
                "geral_updated": result.geral_updated,
            },
        )
        return HttpResponseRedirect(_entregues_url())


class DistribuicaoPDFView(PodeDistribuirMixin, View):
    """Update selected processes and generate the distribution PDF."""

    def post(self, request: HttpRequest) -> HttpResponse:
        responsavel_raw = request.POST.get("responsavel", "").strip()
        assunto = request.POST.get("assunto", "").strip()
        if not responsavel_raw:
            messages.error(request, "Selecione um responsável.")
            return HttpResponseRedirect(reverse("core:distribuicao"))

        try:
            procurador_id = int(responsavel_raw)
        except (TypeError, ValueError):
            messages.error(request, "Responsável inválido.")
            return HttpResponseRedirect(reverse("core:distribuicao"))

        if not Procurador.objects.filter(pk=procurador_id, ativo=True).exists():
            messages.error(request, "Responsável inválido.")
            return HttpResponseRedirect(reverse("core:distribuicao"))

        faz_ids = request.POST.getlist("faz")
        ger_ids = request.POST.getlist("ger")

        if not faz_ids and not ger_ids:
            messages.error(request, "Selecione pelo menos um processo.")
            return HttpResponseRedirect(reverse("core:distribuicao"))

        result = distribuir_processos(
            procurador_id=procurador_id,
            fazendaria_ids=faz_ids,
            geral_ids=ger_ids,
        )
        generated_by = request.user.get_full_name().strip() or request.user.username

        buf = gerar_pdf_distribuicao(
            processos=result.processos_pdf,
            responsavel=result.responsavel_nome,
            assunto=assunto,
            generated_by=generated_by,
        )

        filename = "distribuicao_processos.pdf"
        response = HttpResponse(buf.read(), content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        logger.info(
            "distribuicao PDF generated",
            extra={
                "user_id": request.user.pk,
                "procurador_id": procurador_id,
                "responsavel": result.responsavel_nome,
                "assunto": assunto,
                "generated_by": generated_by,
                "fazendaria_atualizados": result.fazendaria_atualizados,
                "geral_atualizados": result.geral_atualizados,
            },
        )
        return response


class StaffRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Restrict a view to staff users (same gate as Auditoria/Cadastros)."""

    def test_func(self) -> bool:
        user = self.request.user
        return bool(user.is_authenticated and user.is_staff)


class SincronizacaoView(StaffRequiredMixin, TemplateView):
    """Show sync status and the list of pending conflicts."""

    template_name = "core/sincronizacao.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ctx = super().get_context_data(**kwargs)
        ctx["status"] = get_sync_status()
        ctx["supabase_status"] = get_supabase_sync_status()
        ctx["update_status"] = get_update_status()
        ctx["conflitos"] = SyncConflict.objects.filter(resolved=False)
        ctx["resolvidos_recentes"] = SyncConflict.objects.filter(resolved=True)[:10]
        return ctx


class SincronizarView(StaffRequiredMixin, View):
    """Run a synchronization pass on demand."""

    def post(self, request: HttpRequest) -> HttpResponse:
        try:
            config = SyncConfig.from_settings()
            result = execute_sync(config)
        except Exception as exc:  # noqa: BLE001 - surface any failure to the user
            logger.exception("manual sync failed")
            messages.error(request, f"Falha na sincronização: {exc}")
            return HttpResponseRedirect(reverse("core:sincronizacao"))

        if result.network_offline:
            messages.warning(
                request,
                "Sincronização local concluída sem conexão. As alterações serão "
                "enviadas quando a internet voltar.",
            )
        else:
            messages.success(
                request,
                f"Sincronização concluída. Alterações aplicadas: {result.applied}; "
                f"conflitos: {result.conflicts}.",
            )
        return HttpResponseRedirect(reverse("core:sincronizacao"))


class SincronizarSupabaseView(StaffRequiredMixin, View):
    """Run a Supabase hub synchronization pass on demand (LEGACY / DEPRECATED).

    Prefer the offline backup command ``backup_supabase``. Keep
    ``SUPABASE_SYNC_ENABLED=false`` on the single-server deployment.
    """

    def post(self, request: HttpRequest) -> HttpResponse:
        logger.warning(
            "DEPRECATED: SincronizarSupabaseView invoked; prefer backup_supabase "
            "and set SUPABASE_SYNC_ENABLED=false"
        )
        config = SupabaseSyncConfig.from_settings()
        if not config.enabled:
            messages.warning(
                request,
                "Sincronização com o Supabase está desativada (SUPABASE_SYNC_ENABLED). "
                "Use o backup offline (backup_supabase) em vez do hub de sync.",
            )
            return HttpResponseRedirect(reverse("core:sincronizacao"))
        try:
            result = execute_supabase_sync(config)
        except Exception as exc:  # noqa: BLE001 - surface any failure to the user
            logger.exception("manual supabase sync failed")
            messages.error(request, f"Falha na sincronização com o Supabase: {exc}")
            return HttpResponseRedirect(reverse("core:sincronizacao"))

        if result.used_fallback_git:
            messages.warning(
                request,
                "Supabase indisponível: a sincronização foi feita via Git (fallback). "
                f"Alterações aplicadas: {result.applied}; conflitos: {result.conflicts}.",
            )
        else:
            messages.success(
                request,
                f"Sincronização com o Supabase concluída. Alterações aplicadas: "
                f"{result.applied}; conflitos: {result.conflicts}; "
                f"fila pendente: {result.pending_outbox}.",
            )
        return HttpResponseRedirect(reverse("core:sincronizacao"))


class ResolverConflitoView(StaffRequiredMixin, View):
    """Apply a manual resolution to a single conflict."""

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        resolution = request.POST.get("resolution", "")
        if resolution not in {SyncResolution.LOCAL, SyncResolution.REMOTE}:
            messages.error(request, "Resolução inválida.")
            return HttpResponseRedirect(reverse("core:sincronizacao"))

        resolved = resolve_conflict(pk, resolution)
        if resolved:
            messages.success(request, "Conflito resolvido.")
        else:
            messages.warning(request, "Conflito não encontrado ou já resolvido.")
        return HttpResponseRedirect(reverse("core:sincronizacao"))
