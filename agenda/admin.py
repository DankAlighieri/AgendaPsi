from django import forms
from django.contrib import admin
from .models import (
    Agenda,
    Atividade,
    Consulta,
    ObjetivoTerapeutico,
    ObservacaoConsulta,
    Paciente,
    Profissional,
    RegistroAuditoria,
    Tratamento,
)


class PacienteInline(admin.TabularInline):
    model = Paciente
    extra = 0


class ConsultaInline(admin.TabularInline):
    model = Consulta
    extra = 0


class TratamentoAdminForm(forms.ModelForm):
    """Não reativa tratamento encerrado e conta cada alteração na versão."""

    class Meta:
        model = Tratamento
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Campo desabilitado ignora o valor enviado. A decisão é por linha.
        if self.instance.pk and not self.instance.ativo and 'ativo' in self.fields:
            self.fields['ativo'].disabled = True

    def save(self, commit=True):
        if self.instance.pk and self.has_changed():
            self.instance.versao += 1
        return super().save(commit)


def _bloquear_se_envio(request, queryset):
    """No envio, segura a linha até o fim da transação do Admin.

    Evita que um encerramento feito pelo sistema seja desfeito por um
    salvamento do Admin já em andamento.
    """
    return queryset.select_for_update() if request.method == 'POST' else queryset


def _encerrado(tratamento_id):
    # Consulta o banco: durante o envio a instância já tem os dados do formulário.
    return Tratamento.objects.filter(pk=tratamento_id, ativo=False).exists()


class TratamentoInline(admin.TabularInline):
    model = Tratamento
    form = TratamentoAdminForm
    extra = 0
    readonly_fields = ('versao',)

    def get_queryset(self, request):
        return _bloquear_se_envio(request, super().get_queryset(request))


class AtividadeInline(admin.TabularInline):
    model = Atividade
    extra = 0


class ObservacaoConsultaInline(admin.TabularInline):
    model = ObservacaoConsulta
    extra = 0

    # Observação só entra pelo fluxo do sistema (validação, idempotência e
    # auditoria) e, nesta versão, não é editada nem excluída.
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ObjetivoTerapeuticoInline(admin.TabularInline):
    model = ObjetivoTerapeutico
    extra = 0

    # Aqui `obj` é o tratamento.
    def has_add_permission(self, request, obj=None):
        if obj and _encerrado(obj.pk):
            return False
        return super().has_add_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        if obj and _encerrado(obj.pk):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj and _encerrado(obj.pk):
            return False
        return super().has_delete_permission(request, obj)


@admin.register(Profissional)
class ProfissionalAdmin(admin.ModelAdmin):
    list_display = ('nome', 'email', 'telefone', 'crp')
    search_fields = ('nome', 'email', 'crp')
    fieldsets = (
        ('Identificação', {'fields': ('nome', 'crp')}),
        ('Contato', {'fields': (('email', 'telefone'),)}),
        ('Acesso', {
            'fields': ('user',),
            'description': 'Conta usada no login; o e-mail dela acompanha o do profissional.',
        }),
    )
    inlines = [PacienteInline]


@admin.register(Paciente)
class PacienteAdmin(admin.ModelAdmin):
    list_display = ('nome', 'profissional', 'telefone', 'email', 'status')
    list_filter = ('profissional', 'status')
    search_fields = ('nome', 'email')
    fieldsets = (
        (None, {'fields': ('profissional', 'status')}),
        ('Dados pessoais', {'fields': ('nome', ('data_nascimento', 'cpf'))}),
        ('Contato', {'fields': (('telefone', 'email'),)}),
    )
    inlines = [ConsultaInline, TratamentoInline]


@admin.register(Consulta)
class ConsultaAdmin(admin.ModelAdmin):
    list_display = ('paciente', 'data_hora', 'status')
    list_filter = ('status', 'data_hora')
    search_fields = ('paciente__nome',)
    fieldsets = (
        (None, {'fields': ('paciente', 'status')}),
        ('Horário', {'fields': ('data_hora', 'agenda')}),
        ('Google Calendar', {
            'fields': ('google_sync_status', 'google_event_id'),
            'classes': ('collapse',),
        }),
        ('Controle', {
            'fields': ('versao',),
            'classes': ('collapse',),
            'description': 'Gerenciada pelo sistema a cada remarcação ou cancelamento.',
        }),
    )
    # A versão ordena os eventos da outbox; editá-la à mão quebraria a sincronização.
    readonly_fields = ('versao',)
    inlines = [AtividadeInline, ObservacaoConsultaInline]


