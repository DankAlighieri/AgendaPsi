import random
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from agenda.models import Consulta, OutboxEvent
from integracoes.calendar import (
    GoogleCalendarClient,
    GoogleCalendarError,
    evento_da_consulta,
)
from integracoes.models import GoogleCredencial


MAX_ATTEMPTS = 5
MAX_CONSECUTIVE_FAILURES = 3


def _profissional_id(evento):
    if evento.consulta_id:
        return evento.consulta.paciente.profissional_id
    return evento.payload.get('profissional_id')


def _cliente(evento):
    profissional_id = _profissional_id(evento)
    if not profissional_id:
        raise GoogleCalendarError('Outbox sem profissional associado.')
    credencial = GoogleCredencial.objects.get(profissional_id=profissional_id)
    return GoogleCalendarClient(credencial)


def _processar_evento(evento):
    if evento.tipo == OutboxEvent.Tipo.DELETE_EVENT:
        _cliente(evento).delete(evento.payload['google_event_id'])
        return

    if evento.consulta is None:
        raise GoogleCalendarError('Outbox sem consulta associada.')
    payload = evento_da_consulta(evento.consulta)
    if evento.tipo == OutboxEvent.Tipo.CREATE_EVENT:
        _cliente(evento).create(payload)
    elif evento.tipo == OutboxEvent.Tipo.UPDATE_EVENT:
        _cliente(evento).update(payload['id'], payload)
    else:
        raise GoogleCalendarError(f'Tipo de outbox desconhecido: {evento.tipo}')


def _tem_predecessor(evento):
    if not evento.consulta_id:
        return False
    return OutboxEvent.objects.filter(
        consulta_id=evento.consulta_id,
        versao__lt=evento.versao,
        status__in=(OutboxEvent.Status.PENDENTE, OutboxEvent.Status.FALHA),
    ).exists()


def _proxima_tentativa(tentativas):
    segundos = min(3600, 30 * (2 ** max(0, tentativas - 1)))
    return timezone.now() + timedelta(seconds=segundos + random.uniform(0, 5))


def processar_proximo_evento(*, retry_failed=False, evento_id=None):
    with transaction.atomic():
        estados = [OutboxEvent.Status.PENDENTE]
        if retry_failed:
            estados.append(OutboxEvent.Status.FALHA)
        fila = (
            OutboxEvent.objects.select_for_update(
                of=('self',), skip_locked=True
            )
            .select_related('consulta__paciente')
            .filter(
                status__in=estados,
                proxima_tentativa_em__lte=timezone.now(),
            )
        )
        if evento_id is not None:
            fila = fila.filter(pk=evento_id)
        evento = fila.order_by('criado_em', 'pk').first()
        if evento is None or _tem_predecessor(evento):
            return None

        if retry_failed and evento.status == OutboxEvent.Status.FALHA:
            evento.status = OutboxEvent.Status.PENDENTE
            evento.tentativas = 0

        try:
            _processar_evento(evento)
        except (GoogleCalendarError, GoogleCredencial.DoesNotExist) as exc:
            evento.tentativas += 1
            evento.ultimo_erro = str(exc)[:2000]
            if evento.tentativas >= MAX_ATTEMPTS:
                evento.status = OutboxEvent.Status.FALHA
                if evento.consulta_id:
                    Consulta.objects.filter(pk=evento.consulta_id).update(
                        google_sync_status=Consulta.SyncStatusGoogleCalendar.FALHA
                    )
            else:
                evento.status = OutboxEvent.Status.PENDENTE
                evento.proxima_tentativa_em = _proxima_tentativa(
                    evento.tentativas
                )
            evento.save(update_fields=[
                'tentativas', 'ultimo_erro', 'status',
                'proxima_tentativa_em',
            ])
            return False

        evento.status = OutboxEvent.Status.PROCESSADO
        evento.processado_em = timezone.now()
        evento.ultimo_erro = ''
        evento.save(update_fields=[
            'status', 'processado_em', 'ultimo_erro',
        ])
        if evento.consulta_id:
            Consulta.objects.filter(
                pk=evento.consulta_id,
                versao=evento.versao,
            ).update(
                google_sync_status=Consulta.SyncStatusGoogleCalendar.SINCRONIZADO
            )
        return True


class Command(BaseCommand):
    help = 'Processa a outbox de eventos do Google Calendar.'

    def add_arguments(self, parser):
        parser.add_argument('--limite', type=int, default=100)
        parser.add_argument(
            '--reprocessar-falhas', action='store_true',
            help='Tenta novamente eventos que atingiram o limite de tentativas.',
        )

    def handle(self, *args, **options):
        processados = falhas = 0
        consecutivas = 0
        for _ in range(options['limite']):
            resultado = processar_proximo_evento(
                retry_failed=options['reprocessar_falhas']
            )
            if resultado is None:
                break
            if resultado:
                processados += 1
                consecutivas = 0
            else:
                falhas += 1
                consecutivas += 1
                if consecutivas >= MAX_CONSECUTIVE_FAILURES:
                    break
        self.stdout.write(
            self.style.SUCCESS(
                f'Outbox processada: {processados} sucesso(s), {falhas} falha(s).'
            )
        )
