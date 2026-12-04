"""Cadastro do profissional com confirmação do e-mail por código.

A conta só é criada depois que o código enviado por e-mail é informado.
"""
import logging
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import F, Max, Q, Sum
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from agenda.models import CadastroPendente, Profissional


VALIDADE_CODIGO = timedelta(minutes=10)
VALIDADE_CADASTRO = timedelta(hours=1)
INTERVALO_REENVIO = timedelta(minutes=1)
MAX_TENTATIVAS = 5
# Por e-mail, dentro da validade do cadastro. Limita também a adivinhação.
MAX_ENVIOS = 5

logger = logging.getLogger(__name__)


class ErroDeCadastro(ValidationError):
    """Base das recusas deste fluxo."""


class LimiteDeEnvio(ErroDeCadastro):
    pass


class FalhaNoEnvio(ErroDeCadastro):
    pass


class CodigoInvalido(ErroDeCadastro):
    pass


class CadastroIndisponivel(ErroDeCadastro):
    """Expirou, já foi concluído ou os dados passaram a estar em uso."""


def _pendentes_validos():
    return CadastroPendente.objects.filter(
        criado_em__gt=timezone.now() - VALIDADE_CADASTRO
    )


def buscar_pendente(cadastro_id):
    """Devolve o cadastro pendente ainda válido, ou None."""
    if not cadastro_id:
        return None
    return _pendentes_validos().filter(pk=cadastro_id).first()


def _gerar_codigo():
    return f'{secrets.randbelow(10 ** 6):06d}'


def _hash_codigo(cadastro_id, codigo):
    return salted_hmac(
        'agenda.cadastro.codigo', f'{cadastro_id}:{codigo}', algorithm='sha256'
    ).hexdigest()


def _verificar_limite_de_envio(email):
    envios = _pendentes_validos().filter(email=email).aggregate(
        total=Sum('envios'), ultimo=Max('enviado_em')
    )
    if (envios['total'] or 0) >= MAX_ENVIOS:
        raise LimiteDeEnvio(
            'Muitos códigos foram enviados para este e-mail. '
            'Tente novamente mais tarde.'
        )
    if envios['ultimo'] and timezone.now() - envios['ultimo'] < INTERVALO_REENVIO:
        raise LimiteDeEnvio('Aguarde um minuto antes de pedir um novo código.')


