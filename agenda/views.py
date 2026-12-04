from datetime import date, timedelta
from uuid import uuid4
import logging
from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseBadRequest
from .forms import ConsultaForm, HorarioIndividualForm, HorariosLoteForm, LoginForm, ProfissionalFormCadastro, PacienteFormCadastro, ProfissionalFormUpdate,TratamentoFormCadastro,PacienteFormUpdate, GestaoObjetivosForm, StatusObjetivoForm, RemarcacaoForm
from .models import AcessoFichaPaciente, Consulta, Tratamento, Paciente
from .services import agendar_consulta, criar_horario_individual, criar_horarios_lote, horarios_futuros, intervalo_semana, agrupar_por_dia, ChaveIdempotenciaReutilizada, ConflitoAgendamento, agendar_consulta, agendamento_ja_processado, remarcar_consulta, ConsultaDesatualizada, cancelar_consulta
from .services import PacienteComRegistrosClinicos, excluir_paciente, inativar_paciente, registros_clinicos
from .cadastro import CadastroIndisponivel, CodigoInvalido, ErroDeCadastro, FalhaNoEnvio, LimiteDeEnvio, buscar_pendente, confirmar_cadastro, iniciar_cadastro, reenviar_codigo
from .forms import CodigoConfirmacaoForm, TratamentoFormEdicao, VersaoForm
from .services import FalhaNaAuditoria, TratamentoDesatualizado, TratamentoEncerrado, atualizar_status_objetivo, atualizar_tratamento, cadastrar_objetivo, encerrar_tratamento
from .decorators import profissional_required
from django.core.exceptions import ValidationError
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.utils.http import url_has_allowed_host_and_scheme
from django.urls import reverse
from django.views.decorators.http import require_POST
from django.core.paginator import Paginator
from django.utils import timezone
from django.db.models import Exists, OuterRef

SESSAO_CADASTRO = "cadastro_pendente"
logger = logging.getLogger(__name__)

def _renderizar_agenda(req):
    profissional = req.profissional
    segunda, inicio, fim = intervalo_semana(req.GET.get('semana'))
    horarios = list(horarios_futuros(profissional).filter(
        data_hora__gte=inicio, data_hora__lt=fim
    ))

    return render(req, 'agenda.html', {
        'profissional': profissional,
        'horarios': horarios,
        'dias': agrupar_por_dia(horarios),
        'consultas':Consulta.objects.filter(
            paciente__profissional=profissional,
            data_hora__gte=inicio, data_hora__lt=fim,
        ).select_related('paciente').order_by('data_hora'),
        'inicio_semana': segunda,
        'fim_semana': segunda + timedelta(days=6),
        'semana_anterior': segunda - timedelta(weeks=1),
        'proxima_semana': segunda + timedelta(weeks=1),
    })

@profissional_required
def index(req):
    return _renderizar_agenda(req)

def cadastroProfissional(req):
    status = 200
    if req.method == "POST":
        form = ProfissionalFormCadastro(req.POST)
        if form.is_valid():
            dados = {
                campo: form.cleaned_data[campo]
                for campo in ("nome", "email", "telefone", "crp", "senha")
            }
            try:
                cadastro = iniciar_cadastro(**dados)
            except LimiteDeEnvio as exc:
                form.add_error(None, exc)
                status = 429
            except FalhaNoEnvio as exc:
                form.add_error(None, exc)
                status = 503
            else:
                # Só este navegador pode confirmar este cadastro.
                req.session[SESSAO_CADASTRO] = str(cadastro.pk)
                messages.success(req, "Enviamos um código para o seu e-mail.")
                return redirect("confirmarCadastro")
    else:
        form = ProfissionalFormCadastro()
    return render(req, "cadastro.html", {
        "form": form,
        "titulo": "Cadastro do profissional",
        "subtitulo": "Preencha seus dados.",
        "link_url": reverse("index"),
        "link_texto": "Voltar à agenda",
        "texto_botao": "Cadastrar",
        }, status=status)

