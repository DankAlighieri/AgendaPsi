import threading
import datetime as datetime_
from datetime import datetime, time, timedelta
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.forms.models import modelform_factory
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature,Client
from django.urls import reverse
from django.utils import timezone

from .forms import (
    ConsultaForm,
    HorariosLoteForm,
    PacienteFormCadastro,
    ProfissionalFormCadastro,
    ProfissionalFormUpdate,
    TratamentoFormCadastro,
)
from .models import (
    AcessoFichaPaciente,
    Agenda,
    Consulta,
    OutboxEvent,
    Paciente,
    Profissional,
    RequisicaoIdempotente,
    Tratamento,
)
from .services import (
    MAX_SEMANAS_LOTE,
    ChaveIdempotenciaReutilizada,
    ConflitoAgendamento,
    agendar_consulta,
    criar_horario_individual,
    criar_horarios_lote,
    google_event_id_para,
    horarios_padrao,
)
from .models import Profissional, Paciente
from .forms import (
    ConsultaForm,
    PacienteFormCadastro,
    PacienteFormUpdate,
    ProfissionalFormCadastro,
    ProfissionalFormUpdate,
    TratamentoFormCadastro
)
from .models import Agenda, Consulta, ObjetivoTerapeutico, Paciente, Profissional, Tratamento
from .services import agendar_consulta, horarios_futuros, horarios_padrao
from .services import ConsultaDesatualizada, cancelar_consulta, remarcar_consulta
from agenda.models import Paciente
from agenda.views import cadastroPaciente
from django.db.models import ProtectedError
import re
from django.core import mail
from .models import CadastroPendente
from .models import Atividade, ObservacaoConsulta
from .services import PacienteComRegistrosClinicos, excluir_paciente, inativar_paciente


SENHA_TESTE = 'Zx9!kLmQ2#vT'


def criar_profissional(apelido, crp):
    """Cria um profissional com usuário, para testes com sessão."""
    email = f'{apelido}@example.com'
    user = get_user_model().objects.create_user(
        username=email, email=email, password=SENHA_TESTE,
    )
    return Profissional.objects.create(
        user=user, nome=apelido.title(), email=email, telefone='87999990000', crp=crp,
    )


class CadastroPacienteViewTest(TestCase):

    def setUp(self):
        User = get_user_model()

        self.user = User.objects.create_user(#forcando a criação de um usuário para o teste
            username="teste",
            password="123456"
        )

        self.profissional = Profissional.objects.create(
            user=self.user,
            nome="Profissional Teste",
            email="profissional@email.com",
            telefone="87999999999",
            crp="123456"
        )

        self.client.force_login(self.user)#forcando o login do usuário

    def test_acessar_pagina_cadastro(self):
        response = self.client.get(
            reverse("cadastroPaciente")
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "cadastro.html")

    def test_acesso_sem_login_redireciona_para_login(self):
        self.client.logout()

        response = self.client.get(reverse("cadastroPaciente"))

        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('cadastroPaciente')}",
        )

    def test_cadastrar_paciente_com_dados_validos(self):
        dados = {
            "nome": "Paciente Teste",
            "cpf": "52998224725",
            "telefone": "87988888888",
            "email": "paciente@email.com",
            "data_nascimento": "2000-05-10"
        }

        response = self.client.post(
            reverse("cadastroPaciente"),
            dados
        )

        self.assertRedirects(response, reverse("cadastroPaciente"))

        paciente = Paciente.objects.get(
            cpf="52998224725"
        )

        self.assertEqual(paciente.nome, "Paciente Teste")
        self.assertEqual(
            paciente.profissional,
            self.profissional
        )

    def test_outro_profissional_pode_cadastrar_paciente_com_email_existente(self):
        Paciente.objects.create(
            profissional=self.profissional,
            data_nascimento="2000-05-10",
            cpf="52998224725",
            nome="Paciente Existente",
            telefone="87988888888",
            email="paciente@email.com",
        )
        User = get_user_model()
        outro_user = User.objects.create_user(username="outro")
        outro_profissional = Profissional.objects.create(
            user=outro_user,
            nome="Outro Profissional",
            email="outro-profissional@email.com",
            telefone="87999999998",
            crp="654321",
        )
        self.client.force_login(outro_user)

        response = self.client.post(
            reverse("cadastroPaciente"),
            {
                "nome": "Outro Paciente",
                "cpf": "11144477735",
                "telefone": "87988888887",
                "email": "paciente@email.com",
                "data_nascimento": "2000-05-10",
            },
        )

        self.assertRedirects(response, reverse("cadastroPaciente"))
        paciente = Paciente.objects.get(cpf="11144477735")
        self.assertEqual(paciente.profissional, outro_profissional)

    def test_nao_cadastrar_paciente_com_dados_invalidos(self):
        dados = {
            "nome": "",
            "cpf": "52998224725",
            "telefone": "87988888888",
            "email": "paciente@email.com",
            "data_nascimento": "2000-05-10"
        }

        response = self.client.post(
            reverse("cadastroPaciente"),
            dados
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Paciente.objects.count(), 0)
        self.assertIn("nome", response.context["form"].errors)

    def test_campos_invalidos_exibem_erros_especificos(self):
        dados = {
            "nome": "Paciente Teste",
            "cpf": "52998224725",
            "telefone": "87988888888",
            "email": "email-invalido",
            "data_nascimento": "data-invalida",
        }

        response = self.client.post(reverse("cadastroPaciente"), dados)

        self.assertEqual(response.status_code, 200)
        self.assertIn("email", response.context["form"].errors)
        self.assertIn("data_nascimento", response.context["form"].errors)
        self.assertEqual(Paciente.objects.count(), 0)

    def test_cpf_com_digitos_verificadores_invalidos_nao_cadastra(self):
        dados = {
            "nome": "Paciente Teste",
            "cpf": "529.982.247-24",
            "telefone": "87988888888",
            "email": "paciente@email.com",
            "data_nascimento": "2000-05-10",
        }

        response = self.client.post(reverse("cadastroPaciente"), dados)

        self.assertEqual(response.status_code, 200)
        self.assertIn("cpf", response.context["form"].errors)
        self.assertEqual(Paciente.objects.count(), 0)

    def test_valid_form(self):
        dados = {
            "nome": "João",
            "cpf": "529.982.247-25",
            "telefone": "(87)9 9999-9999",
            "email": "joao@email.com",
            "data_nascimento": "2000-05-10"
        }

        form = PacienteFormCadastro(data=dados)
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["cpf"], "52998224725")

    def test_cpf_com_digitos_repetidos_e_invalido(self):
        dados = {
            "nome": "João",
            "cpf": "111.111.111-11",
            "telefone": "(87)9 9999-9999",
            "email": "joao@email.com",
            "data_nascimento": "2000-05-10",
        }

        form = PacienteFormCadastro(data=dados)

        self.assertFalse(form.is_valid())
        self.assertIn("cpf", form.errors)


