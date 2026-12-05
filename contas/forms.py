import logging
import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.password_validation import validate_password
from django.core.mail import EmailMultiAlternatives
from django.db import IntegrityError, transaction
from django.template import loader

from agenda.models import Profissional

logger = logging.getLogger(__name__)


class ProfissionalFormCadastro(forms.ModelForm):
    crp = forms.CharField(max_length=20)

    senha = forms.CharField(
        label="Senha",
        widget=forms.PasswordInput # esconder input com *
    )

    confirmarSenha = forms.CharField(
        label="Confirmar Senha",
        widget=forms.PasswordInput
    )

    class Meta:
        model = Profissional
        fields = ["nome", "email", "telefone", "crp"]

    def clean_crp(self):
        crp = re.sub(r"\D", "", self.cleaned_data["crp"])
        # 2 dígitos da região mais 4 a 6 do registro
        if not re.fullmatch(r"[0-9]{6,8}", crp):
            raise forms.ValidationError(
                "Informe um CRP válido: região (2 dígitos) e registro (4 a 6 dígitos)."
            )
        return crp

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        User = get_user_model()

        if Profissional.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("Já existe um profissional com este e-mail.")

        if User.objects.filter(username__iexact=email).exists():
            raise forms.ValidationError("Este e-mail não pode ser usado.")

        return email

    def clean(self):
        cleaned = super().clean()
        senha = cleaned.get("senha")

        if senha and senha != cleaned.get("confirmarSenha"):
            self.add_error("confirmarSenha", "As senhas não são iguais!")
        elif senha:
            email = cleaned.get("email", "")
            # Usuário ainda não salvo, para comparar a senha com o e-mail e o nome.
            candidato = get_user_model()(
                username=email, email=email, first_name=cleaned.get("nome", "")
            )
            try:
                validate_password(senha, user=candidato)
            except forms.ValidationError as exec:
                self.add_error("senha", exec)
        return cleaned

# Este formulário só valida: a conta é criada em contas.cadastro,
# depois da confirmação do e-mail.
class CodigoConfirmacaoForm(forms.Form):
    codigo = forms.RegexField(
        label="Código de confirmação",
        regex=r"\A[0-9]{6}\Z",
        error_messages={"invalid": "Digite os 6 dígitos do código."},
        widget=forms.TextInput(attrs={
            "inputmode": "numeric",
            "autocomplete": "one-time-code",
            "maxlength": "6",
            "autofocus": True,
        }),
    )

class ProfissionalFormUpdate(forms.ModelForm):
    class Meta:
        model = Profissional
        fields = ["email", "telefone"]
        labels = {"email": "E-mail", "telefone": "Telefone"}

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        User = get_user_model()

        outro_profissional = Profissional.objects.filter(
            email__iexact=email
        ).exclude(pk=self.instance.pk)
        outro_user = User.objects.filter(
            username__iexact=email
        ).exclude(pk=self.instance.user_id)
        if outro_profissional.exists() or outro_user.exists():
            raise forms.ValidationError("Já existe um profissional com este e-mail.")

        return email

    def save(self, commit=True):
        profissional = super().save(commit=False)

        if not commit:
            return profissional
        try:
            with transaction.atomic():
                user = profissional.user
                user.email = user.username = profissional.email
                user.save(update_fields=["email", "username"])
                profissional.save(update_fields=["email", "telefone"])
        except IntegrityError:
            raise forms.ValidationError(
                {"email": "Já existe um profissional com este e-mail."}
            )

        return profissional

class LoginForm(forms.Form):
    email = forms.CharField(
        label="email",
        max_length=100
    )

    senha = forms.CharField(
        label="senha",
        widget=forms.PasswordInput
    )


class RecuperacaoSenhaForm(PasswordResetForm):
    """Pedido de redefinição de senha (US25)."""

    def get_users(self, email):
        # Inclui contas sem senha utilizável (D3) e só usuários com
        # profissional (D4): o superusuário do Admin não é recuperado aqui.
        return get_user_model()._default_manager.filter(
            email__iexact=email, is_active=True, profissional__isnull=False,
        )

    def send_mail(self, subject_template_name, email_template_name, context,
                  from_email, to_email, html_email_template_name=None):
        # Reescrito para que a falha não vá ao log com destinatário, token ou
        # traceback (o padrão do Django usa logger.exception). D6: a resposta
        # continua a mesma mensagem genérica.
        assunto = ''.join(
            loader.render_to_string(subject_template_name, context).splitlines()
        )
        corpo = loader.render_to_string(email_template_name, context)
        try:
            EmailMultiAlternatives(assunto, corpo, from_email, [to_email]).send()
        except Exception as exc:
            logger.error(
                'Falha ao enviar link de redefinição de senha (usuário %s): %s',
                context['user'].pk, type(exc).__name__,
            )
