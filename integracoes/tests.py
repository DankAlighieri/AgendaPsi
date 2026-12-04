from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from agenda.models import Profissional

from .models import GoogleCredencial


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
        self.assertEqual(response['Location'], reverse('updatePerfilProfissional'))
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