def confirmarCadastro(req):
    cadastro = buscar_pendente(req.session.get(SESSAO_CADASTRO))
    if cadastro is None:
        req.session.pop(SESSAO_CADASTRO, None)
        messages.info(req, "Preencha os dados para receber um código.")
        return redirect("cadastroProfissional")

    form = CodigoConfirmacaoForm(req.POST if req.method == "POST" else None)

    if req.method == "POST" and form.is_valid():
        try:
            confirmar_cadastro(cadastro.pk, form.cleaned_data["codigo"])
        except CodigoInvalido as exc:
            form.add_error("codigo", exc)
        except CadastroIndisponivel as exc:
            req.session.pop(SESSAO_CADASTRO, None)
            messages.error(req, exc.messages[0])
            return redirect("cadastroProfissional")
        else:
            req.session.pop(SESSAO_CADASTRO, None)
            messages.success(req, "Cadastro efetuado com sucesso!")
            return redirect("login")

    return render(req, "confirmar_email.html", {
        "form": form,
        "titulo": "Confirme seu e-mail",
        "subtitulo": f"Digite o código enviado para {cadastro.email}.",
        "link_url": reverse("cadastroProfissional"),
        "link_texto": "Corrigir meus dados",
        "texto_botao": "Confirmar e concluir cadastro",
    })

@require_POST
def reenviarCodigo(req):
    try:
        reenviar_codigo(req.session.get(SESSAO_CADASTRO))
    except CadastroIndisponivel as exc:
        messages.error(req, exc.messages[0])
        return redirect("cadastroProfissional")
    except ErroDeCadastro as exc:
        messages.error(req, exc.messages[0])
    else:
        messages.success(req, "Enviamos um novo código. O anterior deixou de valer.")
    return redirect("confirmarCadastro")

@profissional_required
def cadastroTratamento(req):
    # ?paciente=<id> apenas pré-seleciona; o form só aceita pacientes do profissional.
    form = TratamentoFormCadastro(
        req.POST if req.method == "POST" else None,
        initial={"paciente": req.GET.get("paciente")},
        profissional=req.profissional,
    )

    if req.method == "POST" and form.is_valid():
        form.save()
        messages.success(req, "Tratamento cadastrado")
        return redirect("cadastroTratamento")

    return render(req, "cadastro.html", {
        "form": form,
        "titulo": "Cadastro de tratamento",
        "subtitulo": "O tratamento vale para todas as sessões do paciente.",
        "link_url": reverse("index"),
        "link_texto": "Voltar à agenda",
        "texto_botao": "Cadastrar",
    })

def _tratamento_do_profissional(req, tratamento_id):
    return get_object_or_404(
        Tratamento.objects.select_related("paciente"),
        pk=tratamento_id,
        paciente__profissional=req.profissional,
    )


def _recusa_de_tratamento(req, tratamento, mensagem):
    return render(req, "tratamento_aviso.html", {
        "tratamento": tratamento,
        "mensagem": mensagem,
    }, status=409)


def _falha_na_auditoria(req, tratamento):
    logger.exception(
        "Falha ao auditar o tratamento %s pelo profissional %s",
        tratamento.pk,
        req.profissional.pk,
    )
    return HttpResponse(
        "Não foi possível registrar a auditoria. Nada foi alterado.",
        status=503,
        content_type="text/plain; charset=utf-8",
    )


@profissional_required
def edicao_tratamento(req, tratamento_id):
    tratamento = _tratamento_do_profissional(req, tratamento_id)
    encerrado = TratamentoEncerrado().messages[0]
    status = 200

    if not tratamento.ativo:
        if req.method == "POST":
            return _recusa_de_tratamento(req, tratamento, encerrado)
        messages.error(req, encerrado)
        return redirect("fichaPaciente", paciente_id=tratamento.paciente_id)

    if req.method == "POST":
        form = TratamentoFormEdicao(req.POST)
        if form.is_valid():
            try:
                alterados = atualizar_tratamento(
                    profissional=req.profissional,
                    tratamento_id=tratamento.pk,
                    versao=form.cleaned_data["versao"],
                    dados=form.cleaned_data,
                    correlation_id=uuid4(),
                )
            except TratamentoEncerrado:
                return _recusa_de_tratamento(req, tratamento, encerrado)
            except TratamentoDesatualizado as exc:
                # Recarrega o formulário com o que está gravado agora.
                tratamento.refresh_from_db()
                form = TratamentoFormEdicao(instance=tratamento)
                messages.error(req, exc.messages[0])
                status = 409
            except FalhaNaAuditoria:
                return _falha_na_auditoria(req, tratamento)
            else:
                if alterados:
                    messages.success(req, "Tratamento atualizado.")
                else:
                    messages.info(req, "Nenhum dado foi alterado.")
                return redirect("fichaPaciente", paciente_id=tratamento.paciente_id)
    else:
        form = TratamentoFormEdicao(instance=tratamento)

    return render(req, "edicao_tratamento.html", {
        "tratamento": tratamento,
        "form": form,
    }, status=status)


