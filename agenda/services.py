from datetime import date, datetime, timezone as datetime_timezone
from hashlib import sha256
from itertools import groupby
from zoneinfo import ZoneInfo
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Exists, F, OuterRef, ProtectedError, Subquery
from django.core.exceptions import ValidationError
from django.utils import timezone
from datetime import time, timedelta
import hmac
from uuid import NAMESPACE_URL, uuid5
from . import cifra
from .models import (
    Agenda, Atividade, Consulta, LoteAgenda, ObjetivoTerapeutico,
    ObservacaoConsulta, OutboxEvent, Paciente, RegistroAuditoria,
    RequisicaoIdempotente, Tratamento, HorarioRemovido
)


HORAS_ATENDIMENTO = (8, 9, 10, 11, 14, 15, 16, 17)
DIAS_DISPONIVEIS = 30
MAX_SEMANAS_LOTE = 52


def horarios_padrao(profissional):
    """Disponibiliza os próximos 30 dias sem cadastro manual de horários."""
    agora = timezone.now()
    hoje = timezone.localdate(agora)
    datas = []
    for deslocamento in range(DIAS_DISPONIVEIS):
        dia = hoje + timedelta(days=deslocamento)
        if dia.weekday() >= 5:
            continue
        for hora in HORAS_ATENDIMENTO:
            inicio = timezone.make_aware(datetime.combine(dia, time(hour=hora)))
            if inicio > agora:
                datas.append(inicio)
    existentes = set(Agenda.objects.filter(
        profissional=profissional, data_hora__in=datas
    ).values_list('data_hora', flat=True))

    excluidos = set(
        HorarioRemovido.objects.filter(
            profissional=profissional,
            data_hora__in=datas,
        ).values_list('data_hora', flat=True)
    )

    Agenda.objects.bulk_create([
        Agenda(profissional=profissional, data_hora=inicio, automatico=True)
        for inicio in datas
        if inicio not in existentes and inicio not in excluidos
    ], ignore_conflicts=True)
    return Agenda.objects.filter(profissional=profissional, data_hora__in=datas)


def horarios_futuros(profissional):
    """Todos os horários futuros (grade e manuais), marcando os reservados.

    Nos reservados, `paciente_reservado_id` indica o paciente da consulta e
    `tratamento_ativo_id`, o tratamento ativo mais recente dele (ou None).
    """
    horarios_padrao(profissional)
    consultas_ativas = Consulta.objects.filter(
        paciente__profissional=profissional,
        data_hora=OuterRef('data_hora'),
    ).exclude(status=Consulta.Status.CANCELADA)
    # As condições sobre a consulta ficam no mesmo filter() para valerem
    # para a mesma consulta do paciente.
    tratamentos_ativos = Tratamento.objects.filter(
        ativo=True,
        paciente__profissional=profissional,
        paciente__consultas__data_hora=OuterRef('data_hora'),
        paciente__consultas__status__in=[
            Consulta.Status.AGENDADA, Consulta.Status.REALIZADA,
        ],
    ).order_by('-data_inicio', '-pk')
    return Agenda.objects.filter(
        profissional=profissional,
        data_hora__gt=timezone.now(),
    ).annotate(
        reservado=Exists(consultas_ativas),
        paciente_reservado_id=Subquery(consultas_ativas.values('paciente_id')[:1]),
        tratamento_ativo_id=Subquery(tratamentos_ativos.values('pk')[:1]),
    ).order_by('data_hora')


def intervalo_semana(valor):
    hoje = timezone.localdate()
    try:
        dia = date.fromisoformat(valor)
    except (TypeError, ValueError):
        dia = hoje

    if abs((dia - hoje).days) > 730:
        dia = hoje

    segunda = dia - timedelta(days=dia.weekday())
    inicio = timezone.make_aware(datetime.combine(segunda, time.min))
    fim = timezone.make_aware(
        datetime.combine(segunda + timedelta(weeks=1), time.min)
    )
    return segunda, inicio, fim

def intervalo_mes(valor):
    """Mês de `valor` ("YYYY-MM") no fuso local: (primeiro dia, início, fim)."""
    hoje = timezone.localdate()
    try:
        ano, mes = (int(parte) for parte in valor.split('-'))
        primeiro = date(ano, mes, 1)
    except (AttributeError, TypeError, ValueError):
        primeiro = hoje.replace(day=1)

    if abs((primeiro - hoje).days) > 730:
        primeiro = hoje.replace(day=1)

    proximo = (primeiro + timedelta(days=32)).replace(day=1)
    inicio = timezone.make_aware(datetime.combine(primeiro, time.min))
    fim = timezone.make_aware(datetime.combine(proximo, time.min))
    return primeiro, inicio, fim


