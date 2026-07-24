"""Shared catalog models used by both fazendaria and geral modules."""

from __future__ import annotations

from django.db import models


class Modulo(models.TextChoices):
    """Identifies which prosecution office a record belongs to."""

    FAZENDARIA = "fazendaria", "Fazendária"
    GERAL = "geral", "Geral"
    AMBOS = "ambos", "Ambos"


class TimestampedModel(models.Model):
    """Abstract base providing creation/update timestamps."""

    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class ProcuradorManager(models.Manager):
    def get_by_natural_key(self, nome: str):
        return self.get(nome=nome)


class Procurador(TimestampedModel):
    nome = models.CharField("nome", max_length=120, unique=True)
    modulo = models.CharField(
        "módulo",
        max_length=16,
        choices=Modulo.choices,
        default=Modulo.AMBOS,
    )
    ativo = models.BooleanField("ativo", default=True)

    objects = ProcuradorManager()

    class Meta:
        ordering = ["nome"]
        verbose_name = "procurador"
        verbose_name_plural = "procuradores"

    def __str__(self) -> str:
        return self.nome

    def natural_key(self) -> tuple[str]:
        return (self.nome,)


class SetorManager(models.Manager):
    def get_by_natural_key(self, nome: str):
        return self.get(nome=nome)


class Setor(TimestampedModel):
    """Destination sector / public agency that receives processes."""

    nome = models.CharField("nome", max_length=120, unique=True)
    sigla = models.CharField("sigla", max_length=32, blank=True)
    ativo = models.BooleanField("ativo", default=True)

    objects = SetorManager()

    class Meta:
        ordering = ["nome"]
        verbose_name = "setor"
        verbose_name_plural = "setores"

    def __str__(self) -> str:
        if self.sigla:
            return f"{self.sigla} - {self.nome}"
        return self.nome

    def natural_key(self) -> tuple[str]:
        return (self.nome,)


class AssuntoManager(models.Manager):
    def get_by_natural_key(self, nome: str, modulo: str):
        return self.get(nome=nome, modulo=modulo)


class Assunto(TimestampedModel):
    nome = models.CharField("nome", max_length=200)
    modulo = models.CharField(
        "módulo",
        max_length=16,
        choices=Modulo.choices,
        default=Modulo.AMBOS,
    )
    ativo = models.BooleanField("ativo", default=True)

    objects = AssuntoManager()

    class Meta:
        ordering = ["nome"]
        unique_together = [("nome", "modulo")]
        verbose_name = "assunto"
        verbose_name_plural = "assuntos"

    def __str__(self) -> str:
        return self.nome

    def natural_key(self) -> tuple[str, str]:
        return (self.nome, self.modulo)


class TipoParecerManager(models.Manager):
    def get_by_natural_key(self, codigo: str):
        return self.get(codigo=codigo)


class TipoParecer(TimestampedModel):
    """Normalized parecer types observed in the spreadsheets.

    Examples from the 2026 sheets:
        - D  -> Despacho
        - P  -> Parecer
        - Pd -> Parecer deferindo
        - Pi -> Parecer indeferindo
        - R  -> Remessa
    """

    codigo = models.CharField("código", max_length=8, unique=True)
    nome = models.CharField("nome", max_length=80)
    ativo = models.BooleanField("ativo", default=True)

    objects = TipoParecerManager()

    class Meta:
        ordering = ["nome"]
        verbose_name = "tipo de parecer"
        verbose_name_plural = "tipos de parecer"

    def __str__(self) -> str:
        return f"{self.codigo} - {self.nome}"

    def natural_key(self) -> tuple[str]:
        return (self.codigo,)


class SyncResolution(models.TextChoices):
    PENDING = "pending", "Pendente"
    LOCAL = "local", "Manter versão local"
    REMOTE = "remote", "Manter versão remota"


class SyncConflict(models.Model):
    """A record that changed on two nodes since the last sync.

    We keep both serialized versions so the user can review the difference and
    pick a winner from the synchronization screen. The local database is never
    overwritten automatically while the conflict is unresolved.
    """

    model_label = models.CharField("modelo", max_length=100)
    object_pk = models.CharField("pk do objeto", max_length=64)
    object_repr = models.CharField("descrição", max_length=255, blank=True)

    remote_node = models.CharField("nó de origem", max_length=100)

    local_data = models.JSONField("versão local", default=dict, blank=True)
    remote_data = models.JSONField("versão remota", default=dict, blank=True)

    local_updated_at = models.DateTimeField("atualizado (local)", null=True, blank=True)
    remote_updated_at = models.DateTimeField("atualizado (remoto)", null=True, blank=True)

    detected_at = models.DateTimeField("detectado em", auto_now_add=True)
    resolution = models.CharField(
        "resolução",
        max_length=16,
        choices=SyncResolution.choices,
        default=SyncResolution.PENDING,
    )
    resolved = models.BooleanField("resolvido", default=False)
    resolved_at = models.DateTimeField("resolvido em", null=True, blank=True)

    class Meta:
        ordering = ["-detected_at"]
        verbose_name = "conflito de sincronização"
        verbose_name_plural = "conflitos de sincronização"
        indexes = [
            models.Index(fields=["resolved"]),
            models.Index(fields=["model_label", "object_pk"]),
        ]

    def __str__(self) -> str:
        return f"{self.model_label}#{self.object_pk} ({self.remote_node})"

    @property
    def diff_rows(self) -> list[dict[str, object]]:
        """Return only the fields that differ between the two versions."""

        from core.services.sync_git import fields_for_merge

        local_fields = fields_for_merge((self.local_data or {}).get("fields", {}))
        remote_fields = fields_for_merge((self.remote_data or {}).get("fields", {}))
        keys = sorted(set(local_fields) | set(remote_fields))
        rows: list[dict[str, object]] = []
        for key in keys:
            local_value = local_fields.get(key)
            remote_value = remote_fields.get(key)
            if local_value != remote_value:
                rows.append(
                    {"field": key, "local": local_value, "remote": remote_value}
                )
        return rows


class SyncOutbox(models.Model):
    """A durable queue of local changes pending push to the Supabase hub.

    The Supabase sync writes one row per changed record so that offline edits
    are never lost: the row stays ``pending`` until a push succeeds. It runs in
    parallel to the Git sync and does not affect it.
    """

    class Operation(models.TextChoices):
        UPSERT = "upsert", "Criação/atualização"
        DELETE = "delete", "Exclusão"

    node_id = models.CharField("nó de origem", max_length=100)
    model_label = models.CharField("modelo", max_length=100)
    object_pk = models.CharField("pk do objeto", max_length=64)
    operation = models.CharField(
        "operação",
        max_length=16,
        choices=Operation.choices,
        default=Operation.UPSERT,
    )
    payload = models.JSONField("conteúdo serializado", default=dict, blank=True)

    created_at = models.DateTimeField("criado em", auto_now_add=True)
    synced_at = models.DateTimeField("enviado em", null=True, blank=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name = "item da fila de sincronização"
        verbose_name_plural = "itens da fila de sincronização"
        indexes = [
            models.Index(fields=["synced_at"]),
            models.Index(fields=["model_label", "object_pk"]),
        ]

    def __str__(self) -> str:
        state = "enviado" if self.synced_at else "pendente"
        return f"{self.model_label}#{self.object_pk} ({state})"