@profissional_required
@require_POST
def encerramento_tratamento(req, tratamento_id):
    tratamento = _tratamento_do_profissional(req, tratamento_id)
    form = VersaoForm(req.POST)
    # Repetir o encerramento não depende da versão enviada.
    if not form.is_valid() and tratamento.ativo:
        return HttpResponseBadRequest("Versão inválida.")

    try:
        encerrou = encerrar_tratamento(
            profissional=req.profissional,
            tratamento_id=tratamento.pk,
            versao=form.cleaned_data.get("versao"),
            correlation_id=uuid4(),
        )
    except TratamentoDesatualizado as exc:
        return _recusa_de_tratamento(req, tratamento, exc.messages[0])
    except FalhaNaAuditoria:
        return _falha_na_auditoria(req, tratamento)

    if encerrou:
        messages.success(req, "Tratamento encerrado.")
    else:
        messages.info(req, "O tratamento já está encerrado.")
    return redirect("fichaPaciente", paciente_id=tratamento.paciente_id)


def _objetivos_somente_leitura(req, tratamento):
    """Recusa a escrita e mostra os objetivos como estão."""
    tratamento.ativo = False
    return render(req, "gestao_objetivos.html", {
        "tratamento": tratamento,
        "objetivos": [(o, None) for o in tratamento.objetivos.order_by("pk")],
        "recusado": True,
    }, status=409)


@profissional_required
def cadastroGestaoObjetivo(req, tratamento_id):
    # filtro contra Broken access
    tratamento = get_object_or_404(
        Tratamento.objects.select_related("paciente"),
        pk=tratamento_id,
        paciente__profissional=req.profissional,
    )

    form_novo = GestaoObjetivosForm()
    form_status_enviado = None
    objetivo_enviado_id = None

    if req.method == "POST" and not tratamento.ativo:
        return _objetivos_somente_leitura(req, tratamento)

    if req.method == "POST":
        acao = req.POST.get("acao")

        if acao == "cadastrar":
            form_novo = GestaoObjetivosForm(req.POST)

            if form_novo.is_valid():
                try:
                    cadastrar_objetivo(
                        profissional=req.profissional,
                        tratamento_id=tratamento.pk,
                        descricao=form_novo.cleaned_data["descricao"],
                    )
                except TratamentoEncerrado:
                    return _objetivos_somente_leitura(req, tratamento)
                messages.success(req, "Objetivo cadastrado.")
                return redirect("cadastroGestaoObjetivo", tratamento_id=tratamento.pk)

        elif acao == "status":
            objetivo_id = req.POST.get("objetivo_id", "")
            if not objetivo_id.isdecimal():
                return HttpResponseBadRequest("Objetivo inválido.")

            objetivo = get_object_or_404(tratamento.objetivos, pk=objetivo_id)
            objetivo_enviado_id = objetivo.pk
            form_status_enviado = StatusObjetivoForm(
                req.POST, auto_id=f"id_objetivo_{objetivo.pk}_%s"
            )

            if form_status_enviado.is_valid():
                try:
                    atualizou = atualizar_status_objetivo(
                        profissional=req.profissional,
                        tratamento_id=tratamento.pk,
                        objetivo_id=objetivo.pk,
                        status=form_status_enviado.cleaned_data["status"],
                        versao=form_status_enviado.cleaned_data["versao"],
                    )
                except TratamentoEncerrado:
                    return _objetivos_somente_leitura(req, tratamento)

                if atualizou:
                    messages.success(req, "Status atualizado.")
                else:
                    messages.error(
                        req,
                        "O objetivo foi alterado em outro acesso. "
                        "Confira o status atual e tente novamente.",
                    )
                return redirect("cadastroGestaoObjetivo", tratamento_id=tratamento.pk)

        else:
            return HttpResponseBadRequest("Ação inválida.")

    objetivos = []
    for objetivo in tratamento.objetivos.order_by("pk"):
        if objetivo.pk == objetivo_enviado_id:
            form_status = form_status_enviado
        else:
            form_status = StatusObjetivoForm(
                initial={"status": objetivo.status, "versao": objetivo.versao},
                auto_id=f"id_objetivo_{objetivo.pk}_%s",
            )
        objetivos.append((objetivo, form_status))

    return render(req, "gestao_objetivos.html", {
        "tratamento": tratamento,
        "objetivos": objetivos,
        "form_novo": form_novo,
    })