def intervalo_periodo(de, ate):
    """Período por datas locais, com `ate` inclusivo. Qualquer ponta pode faltar."""
    inicio = (
        timezone.make_aware(datetime.combine(de, time.min)) if de else None
    )
    fim = (
        timezone.make_aware(
            datetime.combine(ate + timedelta(days=1), time.min)
        )
        if ate else None
    )
    return inicio, fim


def consultas_do_profissional(
    profissional, *, inicio=None, fim=None, status=None, paciente=None,
):
    """Consultas dos pacientes do profissional, lidas só do banco local.

    O filtro por profissional está no queryset base. Início é inclusivo e fim
    é exclusivo. A ordem (data_hora, pk) mantém a paginação estável.
    """
    consultas = Consulta.objects.filter(paciente__profissional=profissional)
    if inicio is not None:
        consultas = consultas.filter(data_hora__gte=inicio)
    if fim is not None:
        consultas = consultas.filter(data_hora__lt=fim)
    if status:
        consultas = consultas.filter(status=status)
    if paciente is not None:
        consultas = consultas.filter(paciente=paciente)
    return consultas.select_related('paciente').order_by('data_hora', 'pk')

def agrupar_por_dia(horarios):
    """Agrupa horários, já ordenados e anotados com `reservado`, por dia local."""
    dias = []
    # O banco devolve em UTC: o dia precisa ser o do fuso de São Paulo.
    for data, grupo in groupby(
        horarios, key=lambda horario: timezone.localdate(horario.data_hora)
    ):
        do_dia = list(grupo)
        ocupados = sum(horario.reservado for horario in do_dia)
        dias.append({
            'data': data,
            'horarios': do_dia,
            'livres': len(do_dia) - ocupados,
            'ocupados': ocupados,
        })
    return dias

class ConflitoAgendamento(ValidationError):
    """Horário já ocupado (RN02). A view responde 409."""


class ChaveIdempotenciaReutilizada(ValidationError):
    """Mesma Idempotency-Key com dados diferentes. A view responde 422."""


class HorarioComConsulta(ValidationError):
    """O horário não pode ser removido enquanto houver consulta vinculada."""


def remover_horario(*, profissional, horario_id):
    """Remove um horário livre e registra a supressão da grade automática."""
    try:
        with transaction.atomic():
            horario = Agenda.objects.select_for_update().get(
                pk=horario_id,
                profissional=profissional,
            )
            if Consulta.objects.filter(agenda_id=horario.pk).exists():
                raise HorarioComConsulta(
                    'Cancele ou remarque a consulta antes de remover este horário.'
                )

            HorarioRemovido.objects.get_or_create(
                profissional=profissional,
                data_hora=horario.data_hora,
            )
            horario.delete()
    except Agenda.DoesNotExist as exc:
        raise ValidationError('Horário indisponível para este profissional.') from exc


def google_event_id_para(consulta_id):
    # Google aceita 5-1024 caracteres em base32hex (0-9, a-v); hex cabe nisso.
    return uuid5(NAMESPACE_URL, f'agenda:consulta:{consulta_id}').hex

def _consulta_da_chave(profissional, chave, payload_hash):
    registro = (
        RequisicaoIdempotente.objects
        .select_related('consulta')
        .filter(profissional=profissional, escopo="agendar_consulta", chave=chave)
        .first()
    )
    if registro is None:
        return None
    if registro.payload_hash != payload_hash:
        raise ChaveIdempotenciaReutilizada('Esta chave já foi usada com outros dados.')
    return registro.consulta

def _hash_agendamento(paciente_id, horario_id):
    return sha256(f'{paciente_id}|{horario_id}'.encode()).hexdigest()


def agendamento_ja_processado(*, profissional, chave, paciente_id, horario_id):
    """Replay de uma chave já concluída. Devolve None se a chave é nova."""
    if not chave:
        return None
    try:
        paciente_id, horario_id = int(paciente_id), int(horario_id)
    except (TypeError, ValueError):
        return None  # o formulário rejeita esses valores
    return _consulta_da_chave(
        profissional, chave, _hash_agendamento(paciente_id, horario_id)
    )

