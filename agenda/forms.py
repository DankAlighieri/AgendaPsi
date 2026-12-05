import re

from django import forms
from django.utils import timezone
from .models import ObservacaoConsulta
from .models import Agenda, Paciente, Tratamento, ObjetivoTerapeutico
from .services import MAX_SEMANAS_LOTE, horarios_futuros
from .models import (
    Agenda, Atividade, Consulta, ObservacaoConsulta, Paciente,
    Tratamento, ObjetivoTerapeutico,
)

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


class AtividadeConsultaForm(forms.ModelForm):
    class Meta:
        model = Atividade
        fields = ['atividade']
        labels = {'atividade': 'Atividade realizada'}
        widgets = {
            'atividade': forms.Textarea(attrs={'rows': 3}),
        }


class ObservacaoConsultaForm(forms.ModelForm):
    class Meta:
        model = ObservacaoConsulta
        fields = ['tipo', 'observacao']
        labels = {
            'tipo': 'Tipo de observação',
            'observacao': 'Observação clínica',
        }
        widgets = {
            'observacao': forms.Textarea(attrs={'rows': 3}),
        }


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
    
class AgendaFiltroForm(forms.Form):
    """Filtros GET da agenda. O profissional vem da sessão, nunca do GET."""

    status = forms.ChoiceField(
        label='Status', required=False,
        choices=[('', 'Todos')] + list(Consulta.Status.choices),
    )
    paciente = forms.ModelChoiceField(
        label='Paciente', required=False,
        queryset=Paciente.objects.none(), empty_label='Todos',
    )
    de = forms.DateField(
        label='De', required=False,
        widget=forms.DateInput(attrs={'type': 'date'}),
    )
    ate = forms.DateField(
        label='Até', required=False,
        widget=forms.DateInput(attrs={'type': 'date'}),
    )

    def __init__(self, *args, profissional, **kwargs):
        super().__init__(*args, **kwargs)
        # Inclui inativos: o histórico deve continuar consultável.
        self.fields['paciente'].queryset = profissional.pacientes.order_by(
            'nome', 'pk'
        )

    def clean(self):
        cleaned = super().clean()
        de, ate = cleaned.get('de'), cleaned.get('ate')
        if de and ate and ate < de:
            self.add_error(
                'ate', 'A data final não pode ser anterior à data inicial.'
            )
        return cleaned


LIMITE_OBSERVACAO = 5000


class ObservacaoForm(forms.Form):
    """Tipo e texto. Consulta, profissional e data nunca vêm do formulário."""

    tipo = forms.ChoiceField(
        label='Tipo', choices=ObservacaoConsulta.Tipo.choices,
    )
    observacao = forms.CharField(
        label='Observação', max_length=LIMITE_OBSERVACAO,
        widget=forms.Textarea(attrs={'rows': 6}),
    )

    def clean_observacao(self):
        # O navegador envia CRLF no textarea.
        return self.cleaned_data['observacao'].replace('\r\n', '\n')
