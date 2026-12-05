from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from agenda.models import Agenda, Consulta, OutboxEvent, Paciente, Profissional

from .models import GoogleCredencial
from .calendar import GoogleCalendarError


class GoogleOAuthFlowTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username='ana@example.com',
            password='senha-de-teste',
        )
        self.profissional = Profissional.objects.create(
            user=user,
            nome='Ana',
            email='ana@example.com',
            telefone='11999999999',
            crp='123456',
        )
        self.client.force_login(user)

    def test_pagina_google_calendar_exibe_fluxo_de_conexao(self):
        response = self.client.get(reverse('google_calendar'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'integracoes/google_calendar.html')
        self.assertContains(response, 'Conectar Google Calendar')
        self.assertContains(response, reverse('google_conectar'))

    def test_pagina_google_calendar_exibe_desconexao_quando_conectado(self):
        GoogleCredencial.objects.create(
            profissional=self.profissional,
            refresh_token_cifrado='token-cifrado',
        )

        response = self.client.get(reverse('google_calendar'))

        self.assertContains(response, 'Google Calendar conectado')
        self.assertContains(response, reverse('google_desconectar'))

    def test_callback_invalido_exibe_template_e_responde_400(self):
        response = self.client.get(reverse('google_callback'))

        self.assertEqual(response.status_code, 400)
        self.assertTemplateUsed(
            response, 'integracoes/google_callback_error.html'
        )

    def test_google_conectar_guarda_state_e_code_verifier_na_sessao(self):
        flow = Mock()
        flow.code_verifier = 'pkce-verifier'
        flow.authorization_url.return_value = (
            'https://accounts.google.com/authorize?state=oauth-state',
            'oauth-state',
        )

        with patch('integracoes.views.criar_flow', return_value=flow):
            response = self.client.get(reverse('google_conectar'))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.session['google_oauth_state'], 'oauth-state')
        self.assertEqual(
            self.client.session['google_oauth_code_verifier'],
            'pkce-verifier',
        )

    def test_google_callback_reutiliza_o_code_verifier_salvo(self):
        session = self.client.session
        session['google_oauth_state'] = 'oauth-state'
        session['google_oauth_code_verifier'] = 'pkce-verifier'
        session.save()

        flow = Mock()
        flow.credentials = SimpleNamespace(
            refresh_token='refresh-token',
            scopes=['https://www.googleapis.com/auth/calendar.events'],
        )

        with (
            patch('integracoes.views.criar_flow', return_value=flow) as criar_flow,
            patch('integracoes.views.cifrar', return_value='token-cifrado'),
        ):
            response = self.client.get(
                reverse('google_callback'),
                {'state': 'oauth-state', 'code': 'authorization-code'},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('google_calendar'))
        criar_flow.assert_called_once_with(
            state='oauth-state',
            code_verifier='pkce-verifier',
        )
        flow.fetch_token.assert_called_once()
        self.assertTrue(
            GoogleCredencial.objects.filter(
                profissional=self.profissional,
                refresh_token_cifrado='token-cifrado',
            ).exists()
        )
        self.assertNotIn('google_oauth_state', self.client.session)
        self.assertNotIn('google_oauth_code_verifier', self.client.session)


class GoogleOutboxTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username='ana@example.com',
            password='senha-de-teste',
        )
        self.profissional = Profissional.objects.create(
            user=user,
            nome='Ana',
            email='ana@example.com',
            telefone='11999999999',
            crp='123456',
        )
        self.paciente = Paciente.objects.create(
            profissional=self.profissional,
            nome='Cliente',
            telefone='11988888888',
        )
        horario = Agenda.objects.create(
            profissional=self.profissional,
            data_hora=timezone.now() + timedelta(days=1),
        )
        self.consulta = Consulta.objects.create(
            paciente=self.paciente,
            agenda=horario,
            data_hora=horario.data_hora,
            google_event_id='a' * 32,
        )
        self.evento = OutboxEvent.objects.create(
            tipo=OutboxEvent.Tipo.CREATE_EVENT,
            consulta=self.consulta,
            payload={'google_event_id': self.consulta.google_event_id},
        )
        GoogleCredencial.objects.create(
            profissional=self.profissional,
            refresh_token_cifrado='token-cifrado',
        )

    def test_outbox_agenda_processamento_apos_commit(self):
        with (
            patch('integracoes.signals._processar_evento') as processar,
            self.captureOnCommitCallbacks(execute=True) as callbacks,
        ):
            evento = OutboxEvent.objects.create(
                tipo=OutboxEvent.Tipo.UPDATE_EVENT,
                consulta=self.consulta,
                versao=1,
                payload={'google_event_id': self.consulta.google_event_id},
            )

        self.assertEqual(len(callbacks), 1)
        processar.assert_called_once_with(evento.pk)

    @patch(
        'integracoes.management.commands.process_google_outbox.'
        'GoogleCalendarClient'
    )
    def test_worker_processa_criacao_e_atualiza_status(self, client_class):
        client_class.return_value.create.return_value = {}

        call_command('process_google_outbox')

        self.evento.refresh_from_db()
        self.consulta.refresh_from_db()
        self.assertEqual(self.evento.status, OutboxEvent.Status.PROCESSADO)
        self.assertEqual(
            self.consulta.google_sync_status,
            Consulta.SyncStatusGoogleCalendar.SINCRONIZADO,
        )
        client_class.return_value.create.assert_called_once()

    @patch(
        'integracoes.management.commands.process_google_outbox.'
        'GoogleCalendarClient'
    )
    def test_falha_na_api_preserva_consulta_e_agenda(self, client_class):
        client_class.return_value.create.side_effect = GoogleCalendarError(
            'indisponível'
        )

        call_command('process_google_outbox', limite=1)

        self.evento.refresh_from_db()
        self.consulta.refresh_from_db()
        self.assertEqual(self.evento.status, OutboxEvent.Status.PENDENTE)
        self.assertEqual(self.evento.tentativas, 1)
        self.assertEqual(
            self.consulta.google_sync_status,
            Consulta.SyncStatusGoogleCalendar.PENDENTE,
        )

    @patch(
        'integracoes.management.commands.process_google_outbox.'
        'GoogleCalendarClient'
    )
    def test_worker_atualiza_evento_remarcado(self, client_class):
        self.evento.status = OutboxEvent.Status.PROCESSADO
        self.evento.save(update_fields=['status'])
        self.consulta.versao = 1
        self.consulta.save(update_fields=['versao'])
        evento = OutboxEvent.objects.create(
            tipo=OutboxEvent.Tipo.UPDATE_EVENT,
            consulta=self.consulta,
            versao=1,
            payload={'google_event_id': self.consulta.google_event_id},
        )

        call_command('process_google_outbox')

        evento.refresh_from_db()
        self.assertEqual(evento.status, OutboxEvent.Status.PROCESSADO)
        client_class.return_value.update.assert_called_once()

    @patch(
        'integracoes.management.commands.process_google_outbox.'
        'GoogleCalendarClient'
    )
    def test_worker_exclui_evento_cancelado(self, client_class):
        self.evento.status = OutboxEvent.Status.PROCESSADO
        self.evento.save(update_fields=['status'])
        self.consulta.status = Consulta.Status.CANCELADA
        self.consulta.versao = 1
        self.consulta.save(update_fields=['status', 'versao'])
        evento = OutboxEvent.objects.create(
            tipo=OutboxEvent.Tipo.DELETE_EVENT,
            consulta=self.consulta,
            versao=1,
            payload={'google_event_id': self.consulta.google_event_id},
        )

        call_command('process_google_outbox')

        evento.refresh_from_db()
        self.assertEqual(evento.status, OutboxEvent.Status.PROCESSADO)
        client_class.return_value.delete.assert_called_once_with(
            self.consulta.google_event_id
        )