def agendar_consulta(*, profissional, paciente, horario, chave_idempotencia=None):
    """Reserva o horário e grava o evento do Google na outbox, na mesma transação."""
    payload_hash = _hash_agendamento(paciente.pk, horario.pk)

    try:
        with transaction.atomic():
            registro = None
            if chave_idempotencia:
                # O índice único serializa requisições concorrentes com a mesma
                # chave: a segunda espera a primeira terminar.
                registro = RequisicaoIdempotente.objects.create(
                    profissional=profissional, escopo="agendar_consulta",
                    chave=chave_idempotencia, payload_hash=payload_hash,
                )

            # RN01: horário e paciente resolvidos no escopo do profissional.
            horario = Agenda.objects.select_for_update().get(
                pk=horario.pk, profissional=profissional
            )
            if paciente.profissional_id != profissional.pk:
                raise ValidationError('Selecione um cliente deste psicólogo.')
            # Relido com lock: o paciente pode ter sido inativado ou excluído.
            ativo = Paciente.objects.select_for_update().filter(
                pk=paciente.pk, status=Paciente.Status.ATIVO,
            ).first()
            if ativo is None:
                raise ValidationError('Este paciente não está ativo.')
            if horario.data_hora <= timezone.now():
                raise ValidationError('Selecione um horário no futuro.')

            # RN02: com o lock, a checagem abaixo é confiável (inclui consulta legada).
            ocupado = Consulta.objects.filter(
                paciente__profissional=profissional, data_hora=horario.data_hora,
            ).exclude(status=Consulta.Status.CANCELADA).exists()
            if ocupado:
                raise ConflitoAgendamento(
                    'Este horário já está ocupado. Selecione outro horário.'
                )

            # RN03: data e hora vêm sempre do horário, nunca da requisição.
            consulta = Consulta(
                paciente=paciente, agenda=horario, data_hora=horario.data_hora,
                google_sync_status=Consulta.SyncStatusGoogleCalendar.PENDENTE,
            )
            consulta.save()
            consulta.google_event_id = google_event_id_para(consulta.pk)
            Consulta.objects.filter(pk=consulta.pk).update(
                google_event_id=consulta.google_event_id
            )

            OutboxEvent.objects.create(
                tipo=OutboxEvent.Tipo.CREATE_EVENT,
                consulta=consulta,
                payload={'google_event_id': consulta.google_event_id},
            )

            if registro:
                registro.consulta = consulta
                registro.save(update_fields=['consulta'])
            return consulta

    except Agenda.DoesNotExist as exc:
        raise ValidationError('Horário indisponível para este psicólogo.') from exc
    except IntegrityError as exc:
        # Pode ser a chave repetida (replay) ou o índice parcial (corrida).
        if chave_idempotencia:
            anterior = _consulta_da_chave(profissional, chave_idempotencia, payload_hash)
            if anterior is not None:
                return anterior
        raise ConflitoAgendamento(
            'Este horário já está ocupado. Selecione outro horário.'
        ) from exc

class ConsultaDesatualizada(ConflitoAgendamento):
    """A consulta mudou depois que a tela de remarcação foi aberta."""


def remarcar_consulta(*, profissional, consulta_id, horario, versao):
    """Move a consulta para outro horário livre e grava o evento na outbox.

    `versao` é a versão que o profissional viu ao escolher o novo horário.
    Se a consulta já está no horário pedido, nada muda.
    """
    try:
        with transaction.atomic():
            # a consulta é resolvida no escopo do profissional
            consulta = Consulta.objects.select_for_update(of=('self',)).get(
                pk=consulta_id, paciente__profissional=profissional
            )
            if consulta.status != Consulta.Status.AGENDADA:
                raise ValidationError('Só consultas agendadas podem ser remarcadas.')
            # Impede que uma consulta passada de paciente inativo volte à agenda.
            if consulta.paciente.status == Paciente.Status.INATIVO:
                raise ValidationError(
                    'Consultas de paciente inativo não podem ser remarcadas.'
                )

            # evitar deadlock
            ids = {horario.pk, consulta.agenda_id} - {None}
            bloqueados = {
                item.pk: item
                for item in Agenda.objects.select_for_update()
                .filter(pk__in=ids, profissional=profissional)
                .order_by('pk')
            }
            destino = bloqueados.get(horario.pk)
            if destino is None:
                raise ValidationError('Horário indisponível para este psicólogo.')

            # reenvio de uma remarcação já feita
            if destino.data_hora == consulta.data_hora:
                return consulta
            if consulta.versao != versao:
                raise ConsultaDesatualizada(
                    'A consulta foi alterada em outro acesso. '
                    'Confira o horário atual e tente novamente.'
                )
            if destino.data_hora <= timezone.now():
                raise ValidationError('Selecione um horário no futuro.')

            # com o lock, a checagem é confiável (inclui consulta legada)
            ocupado = Consulta.objects.filter(
                paciente__profissional=profissional, data_hora=destino.data_hora,
            ).exclude(status=Consulta.Status.CANCELADA).exclude(pk=consulta.pk).exists()
            if ocupado:
                raise ConflitoAgendamento(
                    'Este horário já está ocupado. Selecione outro horário.'
                )

            google_event_id = (
                consulta.google_event_id or google_event_id_para(consulta.pk)
            )
            atualizadas = Consulta.objects.filter(
                pk=consulta.pk, versao=versao, status=Consulta.Status.AGENDADA,
            ).update(
                agenda=destino,
                data_hora=destino.data_hora,
                versao=versao + 1,
                google_event_id=google_event_id,
                google_sync_status=Consulta.SyncStatusGoogleCalendar.PENDENTE,
            )
            if not atualizadas:
                raise ConsultaDesatualizada(
                    'A consulta foi alterada em outro acesso. '
                    'Confira o horário atual e tente novamente.'
                )

            consulta.refresh_from_db()
            OutboxEvent.objects.create(
                tipo=OutboxEvent.Tipo.UPDATE_EVENT,
                consulta=consulta,
                versao=consulta.versao,
                payload={'google_event_id': google_event_id},
            )
            return consulta

    except Consulta.DoesNotExist as exc:
        raise ValidationError('Consulta indisponível para este psicólogo.') from exc
    except IntegrityError as exc:
        # Corrida pelo mesmo destino: o índice parcial barra a segunda.
        raise ConflitoAgendamento(
            'Este horário já está ocupado. Selecione outro horário.'
        ) from exc


