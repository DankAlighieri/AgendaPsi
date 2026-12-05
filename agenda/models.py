from uuid import uuid4

from django.db import models
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.utils import timezone
from django.conf import settings
from .cifra import TextoCifradoField

class Profissional(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='profissional',
    )
    nome = models.CharField(max_length=150)
    email = models.EmailField(unique=True)
    telefone = models.CharField(max_length=20)
    crp = models.CharField(
        max_length=20,
        unique=True,
        validators=[
            RegexValidator(
                regex=r"\A[0-9]{6,8}\Z",
                message=(
                    "Informe um CRP válido: região (2 dígitos) e "
                    "registro (4 a 6 dígitos)."
                ),
            )
        ],
    )

    def __str__(self):
        return self.nome


class CadastroPendente(models.Model):
    """Cadastro à espera da confirmação do e-mail; ainda não existe conta."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    nome = models.CharField(max_length=150)
    email = models.EmailField(db_index=True)
    telefone = models.CharField(max_length=20)
    crp = models.CharField(max_length=20)
    # Senha e código são guardados apenas como hash.
    senha_hash = models.CharField(max_length=128)
    codigo_hash = models.CharField(max_length=64)
    codigo_expira_em = models.DateTimeField()
    tentativas = models.PositiveSmallIntegerField(default=0)
    envios = models.PositiveSmallIntegerField(default=1)
    enviado_em = models.DateTimeField()
    criado_em = models.DateTimeField(default=timezone.now)


class Paciente(models.Model):
    profissional = models.ForeignKey(
        Profissional,
        on_delete=models.CASCADE,
        related_name='pacientes'
    )

    data_nascimento = models.DateField(null=True, blank=True)
    cpf = models.CharField(max_length=14, blank=True)
    nome = models.CharField(max_length=150)
    telefone = models.CharField(max_length=20, blank=False)
    email = models.EmailField(blank=True)

    class Status(models.TextChoices):
        ATIVO = "ATIVO", "Ativo"
        INATIVO = "INATIVO", "Inativo"

    # Inativar preserva o histórico quando a exclusão é bloqueada (US07).
    status = models.CharField(
        max_length=7,
        choices=Status.choices,
        default=Status.ATIVO,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(telefone=""),
                name="paciente_telefone_preenchido"
            ),
        ]

        indexes = [
            models.Index(
                fields=["profissional", "nome"],
                name="pac_prof_nome_idx",
            ),
        ]

    def __str__(self):
        return self.nome

class Agenda(models.Model):
    profissional = models.ForeignKey(
        Profissional, on_delete=models.CASCADE, related_name='agenda'
    )
    data_hora = models.DateTimeField('Data e horário')
    # True quando veio da grade padrão; cadastro manual ou em lote é False.
    automatico = models.BooleanField('Gerado pela grade', default=False)

    class Meta:
        ordering = ['data_hora']
        constraints = [
            models.UniqueConstraint(
                fields=['profissional', 'data_hora'], name='agenda_horario_unico'
            ),
        ]

    @property
    def ocupado(self):
        # Inclui consultas anteriores à criação da tabela de agenda.
        return Consulta.objects.filter(
            paciente__profissional_id=self.profissional_id,
            data_hora=self.data_hora,
        ).exclude(status=Consulta.Status.CANCELADA).exists()

    def __str__(self):
        horario = timezone.localtime(self.data_hora)
        return f'{horario:%d/%m/%Y %H:%M} - {self.profissional}'


class HorarioRemovido(models.Model):
    profissional = models.ForeignKey(
        Profissional,
        on_delete=models.CASCADE,
        related_name='horarios_removidos'
    )

    data_hora = models.DateTimeField('Data de horario')

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['profissional', 'data_hora'],
                name='horario_removido_unico',
            ),
        ]

class Consulta(models.Model):
    class SyncStatusGoogleCalendar(models.TextChoices):
        PENDENTE = 'PENDENTE', 'Pendente'
        SINCRONIZADO = 'SINCRONIZADO', 'Sincronizado'
        FALHA = 'FALHA', 'Falha'


    class Status(models.TextChoices):
        AGENDADA = 'AGENDADA', 'Agendada'
        REALIZADA = 'REALIZADA', 'Realizada'
        CANCELADA = 'CANCELADA', 'Cancelada'

    paciente = models.ForeignKey(
        Paciente,
        on_delete=models.CASCADE,
        related_name='consultas'
    )

    data_hora = models.DateTimeField()

    agenda = models.ForeignKey(
        Agenda, on_delete=models.PROTECT, related_name='consultas',
        null=True, blank=True,
    )

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.AGENDADA
    )

    google_event_id = models.CharField(
        max_length=255,
        blank=True
    )

    google_sync_status = models.CharField(
        max_length=15,
        choices=SyncStatusGoogleCalendar.choices,
        default=SyncStatusGoogleCalendar.PENDENTE
    )

    # Aumenta a cada remarcação ou cancelamento: controle otimista e ordem da outbox.
    versao = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['agenda'],
                condition=~models.Q(status='CANCELADA'),
                name='consulta_ativa_por_horario',
            ),
        ]
        indexes = [
                    models.Index(
                        fields=['paciente', 'data_hora', 'status'],
                        name='consulta_pac_data_status_idx',
                    ),
        ]

    def clean(self):
        super().clean()
        if self.agenda_id and self.paciente_id:
            if self.agenda.profissional_id != self.paciente.profissional_id:
                raise ValidationError('O paciente deve pertencer ao psicólogo da agenda.')
            if self.data_hora != self.agenda.data_hora:
                raise ValidationError('A consulta deve usar a data e o horário da agenda.')
        if self.paciente_id and self.data_hora and self.status != self.Status.CANCELADA:
            conflito = Consulta.objects.filter(
                paciente__profissional_id=self.paciente.profissional_id,
                data_hora=self.data_hora,
            ).exclude(status=self.Status.CANCELADA).exclude(pk=self.pk)
            if conflito.exists():
                raise ValidationError('Este horário já está ocupado.')

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

class Tratamento(models.Model):

    class Frequencia(models.TextChoices):
        DUASVEZES = 'DUAS VEZES', 'Duas vezes por semana'
        SEMANAL = 'SEMANAL', 'Semanal'
        QUINZENAL = 'QUINZENAL', 'Quinzenal'
        MENSAL = 'MENSAL', 'Mensal'

    paciente = models.ForeignKey(
        Paciente,
        on_delete=models.PROTECT,
        related_name='tratamentos'
    )

    data_inicio = models.DateField()
    data_fim_prevista = models.DateField(null=True, blank=True)

    frequencia = models.CharField(
        max_length=12,
        choices=Frequencia.choices
    )

    objetivo = models.TextField(blank=True)

    ativo = models.BooleanField(default=True)

    # Aumenta a cada edição ou encerramento: controle otimista.
    versao = models.PositiveIntegerField('Versão', default=0)

    def __str__(self):
        return f'Tratamento de {self.paciente} desde {self.data_inicio:%d/%m/%Y}'

class Atividade(models.Model):
    consulta = models.ForeignKey(
        Consulta,
        on_delete=models.PROTECT,
        db_column='id_consulta',
        related_name='atividades',
    )
    atividade = models.TextField()

    class Meta:
        db_table = 'atividade'

class ObservacaoConsulta(models.Model):

    class Tipo(models.TextChoices):
        PROBLEMA = 'PROBLEMA', 'Problema relatado'
        EVOLUCAO = 'EVOLUCAO', 'Evolução'
        OUTRO = 'OUTRO', 'Outro'

    consulta = models.ForeignKey(
        Consulta,
        on_delete=models.PROTECT,
        db_column='id_consulta',
        related_name='observacoes'
    )

    tipo = models.CharField(
        max_length=10,
        choices=Tipo.choices,
        default=Tipo.OUTRO
    )

    # Cifrado em repouso (RN05): veja agenda/cifra.py.
    observacao = TextoCifradoField()

    # Definida pelo servidor; nenhum formulário a aceita.
    data_registro = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        db_table = 'observacao_consulta'

class ObjetivoTerapeutico(models.Model):

    class Status(models.TextChoices):
        PENDENTE = 'PENDENTE', 'Pendente'
        ANDAMENTO = 'ANDAMENTO', 'Em andamento'
        CONCLUIDO = 'CONCLUIDO', 'Concluído'

    tratamento = models.ForeignKey(
        Tratamento,
        on_delete=models.PROTECT,
        related_name='objetivos'
    )

    descricao = models.TextField()

    status = models.CharField(
        max_length=15,
        choices=Status.choices,
        default=Status.PENDENTE
    )

    versao = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f'{self.descricao[:50]} ({self.get_status_display()})'

class LoteAgenda(models.Model):
    profissional = models.ForeignKey(
        Profissional,
        on_delete=models.CASCADE,
        related_name='lotes_agenda',
    )
    chave_idempotencia = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    criado_em = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['profissional', 'chave_idempotencia'],
                name='lote_agenda_chave_unica',
            ),
        ]

class OutboxEvent(models.Model):
    class Tipo(models.TextChoices):
        CREATE_EVENT = 'CREATE_EVENT', 'Criar evento no Google Calendar'
        UPDATE_EVENT = 'UPDATE_EVENT', 'Atualizar evento no Google Calendar'
        DELETE_EVENT = 'DELETE_EVENT', 'Excluir evento no Google Calendar'

    class Status(models.TextChoices):
        PENDENTE = 'PENDENTE', 'Pendente'
        PROCESSADO = 'PROCESSADO', 'Processado'
        FALHA = 'FALHA', 'Falha definitiva'
        ANULADO = 'ANULADO', 'Anulado'

    tipo = models.CharField(max_length=20, choices=Tipo.choices)
    correlation_id = models.UUIDField(default=uuid4, editable=False, db_index=True)
    # SET_NULL: o pedido de exclusão no Google precisa sobreviver à consulta.
    consulta = models.ForeignKey(
        Consulta, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='outbox',
    )
    payload = models.JSONField(default=dict)
    # Versão da consulta que gerou o evento; o worker aplica em ordem crescente.
    versao = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDENTE
    )
    tentativas = models.PositiveIntegerField(default=0)
    proxima_tentativa_em = models.DateTimeField(default=timezone.now)
    ultimo_erro = models.TextField(blank=True)
    criado_em = models.DateTimeField(default=timezone.now)
    processado_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['consulta'],
                condition=models.Q(tipo='CREATE_EVENT'),
                name='outbox_create_event_unico_por_consulta',
            ),
            models.UniqueConstraint(
                fields=['consulta', 'versao'],
                condition=models.Q(tipo='UPDATE_EVENT'),
                name='outbox_update_event_unico_por_versao',
            ),
            models.UniqueConstraint(
                fields=['consulta', 'versao'],
                condition=models.Q(tipo='DELETE_EVENT'),
                name='outbox_delete_event_unico_por_versao',
            ),
        ]
        indexes = [
            models.Index(
                fields=['status', 'proxima_tentativa_em'],
                name='outbox_fila_idx',
            ),
        ]


class RequisicaoIdempotente(models.Model):
    profissional = models.ForeignKey(
        Profissional, on_delete=models.CASCADE, related_name='requisicoes_idempotentes'
    )
    escopo = models.CharField(max_length=50)
    chave = models.CharField(max_length=255)
    payload_hash = models.CharField(max_length=64)
    consulta = models.ForeignKey(
        Consulta, on_delete=models.CASCADE, null=True, blank=True,
        related_name='+',
    )
    # Observação criada por esta requisição (reenvio com a mesma chave).
    observacao = models.ForeignKey(
        ObservacaoConsulta, on_delete=models.CASCADE, null=True, blank=True,
        related_name='+',
    )
    criado_em = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['profissional', 'escopo', 'chave'],
                name='requisicao_idempotente_unica',
            ),
        ]


class AcessoFichaPaciente(models.Model):
   

    profissional_id = models.PositiveBigIntegerField()
    paciente_id = models.PositiveBigIntegerField()
    acessado_em = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ['-acessado_em', '-pk']

    def __str__(self):
        return (
            f'Acesso do profissional {self.profissional_id} '
            f'à ficha do paciente {self.paciente_id} em {self.acessado_em}'
        )


class AuditoriaImutavel(Exception):
    """A trilha de auditoria só aceita inclusões."""


class RegistroAuditoriaQuerySet(models.QuerySet):
    # bulk_update passa por update().
    def update(self, **kwargs):
        raise AuditoriaImutavel('Registros de auditoria não podem ser alterados.')

    def delete(self):
        raise AuditoriaImutavel('Registros de auditoria não podem ser apagados.')


class RegistroAuditoria(models.Model):
    """Quem mudou o quê em um registro clínico (P3). Nunca guarda valores."""

    class Acao(models.TextChoices):
        EDICAO = 'EDICAO', 'Edição'
        ENCERRAMENTO = 'ENCERRAMENTO', 'Encerramento'
        OBSERVACAO = 'OBSERVACAO', 'Inclusão de observação'

    # Sem chaves estrangeiras: a trilha sobrevive aos registros que descreve.
    profissional_id = models.PositiveBigIntegerField('Profissional (id)')
    entidade = models.CharField(max_length=30)
    registro_id = models.PositiveBigIntegerField('Registro (id)')
    acao = models.CharField('Ação', max_length=12, choices=Acao.choices)
    campos = models.JSONField('Campos alterados', default=list)
    ocorrido_em = models.DateTimeField(
        'Ocorrido em', default=timezone.now, editable=False
    )
    correlation_id = models.UUIDField('Correlation ID')

    objects = RegistroAuditoriaQuerySet.as_manager()

    class Meta:
        verbose_name = 'registro de auditoria'
        verbose_name_plural = 'registros de auditoria'
        ordering = ['-ocorrido_em', '-pk']
        indexes = [
            models.Index(
                fields=['entidade', 'registro_id', 'ocorrido_em'],
                name='auditoria_registro_idx',
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AuditoriaImutavel('Registros de auditoria não podem ser alterados.')
        # Impede que uma instância nova com id existente vire UPDATE.
        kwargs['force_insert'] = True
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditoriaImutavel('Registros de auditoria não podem ser apagados.')

    def __str__(self):
        return f'{self.get_acao_display()} de {self.entidade} {self.registro_id}'
