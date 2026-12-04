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
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .forms import ConsultaForm
from .models import Agenda, Consulta, Paciente, Profissional
from .services import agendar_consulta, google_event_id_para, horarios_padrao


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
        self.assertEqual(self.client.get(reverse('agendaProfissional', args=[99999])).status_code, 404)