def _encerrar_eventos_google(consulta, *, versao):
    """Anula os envios pendentes e, se preciso, pede a exclusão no Google.

    Deve rodar dentro de uma transação. Devolve True se há uma exclusão a enviar.
    """
    eventos = list(consulta.outbox.select_for_update().order_by('pk'))
    # Sem nenhuma tentativa de envio, o Google não conhece a consulta:
    # a criação pendente e a exclusão se anulam.
    nunca_enviada = any(
        evento.tipo == OutboxEvent.Tipo.CREATE_EVENT for evento in eventos
    ) and all(
        evento.tentativas == 0
        and evento.status != OutboxEvent.Status.PROCESSADO
        for evento in eventos
    )
    consulta.outbox.filter(status=OutboxEvent.Status.PENDENTE).update(
        status=OutboxEvent.Status.ANULADO
    )

    # Consulta legada sem google_event_id não tem o que excluir.
    if not consulta.google_event_id or nunca_enviada:
        return False

    OutboxEvent.objects.create(
        tipo=OutboxEvent.Tipo.DELETE_EVENT,
        consulta=consulta,
        versao=versao,
        payload={'google_event_id': consulta.google_event_id},
    )
    return True


def _transicionar_consulta_agendada(consulta, *, destino, **campos):
    """Aplica uma única transição concorrente a partir de AGENDADA."""
    destinos = Consulta.Status
    if destino not in (destinos.CANCELADA, destinos.REALIZADA):
        raise ValueError('Transição de consulta não permitida.')

    if consulta.status == destino:
        return False
    if consulta.status != destinos.AGENDADA:
        if destino == destinos.REALIZADA:
            raise ValidationError(
                'Consultas canceladas não podem ser marcadas como realizadas.'
            )
        raise ValidationError('Consultas realizadas não podem ser canceladas.')

    atualizadas = Consulta.objects.filter(
        pk=consulta.pk, status=destinos.AGENDADA,
    ).update(status=destino, **campos)
    if not atualizadas:
        consulta.refresh_from_db()
        if consulta.status == destino:
            return False
        if consulta.status != destinos.AGENDADA:
            if destino == destinos.REALIZADA:
                raise ValidationError(
                    'Consultas canceladas não podem ser marcadas como realizadas.'
                )
            raise ValidationError('Consultas realizadas não podem ser canceladas.')
        raise ValidationError('A consulta não pôde ser atualizada.')

    consulta.refresh_from_db()
    return True


def _consulta_do_profissional_bloqueada(profissional, consulta_id):
    try:
        return Consulta.objects.select_for_update(of=('self',)).get(
            pk=consulta_id, paciente__profissional=profissional,
        )
    except Consulta.DoesNotExist as exc:
        raise ValidationError(
            'Consulta indisponível para este psicólogo.'
        ) from exc


def realizar_consulta(*, profissional, consulta_id):
    """Marca como realizada; repetir a transição é idempotente."""
    with transaction.atomic():
        consulta = _consulta_do_profissional_bloqueada(
            profissional, consulta_id
        )
        return _transicionar_consulta_agendada(
            consulta, destino=Consulta.Status.REALIZADA,
        )


def registrar_atividade_consulta(*, profissional, consulta_id, atividade):
    with transaction.atomic():
        consulta = _consulta_do_profissional_bloqueada(
            profissional, consulta_id
        )
        if consulta.status != Consulta.Status.REALIZADA:
            raise ValidationError(
                'Só consultas realizadas podem receber registros clínicos.'
            )
        return Atividade.objects.create(
            consulta=consulta, atividade=atividade,
        )


def registrar_observacao_consulta(
    *, profissional, consulta_id, tipo, observacao,
):
    with transaction.atomic():
        consulta = _consulta_do_profissional_bloqueada(
            profissional, consulta_id
        )
        if consulta.status != Consulta.Status.REALIZADA:
            raise ValidationError(
                'Só consultas realizadas podem receber registros clínicos.'
            )
        return ObservacaoConsulta.objects.create(
            consulta=consulta, tipo=tipo, observacao=observacao,
        )