@admin.register(Agenda)
class AgendaAdmin(admin.ModelAdmin):
    list_display = ('profissional', 'data_hora', 'ocupado')
    list_filter = ('profissional', 'data_hora')
    search_fields = ('profissional__nome',)
    fieldsets = (
        ('Identidade', {'fields': ('profissional',)}),
        ('Data', {'fields': ('data_hora',)}),
        ('Situação', {'fields': ('ocupado', 'automatico')}),
    )

    @admin.display(boolean=True, description='Ocupado')
    def ocupado(self, obj):
        return obj.ocupado if obj and obj.pk else False

    def get_readonly_fields(self, request, obj=None):
        campos = ['ocupado', 'automatico']
        if obj and obj.consultas.exists():
            campos += ('profissional', 'data_hora')
        return campos


@admin.register(Tratamento)
class TratamentoAdmin(admin.ModelAdmin):
    list_display = (
        'paciente',
        'data_inicio',
        'data_fim_prevista',
        'frequencia',
        'ativo',
    )
    list_filter = ('frequencia', 'ativo')
    form = TratamentoAdminForm
    fieldsets = (
        (None, {'fields': ('paciente', 'ativo')}),
        ('Período', {'fields': (('data_inicio', 'data_fim_prevista'), 'frequencia')}),
        ('Objetivo', {'fields': ('objetivo',)}),
        ('Controle', {
            'fields': ('versao',),
            'classes': ('collapse',),
            'description': 'Gerenciada pelo sistema a cada edição ou encerramento.',
        }),
    )
    readonly_fields = ('versao',)
    inlines = [ObjetivoTerapeuticoInline]

    def get_object(self, request, object_id, from_field=None):
        # Bloqueia só aqui: a listagem também recebe POST, fora de transação.
        obj = super().get_object(request, object_id, from_field)
        if obj is None or request.method != 'POST':
            return obj
        return Tratamento.objects.select_for_update().get(pk=obj.pk)


@admin.register(Atividade)
class AtividadeAdmin(admin.ModelAdmin):
    list_display = ('consulta', 'atividade')
    search_fields = ('atividade',)


@admin.register(ObservacaoConsulta)
class ObservacaoConsultaAdmin(admin.ModelAdmin):
    # O texto clínico fica fora da listagem e a observação é só leitura.
    list_display = ('consulta', 'tipo', 'data_registro')
    list_filter = ('tipo', 'data_registro')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ObjetivoTerapeutico)
class ObjetivoTerapeuticoAdmin(admin.ModelAdmin):
    list_display = ('tratamento', 'descricao', 'status')
    list_filter = ('status',)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'tratamento':
            kwargs['queryset'] = _bloquear_se_envio(
                request, Tratamento.objects.filter(ativo=True)
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        if obj and _encerrado(obj.tratamento_id):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj and _encerrado(obj.tratamento_id):
            return False
        return super().has_delete_permission(request, obj)


@admin.register(RegistroAuditoria)
class RegistroAuditoriaAdmin(admin.ModelAdmin):
    list_display = ('ocorrido_em', 'profissional_id', 'entidade', 'registro_id', 'acao')
    list_filter = ('entidade', 'acao', 'ocorrido_em')
    search_fields = ('=registro_id', '=profissional_id')
    fieldsets = (
        ('Quem e quando', {'fields': ('profissional_id', 'ocorrido_em', 'correlation_id')}),
        ('O que mudou', {'fields': ('entidade', 'registro_id', 'acao', 'campos')}),
    )
    readonly_fields = (
        'profissional_id', 'ocorrido_em', 'correlation_id',
        'entidade', 'registro_id', 'acao', 'campos',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
