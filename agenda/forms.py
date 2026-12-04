import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.db import transaction, IntegrityError
from django.utils import timezone
from .models import Agenda, Paciente, Profissional,Tratamento, ObjetivoTerapeutico
from .services import MAX_SEMANAS_LOTE, horarios_futuros
def validar_periodo(form, cleaned):
    data_inicio = cleaned.get("data_inicio")
    data_fim_prevista = cleaned.get("data_fim_prevista")

    if data_inicio and data_fim_prevista and data_fim_prevista < data_inicio:
        form.add_error(
            "data_fim_prevista",
            "A data de término prevista não pode ser anterior à data de início.",
        )


###
# Reutilizando o modelo de dados ja definido
class TratamentoFormCadastro(forms.ModelForm):
    paciente = forms.ModelChoiceField(
        label="Paciente",
        queryset=Paciente.objects.all().order_by("nome"),
        empty_label="Selecione o paciente",
    )
    data_inicio = forms.DateField(
        label="Data de início",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    data_fim_prevista = forms.DateField(
        label="Data de término prevista",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    frequencia = forms.ChoiceField(
        label="Frequência",
        choices=Tratamento.Frequencia.choices,
    )
    objetivo = forms.CharField(
        label="Objetivo",
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
    )

    class Meta:
        model = Tratamento
        fields = [
            "paciente",
            "data_inicio",
            "data_fim_prevista",
            "frequencia",
            "objetivo",
        ]

    def __init__(self, *args, profissional=None, **kwargs):
        super().__init__(*args, **kwargs)
        pacientes = Paciente.objects.filter(status=Paciente.Status.ATIVO)
        if profissional is not None:
            pacientes = pacientes.filter(profissional=profissional)
        self.fields["paciente"].queryset = pacientes.order_by("nome")

    def clean(self):
        cleaned = super().clean()
        validar_periodo(self, cleaned)
        return cleaned


class VersaoForm(forms.Form):
    versao = forms.IntegerField(min_value=0, widget=forms.HiddenInput)


class TratamentoFormEdicao(forms.ModelForm):
    data_inicio = forms.DateField(
        label="Data de início",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    data_fim_prevista = forms.DateField(
        label="Data de término prevista",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    frequencia = forms.ChoiceField(
        label="Frequência",
        choices=Tratamento.Frequencia.choices,
    )
    objetivo = forms.CharField(
        label="Objetivo",
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    versao = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

    class Meta:
        model = Tratamento
        # Paciente e situação não são editáveis.
        fields = ["data_inicio", "data_fim_prevista", "frequencia", "objetivo"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["versao"] = self.instance.versao

    def clean(self):
        cleaned = super().clean()
        validar_periodo(self, cleaned)
        return cleaned


class GestaoObjetivosForm(forms.ModelForm):
    class Meta:
        model = ObjetivoTerapeutico
        fields = ["descricao"]
        labels = {"descricao": "Descrição"}

class StatusObjetivoForm(forms.Form):
    status = forms.ChoiceField(
        label="Status",
        choices = ObjetivoTerapeutico.Status.choices,
    )
    
    versao = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

class PacienteFormCadastro(forms.ModelForm):

    data_nascimento = forms.DateField(
        label="Data de nascimento (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    cpf = forms.CharField(
        label="CPF (opcional)",
        required=False,
        max_length=14,
        widget=forms.TextInput(attrs={
            "placeholder": "000.000.000-00",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )
    nome = forms.CharField(
        label="Nome",
        max_length=150,
    )
    telefone = forms.CharField(
        label="Telefone",  
        max_length=20,
        widget=forms.TextInput(attrs={
            "placeholder": "(00) 00000-0000",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )
    email = forms.EmailField(
        label="Email (opcional)",
        max_length=254,
        required=False,
    )

    class Meta:
        model = Paciente

        fields = ["data_nascimento","cpf","nome","telefone","email"]

    def clean_cpf(self):
        cpf = self.cleaned_data["cpf"].strip().replace(".", "").replace("-", "").replace(" ", "")
        if not cpf:
            return ""
        if (
            len(cpf) != 11
            or not cpf.isascii()
            or not cpf.isdigit()
            or cpf == cpf[0] * 11
        ):
            raise forms.ValidationError("Informe um CPF válido.")

        digitos = [int(digito) for digito in cpf]
        soma = sum(digito * peso for digito, peso in zip(digitos[:9], range(10, 1, -1)))
        primeiro = (soma * 10) % 11
        if primeiro == 10:
            primeiro = 0

        soma = sum(digito * peso for digito, peso in zip(digitos[:10], range(11, 1, -1)))
        segundo = (soma * 10) % 11
        if segundo == 10:
            segundo = 0

        if digitos[9:] != [primeiro, segundo]:
            raise forms.ValidationError("Informe um CPF válido.")

        return cpf

    def clean_telefone(self):
        telefone = re.sub(r"[\s().-]", "", self.cleaned_data["telefone"])
        # DDD e número, com ou sem o código do país.
        if not re.fullmatch(r"\+?[0-9]{10,13}", telefone):
            raise forms.ValidationError("Informe um telefone válido, com DDD.")
        return telefone

    def clean_data_nascimento(self):
        data = self.cleaned_data["data_nascimento"]
        if data and data > timezone.localdate():
            raise forms.ValidationError("A data de nascimento não pode ser no futuro.")
        return data

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()
    
    #chamar o form.is_valid() na view

class PacienteFormUpdate(forms.ModelForm):
    data_nascimento = forms.DateField(
        label="Data de nascimento (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    cpf = forms.CharField(
        label="CPF (opcional)",   
        required=False,
        max_length=14,
        widget=forms.TextInput(attrs={
            "placeholder": "000.000.000-00",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )
    nome = forms.CharField(
        label="Nome",
        max_length=150,
    )
    telefone = forms.CharField(
        label="Telefone",
        max_length=20,
        widget=forms.TextInput(attrs={
            "placeholder": "(00) 00000-0000",
            "inputmode": "numeric",
            "autocomplete": "off",
        }),
    )
    email = forms.EmailField(
        label="Email (opcional)",
        max_length=254,
        required=False,
    )
    class Meta:
        model = Paciente
        fields = ["data_nascimento", "cpf", "nome", "telefone", "email"]

    def clean_cpf(self):
        cpf = self.cleaned_data["cpf"].strip().replace(".", "").replace("-", "").replace(" ", "")
        if not cpf:
            return ""
        if (
            len(cpf) != 11
            or not cpf.isascii()
            or not cpf.isdigit()
            or cpf == cpf[0] * 11
        ):
            raise forms.ValidationError("Informe um CPF válido.")

        digitos = [int(digito) for digito in cpf]
        soma = sum(digito * peso for digito, peso in zip(digitos[:9], range(10, 1, -1)))
        primeiro = (soma * 10) % 11
        if primeiro == 10:
            primeiro = 0

        soma = sum(digito * peso for digito, peso in zip(digitos[:10], range(11, 1, -1)))
        segundo = (soma * 10) % 11
        if segundo == 10:
            segundo = 0

        if digitos[9:] != [primeiro, segundo]:
            raise forms.ValidationError("Informe um CPF válido.")
        outro_cpf = Paciente.objects.filter(cpf = cpf).exclude(pk=self.instance.pk).exists()
        if outro_cpf:
            raise forms.ValidationError("Já existe um paciente com este cpf.")

        return cpf
    
    def clean_telefone(self):
        telefone = re.sub(r"[\s().-]", "", self.cleaned_data["telefone"])
        # DDD e número, com ou sem o código do país.
        if not re.fullmatch(r"\+?[0-9]{10,13}", telefone):
            raise forms.ValidationError("Informe um telefone válido, com DDD.")
        return telefone

    def clean_data_nascimento(self):
        data = self.cleaned_data["data_nascimento"]
        if data and data > timezone.localdate():
            raise forms.ValidationError("A data de nascimento não pode ser no futuro.")
        return data

    def clean_email(self):

        email = self.cleaned_data["email"].strip().lower()

        if email and Paciente.objects.filter(email=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Já existe um paciente com este e-mail.")

        return email

    def save(self,commit=True):
        paciente = super().save(commit=False)
        if commit:
            if paciente.pk:
                campos_alterados = self.changed_data
                if campos_alterados:
                    paciente.save(update_fields=campos_alterados)
            else:
                paciente.save()
        return paciente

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

# Este formulário só valida: a conta é criada em agenda.cadastro,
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

class ConsultaForm(forms.Form):
    paciente = forms.ModelChoiceField(
        label='Cliente', queryset=Paciente.objects.none(), empty_label='Selecione o cliente'
    )
    agenda = forms.ModelChoiceField(
        label='Horário disponível', queryset=Agenda.objects.none(),
        empty_label='Selecione o horário',
    )

    def __init__(self, *args, profissional, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['paciente'].queryset = profissional.pacientes.filter(
            status=Paciente.Status.ATIVO
        ).order_by('nome')
        self.fields['agenda'].queryset = horarios_futuros(profissional).filter(
            reservado=False
        ).select_related('profissional')
        self.fields['agenda'].error_messages['invalid_choice'] = (
            'Este horário não está disponível. Escolha outro horário da lista.'
        )


class RemarcacaoForm(forms.Form):
    agenda = forms.ModelChoiceField(
        label='Novo horário', queryset=Agenda.objects.none(),
        empty_label='Selecione o horário',
    )
    versao = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

    def __init__(self, *args, profissional, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['agenda'].queryset = horarios_futuros(profissional).filter(
            reservado=False
        ).select_related('profissional')
        self.fields['agenda'].error_messages['invalid_choice'] = (
            'Este horário não está disponível. Escolha outro horário da lista.'
        )


class HorarioIndividualForm(forms.Form):
    data = forms.DateField(
        label='Data',
        widget=forms.DateInput(attrs={'type': 'date'}),
    )
    hora = forms.TimeField(
        label='Horário',
        input_formats=['%H:%M'],
        widget=forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
    )


class HorariosLoteForm(forms.Form):
    DIAS_DA_SEMANA = (
        ('0', 'Segunda-feira'),
        ('1', 'Terça-feira'),
        ('2', 'Quarta-feira'),
        ('3', 'Quinta-feira'),
        ('4', 'Sexta-feira'),
        ('5', 'Sábado'),
        ('6', 'Domingo'),
    )

    data_inicio = forms.DateField(
        label='A partir de',
        widget=forms.DateInput(attrs={'type': 'date'}),
    )
    dia_semana = forms.ChoiceField(
        label='Dia da semana',
        choices=DIAS_DA_SEMANA,
    )
    hora = forms.TimeField(
        label='Horário',
        input_formats=['%H:%M'],
        widget=forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
    )
    semanas = forms.IntegerField(
        label='Quantidade de semanas',
        min_value=1,
        max_value=MAX_SEMANAS_LOTE,
    )
    chave_idempotencia = forms.UUIDField(
        widget=forms.HiddenInput,
    )