def loginProfissional(req):
    destino = req.POST.get("next") or req.GET.get("next") or ""
    if req.method == "POST":
        form = LoginForm(req.POST)
        if form.is_valid():
            username = form.cleaned_data["email"].strip().lower()
            senha = form.cleaned_data["senha"]
            user = authenticate(req, username = username, password = senha)
            if user is not None and hasattr(user, "profissional"):
                login(req, user)
                if url_has_allowed_host_and_scheme(destino, allowed_hosts={req.get_host()}):
                    return redirect(destino)
                return redirect("index")
            else:
                form.add_error(None, "Email ou senha inválidos!")
    else:
        form = LoginForm()
    return render(req, "login.html", {"form": form, "next": destino})

@profissional_required
def updatePerfilProfissional(req):
    form = ProfissionalFormUpdate(
        req.POST if req.method == "POST" else None,
        instance=req.profissional,
    )

    if req.method == "POST" and form.is_valid():
        try:
            form.save()
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(req, "Perfil atualizado!")
            return redirect("updatePerfilProfissional")

    return render(req, "cadastro.html", {
        "form": form,
        "titulo": "Atualizar perfil",
        "subtitulo": "Altere seus dados de contato.",
        "link_url": reverse("index"),
        "link_texto": "Voltar à agenda",
        "texto_botao": "Salvar",
    })

@require_POST
def logoutProfissional(req):
    logout(req)
    messages.success(req, "Você saiu da sua conta.")
    return redirect("login")

@profissional_required
def cadastroPaciente(req):
    form = PacienteFormCadastro(
        req.POST if req.method == "POST" else None
    )

    if req.method == "POST" and form.is_valid():
            paciente = form.save(commit=False)
            paciente.profissional = req.profissional
            paciente.save()

            messages.success(req, "Paciente cadastrado")
            return redirect("cadastroPaciente")

    return render(req, "cadastro.html", {
            "form": form,
            "titulo": "Cadastro de paciente",
            "subtitulo": "Preencha os dados do paciente.",
            "link_url": reverse("index"),
            "link_texto": "Voltar à agenda",
            "texto_botao": "Salvar",
        })

@profissional_required
def pacienteUpdate(req,paciente_id):

    paciente = get_object_or_404(
        req.profissional.pacientes, id=paciente_id, profissional=req.profissional
    )
    form = PacienteFormUpdate(
                req.POST if req.method == "POST" else None,
                instance=paciente
    )

    if req.method == "POST" and form.is_valid():
        try:
            form.save()
            messages.success(req, "Paciente atualizado")
            return redirect("cadastroPaciente")
        except ValidationError as exc:
            form.add_error(None, exc)

    return render(req, "cadastro.html", {"form": form})

@profissional_required
def listarPacientes(req):
    pacientes = Paciente.objects.filter(
        profissional=req.profissional
    )

    busca = req.GET.get("q", "").strip()

    if busca:
        pacientes = pacientes.filter(nome__icontains=busca)

    pacientes = pacientes.annotate(
        tem_tratamento_ativo=Exists(
            Tratamento.objects.filter(
                paciente_id=OuterRef("pk"),
                ativo=True,
            )
        )
    )

    tratamento_ativo = req.GET.get("tratamento_ativo", "")

    if tratamento_ativo == "true":
        pacientes = pacientes.filter(tem_tratamento_ativo=True)

    elif tratamento_ativo == "false":
        pacientes = pacientes.filter(tem_tratamento_ativo=False)

    pacientes = pacientes.order_by("nome", "pk")

    paginator = Paginator(pacientes, 10)
    pagina = paginator.get_page(req.GET.get("page"))

    return render(req, "lista_pacientes.html", {
        "pagina": pagina,
        "busca": busca,
        "tratamento_ativo": tratamento_ativo,
    })