def cancelar_consulta(*, profissional, consulta_id):
    """Cancela a consulta, liberando o horário, e ajusta a outbox.

    Devolve False se ela já estava cancelada. A consulta nunca é apagada.
    """
    with transaction.atomic():
        consulta = _consulta_do_profissional_bloqueada(
            profissional, consulta_id
        )
        cancelou = _transicionar_consulta_agendada(
            consulta,
            destino=Consulta.Status.CANCELADA,
            versao=F('versao') + 1,
            agenda=None,
        )
        if not cancelou:
            return False

        excluir = _encerrar_eventos_google(consulta, versao=consulta.versao)
        sincronizacao = Consulta.SyncStatusGoogleCalendar
        Consulta.objects.filter(pk=consulta.pk).update(
            google_sync_status=(
                sincronizacao.PENDENTE if excluir
                else sincronizacao.SINCRONIZADO
            )
        )
        return True


def _data_hora_local(data, hora):
    zona = ZoneInfo('America/Sao_Paulo')
    data_hora_sem_fuso = datetime.combine(data, hora)
    candidatos = []

    for fold in (0, 1):
        candidato = data_hora_sem_fuso.replace(tzinfo=zona, fold=fold)
        volta = (
            candidato
            .astimezone(datetime_timezone.utc)
            .astimezone(zona)
            .replace(tzinfo=None)
        )
        if volta == data_hora_sem_fuso:
            candidatos.append(candidato)

    if not candidatos:
        raise ValidationError(
            'Essa hora local não existe por causa da mudança de fuso.'
        )

    offsets = {candidato.utcoffset() for candidato in candidatos}
    if len(offsets) > 1:
        raise ValidationError(
            'Essa hora local é ambígua por causa da mudança de fuso.'
        )

    return candidatos[0]


def criar_horario_individual(*, profissional, data, hora):
    data_hora = _data_hora_local(data, hora)

    if data_hora <= timezone.now():
        raise ValidationError('Selecione uma data e horário futuros.')

    try:
        with transaction.atomic():
            HorarioRemovido.objects.filter(
                profissional=profissional,
                data_hora=data_hora,
            ).delete()

            # Um horário gerado pela grade passa a ser do profissional.
            adotados = Agenda.objects.filter(
                profissional=profissional,
                data_hora=data_hora,
                automatico=True,
            ).update(automatico=False)

            if adotados:
                return Agenda.objects.get(
                    profissional=profissional,
                    data_hora=data_hora,
                )

            return Agenda.objects.create(
                profissional=profissional,
                data_hora=data_hora,
            )
    except IntegrityError as exc:
        existe = Agenda.objects.filter(
            profissional=profissional,
            data_hora=data_hora,
        ).exists()

        if existe:
            raise ValidationError(
                'Este horário já está cadastrado na agenda.'
            ) from exc

        raise


def _conflitos_manuais(profissional, horarios):
    """Horários já cadastrados pelo profissional (os da grade não contam)."""
    return list(
        Agenda.objects.filter(
            profissional=profissional,
            data_hora__in=horarios,
            automatico=False,
        )
        .order_by('data_hora')
        .values_list('data_hora', flat=True)
    )


def _mensagem_conflitos(conflitos):
    datas = ', '.join(
        timezone.localtime(data_hora).strftime('%d/%m/%Y %H:%M')
        for data_hora in conflitos
    )
    return f'Nenhum horário foi cadastrado. Conflitos: {datas}.'


