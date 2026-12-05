from django.urls import path
from . import views

urlpatterns = [
    path('agenda/', views.agenda_profissional, name='agendaProfissional'),
    path('consultas/nova/', views.cadastro_consulta, name='cadastroConsulta'),
    path(
        'consultas/<int:consulta_id>/observacoes/nova/',
        views.adicionar_observacao,
        name='adicionarObservacao',
    ),
    path(
        'consultas/<int:consulta_id>/remarcar/',
        views.remarcacao_consulta,
        name='remarcacaoConsulta',
    ),
    path(
        'consultas/<int:consulta_id>/cancelar/',
        views.cancelamento_consulta,
        name='cancelamentoConsulta',
    ),
    path(
        'consultas/<int:consulta_id>/realizar/',
        views.realizacao_consulta,
        name='realizacaoConsulta',
    ),
    path(
        'agenda/horarios/remover/',
        views.remover_horarios,
        name='removerHorarios',
    ),
    path(
        'agenda/horarios/<int:horario_id>/remover/',
        views.remover_horario_view,
        name='removerHorario',
    ),
    path('agenda/horarios/', views.gerenciar_horarios,name='gerenciarHorarios'),
    path('cadastroPaciente', views.cadastroPaciente, name='cadastroPaciente'),
    path('pacientes/', views.listarPacientes, name='listarPacientes'),
    path(
        'pacientes/<int:paciente_id>/ficha/',
        views.ficha_paciente,
        name='fichaPaciente',
    ),
    path('tratamentos/novo/', views.cadastroTratamento, name='cadastroTratamento'),
    path(
        'tratamentos/<int:tratamento_id>/editar/',
        views.edicao_tratamento,
        name='edicaoTratamento',
    ),
    path(
        'tratamentos/<int:tratamento_id>/encerrar/',
        views.encerramento_tratamento,
        name='encerramentoTratamento',
    ),
    path('tratamentos/<int:tratamento_id>/objetivos/', views.cadastroGestaoObjetivo, name='cadastroGestaoObjetivo'),
    path('pacientes/<int:paciente_id>/editar/', views.pacienteUpdate, name='pacienteUpdate'),
    path(
        'pacientes/<int:paciente_id>/excluir/',
        views.exclusao_paciente,
        name='exclusaoPaciente',
    ),
    path(
        'pacientes/<int:paciente_id>/inativar/',
        views.inativacao_paciente,
        name='inativacaoPaciente',
    ),
]