@profissional_required
def ficha_paciente(req, paciente_id):
    paciente = get_object_or_404(
        Paciente.objects.select_related("profissional"),
        pk=paciente_id,
        profissional=req.profissional,
    )

    try:
        AcessoFichaPaciente.objects.create(
            profissional_id=req.profissional.pk,
            paciente_id=paciente.pk,
        )
    except DatabaseError:
        logger.exception(
            "Falha ao registrar acesso à ficha do paciente %s "
            "pelo profissional %s",
            paciente.pk,
            req.profissional.pk,
        )
        return HttpResponse(
            "Não foi possível registrar o acesso à ficha.",
            status=503,
            content_type="text/plain",
        )

    consultas = (
        Consulta.objects.filter(paciente=paciente)
        .select_related("agenda")
        .prefetch_related("atividades", "observacoes")
        .order_by("-data_hora", "-pk")
    )
    consultas_pagina = Paginator(consultas, 10).get_page(
        req.GET.get("consultas_page")
    )

    tratamentos = (
        Tratamento.objects.filter(paciente=paciente)
        .prefetch_related("objetivos")
        .order_by("-ativo", "-data_inicio", "-pk")
    )
    tratamentos_pagina = Paginator(tratamentos, 10).get_page(
        req.GET.get("tratamentos_page")
    )

    return render(req, "ficha_paciente.html", {
        "paciente": paciente,
        "consultas_pagina": consultas_pagina,
        "tratamentos_pagina": tratamentos_pagina,
    })

@profissional_required
def exclusao_paciente(req, paciente_id):
    """GET mostra a confirmação; só o POST exclui."""
    paciente = get_object_or_404(req.profissional.pacientes, pk=paciente_id)
    status = 200

    if req.method == "POST":
        try:
            excluir_paciente(
                profissional=req.profissional, paciente_id=paciente.pk
            )
        except PacienteComRegistrosClinicos:
            # A tela lista os registros que bloqueiam e oferece a inativação.
            status = 409
        except ValidationError as exc:
            messages.info(req, exc.messages[0])
            return redirect("listarPacientes")
        else:
            messages.success(req, "Paciente excluído.")
            return redirect("listarPacientes")

    return render(req, "exclusao_paciente.html", {
        "paciente": paciente,
        "registros": registros_clinicos(paciente.pk),
        "total_consultas": paciente.consultas.count(),
        "consultas_futuras": paciente.consultas.filter(
            status=Consulta.Status.AGENDADA, data_hora__gt=timezone.now(),
        ).count(),
    }, status=status)

@profissional_required
@require_POST
def inativacao_paciente(req, paciente_id):
    paciente = get_object_or_404(req.profissional.pacientes, pk=paciente_id)
    try:
        canceladas = inativar_paciente(
            profissional=req.profissional, paciente_id=paciente.pk
        )
    except ValidationError as exc:
        messages.info(req, exc.messages[0])
    else:
        if canceladas is None:
            messages.info(req, "O paciente já está inativo.")
        else:
            mensagem = "Paciente inativado. O histórico foi preservado."
            if canceladas:
                mensagem += f" Consultas futuras canceladas: {canceladas}."
            messages.success(req, mensagem)
    return redirect("listarPacientes")

@profissional_required
def agenda_profissional(req):
    return _renderizar_agenda(req)

@profissional_required
def cadastro_consulta(req):
    profissional = req.profissional
    form = ConsultaForm(req.POST if req.method == 'POST' else None, profissional=profissional)
    chave = (
        req.headers.get('Idempotency-Key')
        or req.POST.get('chave_idempotencia')
        or str(uuid4())
    )[:255]
    status = 200

    if req.method == 'POST':
        try:
            anterior = agendamento_ja_processado(
                profissional=profissional, chave=chave,
                paciente_id=req.POST.get('paciente'),
                horario_id=req.POST.get('agenda'),
            )
        except ChaveIdempotenciaReutilizada as exc:
            form.is_valid()  # necessário para poder usar add_error
            form.add_error(None, exc)
            status = 422
        else:
            if anterior is not None:
                messages.info(req, 'Esta consulta já havia sido agendada.')
                return redirect('agendaProfissional')
            if form.is_valid():
                try:
                    agendar_consulta(
                        profissional=profissional,
                        paciente=form.cleaned_data['paciente'],
                        horario=form.cleaned_data['agenda'],
                        chave_idempotencia=chave,
                    )
                except ConflitoAgendamento as exc:
                    form.add_error(None, exc)
                    status = 409
                except ChaveIdempotenciaReutilizada as exc:
                    form.add_error(None, exc)
                    status = 422
                except ValidationError as exc:
                    form.add_error(None, exc)
                else:
                    messages.success(req, 'Consulta agendada com sucesso! O horário agora está ocupado.')
                    return redirect('agendaProfissional')

    return render(req, 'consulta.html', {
        'profissional': profissional, 'form': form, 'chave_idempotencia': chave,
    }, status=status)

