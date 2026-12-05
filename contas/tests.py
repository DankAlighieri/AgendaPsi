"""Cadastro com confirmação de e-mail, login, logout e perfil (aplicação contas)."""

import re
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.forms.models import modelform_factory
from django.test import Client, TestCase
from django.urls import resolve, reverse

from agenda.models import CadastroPendente, Profissional
from agenda.tests import SENHA_TESTE, criar_profissional
from integracoes.models import GoogleCredencial

from .forms import ProfissionalFormCadastro, ProfissionalFormUpdate


class RotasPreservadasTests(TestCase):
    """#67: caminhos e nomes de URL iguais aos de antes da aplicação contas."""

    ROTAS = {
        'cadastroProfissional': '/cadastroProfissional/',
        'confirmarCadastro': '/cadastroProfissional/confirmar/',
        'reenviarCodigo': '/cadastroProfissional/reenviar/',
        'login': '/login/',
        'logout': '/logout/',
        'updatePerfilProfissional': '/updatePerfil',
    }

    def test_caminhos_e_nomes_preservados(self):
        for nome, caminho in self.ROTAS.items():
            with self.subTest(nome=nome):
                self.assertEqual(reverse(nome), caminho)
                self.assertEqual(resolve(caminho).url_name, nome)

    def test_views_vivem_em_contas(self):
        for caminho in self.ROTAS.values():
            with self.subTest(caminho=caminho):
                self.assertEqual(resolve(caminho).func.__module__, 'contas.views')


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

        with patch('contas.cadastro._gerar_codigo', return_value='123456'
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
        with patch('contas.cadastro.send_mail', side_effect=OSError):
            with self.assertLogs('contas.cadastro', 'ERROR') as logs:
                response = self.cadastrar()

        self.assertContains(response, 'Não foi possível enviar', status_code=503)
        self.assertFalse(CadastroPendente.objects.exists())
        self.assertNotIn('carla@example.com', ''.join(logs.output))

    def test_falha_no_reenvio_mantem_o_codigo_anterior(self):
        self.cadastrar()
        codigo = codigo_enviado()
        self.envelhecer(enviado_em=timedelta(minutes=2))

        with patch('contas.cadastro.send_mail', side_effect=OSError):
            with self.assertLogs('contas.cadastro', 'ERROR'):
                response = self.reenviar()

        self.assertContains(response, 'Não foi possível enviar')
        self.assertRedirects(self.confirmar(codigo), reverse('login'))

    def test_reenvio_exige_post(self):
        self.assertEqual(
            self.client.get(reverse('reenviarCodigo')).status_code, 405,
        )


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

    def test_pagina_exibe_botoes_de_conexao_do_google_calendar(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'Conectar Google Calendar')
        self.assertContains(response, f'action="{reverse("google_conectar")}"')
        self.assertContains(response, f'href="{reverse("google_calendar")}"')

        GoogleCredencial.objects.create(
            profissional=self.ana,
            refresh_token_cifrado='token-cifrado-de-teste',
        )
        response = self.client.get(self.url)
        self.assertContains(response, 'Agenda Google conectada.')
        self.assertContains(response, 'method="post"')
        self.assertContains(response, f'action="{reverse("google_desconectar")}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')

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