class TratamentoFormCadastroTest(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="ana@example.com",
            password="senha123",
        )
        self.profissional = Profissional.objects.create(
            user=user,
            nome="Ana",
            email="ana@example.com",
            telefone="111",
            crp="123",
        )
        self.paciente = Paciente.objects.create(
            profissional=self.profissional,
            nome="Cliente",
            telefone="333",
        )

    def test_campos_do_formulario_de_tratamento(self):
        form = TratamentoFormCadastro(profissional=self.profissional)

        self.assertEqual(
            list(form.fields),
            [
                "paciente",
                "data_inicio",
                "data_fim_prevista",
                "frequencia",
                "objetivo",
            ],
        )
        self.assertQuerySetEqual(form.fields["paciente"].queryset, [self.paciente])

    def test_formulario_valida_datas_do_tratamento(self):
        form = TratamentoFormCadastro(data={
            "paciente": self.paciente.pk,
            "data_inicio": "2026-11-27",
            "data_fim_prevista": "2026-11-20",
            "frequencia": Tratamento.Frequencia.SEMANAL,
            "objetivo": "Reduzir sintomas",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("data_fim_prevista", form.errors)


class CadastroTratamentoViewTest(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(
            username="ana@example.com",
            password="senha123",
        )
        self.profissional = Profissional.objects.create(
            user=self.user,
            nome="Ana",
            email="ana@example.com",
            telefone="111",
            crp="123",
        )
        self.paciente = Paciente.objects.create(
            profissional=self.profissional,
            nome="Cliente",
            telefone="333",
        )
        outro_user = User.objects.create_user(
            username="bruno@example.com",
            password="senha123",
        )
        self.outro_profissional = Profissional.objects.create(
            user=outro_user,
            nome="Bruno",
            email="bruno@example.com",
            telefone="222",
            crp="456",
        )
        self.outro_paciente = Paciente.objects.create(
            profissional=self.outro_profissional,
            nome="Outro cliente",
            telefone="444",
        )
        self.client.force_login(self.user)

    def test_acesso_sem_login_redireciona_para_login(self):
        self.client.logout()

        response = self.client.get(reverse("cadastroTratamento"))

        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('cadastroTratamento')}",
        )

    def test_get_lista_apenas_pacientes_do_profissional_logado(self):
        response = self.client.get(reverse("cadastroTratamento"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "cadastro.html")
        form = response.context["form"]
        self.assertQuerySetEqual(
            form.fields["paciente"].queryset,
            [self.paciente],
        )

    def test_cadastra_tratamento_com_dados_validos(self):
        response = self.client.post(reverse("cadastroTratamento"), {
            "paciente": self.paciente.pk,
            "data_inicio": "2026-11-27",
            "data_fim_prevista": "2027-05-27",
            "frequencia": Tratamento.Frequencia.SEMANAL,
            "objetivo": "Reduzir sintomas",
        })

        self.assertRedirects(response, reverse("cadastroTratamento"))
        tratamento = Tratamento.objects.get()
        self.assertEqual(tratamento.paciente, self.paciente)
        self.assertEqual(tratamento.frequencia, Tratamento.Frequencia.SEMANAL)
        self.assertEqual(tratamento.objetivo, "Reduzir sintomas")

    def test_nao_cadastra_tratamento_com_data_fim_anterior(self):
        response = self.client.post(reverse("cadastroTratamento"), {
            "paciente": self.paciente.pk,
            "data_inicio": "2026-11-27",
            "data_fim_prevista": "2026-11-20",
            "frequencia": Tratamento.Frequencia.SEMANAL,
            "objetivo": "Reduzir sintomas",
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn("data_fim_prevista", response.context["form"].errors)
        self.assertFalse(Tratamento.objects.exists())

    def test_nao_cadastra_tratamento_para_paciente_de_outro_profissional(self):
        response = self.client.post(reverse("cadastroTratamento"), {
            "paciente": self.outro_paciente.pk,
            "data_inicio": "2026-11-27",
            "data_fim_prevista": "2027-05-27",
            "frequencia": Tratamento.Frequencia.SEMANAL,
            "objetivo": "Reduzir sintomas",
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn("paciente", response.context["form"].errors)
        self.assertFalse(Tratamento.objects.exists())


class AgendamentoTests(TestCase):
    def setUp(self):
        relogio = patch('django.utils.timezone.now', return_value=timezone.make_aware(
            datetime_.datetime(2026, 10, 26, 7)
        ))
        relogio.start()
        self.addCleanup(relogio.stop)
        self.user = get_user_model().objects.create_user(
            username='ana'
        )
        self.profissional = Profissional.objects.create(
            user=self.user, nome='Ana', email='ana@example.com', telefone='111', crp='123'
        )
        outro_user = get_user_model().objects.create_user(
            username='bruno'
        )
        self.outro = Profissional.objects.create(
            user=outro_user, nome='Bruno', email='bruno@example.com', telefone='222', crp='456'
        )
        self.client.force_login(self.user)
        self.paciente = Paciente.objects.create(
            profissional=self.profissional, nome='Cliente', telefone='333',
            email='cliente@example.com',
        )
        self.outro_paciente = Paciente.objects.create(
            profissional=self.outro, nome='Outro cliente', telefone='444',
            email='outro-cliente@example.com',
        )
        self.horario = Agenda.objects.create(
            profissional=self.profissional,
            data_hora=timezone.localtime(timezone.now() + datetime_.timedelta(days=1)).replace(
                hour=8, minute=0, second=0, microsecond=0
            ),
        )
        self.url = reverse('cadastroConsulta')

    def reservar(self):
        return agendar_consulta(
            profissional=self.profissional, paciente=self.paciente, horario=self.horario
        )

    def test_formulario_lista_apenas_clientes_e_horarios_livres_do_profissional(self):
        passado = Agenda.objects.create(
            profissional=self.profissional, data_hora=timezone.now() - datetime_.timedelta(days=1)
        )
        externo = Agenda.objects.create(
            profissional=self.outro, data_hora=self.horario.data_hora
        )
        form = ConsultaForm(profissional=self.profissional)
        self.assertQuerySetEqual(form.fields['paciente'].queryset, [self.paciente])
        self.assertIn(self.horario, form.fields['agenda'].queryset)
        self.assertTrue(all(
            horario.profissional_id == self.profissional.pk
            for horario in form.fields['agenda'].queryset
        ))
        self.assertNotIn(passado, form.fields['agenda'].queryset)
        self.assertNotIn(externo, form.fields['agenda'].queryset)

    def test_post_reserva_e_remove_horario_do_formulario(self):
        response = self.client.post(self.url, {
            'paciente': self.paciente.pk, 'agenda': self.horario.pk,
        })
        self.assertRedirects(response, reverse('agendaProfissional'))
        consulta = Consulta.objects.get()
        self.assertEqual(consulta.agenda, self.horario)
        self.assertEqual(consulta.data_hora, self.horario.data_hora)
        self.assertEqual(consulta.status, Consulta.Status.AGENDADA)
        self.assertEqual(consulta.google_event_id, google_event_id_para(consulta.pk))
        self.assertEqual(
            consulta.google_sync_status, Consulta.SyncStatusGoogleCalendar.PENDENTE
        )
        self.assertTrue(self.horario.ocupado)
        form = ConsultaForm(profissional=self.profissional)
        self.assertNotIn(self.horario, form.fields['agenda'].queryset)
        self.assertContains(self.client.get(reverse('agendaProfissional')), 'Ocupado')

    def test_post_repetido_nao_duplica_consulta(self):
        self.reservar()
        response = self.client.post(self.url, {
            'paciente': self.paciente.pk, 'agenda': self.horario.pk,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Consulta.objects.count(), 1)
        self.assertContains(response, 'Este horário não está disponível')

    def test_formulario_rejeita_cliente_de_outro_profissional(self):
        response = self.client.post(self.url, {
            'paciente': self.outro_paciente.pk, 'agenda': self.horario.pk,
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Consulta.objects.exists())

    def test_servico_rejeita_horario_de_outro_profissional(self):
        with self.assertRaises(ValidationError):
            agendar_consulta(profissional=self.outro, paciente=self.outro_paciente, horario=self.horario)

    def test_formulario_rejeita_horario_de_outro_profissional(self):
        externo = Agenda.objects.create(profissional=self.outro, data_hora=self.horario.data_hora)
        response = self.client.post(self.url, {'paciente': self.paciente.pk, 'agenda': externo.pk})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Consulta.objects.exists())

    def test_reserva_revalida_horario_apos_formulario_ser_validado(self):
        form = ConsultaForm(
            {'paciente': self.paciente.pk, 'agenda': self.horario.pk},
            profissional=self.profissional,
        )
        self.assertTrue(form.is_valid())
        self.reservar()
        with self.assertRaises(ValidationError):
            agendar_consulta(
                profissional=self.profissional, paciente=form.cleaned_data['paciente'],
                horario=form.cleaned_data['agenda'],
            )
        self.assertEqual(Consulta.objects.count(), 1)

    def test_profissionais_podem_atender_no_mesmo_horario(self):
        self.reservar()
        externo = Agenda.objects.create(profissional=self.outro, data_hora=self.horario.data_hora)
        agendar_consulta(profissional=self.outro, paciente=self.outro_paciente, horario=externo)
        self.assertTrue(externo.ocupado)
        self.assertEqual(Consulta.objects.count(), 2)

    def test_servico_rejeita_horario_passado(self):
        self.horario.data_hora = timezone.now() - datetime_.timedelta(days=1)
        self.horario.save()
        with self.assertRaises(ValidationError):
            self.reservar()

    def test_cancelamento_libera_horario(self):
        consulta = self.reservar()
        consulta.status = Consulta.Status.CANCELADA
        consulta.save()
        self.assertFalse(self.horario.ocupado)
        self.reservar()
        self.assertEqual(Consulta.objects.count(), 2)

    def test_view_cancela_consulta_e_libera_horario(self):
        consulta = self.reservar()

        response = self.client.post(
            reverse('cancelamentoConsulta', args=[consulta.pk])
        )

        self.assertRedirects(response, reverse('agendaProfissional'))
        consulta.refresh_from_db()
        self.assertEqual(consulta.status, Consulta.Status.CANCELADA)
        self.assertFalse(self.horario.ocupado)

        self.reservar()
        self.assertEqual(Consulta.objects.count(), 2)

    def test_view_cancelar_consulta_repetidamente_e_idempotente(self):
        consulta = self.reservar()
        url = reverse('cancelamentoConsulta', args=[consulta.pk])

        primeira_resposta = self.client.post(url)
        segunda_resposta = self.client.post(url)

        self.assertRedirects(primeira_resposta, reverse('agendaProfissional'))
        self.assertRedirects(segunda_resposta, reverse('agendaProfissional'))
        consulta.refresh_from_db()
        self.assertEqual(consulta.status, Consulta.Status.CANCELADA)
        self.assertEqual(Consulta.objects.count(), 1)

    def test_view_nao_cancela_consulta_de_outro_profissional(self):
        horario_outro = Agenda.objects.create(
            profissional=self.outro,
            data_hora=self.horario.data_hora,
        )
        consulta_outro = agendar_consulta(
            profissional=self.outro,
            paciente=self.outro_paciente,
            horario=horario_outro,
        )

        response = self.client.post(
            reverse('cancelamentoConsulta', args=[consulta_outro.pk])
        )

        self.assertEqual(response.status_code, 404)
        consulta_outro.refresh_from_db()
        self.assertEqual(consulta_outro.status, Consulta.Status.AGENDADA)

    def test_view_cancelamento_aceita_apenas_post(self):
        consulta = self.reservar()

        response = self.client.get(
            reverse('cancelamentoConsulta', args=[consulta.pk])
        )

        self.assertEqual(response.status_code, 405)
        consulta.refresh_from_db()
        self.assertEqual(consulta.status, Consulta.Status.AGENDADA)

    def test_view_cancelamento_exige_profissional_autenticado(self):
        consulta = self.reservar()
        url = reverse('cancelamentoConsulta', args=[consulta.pk])
        self.client.logout()

        response = self.client.post(url)

        self.assertRedirects(
            response,
            f'{reverse("login")}?next={url}',
        )
        consulta.refresh_from_db()
        self.assertEqual(consulta.status, Consulta.Status.AGENDADA)

    def test_view_cancelamento_rejeita_post_sem_token_csrf(self):
        consulta = self.reservar()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)

        response = client.post(
            reverse('cancelamentoConsulta', args=[consulta.pk])
        )

        self.assertEqual(response.status_code, 403)
        consulta.refresh_from_db()
        self.assertEqual(consulta.status, Consulta.Status.AGENDADA)

    def test_view_nao_cancela_consulta_realizada(self):
        consulta = self.reservar()
        consulta.status = Consulta.Status.REALIZADA
        consulta.save()

        response = self.client.post(
            reverse('cancelamentoConsulta', args=[consulta.pk])
        )

        self.assertRedirects(response, reverse('agendaProfissional'))
        consulta.refresh_from_db()
        self.assertEqual(consulta.status, Consulta.Status.REALIZADA)

    def test_consulta_legada_tambem_bloqueia_horario(self):
        Consulta.objects.create(paciente=self.paciente, data_hora=self.horario.data_hora)
        form = ConsultaForm(profissional=self.profissional)
        self.assertNotIn(self.horario, form.fields['agenda'].queryset)
        with self.assertRaises(ValidationError):
            self.reservar()

    def test_banco_impede_duas_consultas_ativas_no_mesmo_horario(self):
        self.reservar()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Consulta.objects.bulk_create([
                Consulta(paciente=self.paciente, agenda=self.horario, data_hora=self.horario.data_hora)
            ])

    def test_modelo_rejeita_inconsistencia_entre_cliente_e_agenda(self):
        with self.assertRaises(ValidationError):
            Consulta.objects.create(
                paciente=self.outro_paciente, agenda=self.horario,
                data_hora=self.horario.data_hora,
            )

    def test_banco_impede_horario_duplicado_por_profissional(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Agenda.objects.create(profissional=self.profissional, data_hora=self.horario.data_hora)

    def test_horarios_sao_gerados_sem_cadastro_manual_e_sem_duplicar(self):
        self.client.force_login(self.outro.user)
        response = self.client.get(reverse('agendaProfissional'))
        self.assertEqual(response.status_code, 200)
        quantidade = self.outro.agenda.count()
        self.assertGreater(quantidade, 0)
        self.client.get(reverse('agendaProfissional'))
        self.assertEqual(self.outro.agenda.count(), quantidade)
        self.assertNotContains(response, 'Adicionar horário')

    def test_grade_respeita_dias_intervalos_e_limite_de_trinta_dias(self):
        horarios = list(horarios_padrao(self.profissional))
        for horario in horarios:
            local = timezone.localtime(horario.data_hora)
            self.assertLess(local.weekday(), 5)
            self.assertIn(local.hour, (8, 9, 10, 11, 14, 15, 16, 17))
            self.assertEqual((local.minute, local.second, local.microsecond), (0, 0, 0))
            self.assertGreater(horario.data_hora, timezone.now())
            self.assertLess(local.date(), timezone.localdate() + datetime_.timedelta(days=30))
        hoje = [timezone.localtime(h.data_hora).hour for h in horarios if timezone.localdate(h.data_hora) == timezone.localdate()]
        self.assertEqual(hoje, [8, 9, 10, 11, 14, 15, 16, 17])

    def test_horarios_passados_de_hoje_nao_aparecem(self):
        with patch('django.utils.timezone.now', return_value=timezone.make_aware(datetime_.datetime(2026, 10, 26, 10, 30))):
            horarios = horarios_padrao(self.profissional)
            hoje = [timezone.localtime(h.data_hora).hour for h in horarios if timezone.localdate(h.data_hora) == timezone.localdate()]
            self.assertEqual(hoje, [11, 14, 15, 16, 17])

    def test_horario_manual_fora_da_grade_pode_ser_agendado(self):
        for data in [datetime_.datetime(2026, 10, 27, 12), datetime_.datetime(2026, 10, 27, 13),
                     datetime_.datetime(2026, 10, 27, 18), datetime_.datetime(2026, 10, 27, 8, 30),
                     datetime_.datetime(2026, 10, 31, 8), datetime_.datetime(2026, 11, 1, 8)]:
            with self.subTest(data=data):
                horario = Agenda.objects.create(profissional=self.profissional, data_hora=timezone.make_aware(data))
                form = ConsultaForm(
                    {'paciente': self.paciente.pk, 'agenda': horario.pk}, profissional=self.profissional,
                )
                self.assertTrue(form.is_valid(), form.errors)
                agendar_consulta(profissional=self.profissional, paciente=self.paciente, horario=horario)

    def test_paginas_do_profissional_autenticado(self):
        self.assertContains(self.client.get(reverse('index')), 'Ana')
        self.assertContains(self.client.get(self.url), 'Cadastrar consulta')
        self.assertEqual(self.client.get(reverse('agendaProfissional')).status_code, 200)

    def test_logout_encerra_a_sessao(self):
        response = self.client.post(reverse('logout'))
        self.assertRedirects(response, reverse('login'))
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_logout_por_get_nao_e_permitido(self):
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
        self.assertIn('_auth_user_id', self.client.session)

    def test_menu_exibe_botao_de_sair(self):
        self.assertContains(
            self.client.get(reverse('agendaProfissional')),
            f'action="{reverse("logout")}"',
        )

    def test_formulario_limita_semanas_do_lote(self):
        dados = {
            'data_inicio': '2026-10-27',
            'dia_semana': '1',
            'hora': '08:00',
            'semanas': MAX_SEMANAS_LOTE + 1,
            'chave_idempotencia': '9c43d2c8-fcb8-4ed1-af6b-4495e1d239ca',
        }
        form = HorariosLoteForm(data=dados)
        self.assertFalse(form.is_valid())
        self.assertIn('semanas', form.errors)

    def test_servico_rejeita_lote_com_semanas_acima_do_limite(self):
        with self.assertRaises(ValidationError):
            criar_horarios_lote(
                profissional=self.profissional,
                data_inicio=timezone.localdate(),
                dia_semana=0,
                hora=datetime_.datetime.min.time(),
                semanas=MAX_SEMANAS_LOTE + 1,
                chave_idempotencia='9c43d2c8-fcb8-4ed1-af6b-4495e1d239ca',
            )

    def lote(self, hora=datetime_.time(14), semanas=8, chave=None):
        return criar_horarios_lote(
            profissional=self.profissional,
            data_inicio=timezone.localdate(),
            dia_semana=1,
            hora=hora,
            semanas=semanas,
            chave_idempotencia=chave or uuid4(),
        )

    def test_lote_assume_horarios_gerados_pela_grade(self):
        horarios_padrao(self.profissional)
        self.assertEqual(self.lote(), 8)
        tercas = [
            h for h in self.profissional.agenda.filter(automatico=False)
            if timezone.localtime(h.data_hora).hour == 14
        ]
        self.assertEqual(len(tercas), 8)

    def test_lote_com_conflito_manual_nao_cria_nem_altera_nada(self):
        horarios_padrao(self.profissional)
        criar_horario_individual(
            profissional=self.profissional, data=datetime_.datetime(2026, 11, 3).date(), hora=datetime_.time(14),
        )
        antes = list(self.profissional.agenda.values_list('pk', 'automatico'))
        with self.assertRaisesMessage(ValidationError, '03/11/2026 14:00'):
            self.lote()
        self.assertEqual(list(self.profissional.agenda.values_list('pk', 'automatico')), antes)

    def test_lote_repetido_nao_duplica(self):
        chave = uuid4()
        self.assertEqual(self.lote(chave=chave), 8)
        quantidade = self.profissional.agenda.count()
        self.assertEqual(self.lote(chave=chave), 0)
        self.assertEqual(self.profissional.agenda.count(), quantidade)

    def test_individual_assume_horario_da_grade_e_rejeita_repeticao(self):
        horarios_padrao(self.profissional)
        dados = {
            'profissional': self.profissional,
            'data': datetime_.datetime(2026, 10, 28).date(),
            'hora': datetime_.time(9),
        }
        quantidade = self.profissional.agenda.count()
        self.assertFalse(criar_horario_individual(**dados).automatico)
        self.assertEqual(self.profissional.agenda.count(), quantidade)
        with self.assertRaisesMessage(ValidationError, 'já está cadastrado'):
            criar_horario_individual(**dados)

    def test_cadastro_aceita_qualquer_dia_e_hora_futuros(self):
        criar_horario_individual(
            profissional=self.profissional, data=datetime_.datetime(2026, 10, 31).date(), hora=datetime_.time(12, 30),
        )
        self.assertEqual(self.lote(hora=datetime_.time(20), semanas=2), 2)

    def test_horario_alem_de_trinta_dias_aparece_na_agenda_e_no_formulario(self):
        horario = criar_horario_individual(
            profissional=self.profissional, data=datetime_.datetime(2027, 3, 2).date(), hora=datetime_.time(9),
        )
        response = self.client.get(reverse('agendaProfissional'), {'semana': '2027-03-02'})
        self.assertIn(horario, response.context['horarios'])
        self.assertIn(horario, ConsultaForm(profissional=self.profissional).fields['agenda'].queryset)

    def test_agenda_agrupa_horarios_pelo_dia_local(self):
        # 22h em São Paulo já é o dia seguinte em UTC.
        horario = criar_horario_individual(
            profissional=self.profissional, data=datetime_.datetime(2026, 10, 28).date(), hora=datetime_.time(22),
        )
        response = self.client.get(reverse('agendaProfissional'), {'semana': '2026-10-28'})
        dia = next(d for d in response.context['dias'] if horario in d['horarios'])
        self.assertEqual(dia['data'], datetime_.datetime(2026, 10, 28).date())
        self.assertEqual(dia['livres'], len(dia['horarios']))
        self.assertEqual(dia['ocupados'], 0)

    # ---------- US11: outbox, estado de sincronização e google_event_id ----------

    def test_agendamento_grava_outbox_e_estado_pendente(self):
        consulta = self.reservar()
        consulta.refresh_from_db()
        self.assertEqual(consulta.status, Consulta.Status.AGENDADA)
        self.assertEqual(
            consulta.google_sync_status, Consulta.SyncStatusGoogleCalendar.PENDENTE
        )
        self.assertEqual(consulta.google_event_id, google_event_id_para(consulta.pk))
        evento = OutboxEvent.objects.get()
        self.assertEqual(evento.consulta, consulta)
        self.assertEqual(evento.tipo, OutboxEvent.Tipo.CREATE_EVENT)
        self.assertEqual(evento.status, OutboxEvent.Status.PENDENTE)
        self.assertEqual(evento.payload, {'google_event_id': consulta.google_event_id})

    def test_google_event_id_e_deterministico_e_valido(self):
        self.assertEqual(google_event_id_para(7), google_event_id_para(7))
        self.assertNotEqual(google_event_id_para(7), google_event_id_para(8))
        # Google exige de 5 a 1024 caracteres em base32hex (0-9, a-v).
        self.assertRegex(google_event_id_para(7), r'^[0-9a-v]{5,1024}$')

    def test_falha_ao_gravar_outbox_desfaz_a_consulta(self):
        with patch.object(OutboxEvent, 'save', side_effect=RuntimeError('falha')):
            with self.assertRaises(RuntimeError):
                self.reservar()
        self.assertFalse(Consulta.objects.exists())
        self.assertFalse(self.horario.ocupado)

    def test_conflito_nao_grava_outbox_nem_segunda_consulta(self):
        self.reservar()
        with self.assertRaises(ConflitoAgendamento):
            self.reservar()
        self.assertEqual(Consulta.objects.count(), 1)
        self.assertEqual(OutboxEvent.objects.count(), 1)

    def test_banco_impede_dois_create_event_para_a_mesma_consulta(self):
        consulta = self.reservar()
        with self.assertRaises(IntegrityError), transaction.atomic():
            OutboxEvent.objects.create(
                tipo=OutboxEvent.Tipo.CREATE_EVENT, consulta=consulta
            )

    # ---------- RN02: horário ocupado, cancelado e corrida ----------

    def test_horario_ocupado_levanta_conflito(self):
        self.reservar()
        with self.assertRaises(ConflitoAgendamento):
            self.reservar()

    def test_horario_com_consulta_cancelada_aceita_novo_agendamento(self):
        primeira = self.reservar()
        primeira.status = Consulta.Status.CANCELADA
        primeira.save()
        segunda = self.reservar()
        self.assertNotEqual(primeira.pk, segunda.pk)
        ativas = Consulta.objects.filter(agenda=self.horario).exclude(
            status=Consulta.Status.CANCELADA
        )
        self.assertEqual(list(ativas), [segunda])
        self.assertEqual(OutboxEvent.objects.count(), 2)

    def test_corrida_simulada_vira_conflito_e_nao_erro_500(self):
        # A checagem passou, mas o índice parcial do banco barra no INSERT.
        with patch.object(Consulta, 'save', side_effect=IntegrityError('unique')):
            with self.assertRaises(ConflitoAgendamento):
                self.reservar()
        self.assertFalse(OutboxEvent.objects.exists())

    def test_corrida_simulada_com_chave_nao_consome_a_chave(self):
        with patch.object(Consulta, 'save', side_effect=IntegrityError('unique')):
            with self.assertRaises(ConflitoAgendamento):
                agendar_consulta(
                    profissional=self.profissional, paciente=self.paciente,
                    horario=self.horario, chave_idempotencia=str(uuid4()),
                )
        self.assertFalse(RequisicaoIdempotente.objects.exists())

    # ---------- RN03: data e hora herdadas do horário ----------

    def test_data_hora_divergente_no_post_e_ignorada_ou_rejeitada(self):
        divergente = self.horario.data_hora + timedelta(hours=3)
        self.client.post(self.url, {
            'paciente': self.paciente.pk,
            'agenda': self.horario.pk,
            'data_hora': divergente.isoformat(),
        })
        self.assertFalse(Consulta.objects.filter(data_hora=divergente).exists())
        for consulta in Consulta.objects.all():
            self.assertEqual(consulta.data_hora, self.horario.data_hora)

    def test_modelo_rejeita_data_hora_diferente_da_agenda(self):
        with self.assertRaises(ValidationError):
            Consulta.objects.create(
                paciente=self.paciente, agenda=self.horario,
                data_hora=self.horario.data_hora + timedelta(hours=1),
            )

    # ---------- RN01: acesso cruzado ----------

    def test_acesso_cruzado_pelo_servico(self):
        horario_bruno = Agenda.objects.create(
            profissional=self.outro, data_hora=self.horario.data_hora
        )
        with self.assertRaisesMessage(ValidationError, 'indisponível'):
            agendar_consulta(
                profissional=self.profissional, paciente=self.paciente,
                horario=horario_bruno,
            )
        with self.assertRaisesMessage(ValidationError, 'cliente'):
            agendar_consulta(
                profissional=self.profissional, paciente=self.outro_paciente,
                horario=self.horario,
            )
        self.assertFalse(Consulta.objects.exists())
        self.assertFalse(OutboxEvent.objects.exists())

    def test_acesso_cruzado_pela_view(self):
        horario_bruno = Agenda.objects.create(
            profissional=self.outro, data_hora=self.horario.data_hora
        )
        resposta = self.client.post(self.url, {
            'paciente': self.outro_paciente.pk, 'agenda': self.horario.pk,
        })
        self.assertEqual(resposta.status_code, 200)
        self.assertIn('paciente', resposta.context['form'].errors)
        resposta = self.client.post(self.url, {
            'paciente': self.paciente.pk, 'agenda': horario_bruno.pk,
        })
        self.assertEqual(resposta.status_code, 200)
        self.assertIn('agenda', resposta.context['form'].errors)
        self.assertFalse(Consulta.objects.exists())
        self.assertFalse(OutboxEvent.objects.exists())

    # ---------- Idempotência no serviço ----------

    def test_mesma_chave_e_mesmo_corpo_devolvem_a_mesma_consulta(self):
        chave = str(uuid4())
        dados = dict(
            profissional=self.profissional, paciente=self.paciente,
            horario=self.horario, chave_idempotencia=chave,
        )
        primeira = agendar_consulta(**dados)
        segunda = agendar_consulta(**dados)
        self.assertEqual(primeira.pk, segunda.pk)
        self.assertEqual(Consulta.objects.count(), 1)
        self.assertEqual(OutboxEvent.objects.count(), 1)
        self.assertEqual(RequisicaoIdempotente.objects.count(), 1)

    def test_mesma_chave_com_corpo_diferente_e_rejeitada(self):
        chave = str(uuid4())
        outro_paciente_da_ana = Paciente.objects.create(
            profissional=self.profissional, nome='Segundo', telefone='555',
        )
        agendar_consulta(
            profissional=self.profissional, paciente=self.paciente,
            horario=self.horario, chave_idempotencia=chave,
        )
        with self.assertRaises(ChaveIdempotenciaReutilizada):
            agendar_consulta(
                profissional=self.profissional, paciente=outro_paciente_da_ana,
                horario=self.horario, chave_idempotencia=chave,
            )
        self.assertEqual(Consulta.objects.count(), 1)

    def test_chave_e_isolada_por_profissional(self):
        chave = str(uuid4())
        externo = Agenda.objects.create(
            profissional=self.outro, data_hora=self.horario.data_hora
        )
        da_ana = agendar_consulta(
            profissional=self.profissional, paciente=self.paciente,
            horario=self.horario, chave_idempotencia=chave,
        )
        do_bruno = agendar_consulta(
            profissional=self.outro, paciente=self.outro_paciente,
            horario=externo, chave_idempotencia=chave,
        )
        self.assertNotEqual(da_ana.pk, do_bruno.pk)
        self.assertEqual(RequisicaoIdempotente.objects.count(), 2)

    def test_falha_nao_consome_a_chave(self):
        self.reservar()
        with self.assertRaises(ConflitoAgendamento):
            agendar_consulta(
                profissional=self.profissional, paciente=self.paciente,
                horario=self.horario, chave_idempotencia=str(uuid4()),
            )
        self.assertFalse(RequisicaoIdempotente.objects.exists())

    # ---------- Idempotency-Key, 409 e 422 na view ----------

    def test_view_renderiza_campo_oculto_da_chave(self):
        self.assertContains(self.client.get(self.url), 'name="chave_idempotencia"')

    def test_view_com_idempotency_key_repetida_nao_duplica(self):
        dados = {'paciente': self.paciente.pk, 'agenda': self.horario.pk}
        cabecalho = {'Idempotency-Key': str(uuid4())}
        destino = reverse('agendaProfissional')
        primeira = self.client.post(self.url, dados, headers=cabecalho)
        segunda = self.client.post(self.url, dados, headers=cabecalho)
        self.assertRedirects(primeira, destino, fetch_redirect_response=False)
        self.assertRedirects(segunda, destino, fetch_redirect_response=False)
        self.assertEqual(Consulta.objects.count(), 1)
        self.assertEqual(OutboxEvent.objects.count(), 1)

    def test_view_com_chave_no_campo_oculto_repetida_nao_duplica(self):
        dados = {
            'paciente': self.paciente.pk, 'agenda': self.horario.pk,
            'chave_idempotencia': str(uuid4()),
        }
        destino = reverse('agendaProfissional')
        primeira = self.client.post(self.url, dados)
        segunda = self.client.post(self.url, dados)
        self.assertRedirects(primeira, destino, fetch_redirect_response=False)
        self.assertRedirects(segunda, destino, fetch_redirect_response=False)
        self.assertEqual(Consulta.objects.count(), 1)
        self.assertEqual(OutboxEvent.objects.count(), 1)

    def test_view_chave_reutilizada_com_outro_corpo_retorna_422(self):
        outro_horario = Agenda.objects.create(
            profissional=self.profissional,
            data_hora=self.horario.data_hora + timedelta(hours=1),
        )
        cabecalho = {'Idempotency-Key': str(uuid4())}
        self.client.post(
            self.url, {'paciente': self.paciente.pk, 'agenda': self.horario.pk},
            headers=cabecalho,
        )
        resposta = self.client.post(
            self.url, {'paciente': self.paciente.pk, 'agenda': outro_horario.pk},
            headers=cabecalho,
        )
        self.assertEqual(resposta.status_code, 422)
        self.assertEqual(Consulta.objects.count(), 1)

    def test_view_retorna_409_e_nao_500_quando_perde_a_corrida(self):
        # O formulário validou, mas outra requisição ocupou o horário antes do serviço.
        mensagem = 'Este horário já está ocupado. Selecione outro horário.'
        with patch('agenda.views.agendar_consulta', side_effect=ConflitoAgendamento(mensagem)):
            resposta = self.client.post(self.url, {
                'paciente': self.paciente.pk, 'agenda': self.horario.pk,
            })
        self.assertEqual(resposta.status_code, 409)
        self.assertIn(mensagem, resposta.context['form'].non_field_errors())
        self.assertFalse(Consulta.objects.exists())


def criar_profissionais_com_sessao(client):
    profissional_a = criar_profissional('ana', '0211111')
    profissional_b = criar_profissional('bruno', '0222222')
    client.force_login(profissional_a.user)
    return profissional_a, profissional_b


class CadastroProfissionalTests(TestCase):
    def dados(self, **extras):
        return {
            'nome': 'Carla Souza', 'email': 'carla@example.com',
            'telefone': '87999999999', 'crp': '02/12345',
            'senha': SENHA_TESTE, 'confirmarSenha': SENHA_TESTE, **extras,
        }

    def concluir(self, response):
        """Informa o código recebido por e-mail e conclui o cadastro."""
        self.assertRedirects(response, reverse('confirmarCadastro'))
        return self.client.post(
            reverse('confirmarCadastro'), {'codigo': codigo_enviado()},
        )

    def test_cadastro_valido_cria_usuario_e_normaliza_crp(self):
        response = self.concluir(
            self.client.post(reverse('cadastroProfissional'), self.dados())
        )
        self.assertRedirects(response, reverse('login'))
        profissional = Profissional.objects.get()
        self.assertEqual(profissional.crp, '0212345')
        self.assertEqual(profissional.user.username, 'carla@example.com')

    def test_cadastro_remove_todos_os_caracteres_que_nao_sao_digitos(self):
        response = self.client.post(
            reverse('cadastroProfissional'),
            self.dados(crp='0A2 / 1B2345'),
        )
        self.assertRedirects(self.concluir(response), reverse('login'))
        self.assertEqual(Profissional.objects.get().crp, '0212345')

    def test_crp_aceita_limites_de_registro_e_qualquer_regiao_com_dois_digitos(self):
        for crp, esperado in (('00/1234', '001234'), ('99/123456', '99123456')):
            with self.subTest(crp=crp):
                form = ProfissionalFormCadastro(self.dados(crp=crp))
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.cleaned_data['crp'], esperado)

    def test_botao_tem_texto(self):
        self.assertContains(self.client.get(reverse('cadastroProfissional')), '>Cadastrar</button>')

    def test_crp_invalido(self):
        for crp in ('abc', '02/abc45', '02/123', '02/1234567', '///'):
            with self.subTest(crp=crp):
                form = ProfissionalFormCadastro(self.dados(crp=crp))
                self.assertFalse(form.is_valid())
                self.assertIn('crp', form.errors)

    def test_mensagem_de_crp_invalido_e_exibida_no_cadastro(self):
        response = self.client.post(
            reverse('cadastroProfissional'),
            self.dados(crp='02/123'),
        )
        self.assertContains(
            response,
            'Informe um CRP válido: região (2 dígitos) e registro (4 a 6 dígitos).',
        )

    def test_formulario_de_modelo_rejeita_crp_forado_formato(self):
        FormularioProfissional = modelform_factory(Profissional, fields=('crp',))
        form = FormularioProfissional(data={'crp': 'abc'})
        self.assertFalse(form.is_valid())
        self.assertIn('crp', form.errors)

    def test_senha_diferente_fraca_ou_igual_ao_email(self):
        casos = (
            ({'confirmarSenha': 'outra'}, 'confirmarSenha'),
            ({'senha': '123', 'confirmarSenha': '123'}, 'senha'),
            ({'senha': 'carla@example.com', 'confirmarSenha': 'carla@example.com'}, 'senha'),
        )
        for extras, campo in casos:
            with self.subTest(extras=extras):
                form = ProfissionalFormCadastro(self.dados(**extras))
                self.assertFalse(form.is_valid())
                self.assertIn(campo, form.errors)

    def test_email_e_crp_duplicados_indicam_o_campo(self):
        criar_profissional('carla', '0212345')
        form = ProfissionalFormCadastro(self.dados(email='CARLA@example.com', crp='02-12345'))
        self.assertFalse(form.is_valid())
        self.assertIn('email', form.errors)
        self.assertIn('crp', form.errors)

    def test_crp_ocupado_antes_da_confirmacao_nao_deixa_usuario_orfao(self):
        response = self.client.post(reverse('cadastroProfissional'), self.dados())
        criar_profissional('outra', '0212345')

        response = self.concluir(response)

        self.assertRedirects(response, reverse('cadastroProfissional'))
        self.assertFalse(get_user_model().objects.filter(username='carla@example.com').exists())


def codigo_enviado():
    """Código de seis dígitos do último e-mail na caixa de saída dos testes."""
    return re.search(r'\b[0-9]{6}\b', mail.outbox[-1].body).group()


class ConfirmacaoDeEmailTests(TestCase):
    def dados(self, **extras):
        return {
            'nome': 'Carla Souza', 'email': 'carla@example.com',
            'telefone': '87999999999', 'crp': '02/12345',
            'senha': SENHA_TESTE, 'confirmarSenha': SENHA_TESTE, **extras,
        }

    def cadastrar(self, client=None, **extras):
        return (client or self.client).post(
            reverse('cadastroProfissional'), self.dados(**extras),
        )

    def confirmar(self, codigo, client=None):
        return (client or self.client).post(
            reverse('confirmarCadastro'), {'codigo': codigo},
        )

    def reenviar(self):
        return self.client.post(reverse('reenviarCodigo'), follow=True)

    def envelhecer(self, **campos):
        """Recua os horários dos cadastros pendentes."""
        for cadastro in CadastroPendente.objects.all():
            CadastroPendente.objects.filter(pk=cadastro.pk).update(**{
                campo: getattr(cadastro, campo) - intervalo
                for campo, intervalo in campos.items()
            })

    def codigo_errado(self):
        return '000000' if codigo_enviado() != '000000' else '111111'

    def assert_sem_conta(self):
        self.assertFalse(Profissional.objects.exists())
        self.assertFalse(get_user_model().objects.exists())

    def test_enviar_o_formulario_manda_o_codigo_sem_criar_a_conta(self):
        response = self.cadastrar()

        self.assertRedirects(response, reverse('confirmarCadastro'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['carla@example.com'])
        self.assert_sem_conta()
        pendente = CadastroPendente.objects.get()
        self.assertNotIn(SENHA_TESTE, pendente.senha_hash)
        self.assertNotEqual(pendente.codigo_hash, codigo_enviado())
        self.assertNotIn(SENHA_TESTE, mail.outbox[0].body)

    def test_tela_de_confirmacao_mostra_o_email_e_o_campo(self):
        self.cadastrar()

        response = self.client.get(reverse('confirmarCadastro'))

        self.assertContains(response, 'carla@example.com')
        self.assertContains(response, 'name="codigo"')

    def test_codigo_correto_cria_a_conta_e_permite_o_login(self):
        self.cadastrar()

        response = self.confirmar(codigo_enviado())

        self.assertRedirects(response, reverse('login'))
        self.assertEqual(Profissional.objects.get().telefone, '87999999999')
        self.assertFalse(CadastroPendente.objects.exists())
        self.assertTrue(self.client.login(
            username='carla@example.com', password=SENHA_TESTE,
        ))

    def test_codigo_errado_ou_mal_formado_nao_cria_a_conta(self):
        self.cadastrar()

        self.assertContains(self.confirmar(self.codigo_errado()), 'Código incorreto.')
        self.assertContains(self.confirmar('12ab'), 'Digite os 6 dígitos do código.')

        self.assert_sem_conta()
        self.assertEqual(CadastroPendente.objects.get().tentativas, 1)

    def test_depois_de_cinco_erros_o_codigo_certo_e_recusado(self):
        self.cadastrar()
        for _ in range(5):
            self.confirmar(self.codigo_errado())

        response = self.confirmar(codigo_enviado())

        self.assertContains(response, 'limite de tentativas')
        self.assert_sem_conta()

    def test_codigo_expirado_e_recusado(self):
        self.cadastrar()
        self.envelhecer(codigo_expira_em=timedelta(minutes=11))

        response = self.confirmar(codigo_enviado())

        self.assertContains(response, 'O código expirou')
        self.assert_sem_conta()

    def test_cadastro_expirado_volta_ao_formulario(self):
        self.cadastrar()
        self.envelhecer(criado_em=timedelta(hours=2))

        response = self.confirmar(codigo_enviado())

        self.assertRedirects(response, reverse('cadastroProfissional'))
        self.assert_sem_conta()

    def test_confirmacao_sem_cadastro_pendente_volta_ao_formulario(self):
        response = self.client.get(reverse('confirmarCadastro'))

        self.assertRedirects(response, reverse('cadastroProfissional'))

    def test_outro_navegador_nao_confirma_nem_altera_o_cadastro(self):
        self.cadastrar()
        codigo = codigo_enviado()
        intruso = Client()

        response = self.confirmar(codigo, client=intruso)
        self.assertRedirects(response, reverse('cadastroProfissional'))

        # O intruso repete o e-mail com outra senha: gera um registro à parte.
        self.envelhecer(enviado_em=timedelta(minutes=2))
        outra = 'Outra#Senha9!xyz'
        self.cadastrar(client=intruso, senha=outra, confirmarSenha=outra)
        codigo_do_intruso = codigo_enviado()
        if codigo_do_intruso != codigo:
            self.assertContains(
                self.confirmar(codigo_do_intruso), 'Código incorreto.',
            )

        self.assertRedirects(self.confirmar(codigo), reverse('login'))
        self.assertTrue(get_user_model().objects.get().check_password(SENHA_TESTE))
        self.assertFalse(CadastroPendente.objects.exists())

    def test_reenvio_troca_o_codigo_e_zera_as_tentativas(self):
        self.cadastrar()
        antigo = codigo_enviado()
        self.confirmar(self.codigo_errado())
        self.envelhecer(enviado_em=timedelta(minutes=2))

        with patch('agenda.cadastro._gerar_codigo', return_value='123456'
                   if antigo != '123456' else '654321'):
            response = self.reenviar()

        self.assertContains(response, 'Enviamos um novo código.')
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(CadastroPendente.objects.get().tentativas, 0)
        self.assertContains(self.confirmar(antigo), 'Código incorreto.')
        self.assertRedirects(self.confirmar(codigo_enviado()), reverse('login'))

    def test_reenvio_antes_de_um_minuto_e_recusado(self):
        self.cadastrar()

        response = self.reenviar()

        self.assertContains(response, 'Aguarde um minuto')
        self.assertEqual(len(mail.outbox), 1)

    def test_limite_de_cinco_envios_por_email(self):
        self.cadastrar()
        for _ in range(4):
            self.envelhecer(enviado_em=timedelta(minutes=2))
            self.reenviar()
        self.envelhecer(enviado_em=timedelta(minutes=2))

        self.assertContains(self.reenviar(), 'Muitos códigos')
        response = self.cadastrar(client=Client())
        self.assertContains(response, 'Muitos códigos', status_code=429)
        self.assertEqual(len(mail.outbox), 5)

    def test_falha_no_envio_nao_deixa_cadastro_pendente(self):
        with patch('agenda.cadastro.send_mail', side_effect=OSError):
            with self.assertLogs('agenda.cadastro', 'ERROR') as logs:
                response = self.cadastrar()

        self.assertContains(response, 'Não foi possível enviar', status_code=503)
        self.assertFalse(CadastroPendente.objects.exists())
        self.assertNotIn('carla@example.com', ''.join(logs.output))

    def test_falha_no_reenvio_mantem_o_codigo_anterior(self):
        self.cadastrar()
        codigo = codigo_enviado()
        self.envelhecer(enviado_em=timedelta(minutes=2))

        with patch('agenda.cadastro.send_mail', side_effect=OSError):
            with self.assertLogs('agenda.cadastro', 'ERROR'):
                response = self.reenviar()

        self.assertContains(response, 'Não foi possível enviar')
        self.assertRedirects(self.confirmar(codigo), reverse('login'))

    def test_reenvio_exige_post(self):
        self.assertEqual(
            self.client.get(reverse('reenviarCodigo')).status_code, 405,
        )


class NormalizarCrpsMigrationTests(TestCase):
    def executar_migracao(self):
        migration = import_module('agenda.migrations.0012_normalizar_validar_crp')
        migration.normalizar_crps(
            django_apps,
            SimpleNamespace(connection=connection),
        )

    def test_normaliza_crps_legados_removendo_caracteres_nao_numericos(self):
        profissional = criar_profissional('legado', '0A2 / 123-45')

        self.executar_migracao()

        profissional.refresh_from_db()
        self.assertEqual(profissional.crp, '0212345')

    def test_migracao_falha_sem_alterar_dados_quando_cria_duplicidade(self):
        legado = criar_profissional('legado', '02/12345')
        atual = criar_profissional('atual', '0212345')

        with self.assertRaisesRegex(RuntimeError, 'duplicados'):
            self.executar_migracao()

        legado.refresh_from_db()
        atual.refresh_from_db()
        self.assertEqual(legado.crp, '02/12345')
        self.assertEqual(atual.crp, '0212345')

    def test_migracao_falha_sem_alterar_dados_quando_tamanho_fica_invalido(self):
        profissional = criar_profissional('invalido', '02/123')

        with self.assertRaisesRegex(RuntimeError, 'inválidos'):
            self.executar_migracao()

        profissional.refresh_from_db()
        self.assertEqual(profissional.crp, '02/123')


class LoginTests(TestCase):
    def setUp(self):
        criar_profissional('ana', '0211111')
        self.dados = {'email': 'ana@example.com', 'senha': SENHA_TESTE}

    def test_next_vai_ao_template_e_e_respeitado(self):
        destino = reverse('cadastroConsulta')
        response = self.client.get(reverse('login'), {'next': destino})
        self.assertContains(response, f'name="next" value="{destino}"')
        response = self.client.post(reverse('login'), {**self.dados, 'next': destino})
        self.assertRedirects(response, destino)

    def test_next_externo_e_ignorado(self):
        response = self.client.post(
            reverse('login'), {**self.dados, 'next': 'https://externo.example/'},
        )
        self.assertRedirects(response, reverse('index'))

    def test_credenciais_invalidas(self):
        response = self.client.post(reverse('login'), {**self.dados, 'senha': 'errada'})
        self.assertContains(response, 'Email ou senha inválidos!')
        self.assertNotIn('_auth_user_id', self.client.session)


class PerfilTests(TestCase):
    def setUp(self):
        self.ana = criar_profissional('ana', '0211111')
        self.bruno = criar_profissional('bruno', '0222222')
        self.client.force_login(self.ana.user)
        self.url = reverse('updatePerfilProfissional')

    def test_pagina_preenchida(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'ana@example.com')
        self.assertContains(response, '>Salvar</button>')

    def test_atualiza_perfil_e_login_juntos(self):
        response = self.client.post(self.url, {'email': 'Nova@Example.com', 'telefone': '87911112222'})
        self.assertRedirects(response, self.url)
        self.ana.refresh_from_db()
        self.ana.user.refresh_from_db()
        self.assertEqual(self.ana.email, 'nova@example.com')
        self.assertEqual(self.ana.telefone, '87911112222')
        self.assertEqual(self.ana.user.username, 'nova@example.com')
        self.assertEqual(self.ana.user.email, 'nova@example.com')
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.client.logout()
        self.assertTrue(self.client.login(username='nova@example.com', password=SENHA_TESTE))

    def test_manter_o_proprio_email(self):
        response = self.client.post(self.url, {'email': 'ana@example.com', 'telefone': '87911112222'})
        self.assertRedirects(response, self.url)

    def test_email_de_outro_profissional_e_rejeitado(self):
        response = self.client.post(self.url, {'email': 'BRUNO@example.com', 'telefone': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('email', response.context['form'].errors)
        self.ana.refresh_from_db()
        self.assertEqual(self.ana.email, 'ana@example.com')

    def test_corrida_pelo_email_vira_erro_de_validacao(self):
        form = ProfissionalFormUpdate(
            {'email': 'novo@example.com', 'telefone': '1'}, instance=self.ana,
        )
        self.assertTrue(form.is_valid())
        get_user_model().objects.create_user(username='novo@example.com')
        with self.assertRaises(ValidationError):
            form.save()
        self.ana.refresh_from_db()
        self.assertEqual(self.ana.email, 'ana@example.com')


class IsolamentoTests(TestCase):
    def setUp(self):
        self.ana, self.bruno = criar_profissionais_com_sessao(self.client)
        self.paciente_ana = Paciente.objects.create(
            profissional=self.ana, nome='Paciente Ana', telefone='87988887776',
        )
        self.paciente_bruno = Paciente.objects.create(
            profissional=self.bruno, nome='Paciente Sigiloso', telefone='87988887777',
        )
        data_hora_bruno = (timezone.now() + timedelta(days=60)).replace(
            hour=20, minute=37, second=0, microsecond=0,
        )
        self.horario_bruno = Agenda.objects.create(
            profissional=self.bruno, data_hora=timezone.now() + datetime_.timedelta(days=60),
        )
        self.consulta_bruno = Consulta.objects.create(
            paciente=self.paciente_bruno, agenda=self.horario_bruno,
            data_hora=self.horario_bruno.data_hora,
        )

    def test_nao_le_dados_de_outro_profissional(self):
        for nome in ('index', 'agendaProfissional', 'cadastroConsulta',
                     'gerenciarHorarios', 'updatePerfilProfissional'):
            with self.subTest(nome=nome):
                response = self.client.get(reverse(nome))
                self.assertNotContains(response, 'Paciente Sigiloso')
                self.assertNotContains(response, 'bruno@example.com')

    def test_agenda_e_consultas_de_outro_profissional_nao_aparecem(self):
        semana = self.horario_bruno.data_hora.date().isoformat()
        response = self.client.get(
            reverse('agendaProfissional'),
            {'semana': semana},
        )

        self.assertEqual(response.context['profissional'], self.ana)
        self.assertNotIn(
            self.horario_bruno.pk,
            {horario.pk for horario in response.context['horarios']},
        )
        self.assertFalse(
            response.context['consultas']
            .filter(pk=self.consulta_bruno.pk)
            .exists()
        )

    def test_formulario_lista_apenas_pacientes_do_profissional_logado(self):
        response = self.client.get(reverse('cadastroConsulta'))
        pacientes = list(response.context['form'].fields['paciente'].queryset)

        self.assertEqual(pacientes, [self.paciente_ana])
        self.assertNotIn(self.paciente_bruno, pacientes)

    def test_perfil_exibido_e_o_do_profissional_logado(self):
        response = self.client.get(reverse('updatePerfilProfissional'))

        self.assertEqual(response.context['form'].instance, self.ana)
        self.assertContains(response, 'ana@example.com')
        self.assertNotContains(response, 'bruno@example.com')

    def test_dono_vem_da_sessao_e_ignora_id_enviado(self):
        self.client.post(reverse('cadastroPaciente'), {
            'nome': 'Novo', 'telefone': '87977776666', 'profissional': self.bruno.pk,
        })
        self.assertEqual(Paciente.objects.get(nome='Novo').profissional, self.ana)
        self.client.post(reverse('updatePerfilProfissional'), {
            'email': 'ana2@example.com', 'telefone': '1', 'profissional_id': self.bruno.pk,
        })
        self.bruno.refresh_from_db()
        self.assertEqual(self.bruno.email, 'bruno@example.com')


class GestaoObjetivosTests(TestCase):
    """US22: cadastro de objetivos terapêuticos e atualização de status."""

    def setUp(self):
        self.ana = criar_profissional('ana', '0211111')
        self.bruno = criar_profissional('bruno', '0222222')
        self.tratamento = self.criar_tratamento(self.ana)
        self.objetivo = self.criar_objetivo(self.tratamento, 'Reduzir ansiedade')
        self.tratamento_bruno = self.criar_tratamento(self.bruno)
        self.objetivo_bruno = self.criar_objetivo(self.tratamento_bruno, 'Objetivo sigiloso')
        self.client.force_login(self.ana.user)
        self.url = self.rota(self.tratamento)

    def criar_tratamento(self, profissional):
        paciente = Paciente.objects.create(
            profissional=profissional, nome=f'Paciente de {profissional.nome}',
            telefone='87988887777',
        )
        return Tratamento.objects.create(
            paciente=paciente, data_inicio=timezone.localdate(),
            frequencia=Tratamento.Frequencia.SEMANAL,
        )

    def criar_objetivo(self, tratamento, descricao):
        return ObjetivoTerapeutico.objects.create(tratamento=tratamento, descricao=descricao)

    def rota(self, tratamento):
        return reverse('cadastroGestaoObjetivo', args=[tratamento.pk])

    def mudar_status(self, objetivo_id, status='CONCLUIDO', versao=0, url=None):
        return self.client.post(url or self.url, {
            'acao': 'status', 'objetivo_id': objetivo_id,
            'status': status, 'versao': versao,
        })

    def assertIntacto(self, objetivo):
        objetivo.refresh_from_db()
        self.assertEqual(
            (objetivo.status, objetivo.versao),
            (ObjetivoTerapeutico.Status.PENDENTE, 0),
        )

    def test_exige_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(
            response, f"{reverse('login')}?next={self.url}",
        )

    def test_lista_somente_objetivos_do_tratamento_com_ids_unicos(self):
        segundo = self.criar_objetivo(self.tratamento, 'Melhorar o sono')
        response = self.client.get(self.url)
        self.assertContains(response, 'Reduzir ansiedade')
        self.assertContains(response, 'Melhorar o sono')
        self.assertNotContains(response, 'Objetivo sigiloso')
        for objetivo in (self.objetivo, segundo):
            self.assertContains(response, f'id="id_objetivo_{objetivo.pk}_status"', count=1)

    def test_cadastra_varios_objetivos_pendentes(self):
        for descricao in ('Primeiro novo', 'Segundo novo'):
            response = self.client.post(self.url, {'acao': 'cadastrar', 'descricao': descricao})
            self.assertRedirects(response, self.url)
        self.assertEqual(self.tratamento.objetivos.count(), 3)
        self.assertFalse(
            self.tratamento.objetivos.exclude(status=ObjetivoTerapeutico.Status.PENDENTE).exists()
        )

    def test_cadastro_ignora_tratamento_e_status_enviados(self):
        self.client.post(self.url, {
            'acao': 'cadastrar', 'descricao': 'Novo',
            'tratamento': self.tratamento_bruno.pk, 'status': 'CONCLUIDO',
        })
        novo = ObjetivoTerapeutico.objects.get(descricao='Novo')
        self.assertEqual(novo.tratamento, self.tratamento)
        self.assertEqual(novo.status, ObjetivoTerapeutico.Status.PENDENTE)

    def test_nao_cadastra_sem_descricao(self):
        response = self.client.post(self.url, {'acao': 'cadastrar', 'descricao': ' '})
        self.assertEqual(response.status_code, 200)
        self.assertIn('descricao', response.context['form_novo'].errors)
        self.assertEqual(self.tratamento.objetivos.count(), 1)

    def test_transicoes_livres_entre_os_status(self):
        for versao, status in enumerate(('ANDAMENTO', 'CONCLUIDO', 'PENDENTE')):
            with self.subTest(status=status):
                response = self.mudar_status(self.objetivo.pk, status, versao)
                self.assertRedirects(response, self.url)
                self.objetivo.refresh_from_db()
                self.assertEqual(
                    (self.objetivo.status, self.objetivo.versao), (status, versao + 1),
                )

    def test_status_invalido_e_rejeitado(self):
        response = self.mudar_status(self.objetivo.pk, 'XYZ')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'errorlist')
        self.assertIntacto(self.objetivo)

    def test_segunda_atualizacao_da_mesma_versao_e_rejeitada(self):
        self.mudar_status(self.objetivo.pk, 'CONCLUIDO')
        response = self.client.post(self.url, {
            'acao': 'status', 'objetivo_id': self.objetivo.pk,
            'status': 'ANDAMENTO', 'versao': 0,
        }, follow=True)
        self.assertContains(response, 'alterado em outro acesso')
        self.objetivo.refresh_from_db()
        self.assertEqual((self.objetivo.status, self.objetivo.versao), ('CONCLUIDO', 1))

    def test_objetivos_distintos_nao_se_bloqueiam(self):
        segundo = self.criar_objetivo(self.tratamento, 'Melhorar o sono')
        self.mudar_status(self.objetivo.pk)
        self.mudar_status(segundo.pk)
        segundo.refresh_from_db()
        self.assertEqual((segundo.status, segundo.versao), ('CONCLUIDO', 1))

    def test_tratamento_de_outro_profissional_responde_404(self):
        url = self.rota(self.tratamento_bruno)
        self.assertEqual(self.client.get(url).status_code, 404)
        response = self.client.post(url, {'acao': 'cadastrar', 'descricao': 'Invasão'})
        self.assertEqual(response.status_code, 404)
        response = self.mudar_status(self.objetivo_bruno.pk, url=url)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.tratamento_bruno.objetivos.count(), 1)
        self.assertIntacto(self.objetivo_bruno)

    def test_objetivo_de_outro_profissional_no_proprio_tratamento_responde_404(self):
        response = self.mudar_status(self.objetivo_bruno.pk)
        self.assertEqual(response.status_code, 404)
        self.assertIntacto(self.objetivo_bruno)

    def test_tratamento_inexistente_responde_404(self):
        url = reverse('cadastroGestaoObjetivo', args=[999999])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_entradas_adulteradas_nao_alteram_dados(self):
        for valor in ('', 'abc', '-1'):
            with self.subTest(objetivo_id=valor):
                self.assertEqual(self.mudar_status(valor).status_code, 400)
        self.assertEqual(self.mudar_status('9' * 30).status_code, 404)
        self.assertLess(self.mudar_status(self.objetivo.pk, versao='9' * 30).status_code, 500)
        self.assertEqual(self.client.post(self.url, {'acao': 'outra'}).status_code, 400)
        self.assertIntacto(self.objetivo)


class LinkHorarioOcupadoTests(TestCase):
    """Links dos horários ocupados da agenda para o tratamento do paciente."""

    def setUp(self):
        self.ana = criar_profissional('ana', '0211111')
        self.paciente = self.criar_paciente(self.ana)
        # Amanhã às 10h07: não colide com a grade e o horário seguinte fica no mesmo dia.
        self.quando = timezone.make_aware(datetime.combine(
            timezone.localdate() + timedelta(days=1), time(10, 7),
        ))
        self.horario = self.criar_horario(self.ana, self.quando)
        self.client.force_login(self.ana.user)

    def criar_paciente(self, profissional, nome='Paciente'):
        return Paciente.objects.create(
            profissional=profissional, nome=nome, telefone='87988887777',
        )

    def criar_horario(self, profissional, data_hora):
        return Agenda.objects.create(profissional=profissional, data_hora=data_hora)

    def criar_tratamento(self, paciente, dias_atras=0, ativo=True):
        return Tratamento.objects.create(
            paciente=paciente, ativo=ativo,
            frequencia=Tratamento.Frequencia.SEMANAL,
            data_inicio=timezone.localdate() - timedelta(days=dias_atras),
        )

    def agendar(self, paciente, horario=None, status=Consulta.Status.AGENDADA):
        horario = horario or self.horario
        return Consulta.objects.create(
            paciente=paciente, agenda=horario,
            data_hora=horario.data_hora, status=status,
        )

    def anotado(self, horario=None):
        return horarios_futuros(self.ana).get(pk=(horario or self.horario).pk)

    def pagina_da_semana(self):
        semana = timezone.localdate(self.quando).isoformat()
        return self.client.get(reverse('index'), {'semana': semana})

    def rota_objetivos(self, tratamento):
        return reverse('cadastroGestaoObjetivo', args=[tratamento.pk])

    def rota_cadastro(self, paciente):
        return f"{reverse('cadastroTratamento')}?paciente={paciente.pk}"

    def dados_tratamento(self, paciente):
        return {
            'paciente': paciente.pk,
            'frequencia': Tratamento.Frequencia.SEMANAL,
            'data_inicio': timezone.localdate().isoformat(),
        }

    def test_abre_o_tratamento_ativo_mais_recente(self):
        self.criar_tratamento(self.paciente, dias_atras=30)
        recente = self.criar_tratamento(self.paciente, dias_atras=1)
        self.criar_tratamento(self.paciente, ativo=False)
        self.agendar(self.paciente)
        url = self.rota_objetivos(recente)
        self.assertEqual(self.anotado().tratamento_ativo_id, recente.pk)
        self.assertContains(self.pagina_da_semana(), f'href="{url}"', count=1)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_consulta_realizada_tambem_tem_link(self):
        tratamento = self.criar_tratamento(self.paciente)
        self.agendar(self.paciente, status=Consulta.Status.REALIZADA)
        self.assertEqual(self.anotado().tratamento_ativo_id, tratamento.pk)

    def test_sem_tratamento_ativo_leva_ao_cadastro(self):
        self.criar_tratamento(self.paciente, ativo=False)
        self.agendar(self.paciente)
        self.assertTrue(self.anotado().reservado)
        self.assertIsNone(self.anotado().tratamento_ativo_id)
        response = self.pagina_da_semana()
        self.assertContains(response, f'href="{self.rota_cadastro(self.paciente)}"', count=1)
        self.assertNotContains(response, '/objetivos/')

    def test_horario_com_consulta_cancelada_fica_livre_e_sem_link(self):
        self.criar_tratamento(self.paciente)
        self.agendar(self.paciente, status=Consulta.Status.CANCELADA)
        self.assertFalse(self.anotado().reservado)
        self.assertIsNone(self.anotado().paciente_reservado_id)
        self.assertIsNone(self.anotado().tratamento_ativo_id)
        response = self.pagina_da_semana()
        self.assertNotContains(response, '/objetivos/')
        self.assertNotContains(response, '?paciente=')

    def test_ignora_o_paciente_que_cancelou(self):
        outro = self.criar_paciente(self.ana, 'Outro')
        self.criar_tratamento(self.paciente)
        self.agendar(self.paciente, status=Consulta.Status.CANCELADA)
        tratamento = self.criar_tratamento(outro, dias_atras=10)
        self.agendar(outro)
        self.assertEqual(self.anotado().paciente_reservado_id, outro.pk)
        self.assertEqual(self.anotado().tratamento_ativo_id, tratamento.pk)

    def test_cancelamento_vale_so_para_o_proprio_horario(self):
        tratamento = self.criar_tratamento(self.paciente)
        seguinte = self.criar_horario(self.ana, self.quando + timedelta(hours=1))
        self.agendar(self.paciente, status=Consulta.Status.CANCELADA)
        self.agendar(self.paciente, horario=seguinte)
        self.assertIsNone(self.anotado().tratamento_ativo_id)
        self.assertEqual(self.anotado(seguinte).tratamento_ativo_id, tratamento.pk)

    def test_cadastro_preseleciona_o_paciente(self):
        response = self.client.get(self.rota_cadastro(self.paciente))
        self.assertContains(response, f'<option value="{self.paciente.pk}" selected>')
        self.assertContains(response, 'Voltar à agenda')
        self.assertContains(response, '>Cadastrar</button>')

    def test_tratamento_cadastrado_vale_para_todas_as_sessoes(self):
        seguinte = self.criar_horario(self.ana, self.quando + timedelta(hours=1))
        self.agendar(self.paciente)
        self.agendar(self.paciente, horario=seguinte)
        url = self.rota_cadastro(self.paciente)
        self.assertContains(self.pagina_da_semana(), f'href="{url}"', count=2)
        self.client.post(url, self.dados_tratamento(self.paciente))
        destino = self.rota_objetivos(Tratamento.objects.get())
        response = self.pagina_da_semana()
        self.assertContains(response, f'href="{destino}"', count=2)
        self.assertNotContains(response, '?paciente=')

    def test_nao_usa_dados_de_outro_profissional(self):
        bruno = criar_profissional('bruno', '0222222')
        alheio = self.criar_paciente(bruno, 'Paciente Sigiloso')
        tratamento_alheio = self.criar_tratamento(alheio)
        self.agendar(alheio, horario=self.criar_horario(bruno, self.quando))
        self.agendar(self.paciente)
        self.assertEqual(self.anotado().paciente_reservado_id, self.paciente.pk)
        self.assertIsNone(self.anotado().tratamento_ativo_id)
        response = self.pagina_da_semana()
        self.assertNotContains(response, self.rota_objetivos(tratamento_alheio))
        self.assertNotContains(response, f'?paciente={alheio.pk}"')

    def test_parametro_alheio_ou_invalido_nao_seleciona_nem_cadastra(self):
        bruno = criar_profissional('bruno', '0222222')
        alheio = self.criar_paciente(bruno, 'Paciente Sigiloso')
        base = reverse('cadastroTratamento')
        for valor in (alheio.pk, 'abc', '', '9' * 30):
            with self.subTest(paciente=valor):
                response = self.client.get(base, {'paciente': valor})
                self.assertNotContains(response, 'Paciente Sigiloso')
                self.assertNotContains(response, f'<option value="{self.paciente.pk}" selected>')
        response = self.client.post(
            self.rota_cadastro(alheio), self.dados_tratamento(alheio),
        )
        self.assertIn('paciente', response.context['form'].errors)
        self.assertFalse(Tratamento.objects.exists())


class PacienteOpcionaisTests(TestCase):
    def test_somente_nome_e_telefone(self):
        profissional = criar_profissional('ana', '0211111')
        self.client.force_login(profissional.user)
        response = self.client.post(
            reverse('cadastroPaciente'), {'nome': 'P', 'telefone': '(87) 99999-9999'},
        )
        self.assertRedirects(response, reverse('cadastroPaciente'))
        paciente = Paciente.objects.get()
        self.assertEqual((paciente.cpf, paciente.email, paciente.data_nascimento), ('', '', None))

    def test_telefone_e_nascimento_invalidos(self):
        for telefone in ('abc', '()-', '123'):
            with self.subTest(telefone=telefone):
                form = PacienteFormCadastro({'nome': 'P', 'telefone': telefone})
                self.assertFalse(form.is_valid())
                self.assertIn('telefone', form.errors)
        form = PacienteFormCadastro({
            'nome': 'P', 'telefone': '87999999999',
            'data_nascimento': timezone.localdate() + datetime_.timedelta(days=1),
        })
        self.assertFalse(form.is_valid())
        self.assertIn('data_nascimento', form.errors)


class PacienteFormUpdateTests(TestCase):
    def setUp(self):
        self.profissional = criar_profissional('ana', '0211111')
        self.paciente = Paciente.objects.create(
            profissional=self.profissional,
            nome='Paciente inicial',
            telefone='87999990001',
        )

    def dados_validos(self, **extras):
        return {
            'data_nascimento': '2000-05-10',
            'cpf': '',
            'nome': 'Paciente atualizado',
            'telefone': '(87) 98888-7777',
            'email': 'PACIENTE@EXAMPLE.COM',
            **extras,
        }

    def test_atualiza_instancia_e_normaliza_dados(self):
        form = PacienteFormUpdate(
            self.dados_validos(),
            instance=self.paciente,
        )

        self.assertTrue(form.is_valid(), form.errors)
        paciente = form.save()

        self.assertEqual(paciente.pk, self.paciente.pk)
        paciente.refresh_from_db()
        self.assertEqual(paciente.nome, 'Paciente atualizado')
        self.assertEqual(paciente.telefone, '87988887777')
        self.assertEqual(paciente.email, 'paciente@example.com')

    def test_email_opcional_vazio_e_aceito_com_outro_paciente_sem_email(self):
        Paciente.objects.create(
            profissional=self.profissional,
            nome='Outro paciente',
            telefone='87999990002',
        )
        form = PacienteFormUpdate(
            self.dados_validos(email=''),
            instance=self.paciente,
        )

        self.assertTrue(form.is_valid(), form.errors)


class PacienteUpdateViewTests(TestCase):
    def setUp(self):
        self.profissional = criar_profissional('ana', '0211111')
        self.outro_profissional = criar_profissional('bruno', '0222222')
        self.paciente = Paciente.objects.create(
            profissional=self.profissional,
            nome='Paciente inicial',
            telefone='87999990001',
        )
        self.paciente_de_outro_profissional = Paciente.objects.create(
            profissional=self.outro_profissional,
            nome='Paciente de outro profissional',
            telefone='87999990002',
        )
        self.client.force_login(self.profissional.user)

    def url(self, paciente=None):
        paciente = paciente or self.paciente
        return reverse('pacienteUpdate', args=[paciente.pk])

    def dados_validos(self, **extras):
        return {
            'data_nascimento': '2000-05-10',
            'cpf': '',
            'nome': 'Paciente atualizado',
            'telefone': '(87) 98888-7777',
            'email': 'paciente@example.com',
            **extras,
        }

    def test_get_carrega_paciente_no_formulario(self):
        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['form'].instance.pk,
            self.paciente.pk,
        )
        self.assertEqual(response.context['form']['nome'].value(), 'Paciente inicial')

    def test_post_atualiza_o_paciente_existente(self):
        response = self.client.post(self.url(), self.dados_validos())

        self.assertRedirects(response, reverse('cadastroPaciente'))
        self.assertEqual(Paciente.objects.count(), 2)
        self.paciente.refresh_from_db()
        self.assertEqual(self.paciente.nome, 'Paciente atualizado')
        self.assertEqual(self.paciente.telefone, '87988887777')
        self.assertEqual(self.paciente.profissional, self.profissional)

    def test_post_invalido_nao_altera_o_paciente(self):
        response = self.client.post(
            self.url(),
            self.dados_validos(telefone='inválido'),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn('telefone', response.context['form'].errors)
        self.paciente.refresh_from_db()
        self.assertEqual(self.paciente.nome, 'Paciente inicial')

    def test_nao_acessa_paciente_de_outro_profissional(self):
        response = self.client.get(self.url(self.paciente_de_outro_profissional))

        self.assertEqual(response.status_code, 404)

    def test_acesso_sem_login_redireciona_para_login(self):
        self.client.logout()

        response = self.client.get(self.url())

        self.assertRedirects(
            response,
            f"{reverse('login')}?next={self.url()}",
        )


class CargaDeDadosTests(TestCase):
    def test_comandos_de_carga_podem_ser_repetidos(self):
        call_command('popular_banco', profissionais=2, stdout=StringIO())
        argumentos = {'profissionais': 2, 'pacientes': 5, 'consultas': 5, 'tratamentos': 3}
        call_command('seed_fake_data', stdout=StringIO(), **argumentos)
        call_command('seed_fake_data', clear=True, stdout=StringIO(), **argumentos)
        self.assertEqual(Profissional.objects.count(), 2)
        self.assertEqual(get_user_model().objects.count(), 2)
        for profissional in Profissional.objects.all():
            self.assertFalse(profissional.user.has_usable_password())


# ---------- Concorrência real (somente PostgreSQL) ----------

def executar_em_paralelo(funcoes):
    """Dispara as funções ao mesmo tempo; devolve o resultado ou a exceção de cada uma."""
    barreira = threading.Barrier(len(funcoes))
    resultados = [None] * len(funcoes)

    def rodar(indice, funcao):
        try:
            barreira.wait(timeout=10)
            resultados[indice] = funcao()
        except Exception as exc:  # o teste inspeciona o tipo da exceção
            resultados[indice] = exc
        finally:
            connection.close()

    threads = [
        threading.Thread(target=rodar, args=(i, f)) for i, f in enumerate(funcoes)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return resultados


@skipUnlessDBFeature('has_select_for_update')
class AgendamentoConcorrenteTests(TransactionTestCase):
    """Em SQLite (sem SELECT ... FOR UPDATE) esta classe é pulada."""

    def setUp(self):
        self.profissional = criar_profissional('ana', '0211111')
        self.horario = Agenda.objects.create(
            profissional=self.profissional,
            data_hora=timezone.now() + timedelta(days=2),
        )

    def ativas(self):
        return Consulta.objects.filter(agenda=self.horario).exclude(
            status=Consulta.Status.CANCELADA
        )

    def test_requisicoes_simultaneas_criam_exatamente_uma_consulta(self):
        pacientes = [
            Paciente.objects.create(
                profissional=self.profissional, nome=f'P{i}', telefone=str(100 + i)
            )
            for i in range(5)
        ]
        resultados = executar_em_paralelo([
            (lambda p=p: agendar_consulta(
                profissional=self.profissional, paciente=p, horario=self.horario,
            ))
            for p in pacientes
        ])
        sucessos = [r for r in resultados if isinstance(r, Consulta)]
        conflitos = [r for r in resultados if isinstance(r, ConflitoAgendamento)]
        self.assertEqual(len(sucessos), 1, resultados)
        self.assertEqual(len(conflitos), 4, resultados)
        self.assertEqual(self.ativas().count(), 1)
        self.assertEqual(OutboxEvent.objects.count(), 1)

    def test_mesma_chave_simultanea_devolve_a_mesma_consulta(self):
        paciente = Paciente.objects.create(
            profissional=self.profissional, nome='P', telefone='123',
        )
        chave = str(uuid4())
        resultados = executar_em_paralelo([
            (lambda: agendar_consulta(
                profissional=self.profissional, paciente=paciente,
                horario=self.horario, chave_idempotencia=chave,
            ))
            for _ in range(2)
        ])
        self.assertTrue(all(isinstance(r, Consulta) for r in resultados), resultados)
        self.assertEqual(resultados[0].pk, resultados[1].pk)
        self.assertEqual(self.ativas().count(), 1)
        self.assertEqual(OutboxEvent.objects.count(), 1)
        self.assertEqual(RequisicaoIdempotente.objects.count(), 1)

class ListarPacientesTests(TestCase):

    def setUp(self):
        self.ana = criar_profissional("ana", "0211111")
        self.bruno = criar_profissional("bruno", "0222222")

        self.client.force_login(self.ana.user)

        self.paciente_ana = Paciente.objects.create(
            profissional=self.ana,
            nome="Maria Oliveira",
            telefone="87999990001",
        )

        self.paciente_ana2 = Paciente.objects.create(
            profissional=self.ana,
            nome="João Santos",
            telefone="87999990002",
        )

        self.paciente_bruno = Paciente.objects.create(
            profissional=self.bruno,
            nome="Maria Sigilosa",
            telefone="87999990003",
        )

    def criar_tratamento(self, paciente, ativo=True):
        return Tratamento.objects.create(
            paciente=paciente,
            data_inicio=timezone.localdate(),
            frequencia=Tratamento.Frequencia.SEMANAL,
            ativo=ativo,
        )

    def acessar_lista(self, params=None):
        return self.client.get(
            reverse("listarPacientes"),
            params or {},
        )

    def test_lista_apresenta_apenas_pacientes_do_profissional(self):
        response = self.acessar_lista()

        self.assertEqual(response.status_code, 200)

        pacientes = list(response.context["pagina"].object_list)

        self.assertEqual(
            {p.pk for p in pacientes},
            {self.paciente_ana.pk, self.paciente_ana2.pk},
        )

        self.assertNotContains(response, "Maria Sigilosa")

    def test_busca_parcial_sem_diferenciar_maiusculas(self):
        response = self.acessar_lista({"q": "MARIA"})

        pacientes = list(response.context["pagina"].object_list)

        self.assertEqual(
            [p.pk for p in pacientes],
            [self.paciente_ana.pk],
        )

    def test_filtra_pacientes_com_tratamento_ativo(self):
        self.criar_tratamento(self.paciente_ana, ativo=True)
        self.criar_tratamento(self.paciente_ana2, ativo=False)

        response = self.acessar_lista({
            "tratamento_ativo": "true",
        })

        pacientes = list(response.context["pagina"].object_list)

        self.assertEqual(
            [p.pk for p in pacientes],
            [self.paciente_ana.pk],
        )

    def test_filtra_pacientes_sem_tratamento_ativo(self):
        self.criar_tratamento(self.paciente_ana, ativo=False)

        response = self.acessar_lista({
            "tratamento_ativo": "false",
        })

        pacientes = list(response.context["pagina"].object_list)

        self.assertEqual(
            {p.pk for p in pacientes},
            {self.paciente_ana.pk, self.paciente_ana2.pk},
        )

    def test_paciente_com_varios_tratamentos_ativos_aparece_uma_vez(self):
        self.criar_tratamento(self.paciente_ana, ativo=True)
        self.criar_tratamento(self.paciente_ana, ativo=True)

        response = self.acessar_lista({
            "tratamento_ativo": "true",
        })

        pacientes = list(response.context["pagina"].object_list)

        self.assertEqual(
            [p.pk for p in pacientes],
            [self.paciente_ana.pk],
        )

    def test_busca_sem_resultados_retorna_lista_vazia(self):
        response = self.acessar_lista({
            "q": "Paciente inexistente",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["pagina"].paginator.count,
            0,
        )

    def test_acesso_sem_login_redireciona(self):
        self.client.logout()

        response = self.acessar_lista()

        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('listarPacientes')}",
        )
    def test_paginacao_e_ordenacao_deterministica(self):
        
        for i in range(12):
            Paciente.objects.create(
                profissional=self.ana,
                nome=f"Paciente {i:02d}",
                telefone=f"8798888{i:04d}",
            )

        primeira_pagina = self.acessar_lista({"page": 1})
        segunda_pagina = self.acessar_lista({"page": 2})

        self.assertEqual(primeira_pagina.status_code, 200)
        self.assertEqual(segunda_pagina.status_code, 200)

        self.assertEqual(primeira_pagina.context["pagina"].number, 1)
        self.assertEqual(segunda_pagina.context["pagina"].number, 2)

        self.assertEqual(
            primeira_pagina.context["pagina"].paginator.per_page,
            10,
        )

        nomes = [
            paciente.nome
            for paciente in primeira_pagina.context["pagina"].object_list
        ]

        self.assertEqual(nomes, sorted(nomes))


class RemarcacaoTests(TestCase):
    def setUp(self):
        relogio = patch('django.utils.timezone.now', return_value=timezone.make_aware(
            datetime_.datetime(2026, 10, 26, 7)
        ))
        relogio.start()
        self.addCleanup(relogio.stop)
        self.profissional = criar_profissional('ana', '0211111')
        self.outro = criar_profissional('bruno', '0222222')
        self.client.force_login(self.profissional.user)
        self.paciente = Paciente.objects.create(
            profissional=self.profissional, nome='Cliente', telefone='333',
        )
        self.antigo = self.criar_horario(dia=27, hora=8)
        self.novo = self.criar_horario(dia=28, hora=9)
        self.consulta = agendar_consulta(
            profissional=self.profissional, paciente=self.paciente, horario=self.antigo,
        )
        self.url = reverse('remarcacaoConsulta', args=[self.consulta.pk])

    def criar_horario(self, dia, hora, profissional=None):
        return Agenda.objects.create(
            profissional=profissional or self.profissional,
            data_hora=timezone.make_aware(datetime_.datetime(2026, 10, dia, hora)),
        )

    def remarcar(self, horario=None, versao=0):
        return remarcar_consulta(
            profissional=self.profissional, consulta_id=self.consulta.pk,
            horario=horario or self.novo, versao=versao,
        )

    def ocupar(self, horario):
        paciente = Paciente.objects.create(
            profissional=horario.profissional, nome='Segundo', telefone='555',
        )
        return agendar_consulta(
            profissional=horario.profissional, paciente=paciente, horario=horario,
        )

    def assert_sem_alteracao(self):
        self.consulta.refresh_from_db()
        self.assertEqual(self.consulta.agenda, self.antigo)
        self.assertEqual(self.consulta.data_hora, self.antigo.data_hora)
        self.assertEqual(self.consulta.versao, 0)
        self.assertFalse(
            OutboxEvent.objects.filter(tipo=OutboxEvent.Tipo.UPDATE_EVENT).exists()
        )

    def test_move_a_mesma_consulta_e_libera_o_horario_antigo(self):
        google_event_id = self.consulta.google_event_id
        Consulta.objects.filter(pk=self.consulta.pk).update(
            google_sync_status=Consulta.SyncStatusGoogleCalendar.SINCRONIZADO
        )

        remarcada = self.remarcar()

        self.assertEqual(remarcada.pk, self.consulta.pk)
        self.assertEqual(Consulta.objects.count(), 1)
        self.assertEqual(remarcada.agenda, self.novo)
        self.assertEqual(remarcada.data_hora, self.novo.data_hora)
        self.assertEqual(remarcada.status, Consulta.Status.AGENDADA)
        self.assertEqual(remarcada.versao, 1)
        self.assertEqual(remarcada.google_event_id, google_event_id)
        self.assertEqual(
            remarcada.google_sync_status, Consulta.SyncStatusGoogleCalendar.PENDENTE
        )
        self.assertFalse(self.antigo.ocupado)
        self.assertTrue(self.novo.ocupado)
        self.ocupar(self.antigo)

    def test_grava_um_evento_de_atualizacao_por_versao(self):
        self.remarcar()
        self.remarcar(horario=self.antigo, versao=1)

        eventos = OutboxEvent.objects.filter(
            tipo=OutboxEvent.Tipo.UPDATE_EVENT
        ).order_by('versao')
        self.assertEqual([evento.versao for evento in eventos], [1, 2])
        for evento in eventos:
            self.assertEqual(evento.status, OutboxEvent.Status.PENDENTE)
            self.assertEqual(
                evento.payload, {'google_event_id': self.consulta.google_event_id}
            )

    def test_banco_impede_dois_eventos_de_atualizacao_na_mesma_versao(self):
        self.remarcar()
        with self.assertRaises(IntegrityError), transaction.atomic():
            OutboxEvent.objects.create(
                tipo=OutboxEvent.Tipo.UPDATE_EVENT, consulta=self.consulta, versao=1,
            )

    def test_destino_ocupado_levanta_conflito(self):
        self.ocupar(self.novo)
        with self.assertRaises(ConflitoAgendamento):
            self.remarcar()
        self.assert_sem_alteracao()

    def test_destino_com_consulta_cancelada_e_aceito(self):
        cancelada = self.ocupar(self.novo)
        cancelada.status = Consulta.Status.CANCELADA
        cancelada.save()
        self.assertEqual(self.remarcar().agenda, self.novo)

    def test_corrida_barrada_pelo_banco_vira_conflito(self):
        # A checagem por data/hora não vê o vínculo; o índice parcial barra.
        concorrente = self.ocupar(self.criar_horario(dia=29, hora=10))
        Consulta.objects.filter(pk=concorrente.pk).update(agenda=self.novo)
        with self.assertRaises(ConflitoAgendamento):
            self.remarcar()
        self.assert_sem_alteracao()

    def test_rejeita_horario_de_outro_profissional(self):
        externo = self.criar_horario(dia=28, hora=10, profissional=self.outro)
        with self.assertRaises(ValidationError):
            self.remarcar(horario=externo)
        self.assert_sem_alteracao()

    def test_servico_rejeita_consulta_de_outro_profissional(self):
        externo = self.criar_horario(dia=28, hora=10, profissional=self.outro)
        with self.assertRaises(ValidationError):
            remarcar_consulta(
                profissional=self.outro, consulta_id=self.consulta.pk,
                horario=externo, versao=0,
            )
        self.assert_sem_alteracao()

    def test_rejeita_horario_passado(self):
        passado = self.criar_horario(dia=23, hora=9)
        with self.assertRaises(ValidationError):
            self.remarcar(horario=passado)
        self.assert_sem_alteracao()

    def test_somente_consulta_agendada_pode_ser_remarcada(self):
        for situacao in (Consulta.Status.REALIZADA, Consulta.Status.CANCELADA):
            with self.subTest(situacao=situacao):
                Consulta.objects.filter(pk=self.consulta.pk).update(status=situacao)
                with self.assertRaises(ValidationError):
                    self.remarcar()
                self.assert_sem_alteracao()
                response = self.client.post(
                    self.url, {'agenda': self.novo.pk, 'versao': 0}
                )
                self.assertRedirects(response, reverse('agendaProfissional'))
                self.assert_sem_alteracao()

    def test_versao_desatualizada_e_rejeitada(self):
        self.remarcar()
        terceiro = self.criar_horario(dia=29, hora=10)
        with self.assertRaises(ConsultaDesatualizada):
            self.remarcar(horario=terceiro, versao=0)
        self.consulta.refresh_from_db()
        self.assertEqual(self.consulta.agenda, self.novo)

    def test_repetir_a_mesma_remarcacao_nao_duplica_evento(self):
        self.remarcar()
        self.assertEqual(self.remarcar(versao=0).versao, 1)
        self.assertEqual(
            OutboxEvent.objects.filter(tipo=OutboxEvent.Tipo.UPDATE_EVENT).count(), 1
        )

    def test_falha_ao_gravar_outbox_desfaz_a_remarcacao(self):
        with patch.object(OutboxEvent, 'save', side_effect=RuntimeError('falha')):
            with self.assertRaises(RuntimeError):
                self.remarcar()
        self.assert_sem_alteracao()

    def test_consulta_legada_ganha_horario_e_google_event_id(self):
        Consulta.objects.filter(pk=self.consulta.pk).update(
            agenda=None, google_event_id=''
        )
        remarcada = self.remarcar()
        self.assertEqual(remarcada.agenda, self.novo)
        self.assertEqual(remarcada.google_event_id, google_event_id_para(remarcada.pk))

    def test_tela_mostra_horario_atual_e_somente_horarios_livres(self):
        response = self.client.get(self.url)
        self.assertContains(response, '27/10/2026 08:00')
        opcoes = response.context['form'].fields['agenda'].queryset
        self.assertIn(self.novo, opcoes)
        self.assertNotIn(self.antigo, opcoes)
        self.assertEqual(response.context['form']['versao'].value(), 0)

    def test_view_remarca_e_abre_a_semana_do_novo_horario(self):
        response = self.client.post(self.url, {'agenda': self.novo.pk, 'versao': 0})
        self.assertRedirects(
            response, f'{reverse("agendaProfissional")}?semana=2026-10-28'
        )
        self.consulta.refresh_from_db()
        self.assertEqual(self.consulta.agenda, self.novo)

    def test_view_reenvio_nao_altera_de_novo(self):
        dados = {'agenda': self.novo.pk, 'versao': 0}
        self.client.post(self.url, dados)
        response = self.client.post(self.url, dados)
        self.assertRedirects(response, reverse('agendaProfissional'))
        self.consulta.refresh_from_db()
        self.assertEqual(self.consulta.versao, 1)

    def test_view_nao_aceita_destino_ocupado(self):
        self.ocupar(self.novo)
        response = self.client.post(self.url, {'agenda': self.novo.pk, 'versao': 0})
        self.assertContains(response, 'Este horário não está disponível')
        self.assert_sem_alteracao()

    def test_view_responde_409_quando_o_destino_e_tomado_durante_o_envio(self):
        with patch(
            'agenda.views.remarcar_consulta',
            side_effect=ConflitoAgendamento('Este horário já está ocupado.'),
        ):
            response = self.client.post(
                self.url, {'agenda': self.novo.pk, 'versao': 0}
            )
        self.assertContains(response, 'já está ocupado', status_code=409)

    def test_view_com_versao_desatualizada_recarrega_a_tela(self):
        self.remarcar()
        terceiro = self.criar_horario(dia=29, hora=10)
        response = self.client.post(
            self.url, {'agenda': terceiro.pk, 'versao': 0}, follow=True
        )
        self.assertRedirects(response, self.url)
        self.assertContains(response, 'alterada em outro acesso')
        self.assertEqual(response.context['form']['versao'].value(), 1)

    def test_view_consulta_alheia_ou_inexistente_responde_404(self):
        self.client.force_login(self.outro.user)
        inexistente = reverse('remarcacaoConsulta', args=[999999])
        for url in (self.url, inexistente):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
                response = self.client.post(url, {'agenda': self.novo.pk, 'versao': 0})
                self.assertEqual(response.status_code, 404)
        self.assert_sem_alteracao()

    def test_view_exige_login(self):
        self.client.logout()
        response = self.client.post(self.url, {'agenda': self.novo.pk, 'versao': 0})
        self.assertRedirects(response, f'{reverse("login")}?next={self.url}')
        self.assert_sem_alteracao()

    def test_agenda_oferece_remarcar_apenas_para_consulta_agendada(self):
        agenda = f'{reverse("agendaProfissional")}?semana=2026-10-27'
        self.assertContains(self.client.get(agenda), self.url)
        Consulta.objects.filter(pk=self.consulta.pk).update(
            status=Consulta.Status.REALIZADA
        )
        self.assertNotContains(self.client.get(agenda), self.url)


@skipUnlessDBFeature('has_select_for_update')
class RemarcacaoConcorrenteTests(TransactionTestCase):
    """Em SQLite (sem SELECT ... FOR UPDATE) esta classe é pulada."""

    def test_remarcacoes_simultaneas_para_o_mesmo_destino(self):
        profissional = criar_profissional('ana', '0211111')
        horarios = [
            Agenda.objects.create(
                profissional=profissional,
                data_hora=timezone.now() + timedelta(days=dias),
            )
            for dias in (2, 3, 4)
        ]
        destino = horarios.pop()
        consultas = [
            agendar_consulta(
                profissional=profissional, horario=horario,
                paciente=Paciente.objects.create(
                    profissional=profissional, nome=f'P{i}', telefone=str(100 + i)
                ),
            )
            for i, horario in enumerate(horarios)
        ]
        resultados = executar_em_paralelo([
            (lambda c=c: remarcar_consulta(
                profissional=profissional, consulta_id=c.pk,
                horario=destino, versao=0,
            ))
            for c in consultas
        ])
        sucessos = [r for r in resultados if isinstance(r, Consulta)]
        conflitos = [r for r in resultados if isinstance(r, ConflitoAgendamento)]
        self.assertEqual(len(sucessos), 1, resultados)
        self.assertEqual(len(conflitos), 1, resultados)
        self.assertEqual(Consulta.objects.filter(agenda=destino).count(), 1)
        self.assertEqual(
            OutboxEvent.objects.filter(tipo=OutboxEvent.Tipo.UPDATE_EVENT).count(), 1
        )


class CancelamentoOutboxTests(TestCase):
    def setUp(self):
        relogio = patch('django.utils.timezone.now', return_value=timezone.make_aware(
            datetime_.datetime(2026, 10, 26, 7)
        ))
        relogio.start()
        self.addCleanup(relogio.stop)
        self.profissional = criar_profissional('ana', '0211111')
        self.outro = criar_profissional('bruno', '0222222')
        self.client.force_login(self.profissional.user)
        self.paciente = Paciente.objects.create(
            profissional=self.profissional, nome='Cliente', telefone='333',
        )
        self.horario = self.criar_horario(dia=27)
        self.consulta = agendar_consulta(
            profissional=self.profissional, paciente=self.paciente,
            horario=self.horario,
        )
        self.url = reverse('cancelamentoConsulta', args=[self.consulta.pk])

    def criar_horario(self, dia):
        return Agenda.objects.create(
            profissional=self.profissional,
            data_hora=timezone.make_aware(datetime_.datetime(2026, 10, dia, 8)),
        )

    def cancelar(self, profissional=None):
        return cancelar_consulta(
            profissional=profissional or self.profissional,
            consulta_id=self.consulta.pk,
        )

    def marcar_criacao(self, **campos):
        OutboxEvent.objects.filter(tipo=OutboxEvent.Tipo.CREATE_EVENT).update(**campos)

    def eventos(self):
        return [
            (evento.tipo, evento.status, evento.versao)
            for evento in self.consulta.outbox.order_by('pk')
        ]

    def test_criacao_nunca_enviada_e_exclusao_se_anulam(self):
        self.assertTrue(self.cancelar())

        self.consulta.refresh_from_db()
        self.assertEqual(self.consulta.status, Consulta.Status.CANCELADA)
        self.assertEqual(self.consulta.versao, 1)
        self.assertEqual(
            self.consulta.google_sync_status,
            Consulta.SyncStatusGoogleCalendar.SINCRONIZADO,
        )
        self.assertFalse(self.horario.ocupado)
        self.assertEqual(self.eventos(), [('CREATE_EVENT', 'ANULADO', 0)])

    def test_evento_ja_criado_no_google_gera_exclusao(self):
        self.marcar_criacao(status=OutboxEvent.Status.PROCESSADO, tentativas=1)

        self.cancelar()

        self.assertEqual(self.eventos(), [
            ('CREATE_EVENT', 'PROCESSADO', 0), ('DELETE_EVENT', 'PENDENTE', 1),
        ])
        exclusao = self.consulta.outbox.get(tipo=OutboxEvent.Tipo.DELETE_EVENT)
        self.consulta.refresh_from_db()
        self.assertEqual(
            exclusao.payload, {'google_event_id': self.consulta.google_event_id}
        )
        self.assertEqual(
            self.consulta.google_sync_status,
            Consulta.SyncStatusGoogleCalendar.PENDENTE,
        )

    def test_criacao_ja_tentada_e_anulada_mas_gera_exclusao(self):
        # A tentativa pode ter chegado ao Google antes de falhar.
        self.marcar_criacao(tentativas=1)
        self.cancelar()
        self.assertEqual(self.eventos(), [
            ('CREATE_EVENT', 'ANULADO', 0), ('DELETE_EVENT', 'PENDENTE', 1),
        ])

    def test_criacao_com_falha_definitiva_gera_exclusao(self):
        self.marcar_criacao(status=OutboxEvent.Status.FALHA, tentativas=5)
        self.cancelar()
        self.assertEqual(self.eventos(), [
            ('CREATE_EVENT', 'FALHA', 0), ('DELETE_EVENT', 'PENDENTE', 1),
        ])

    def test_remarcacao_pendente_e_anulada(self):
        self.marcar_criacao(status=OutboxEvent.Status.PROCESSADO, tentativas=1)
        remarcar_consulta(
            profissional=self.profissional, consulta_id=self.consulta.pk,
            horario=self.criar_horario(dia=28), versao=0,
        )

        self.cancelar()

        self.assertEqual(self.eventos(), [
            ('CREATE_EVENT', 'PROCESSADO', 0),
            ('UPDATE_EVENT', 'ANULADO', 1),
            ('DELETE_EVENT', 'PENDENTE', 2),
        ])

    def test_remarcada_e_nunca_enviada_nao_gera_exclusao(self):
        remarcar_consulta(
            profissional=self.profissional, consulta_id=self.consulta.pk,
            horario=self.criar_horario(dia=28), versao=0,
        )
        self.cancelar()
        self.assertEqual(self.eventos(), [
            ('CREATE_EVENT', 'ANULADO', 0), ('UPDATE_EVENT', 'ANULADO', 1),
        ])

    def test_cancelamento_repetido_nao_altera_nada(self):
        self.marcar_criacao(status=OutboxEvent.Status.PROCESSADO, tentativas=1)
        self.assertTrue(self.cancelar())
        antes = self.eventos()

        self.assertFalse(self.cancelar())

        self.assertEqual(self.eventos(), antes)
        self.consulta.refresh_from_db()
        self.assertEqual(self.consulta.versao, 1)

    def test_cancelar_de_novo_consulta_reativada_gera_nova_exclusao(self):
        self.marcar_criacao(status=OutboxEvent.Status.PROCESSADO, tentativas=1)
        self.cancelar()
        Consulta.objects.filter(pk=self.consulta.pk).update(
            status=Consulta.Status.AGENDADA
        )

        self.assertTrue(self.cancelar())

        exclusoes = self.consulta.outbox.filter(tipo=OutboxEvent.Tipo.DELETE_EVENT)
        self.assertEqual(sorted(e.versao for e in exclusoes), [1, 2])

    def test_consulta_realizada_nao_e_cancelada(self):
        Consulta.objects.filter(pk=self.consulta.pk).update(
            status=Consulta.Status.REALIZADA
        )
        with self.assertRaises(ValidationError):
            self.cancelar()
        self.assertEqual(self.eventos(), [('CREATE_EVENT', 'PENDENTE', 0)])

    def test_servico_rejeita_consulta_de_outro_profissional(self):
        with self.assertRaises(ValidationError):
            self.cancelar(profissional=self.outro)
        self.consulta.refresh_from_db()
        self.assertEqual(self.consulta.status, Consulta.Status.AGENDADA)

    def test_consulta_legada_sem_evento_no_google_nao_gera_exclusao(self):
        self.consulta.outbox.all().delete()
        Consulta.objects.filter(pk=self.consulta.pk).update(google_event_id='')
        self.cancelar()
        self.assertEqual(self.eventos(), [])

    def test_consulta_com_id_do_google_e_sem_historico_gera_exclusao(self):
        self.consulta.outbox.all().delete()
        self.cancelar()
        self.assertEqual(self.eventos(), [('DELETE_EVENT', 'PENDENTE', 1)])

    def test_falha_ao_gravar_outbox_desfaz_o_cancelamento(self):
        self.marcar_criacao(status=OutboxEvent.Status.PROCESSADO, tentativas=1)
        with patch.object(OutboxEvent, 'save', side_effect=RuntimeError('falha')):
            with self.assertRaises(RuntimeError):
                self.cancelar()
        self.consulta.refresh_from_db()
        self.assertEqual(self.consulta.status, Consulta.Status.AGENDADA)
        self.assertEqual(self.consulta.versao, 0)
        self.assertTrue(self.horario.ocupado)

    def test_consulta_cancelada_nao_pode_ser_remarcada(self):
        destino = self.criar_horario(dia=28)
        self.cancelar()
        with self.assertRaises(ValidationError):
            remarcar_consulta(
                profissional=self.profissional, consulta_id=self.consulta.pk,
                horario=destino, versao=0,
            )

    def test_view_volta_para_a_semana_informada(self):
        response = self.client.post(self.url, {'semana': '2026-10-26'})
        self.assertRedirects(
            response, f'{reverse("agendaProfissional")}?semana=2026-10-26'
        )

    def test_view_ignora_semana_invalida(self):
        response = self.client.post(self.url, {'semana': 'https://example.com'})
        self.assertRedirects(response, reverse('agendaProfissional'))

    def test_agenda_mostra_botao_apenas_para_consulta_agendada(self):
        agenda = f'{reverse("agendaProfissional")}?semana=2026-10-27'
        self.assertContains(self.client.get(agenda), f'action="{self.url}"')
        self.cancelar()
        self.assertNotContains(self.client.get(agenda), self.url)


class ExclusaoPacienteTests(TestCase):
    def setUp(self):
        self.ana = criar_profissional('ana', '0211111')
        self.bruno = criar_profissional('bruno', '0222222')
        self.paciente = Paciente.objects.create(
            profissional=self.ana, nome='Carla', telefone='87999990001',
        )
        self.alheio = Paciente.objects.create(
            profissional=self.bruno, nome='Davi', telefone='87999990002',
        )
        self.client.force_login(self.ana.user)

    def agendar(self):
        horario = horarios_padrao(self.ana).order_by('data_hora').first()
        return agendar_consulta(
            profissional=self.ana, paciente=self.paciente, horario=horario,
        )

    def tratamento(self):
        return Tratamento.objects.create(
            paciente=self.paciente, data_inicio=timezone.localdate(),
            frequencia=Tratamento.Frequencia.SEMANAL,
        )

    def excluir(self):
        return self.client.post(
            reverse('exclusaoPaciente', args=[self.paciente.pk])
        )

    def existe(self):
        return Paciente.objects.filter(pk=self.paciente.pk).exists()

    def exclusoes(self):
        return OutboxEvent.objects.filter(tipo=OutboxEvent.Tipo.DELETE_EVENT)

    def marcar_enviada(self, consulta):
        consulta.outbox.update(
            status=OutboxEvent.Status.PROCESSADO, tentativas=1,
        )

    def test_get_so_confirma_e_nao_apaga(self):
        response = self.client.get(
            reverse('exclusaoPaciente', args=[self.paciente.pk])
        )

        self.assertContains(response, 'Confirmar exclusão')
        self.assertContains(response, 'Inativar paciente')
        self.assertTrue(self.existe())

    def test_sem_registros_clinicos_apaga_paciente_e_consultas(self):
        consulta = self.agendar()

        response = self.excluir()

        self.assertRedirects(response, reverse('listarPacientes'))
        self.assertFalse(self.existe())
        self.assertFalse(Consulta.objects.filter(pk=consulta.pk).exists())

    def test_consulta_enviada_ao_google_deixa_pedido_de_exclusao(self):
        consulta = self.agendar()
        self.marcar_enviada(consulta)

        self.excluir()

        evento = self.exclusoes().get()
        self.assertIsNone(evento.consulta_id)
        self.assertEqual(evento.status, OutboxEvent.Status.PENDENTE)
        self.assertEqual(evento.payload, {
            'google_event_id': consulta.google_event_id,
            'profissional_id': self.ana.pk,
        })

    def test_consulta_nunca_enviada_anula_a_criacao(self):
        self.agendar()

        self.excluir()

        self.assertFalse(self.exclusoes().exists())
        self.assertEqual(
            OutboxEvent.objects.get().status, OutboxEvent.Status.ANULADO,
        )

    def test_consulta_cancelada_antes_do_envio_nao_pede_exclusao(self):
        consulta = self.agendar()
        cancelar_consulta(profissional=self.ana, consulta_id=consulta.pk)

        self.excluir()

        self.assertFalse(self.exclusoes().exists())

    def test_exclusao_pendente_do_cancelamento_e_mantida(self):
        consulta = self.agendar()
        self.marcar_enviada(consulta)
        cancelar_consulta(profissional=self.ana, consulta_id=consulta.pk)

        self.excluir()

        evento = self.exclusoes().get()
        self.assertEqual(evento.status, OutboxEvent.Status.PENDENTE)
        self.assertEqual(evento.payload['profissional_id'], self.ana.pk)

    def test_exclusao_ja_processada_nao_e_repetida(self):
        consulta = self.agendar()
        self.marcar_enviada(consulta)
        cancelar_consulta(profissional=self.ana, consulta_id=consulta.pk)
        self.marcar_enviada(consulta)

        self.excluir()

        self.assertEqual(self.exclusoes().count(), 1)

    def test_exclusao_que_falhou_e_pedida_de_novo(self):
        consulta = self.agendar()
        self.marcar_enviada(consulta)
        cancelar_consulta(profissional=self.ana, consulta_id=consulta.pk)
        self.exclusoes().update(status=OutboxEvent.Status.FALHA, tentativas=5)

        self.excluir()

        pendentes = self.exclusoes().filter(status=OutboxEvent.Status.PENDENTE)
        self.assertEqual(pendentes.count(), 1)

    def assert_bloqueada(self, motivo):
        eventos = list(OutboxEvent.objects.values_list('pk', 'status'))

        response = self.excluir()

        self.assertContains(response, motivo, status_code=409)
        self.assertNotContains(response, 'Confirmar exclusão', status_code=409)
        self.assertContains(response, 'Inativar paciente', status_code=409)
        self.assertTrue(self.existe())
        self.assertEqual(
            list(OutboxEvent.objects.values_list('pk', 'status')), eventos,
        )

    def test_tratamento_e_objetivo_bloqueiam(self):
        consulta = self.agendar()
        ObjetivoTerapeutico.objects.create(
            tratamento=self.tratamento(), descricao='Dormir melhor',
        )

        self.assert_bloqueada('1 tratamento')
        self.assertTrue(Consulta.objects.filter(pk=consulta.pk).exists())

    def test_observacao_bloqueia(self):
        ObservacaoConsulta.objects.create(
            consulta=self.agendar(), observacao='Relato',
        )

        self.assert_bloqueada('1 observação de consulta')

    def test_atividade_bloqueia(self):
        Atividade.objects.create(consulta=self.agendar(), atividade='Exercício')

        self.assert_bloqueada('1 atividade de consulta')

    def test_atividade_nao_e_apagada_em_cascata(self):
        consulta = self.agendar()
        Atividade.objects.create(consulta=consulta, atividade='Exercício')

        with self.assertRaises(ProtectedError):
            consulta.delete()

    def test_registro_criado_durante_a_exclusao_desfaz_tudo(self):
        consulta = self.agendar()
        self.marcar_enviada(consulta)
        self.tratamento()
        # Simula a verificação feita antes de o tratamento existir.
        with patch(
            'agenda.services.registros_clinicos',
            side_effect=[[], ['1 tratamento']],
        ):
            with self.assertRaises(PacienteComRegistrosClinicos):
                excluir_paciente(
                    profissional=self.ana, paciente_id=self.paciente.pk,
                )

        self.assertTrue(self.existe())
        self.assertFalse(self.exclusoes().exists())

    def test_paciente_alheio_ou_inexistente_responde_404(self):
        for paciente_id in (self.alheio.pk, 999999):
            excluir = reverse('exclusaoPaciente', args=[paciente_id])
            inativar = reverse('inativacaoPaciente', args=[paciente_id])
            self.assertEqual(self.client.get(excluir).status_code, 404)
            self.assertEqual(self.client.post(excluir).status_code, 404)
            self.assertEqual(self.client.post(inativar).status_code, 404)

        self.alheio.refresh_from_db()
        self.assertEqual(self.alheio.status, Paciente.Status.ATIVO)

    def test_servico_recusa_paciente_alheio(self):
        for servico in (excluir_paciente, inativar_paciente):
            with self.assertRaises(ValidationError):
                servico(profissional=self.ana, paciente_id=self.alheio.pk)

        self.alheio.refresh_from_db()
        self.assertEqual(self.alheio.status, Paciente.Status.ATIVO)

    def test_sem_login_nao_exclui(self):
        self.client.logout()

        response = self.excluir()

        self.assertIn(reverse('login'), response.url)
        self.assertTrue(self.existe())

    def inativar(self):
        return inativar_paciente(
            profissional=self.ana, paciente_id=self.paciente.pk,
        )

    def consulta_passada(self, status=Consulta.Status.AGENDADA):
        return Consulta.objects.create(
            paciente=self.paciente, status=status,
            data_hora=timezone.now() - timedelta(days=7),
        )

    def test_inativacao_preserva_historico_e_pode_ser_repetida(self):
        consulta = self.agendar()
        self.tratamento()
        url = reverse('inativacaoPaciente', args=[self.paciente.pk])

        for _ in range(2):
            self.assertRedirects(
                self.client.post(url), reverse('listarPacientes'),
            )

        self.paciente.refresh_from_db()
        self.assertEqual(self.paciente.status, Paciente.Status.INATIVO)
        self.assertTrue(Consulta.objects.filter(pk=consulta.pk).exists())
        self.assertTrue(self.paciente.tratamentos.exists())

    def test_tela_avisa_quantas_consultas_serao_canceladas(self):
        self.agendar()

        response = self.client.get(
            reverse('exclusaoPaciente', args=[self.paciente.pk])
        )

        self.assertContains(response, 'Consultas futuras que serão canceladas: 1.')

    def test_inativacao_cancela_consulta_futura_e_libera_o_horario(self):
        consulta = self.agendar()
        self.marcar_enviada(consulta)

        response = self.client.post(
            reverse('inativacaoPaciente', args=[self.paciente.pk]), follow=True,
        )

        self.assertContains(response, 'Consultas futuras canceladas: 1.')
        consulta.refresh_from_db()
        self.assertEqual(consulta.status, Consulta.Status.CANCELADA)
        self.assertFalse(consulta.agenda.ocupado)
        self.assertEqual(
            self.exclusoes().get().status, OutboxEvent.Status.PENDENTE,
        )

    def test_inativacao_mantem_passadas_e_consultas_de_outros(self):
        agendada = self.consulta_passada()
        realizada = self.consulta_passada(Consulta.Status.REALIZADA)
        outro = Paciente.objects.create(
            profissional=self.ana, nome='Elisa', telefone='87999990003',
        )
        horario = horarios_padrao(self.ana).order_by('data_hora').last()
        de_outro = agendar_consulta(
            profissional=self.ana, paciente=outro, horario=horario,
        )

        self.assertEqual(self.inativar(), 0)

        for consulta, status in (
            (agendada, Consulta.Status.AGENDADA),
            (realizada, Consulta.Status.REALIZADA),
            (de_outro, Consulta.Status.AGENDADA),
        ):
            consulta.refresh_from_db()
            self.assertEqual(consulta.status, status)

    def test_falha_no_cancelamento_desfaz_a_inativacao(self):
        consulta = self.agendar()

        with patch(
            'agenda.services.cancelar_consulta',
            side_effect=ValidationError('falhou'),
        ):
            with self.assertRaises(ValidationError):
                self.inativar()

        self.paciente.refresh_from_db()
        consulta.refresh_from_db()
        self.assertEqual(self.paciente.status, Paciente.Status.ATIVO)
        self.assertEqual(consulta.status, Consulta.Status.AGENDADA)

    def test_consulta_de_inativo_nao_e_remarcada(self):
        consulta = self.consulta_passada()
        destino = horarios_padrao(self.ana).order_by('data_hora').first()
        self.inativar()

        with self.assertRaises(ValidationError):
            remarcar_consulta(
                profissional=self.ana, consulta_id=consulta.pk,
                horario=destino, versao=consulta.versao,
            )

        consulta.refresh_from_db()
        self.assertLess(consulta.data_hora, timezone.now())

    def test_inativacao_exige_post(self):
        response = self.client.get(
            reverse('inativacaoPaciente', args=[self.paciente.pk])
        )

        self.assertEqual(response.status_code, 405)

    def test_inativo_nao_recebe_consulta_nem_tratamento(self):
        horario = horarios_padrao(self.ana).order_by('data_hora').first()
        inativar_paciente(profissional=self.ana, paciente_id=self.paciente.pk)

        for form in (
            ConsultaForm(profissional=self.ana),
            TratamentoFormCadastro(profissional=self.ana),
        ):
            self.assertNotIn(self.paciente, form.fields['paciente'].queryset)
        # Instância carregada antes da inativação: o serviço relê o status.
        with self.assertRaises(ValidationError):
            agendar_consulta(
                profissional=self.ana, paciente=self.paciente, horario=horario,
            )
        self.assertFalse(Consulta.objects.exists())


class ConsultaFichaPacienteViewTests(TestCase):
    def setUp(self):
        self.ana = criar_profissional('ana', '111111')
        self.alheio = criar_profissional('beto', '222222')
        self.paciente = Paciente.objects.create(
            profissional=self.ana,
            nome='Paciente Ficha',
            cpf='52998224725',
            telefone='87999990000',
            email='ficha@example.com',
            data_nascimento=datetime_.date(2000, 5, 10),
        )
        self.outro_paciente = Paciente.objects.create(
            profissional=self.alheio,
            nome='Paciente Secreto',
            telefone='87999990001',
        )
        self.client.force_login(self.ana.user)
        self.url = reverse('fichaPaciente', args=[self.paciente.pk])

    def criar_consulta(self, dias=0):
        return Consulta.objects.create(
            paciente=self.paciente,
            data_hora=timezone.now() + timedelta(days=dias),
            status=Consulta.Status.REALIZADA,
        )

    def test_exige_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(
            response,
            f"{reverse('login')}?next={self.url}",
        )
        self.assertFalse(AcessoFichaPaciente.objects.exists())

    def test_paciente_alheio_responde_404_sem_criar_auditoria(self):
        response = self.client.get(
            reverse('fichaPaciente', args=[self.outro_paciente.pk])
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(AcessoFichaPaciente.objects.exists())

    def test_ficha_vazia_exibe_dados_e_cria_auditoria(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'ficha_paciente.html')
        self.assertContains(response, 'Paciente Ficha')
        self.assertContains(response, 'Nenhum tratamento cadastrado.')
        self.assertContains(response, 'Nenhuma consulta registrada.')

        acesso = AcessoFichaPaciente.objects.get()
        self.assertEqual(acesso.profissional_id, self.ana.pk)
        self.assertEqual(acesso.paciente_id, self.paciente.pk)
        self.assertIsNotNone(acesso.acessado_em)

    def test_ficha_reune_consultas_tratamentos_observacoes_e_objetivos(self):
        consulta = self.criar_consulta()
        Atividade.objects.create(
            consulta=consulta,
            atividade='Respiração consciente',
        )
        ObservacaoConsulta.objects.create(
            consulta=consulta,
            tipo=ObservacaoConsulta.Tipo.EVOLUCAO,
            observacao='Paciente apresentou melhora.',
        )
        tratamento = Tratamento.objects.create(
            paciente=self.paciente,
            data_inicio=datetime_.date(2026, 1, 1),
            frequencia=Tratamento.Frequencia.SEMANAL,
            objetivo='Reduzir ansiedade',
            ativo=True,
        )
        ObjetivoTerapeutico.objects.create(
            tratamento=tratamento,
            descricao='Dormir melhor',
            status=ObjetivoTerapeutico.Status.ANDAMENTO,
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Respiração consciente')
        self.assertContains(response, 'Paciente apresentou melhora.')
        self.assertContains(response, 'Reduzir ansiedade')
        self.assertContains(response, 'Dormir melhor')
        self.assertEqual(AcessoFichaPaciente.objects.count(), 1)

    def test_historicos_longos_sao_paginados(self):
        for indice in range(12):
            self.criar_consulta(dias=indice)
            Tratamento.objects.create(
                paciente=self.paciente,
                data_inicio=datetime_.date(2026, 1, 1) + timedelta(days=indice),
                frequencia=Tratamento.Frequencia.SEMANAL,
            )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['consultas_pagina'].paginator.count,
            12,
        )
        self.assertEqual(
            response.context['tratamentos_pagina'].paginator.count,
            12,
        )
        self.assertTrue(response.context['consultas_pagina'].has_next())
        self.assertTrue(response.context['tratamentos_pagina'].has_next())

    def test_falha_na_auditoria_impede_exibir_conteudo_clinico(self):
        self.criar_consulta()

        with patch(
            'agenda.models.AcessoFichaPaciente.objects.create',
            side_effect=DatabaseError('falha de auditoria'),
        ):
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 503)
        self.assertNotContains(response, 'Paciente Ficha', status_code=503)
        self.assertTemplateNotUsed(response, 'ficha_paciente.html')
