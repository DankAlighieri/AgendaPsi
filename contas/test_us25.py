"""Testes da US25 – Recuperação de senha por e-mail."""
import re
import smtplib
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core import mail
from django.test import Client, TestCase
from django.urls import reverse

from agenda.tests import SENHA_TESTE, criar_profissional

NOVA_SENHA = 'Qw7#nRt5!pLz'
MENSAGEM_GENERICA = 'Se o e-mail estiver cadastrado, enviaremos um link.'
RE_LINK = re.compile(r'/senha/redefinir/[^/\s]+/[^/\s]+/')


class RecuperacaoSenhaTests(TestCase):
    def setUp(self):
        self.ana = criar_profissional('ana', '111111')
        self.user = self.ana.user

    def pedir(self, email, **kwargs):
        return self.client.post(reverse('password_reset'), {'email': email}, **kwargs)

    def link_do_email(self):
        self.assertEqual(len(mail.outbox), 1)
        encontrado = RE_LINK.search(mail.outbox[0].body)
        self.assertIsNotNone(encontrado, 'O e-mail não tem o link de redefinição.')
        return encontrado.group(0)

    def redefinir(self, link, senha1=NOVA_SENHA, senha2=None, client=None):
        """Abre o link (que troca o token pela sessão) e envia a nova senha."""
        client = client or self.client
        abertura = client.get(link)
        self.assertEqual(abertura.status_code, 302)
        return client.post(abertura.url, {
            'new_password1': senha1,
            'new_password2': senha2 if senha2 is not None else senha1,
        })

    def senha_vale(self, senha):
        return authenticate(username=self.user.username, password=senha) is not None

    def test_pedido_com_email_cadastrado_envia_link(self):
        """US25-C1: e-mail cadastrado (em maiúsculas) recebe o link válido por 1 hora."""
        resposta = self.pedir('ANA@EXAMPLE.COM', follow=True)

        self.assertRedirects(resposta, reverse('password_reset_done'))
        self.assertContains(resposta, MENSAGEM_GENERICA)
        self.assertEqual(mail.outbox[0].to, ['ana@example.com'])
        self.link_do_email()
        self.assertIn('1 hora', mail.outbox[0].body)
        self.assertEqual(settings.PASSWORD_RESET_TIMEOUT, 60 * 60)

    def test_email_desconhecido_mesma_mensagem_sem_envio(self):
        """US25-C2: e-mail desconhecido vê a mesma mensagem e nada é enviado."""
        resposta = self.pedir('ninguem@example.com', follow=True)

        self.assertRedirects(resposta, reverse('password_reset_done'))
        self.assertContains(resposta, MENSAGEM_GENERICA)
        self.assertEqual(mail.outbox, [])

    def test_usuario_sem_profissional_nao_recebe(self):
        """US25-C3: usuário do Admin sem profissional não recebe o link."""
        get_user_model().objects.create_superuser(
            username='admin', email='admin@example.com', password=SENHA_TESTE,
        )

        resposta = self.pedir('admin@example.com', follow=True)

        self.assertContains(resposta, MENSAGEM_GENERICA)
        self.assertEqual(mail.outbox, [])

    def test_conta_sem_senha_utilizavel_recebe_e_redefine(self):
        """US25-C4: conta sem senha utilizável recebe o e-mail e define uma senha."""
        self.user.set_unusable_password()
        self.user.save()

        self.pedir('ana@example.com')
        self.redefinir(self.link_do_email())

        self.assertTrue(self.senha_vale(NOVA_SENHA))

    def test_redefinicao_valida(self):
        """US25-C5: troca a senha, invalida o link e leva ao login com a mensagem."""
        self.pedir('ana@example.com')
        link = self.link_do_email()

        resposta = self.redefinir(link)

        # Sem buscar o destino aqui, para a mensagem ser lida só uma vez, abaixo.
        self.assertRedirects(resposta, reverse('login'), fetch_redirect_response=False)
        login = self.client.get(reverse('login'))
        self.assertContains(login, 'Senha redefinida. Entre com a nova senha.')
        self.assertTrue(self.senha_vale(NOVA_SENHA))
        self.assertFalse(self.senha_vale(SENHA_TESTE))
        reuso = Client().get(link, follow=True)
        self.assertFalse(reuso.context['validlink'])

    def test_link_adulterado_expirado_ou_usado(self):
        """US25-C6: link adulterado ou expirado é recusado, com explicação e novo pedido."""
        self.pedir('ana@example.com')
        link = self.link_do_email()
        adulterado = link[:-3] + 'zz/'

        resposta = Client().get(adulterado, follow=True)
        self.assertFalse(resposta.context['validlink'])
        self.assertContains(resposta, 'inválido ou expirou')
        self.assertContains(resposta, f'href="{reverse("password_reset")}"')

        agora = PasswordResetTokenGenerator()._now()
        depois_de_1h = agora + timedelta(hours=1, minutes=1)
        with patch.object(PasswordResetTokenGenerator, '_now', return_value=depois_de_1h):
            expirado = Client().get(link, follow=True)
        self.assertFalse(expirado.context['validlink'])
        self.assertTrue(self.senha_vale(SENHA_TESTE))

    def test_senha_fraca_ou_confirmacao_diferente_mantem_anterior(self):
        """US25-C7: senha fraca ou confirmação diferente mostra o erro e mantém a anterior."""
        self.pedir('ana@example.com')
        link = self.link_do_email()

        fraca = self.redefinir(link, senha1='123')
        self.assertEqual(fraca.status_code, 200)
        self.assertIn('new_password2', fraca.context['form'].errors)

        diferente = self.client.post(fraca.request['PATH_INFO'], {
            'new_password1': NOVA_SENHA, 'new_password2': NOVA_SENHA + 'x',
        })
        self.assertEqual(diferente.status_code, 200)
        self.assertIn('new_password2', diferente.context['form'].errors)
        self.assertTrue(self.senha_vale(SENHA_TESTE))

    def test_outra_sessao_e_invalidada(self):
        """US25-C8: a redefinição encerra a sessão aberta em outro navegador."""
        outro = Client()
        outro.force_login(self.user)
        self.assertEqual(outro.get(reverse('agendaProfissional')).status_code, 200)

        self.pedir('ana@example.com')
        self.redefinir(self.link_do_email())

        resposta = outro.get(reverse('agendaProfissional'))
        self.assertEqual(resposta.status_code, 302)
        self.assertTrue(resposta.url.startswith(reverse('login')))

    def test_falha_no_envio_mesma_resposta_e_log_sem_dados(self):
        """US25-C9: falha no SMTP mantém a mensagem genérica e loga sem destinatário nem token."""
        recusa = smtplib.SMTPRecipientsRefused({'ana@example.com': (550, b'recusado')})
        with patch('django.core.mail.EmailMultiAlternatives.send', side_effect=recusa), \
                self.assertLogs('contas', level='ERROR') as logs:
            resposta = self.pedir('ana@example.com', follow=True)

        self.assertRedirects(resposta, reverse('password_reset_done'))
        self.assertContains(resposta, MENSAGEM_GENERICA)
        registro = '\n'.join(logs.output)
        self.assertNotIn('ana@example.com', registro)
        self.assertNotIn('/senha/redefinir/', registro)
        for log in logs.records:
            self.assertIsNone(log.exc_info)

    def test_login_tem_link_esqueci_senha(self):
        """US25-C10: a tela de login tem o link "Esqueci minha senha"."""
        resposta = self.client.get(reverse('login'))

        self.assertContains(resposta, 'Esqueci minha senha')
        self.assertContains(resposta, f'href="{reverse("password_reset")}"')
