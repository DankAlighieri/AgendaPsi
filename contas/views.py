from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.views import (
    PasswordResetConfirmView, PasswordResetDoneView, PasswordResetView,
)
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

# O decorator fica na agenda: a dependência é só contas -> agenda.
from agenda.decorators import profissional_required

from .cadastro import (
    CadastroIndisponivel, CodigoInvalido, ErroDeCadastro, FalhaNoEnvio,
    LimiteDeEnvio, buscar_pendente, confirmar_cadastro, iniciar_cadastro,
    reenviar_codigo,
)
from .forms import (
    CodigoConfirmacaoForm, LoginForm, ProfissionalFormCadastro,
    ProfissionalFormUpdate, RecuperacaoSenhaForm,
)

SESSAO_CADASTRO = "cadastro_pendente"


# "cadastro.html" é o formulário genérico compartilhado e continua na agenda.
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

    return render(req, "contas/confirmar_email.html", {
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
    return render(req, "contas/login.html", {"form": form, "next": destino})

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

    return render(req, "contas/perfil.html", {
        "form": form,
        "titulo": "Atualizar perfil",
        "subtitulo": "Altere seus dados de contato.",
        "link_url": reverse("index"),
        "link_texto": "Voltar à agenda",
        "texto_botao": "Salvar",
        "google_conectado": getattr(req.profissional, "google_credencial", None) is not None,
    })

@require_POST
def logoutProfissional(req):
    logout(req)
    messages.success(req, "Você saiu da sua conta.")
    return redirect("login")


_VOLTAR_AO_LOGIN = {"link_url": reverse_lazy("login"), "link_texto": "Voltar ao login"}


class RecuperacaoSenhaView(PasswordResetView):
    form_class = RecuperacaoSenhaForm
    template_name = "contas/recuperacao_senha.html"
    email_template_name = "contas/emails/redefinicao_senha.txt"
    subject_template_name = "contas/emails/redefinicao_senha_assunto.txt"
    extra_context = {
        **_VOLTAR_AO_LOGIN,
        "titulo": "Esqueci minha senha",
        "subtitulo": "Informe o e-mail da sua conta para receber um link de redefinição.",
        "texto_botao": "Enviar link",
    }


class RecuperacaoEnviadaView(PasswordResetDoneView):
    template_name = "contas/recuperacao_enviada.html"
    extra_context = {
        **_VOLTAR_AO_LOGIN,
        "titulo": "Verifique seu e-mail",
        "subtitulo": "Se o e-mail estiver cadastrado, enviaremos um link.",
    }


class RedefinicaoSenhaView(PasswordResetConfirmView):
    # Sem post_reset_login: a troca de senha encerra as outras sessões e o
    # profissional entra de novo pelo login (D5).
    template_name = "contas/redefinicao_senha.html"
    success_url = reverse_lazy("login")
    extra_context = {
        **_VOLTAR_AO_LOGIN,
        "titulo": "Nova senha",
        "subtitulo": "Escolha a nova senha da sua conta.",
        "texto_botao": "Redefinir senha",
    }

    def form_valid(self, form):
        resposta = super().form_valid(form)
        messages.success(self.request, "Senha redefinida. Entre com a nova senha.")
        return resposta