def criar_horarios_lote(
    *,
    profissional,
    data_inicio,
    dia_semana,
    hora,
    semanas,
    chave_idempotencia,
):
    if (
        not isinstance(semanas, int)
        or isinstance(semanas, bool)
        or not 1 <= semanas <= MAX_SEMANAS_LOTE
    ):
        raise ValidationError(
            f'A quantidade de semanas deve estar entre 1 e {MAX_SEMANAS_LOTE}.'
        )

    primeiro_dia = data_inicio + timedelta(
        days=(dia_semana - data_inicio.weekday()) % 7
    )

    horarios = [
        _data_hora_local(
            primeiro_dia + timedelta(weeks=semana),
            hora,
        )
        for semana in range(semanas)
    ]

    if any(data_hora <= timezone.now() for data_hora in horarios):
        raise ValidationError('Todos os horários do lote devem ser futuros.')

    payload = '|'.join(data_hora.isoformat() for data_hora in horarios)
    payload_hash = sha256(payload.encode()).hexdigest()

    try:
        with transaction.atomic():
            lote_anterior = LoteAgenda.objects.filter(
                profissional=profissional,
                chave_idempotencia=chave_idempotencia,
            ).first()

            if lote_anterior:
                if lote_anterior.payload_hash != payload_hash:
                    raise ValidationError(
                        'Esta chave já foi usada com outros dados.'
                    )
                return 0

            conflitos = _conflitos_manuais(profissional, horarios)

            if conflitos:
                raise ValidationError(_mensagem_conflitos(conflitos))

            HorarioRemovido.objects.filter(
                profissional=profissional,
                data_hora__in=horarios,
            ).delete()

            LoteAgenda.objects.create(
                profissional=profissional,
                chave_idempotencia=chave_idempotencia,
                payload_hash=payload_hash,
            )

            # Sem conflitos, o que já existe veio da grade e é adotado pelo lote.
            da_grade = dict(
                Agenda.objects.filter(
                    profissional=profissional,
                    data_hora__in=horarios,
                ).values_list('data_hora', 'pk')
            )
            adotados = Agenda.objects.filter(
                pk__in=da_grade.values(),
                automatico=True,
            ).update(automatico=False)

            if adotados != len(da_grade):
                raise ValidationError(
                    'A agenda mudou durante o cadastro. Tente novamente.'
                )

            Agenda.objects.bulk_create([
                Agenda(
                    profissional=profissional,
                    data_hora=data_hora,
                )
                for data_hora in horarios if data_hora not in da_grade
            ])

    except IntegrityError as exc:
        lote_anterior = LoteAgenda.objects.filter(
            profissional=profissional,
            chave_idempotencia=chave_idempotencia,
        ).first()

        if lote_anterior:
            if lote_anterior.payload_hash == payload_hash:
                return 0
            raise ValidationError(
                'Esta chave já foi usada com outros dados.'
            ) from exc

        conflitos = _conflitos_manuais(profissional, horarios)

        if conflitos:
            raise ValidationError(_mensagem_conflitos(conflitos)) from exc

        raise

    return len(horarios)


class PacienteComRegistrosClinicos(ValidationError):
    """A exclusão apagaria histórico clínico (RN04). A view responde 409."""


def registros_clinicos(paciente_id):
    """Descreve os registros que impedem a exclusão; lista vazia se não houver.

    Objetivos terapêuticos dependem de um tratamento, já contado aqui.
    """
    contagens = (
        (Tratamento.objects.filter(paciente_id=paciente_id),
         'tratamento', 'tratamentos'),
        (ObservacaoConsulta.objects.filter(consulta__paciente_id=paciente_id),
         'observação de consulta', 'observações de consulta'),
        (Atividade.objects.filter(consulta__paciente_id=paciente_id),
         'atividade de consulta', 'atividades de consulta'),
    )
    registros = []
    for queryset, singular, plural in contagens:
        total = queryset.count()
        if total:
            registros.append(f'{total} {singular if total == 1 else plural}')
    return registros


def _bloqueio_de_exclusao(registros):
    return PacienteComRegistrosClinicos(
        'Este paciente não pode ser excluído porque tem registros clínicos: '
        f'{", ".join(registros)}.'
    )


def _preparar_outbox_para_exclusao(consulta, profissional):
    """Garante o pedido de exclusão no Google antes de a consulta ser apagada."""
    ultimo = consulta.outbox.exclude(
        status=OutboxEvent.Status.ANULADO
    ).order_by('pk').last()
    # O cancelamento pode já ter pedido a exclusão: não anular nem repetir.
    ja_pedida = (
        consulta.status == Consulta.Status.CANCELADA
        and ultimo is not None
        and ultimo.tipo == OutboxEvent.Tipo.DELETE_EVENT
        and ultimo.status != OutboxEvent.Status.FALHA
    )
    if not ja_pedida:
        # versao + 1 não colide com uma exclusão anterior.
        _encerrar_eventos_google(consulta, versao=consulta.versao + 1)

    # Sem a consulta, só o payload diz de quem é o calendário.
    for evento in consulta.outbox.filter(
        tipo=OutboxEvent.Tipo.DELETE_EVENT, status=OutboxEvent.Status.PENDENTE,
    ):
        evento.payload = {**evento.payload, 'profissional_id': profissional.pk}
        evento.save(update_fields=['payload'])


def excluir_paciente(*, profissional, paciente_id):
    """Apaga o paciente e suas consultas, se não houver registro clínico.

    Verificação, eventos da outbox e exclusão ficam na mesma transação.
    """
    try:
        with transaction.atomic():
            # o paciente é resolvido no escopo do profissional
            paciente = Paciente.objects.select_for_update().get(
                pk=paciente_id, profissional=profissional
            )
            # O lock impede registros novos nestas consultas até o commit.
            consultas = list(paciente.consultas.select_for_update().order_by('pk'))

            registros = registros_clinicos(paciente_id)
            if registros:
                raise _bloqueio_de_exclusao(registros)

            for consulta in consultas:
                _preparar_outbox_para_exclusao(consulta, profissional)
            paciente.delete()

    except Paciente.DoesNotExist as exc:
        raise ValidationError('Paciente indisponível para este psicólogo.') from exc
    except (ProtectedError, IntegrityError) as exc:
        # Registro criado durante a exclusão: a chave protegida barra e desfaz tudo.
        registros = registros_clinicos(paciente_id)
        if registros:
            raise _bloqueio_de_exclusao(registros) from exc
        raise