@profissional_required
def remarcacao_consulta(req, consulta_id):
    profissional = req.profissional
    consulta = get_object_or_404(
        Consulta.objects.select_related('paciente').filter(
            paciente__profissional=profissional
        ),
        pk=consulta_id,
    )
    if consulta.status != Consulta.Status.AGENDADA:
        messages.info(req, 'Só consultas agendadas podem ser remarcadas.')
        return redirect('agendaProfissional')

    if (
        req.method == 'POST'
        and consulta.agenda_id
        and req.POST.get('agenda') == str(consulta.agenda_id)
    ):
        messages.info(req, 'A consulta já está neste horário.')
        return redirect('agendaProfissional')

    form = RemarcacaoForm(
        req.POST if req.method == 'POST' else None,
        initial={'versao': consulta.versao},
        profissional=profissional,
    )
    status = 200

    if req.method == 'POST' and form.is_valid():
        try:
            remarcada = remarcar_consulta(
                profissional=profissional,
                consulta_id=consulta.pk,
                horario=form.cleaned_data['agenda'],
                versao=form.cleaned_data['versao'],
            )
        except ConsultaDesatualizada as exc:
            # Recarrega a tela para o formulário receber a versão atual.
            messages.error(req, exc.messages[0])
            return redirect('remarcacaoConsulta', consulta_id=consulta.pk)
        except ConflitoAgendamento as exc:
            form.add_error(None, exc)
            status = 409
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(req, 'Consulta remarcada com sucesso!')
            dia = timezone.localdate(remarcada.data_hora)
            return redirect(
                f'{reverse("agendaProfissional")}?semana={dia.isoformat()}'
            )

    return render(req, 'remarcacao.html', {
        'consulta': consulta, 'form': form,
    }, status=status)

@profissional_required
@require_POST
def cancelamento_consulta(req, consulta_id):
    consulta = get_object_or_404(
        Consulta,
        pk=consulta_id,
        paciente__profissional=req.profissional,
    )
    try:
        cancelou = cancelar_consulta(
            profissional=req.profissional, consulta_id=consulta.pk
        )
    except ValidationError as exc:
        messages.info(req, exc.messages[0])
    else:
        if cancelou:
            messages.success(req, "Consulta cancelada.")
        else:
            messages.info(req, "A consulta já está cancelada.")

    # Volta para a semana em que o profissional estava.
    destino = reverse("agendaProfissional")
    try:
        semana = date.fromisoformat(req.POST.get("semana", ""))
    except ValueError:
        return redirect(destino)
    return redirect(f"{destino}?semana={semana.isoformat()}")

@profissional_required
def gerenciar_horarios(req):
    profissional = req.profissional

    form_individual = HorarioIndividualForm()
    form_lote = HorariosLoteForm(
        initial={'chave_idempotencia': uuid4()}
    )

    if req.method == 'POST':
        tipo = req.POST.get('tipo')

        if tipo == 'individual':
            form_individual = HorarioIndividualForm(req.POST)

            if form_individual.is_valid():
                try:
                    criar_horario_individual(
                        profissional=profissional,
                        data=form_individual.cleaned_data['data'],
                        hora=form_individual.cleaned_data['hora'],
                    )
                except ValidationError as exc:
                    form_individual.add_error(None, exc)
                else:
                    messages.success(req, 'Horário cadastrado.')
                    return redirect('gerenciarHorarios')

        elif tipo == 'lote':
            form_lote = HorariosLoteForm(req.POST)

            if form_lote.is_valid():
                try:
                    quantidade = criar_horarios_lote(
                        profissional=profissional,
                        data_inicio=form_lote.cleaned_data['data_inicio'],
                        dia_semana=int(form_lote.cleaned_data['dia_semana']),
                        hora=form_lote.cleaned_data['hora'],
                        semanas=form_lote.cleaned_data['semanas'],
                        chave_idempotencia=form_lote.cleaned_data[
                            'chave_idempotencia'
                        ],
                    )
                except ValidationError as exc:
                    form_lote.add_error(None, exc)
                else:
                    if quantidade:
                        messages.success(
                            req,
                            f'{quantidade} horários cadastrados.',
                        )
                    else:
                        messages.info(
                            req,
                            'Este lote já havia sido processado.',
                        )
                    return redirect('gerenciarHorarios')

        else:
            return HttpResponseBadRequest('Tipo de cadastro inválido.')

    return render(req, 'gerenciar_horarios.html', {
        'form_individual': form_individual,
        'form_lote': form_lote,
        'horarios': horarios_futuros(profissional),
    })