def _enviar_codigo(cadastro, codigo):
    mensagem = render_to_string('contas/emails/codigo_cadastro.txt', {
        'nome': cadastro.nome,
        'codigo': codigo,
        'minutos': int(VALIDADE_CODIGO.total_seconds() // 60),
    })
    try:
        send_mail(
            'Código de confirmação - AgendaPsi', mensagem, None, [cadastro.email]
        )
    except OSError as exc:  # inclui as exceções do smtplib
        # Sem destinatário nem código no log.
        logger.error('Falha ao enviar código de cadastro: %s', type(exc).__name__)
        raise FalhaNoEnvio(
            'Não foi possível enviar o e-mail agora. Tente novamente.'
        ) from exc


def iniciar_cadastro(*, nome, email, telefone, crp, senha):
    """Guarda o cadastro pendente e envia o código. Os dados já vêm validados."""
    CadastroPendente.objects.filter(
        criado_em__lte=timezone.now() - VALIDADE_CADASTRO
    ).delete()
    _verificar_limite_de_envio(email)

    # Cada envio do formulário gera um registro próprio: quem repetir o e-mail
    # de outra pessoa não altera o cadastro que ela está confirmando.
    cadastro = CadastroPendente(
        nome=nome, email=email, telefone=telefone, crp=crp,
        senha_hash=make_password(senha),
    )
    codigo = _gerar_codigo()
    agora = timezone.now()
    cadastro.codigo_hash = _hash_codigo(cadastro.pk, codigo)
    cadastro.codigo_expira_em = agora + VALIDADE_CODIGO
    cadastro.enviado_em = agora
    cadastro.save()

    try:
        _enviar_codigo(cadastro, codigo)
    except FalhaNoEnvio:
        cadastro.delete()
        raise
    return cadastro


def reenviar_codigo(cadastro_id):
    """Troca o código, que invalida o anterior, e envia o novo."""
    cadastro = buscar_pendente(cadastro_id)
    if cadastro is None:
        raise CadastroIndisponivel('O cadastro expirou. Preencha os dados de novo.')
    _verificar_limite_de_envio(cadastro.email)

    campos = (
        'codigo_hash', 'codigo_expira_em', 'tentativas', 'envios', 'enviado_em'
    )
    anterior = {campo: getattr(cadastro, campo) for campo in campos}
    codigo = _gerar_codigo()
    agora = timezone.now()
    # O filtro por enviado_em faz um clique duplo gerar um só envio.
    reservado = CadastroPendente.objects.filter(
        pk=cadastro.pk, enviado_em=cadastro.enviado_em
    ).update(
        codigo_hash=_hash_codigo(cadastro.pk, codigo),
        codigo_expira_em=agora + VALIDADE_CODIGO,
        tentativas=0,
        envios=F('envios') + 1,
        enviado_em=agora,
    )
    if not reservado:
        raise LimiteDeEnvio('Aguarde um minuto antes de pedir um novo código.')

    try:
        _enviar_codigo(cadastro, codigo)
    except FalhaNoEnvio:
        CadastroPendente.objects.filter(pk=cadastro.pk).update(**anterior)
        raise


def confirmar_cadastro(cadastro_id, codigo):
    """Confere o código e cria o usuário e o profissional."""
    if buscar_pendente(cadastro_id) is None:
        raise CadastroIndisponivel('O cadastro expirou. Preencha os dados de novo.')

    # A tentativa é contada antes da comparação, em um UPDATE condicional,
    # para o limite valer também com requisições simultâneas.
    contada = CadastroPendente.objects.filter(
        pk=cadastro_id,
        tentativas__lt=MAX_TENTATIVAS,
        codigo_expira_em__gt=timezone.now(),
    ).update(tentativas=F('tentativas') + 1)
    if not contada:
        raise CodigoInvalido(
            'O código expirou ou o limite de tentativas foi atingido. '
            'Peça um novo código.'
        )

    cadastro = buscar_pendente(cadastro_id)
    if cadastro is None:
        raise CadastroIndisponivel('Este cadastro já foi concluído.')
    if not constant_time_compare(
        cadastro.codigo_hash, _hash_codigo(cadastro.pk, codigo)
    ):
        raise CodigoInvalido('Código incorreto.')
    return _criar_conta(cadastro)


def _dados_em_uso(cadastro):
    return (
        Profissional.objects.filter(
            Q(email__iexact=cadastro.email) | Q(crp=cadastro.crp)
        ).exists()
        or get_user_model().objects.filter(
            username__iexact=cadastro.email
        ).exists()
    )


def _criar_conta(cadastro):
    em_uso = CadastroIndisponivel(
        'O e-mail ou o CRP já foi cadastrado. Confira os dados e tente novamente.'
    )
    try:
        with transaction.atomic():
            apagados, _ = CadastroPendente.objects.filter(pk=cadastro.pk).delete()
            if not apagados:
                raise CadastroIndisponivel('Este cadastro já foi concluído.')
            if _dados_em_uso(cadastro):
                raise em_uso

            user = get_user_model().objects.create(
                username=cadastro.email, email=cadastro.email,
                password=cadastro.senha_hash,
            )
            profissional = Profissional.objects.create(
                user=user, nome=cadastro.nome, email=cadastro.email,
                telefone=cadastro.telefone, crp=cadastro.crp,
            )
            CadastroPendente.objects.filter(email=cadastro.email).delete()
    except IntegrityError as exc:
        # Corrida com outro cadastro do mesmo e-mail ou CRP.
        if _dados_em_uso(cadastro):
            raise em_uso from exc
        raise
    return profissional