def inativar_paciente(*, profissional, paciente_id):
    """Inativa o paciente e cancela as consultas futuras, sem apagar nada.

    Devolve quantas consultas foram canceladas, ou None se já estava inativo.
    """
    try:
        with transaction.atomic():
            # o paciente é resolvido no escopo do profissional
            paciente = Paciente.objects.select_for_update().get(
                pk=paciente_id, profissional=profissional
            )
            if paciente.status == Paciente.Status.INATIVO:
                return None
            paciente.status = Paciente.Status.INATIVO
            paciente.save(update_fields=['status'])

            # O lock vem antes do filtro por data: uma remarcação em andamento
            # termina primeiro e o novo horário é considerado.
            agendadas = list(
                paciente.consultas.select_for_update()
                .filter(status=Consulta.Status.AGENDADA)
                .order_by('pk')
            )
            agora = timezone.now()
            futuras = [c for c in agendadas if c.data_hora > agora]
            for consulta in futuras:
                cancelar_consulta(
                    profissional=profissional, consulta_id=consulta.pk
                )
            return len(futuras)

    except Paciente.DoesNotExist as exc:
        raise ValidationError('Paciente indisponível para este psicólogo.') from exc


CAMPOS_EDITAVEIS_TRATAMENTO = (
    'data_inicio', 'data_fim_prevista', 'frequencia', 'objetivo',
)


class TratamentoEncerrado(ValidationError):
    """Tratamento encerrado e seus objetivos são somente leitura."""

    def __init__(self):
        super().__init__('Este tratamento está encerrado e é somente leitura.')


class TratamentoDesatualizado(ValidationError):
    """A versão enviada não é mais a atual."""

    def __init__(self):
        super().__init__(
            'O tratamento foi alterado em outro acesso. '
            'Confira os dados atuais e tente novamente.'
        )


class FalhaNaAuditoria(Exception):
    """A trilha não pôde ser gravada: a alteração é desfeita (fail closed)."""


def _bloquear_tratamento(profissional, tratamento_id):
    """Bloqueia só o tratamento, resolvido no escopo do profissional.

    Edição, encerramento e escrita de objetivos disputam esta mesma linha.
    """
    return Tratamento.objects.select_for_update(of=('self',)).get(
        pk=tratamento_id, paciente__profissional=profissional
    )


def _auditar_tratamento(profissional, tratamento, acao, campos, correlation_id):
    try:
        RegistroAuditoria.objects.create(
            profissional_id=profissional.pk,
            entidade='tratamento',
            registro_id=tratamento.pk,
            acao=acao,
            campos=campos,
            correlation_id=correlation_id,
        )
    except DatabaseError as exc:
        raise FalhaNaAuditoria from exc


def _normalizado(valor):
    # O navegador envia CRLF no textarea.
    return valor.replace('\r\n', '\n') if isinstance(valor, str) else valor


@transaction.atomic
def atualizar_tratamento(*, profissional, tratamento_id, versao, dados, correlation_id):
    """Grava os campos editáveis; devolve os nomes dos que mudaram.

    `dados` já deve ter sido validado pelo formulário.
    """
    tratamento = _bloquear_tratamento(profissional, tratamento_id)
    if not tratamento.ativo:
        raise TratamentoEncerrado
    if tratamento.versao != versao:
        raise TratamentoDesatualizado

    alterados = [
        campo for campo in CAMPOS_EDITAVEIS_TRATAMENTO
        if _normalizado(getattr(tratamento, campo)) != _normalizado(dados[campo])
    ]
    if not alterados: # nao altera versão nem audita
        return alterados

    for campo in alterados:
        setattr(tratamento, campo, dados[campo])
    tratamento.versao += 1
    tratamento.save(update_fields=[*alterados, 'versao'])
    _auditar_tratamento(
        profissional, tratamento, RegistroAuditoria.Acao.EDICAO,
        alterados, correlation_id,
    )
    return alterados


@transaction.atomic
def encerrar_tratamento(*, profissional, tratamento_id, versao, correlation_id):
    """Encerra sem apagar nada. Devolve False se já estava encerrado."""
    tratamento = _bloquear_tratamento(profissional, tratamento_id)
    if not tratamento.ativo:
        return False
    if tratamento.versao != versao:
        raise TratamentoDesatualizado

    tratamento.ativo = False
    tratamento.versao += 1
    tratamento.save(update_fields=['ativo', 'versao'])
    _auditar_tratamento(
        profissional, tratamento, RegistroAuditoria.Acao.ENCERRAMENTO,
        ['ativo'], correlation_id,
    )
    return True


def _bloquear_tratamento_ativo(profissional, tratamento_id):
    tratamento = _bloquear_tratamento(profissional, tratamento_id)
    if not tratamento.ativo:
        raise TratamentoEncerrado
    return tratamento


@transaction.atomic
def cadastrar_objetivo(*, profissional, tratamento_id, descricao):
    tratamento = _bloquear_tratamento_ativo(profissional, tratamento_id)
    return ObjetivoTerapeutico.objects.create(
        tratamento=tratamento, descricao=descricao
    )


@transaction.atomic
def atualizar_status_objetivo(*, profissional, tratamento_id, objetivo_id, status, versao):
    """Devolve False se o objetivo mudou desde a versão informada."""
    tratamento = _bloquear_tratamento_ativo(profissional, tratamento_id)
    return bool(tratamento.objetivos.filter(pk=objetivo_id, versao=versao).update(
        status=status, versao=F('versao') + 1,
    ))


# ---------- US17: observações de consulta ----------

ESCOPO_OBSERVACAO = 'registrar_observacao'


class ConsultaIndisponivel(ValidationError):
    """A consulta não existe ou não é deste profissional. A view responde 404."""


class ConsultaNaoRealizada(ValidationError):
    """Só consultas realizadas aceitam observações. A view responde 409."""

    def __init__(self):
        super().__init__(
            'Só é possível registrar observações em consultas realizadas.'
        )


def _auditar_observacao(profissional, consulta, correlation_id):
    """Grava quem incluiu observação em qual consulta. Nunca grava o texto."""
    try:
        RegistroAuditoria.objects.create(
            profissional_id=profissional.pk,
            entidade='consulta',
            registro_id=consulta.pk,
            acao=RegistroAuditoria.Acao.OBSERVACAO,
            # Só os nomes dos campos gravados, sem valores.
            campos=['tipo', 'observacao'],
            correlation_id=correlation_id,
        )
    except DatabaseError as exc:
        raise FalhaNaAuditoria from exc


def _observacao_da_chave(profissional, chave, payload_hash):
    registro = (
        RequisicaoIdempotente.objects
        .select_related('observacao')
        .filter(profissional=profissional, escopo=ESCOPO_OBSERVACAO, chave=chave)
        .first()
    )
    if registro is None:
        return None
    if not hmac.compare_digest(registro.payload_hash, payload_hash):
        raise ChaveIdempotenciaReutilizada('Esta chave já foi usada com outros dados.')
    return registro.observacao


def registrar_observacao(
    *, profissional, consulta_id, tipo, texto, correlation_id,
    chave_idempotencia=None,
):
    """Inclui uma observação em consulta realizada. Devolve (observacao, criada).

    A consulta é resolvida no escopo do profissional (RN01), bloqueada e tem o
    status relido na mesma transação da gravação. A auditoria vai junto: se ela
    falhar, a observação não é salva. `criada` é False quando a mesma
    Idempotency-Key já havia registrado esta observação. A data de registro é
    sempre a do servidor.
    """
    if tipo not in ObservacaoConsulta.Tipo.values:
        raise ValidationError('Tipo de observação inválido.')
    texto = _normalizado(texto)
    if not texto or not texto.strip():
        raise ValidationError('Informe o texto da observação.')

    payload_hash = cifra.hash_idempotencia(consulta_id, tipo, texto)
    if chave_idempotencia:
        anterior = _observacao_da_chave(profissional, chave_idempotencia, payload_hash)
        if anterior is not None:
            return anterior, False

    try:
        with transaction.atomic():
            registro = None
            if chave_idempotencia:
                # O índice único serializa envios simultâneos com a mesma chave.
                registro = RequisicaoIdempotente.objects.create(
                    profissional=profissional, escopo=ESCOPO_OBSERVACAO,
                    chave=chave_idempotencia, payload_hash=payload_hash,
                )

            try:
                consulta = Consulta.objects.select_for_update(of=('self',)).get(
                    pk=consulta_id, paciente__profissional=profissional
                )
            except Consulta.DoesNotExist as exc:
                raise ConsultaIndisponivel(
                    'Consulta indisponível para este psicólogo.'
                ) from exc
            if consulta.status != Consulta.Status.REALIZADA:
                raise ConsultaNaoRealizada

            observacao = ObservacaoConsulta.objects.create(
                consulta=consulta, tipo=tipo, observacao=texto,
            )
            _auditar_observacao(profissional, consulta, correlation_id)

            if registro:
                registro.observacao = observacao
                registro.save(update_fields=['observacao'])
            return observacao, True

    except IntegrityError:
        # Chave repetida em envios simultâneos: devolve o que o outro gravou.
        if chave_idempotencia:
            anterior = _observacao_da_chave(
                profissional, chave_idempotencia, payload_hash
            )
            if anterior is not None:
                return anterior, False
        raise
