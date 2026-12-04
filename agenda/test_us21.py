"""US21: atualização e encerramento de tratamento."""

import threading
import time
from datetime import date, timedelta
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.forms import SplitDateTimeField
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from .models import (
    Atividade, AuditoriaImutavel, Consulta, ObjetivoTerapeutico,
    ObservacaoConsulta, Paciente, RegistroAuditoria, Tratamento,
)
from .services import (
    TratamentoDesatualizado, TratamentoEncerrado, atualizar_status_objetivo,
    atualizar_tratamento, cadastrar_objetivo, encerrar_tratamento,
    inativar_paciente,
)
from .tests import SENHA_TESTE, criar_profissional, executar_em_paralelo


FALHA_AUDITORIA = 'agenda.services.RegistroAuditoria.objects.create'


def criar_paciente(profissional):
    return Paciente.objects.create(
        profissional=profissional, nome=f'Paciente de {profissional.nome}',
        telefone='87988887777',
    )


def criar_tratamento(paciente):
    return Tratamento.objects.create(
        paciente=paciente, data_inicio=date(2026, 1, 10),
        data_fim_prevista=date(2026, 6, 10),
        frequencia=Tratamento.Frequencia.SEMANAL, objetivo='Reduzir sintomas',
    )


def criar_registro():
    return RegistroAuditoria.objects.create(
        profissional_id=1, entidade='tratamento', registro_id=2,
        acao=RegistroAuditoria.Acao.EDICAO, campos=['frequencia'],
        correlation_id=uuid4(),
    )


class RegistroAuditoriaTests(TestCase):
    """US21-C7: a trilha de auditoria é append-only."""

    def setUp(self):
        self.registro = criar_registro()

    def assertIntacto(self):
        registro = RegistroAuditoria.objects.get()
        self.assertEqual(registro.campos, ['frequencia'])

    def test_horario_definido_pelo_servidor_em_utc(self):
        """US21-C7: o horário do registro é gravado em UTC."""
        registro = RegistroAuditoria.objects.get()
        self.assertEqual(registro.ocorrido_em.utcoffset().total_seconds(), 0)
        self.assertLessEqual(registro.ocorrido_em, timezone.now())

    def test_recusa_alteracao_pela_instancia(self):
        """US21-C7: salvar um registro existente é recusado."""
        self.registro.campos = ['objetivo']
        with self.assertRaises(AuditoriaImutavel):
            self.registro.save()
        self.assertIntacto()

    def test_recusa_sobrescrever_por_id(self):
        """US21-C7: uma instância nova com o mesmo id não substitui o registro."""
        copia = RegistroAuditoria(
            pk=self.registro.pk, profissional_id=9, entidade='tratamento',
            registro_id=9, acao=RegistroAuditoria.Acao.EDICAO, campos=[],
            correlation_id=uuid4(),
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            copia.save()
        self.assertIntacto()

    def test_recusa_exclusao_e_alteracao_em_massa(self):
        """US21-C7: instância e queryset não apagam nem alteram."""
        registros = RegistroAuditoria.objects.filter(pk=self.registro.pk)
        operacoes = (
            self.registro.delete,
            registros.delete,
            lambda: registros.update(campos=[]),
            lambda: RegistroAuditoria.objects.bulk_update([self.registro], ['campos']),
        )
        for operacao in operacoes:
            with self.subTest(operacao=operacao), self.assertRaises(AuditoriaImutavel):
                with transaction.atomic():
                    operacao()
        self.assertIntacto()

    @skipUnless(connection.vendor == 'postgresql', 'gatilho existe só no PostgreSQL')
    def test_banco_recusa_alteracao_e_exclusao_diretas(self):
        """US21-C7: o gatilho barra operações que contornam o modelo."""
        for sql in (
            'UPDATE agenda_registroauditoria SET registro_id = 99',
            'DELETE FROM agenda_registroauditoria',
        ):
            with self.subTest(sql=sql), self.assertRaisesMessage(DatabaseError, 'imut'):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql)
        self.assertIntacto()


def entrar_como_admin(client):
    admin = get_user_model().objects.create_superuser(
        username='root', email='root@example.com', password=SENHA_TESTE,
    )
    client.force_login(admin)


class RegistroAuditoriaAdminTests(TestCase):
    """US21-C7: o Admin apenas consulta a trilha."""

    def setUp(self):
        entrar_como_admin(self.client)
        self.registro = criar_registro()

    def test_consulta_sem_incluir_alterar_ou_apagar(self):
        """US21-C7: listagem e detalhe abrem; escrita responde 403."""
        rota = 'admin:agenda_registroauditoria_'
        detalhe = reverse(rota + 'change', args=[self.registro.pk])
        self.assertEqual(self.client.get(reverse(rota + 'changelist')).status_code, 200)
        self.assertEqual(self.client.get(detalhe).status_code, 200)
        self.assertEqual(self.client.get(reverse(rota + 'add')).status_code, 403)
        self.assertEqual(self.client.post(detalhe, {'entidade': 'x'}).status_code, 403)
        apagar = reverse(rota + 'delete', args=[self.registro.pk])
        self.assertEqual(self.client.post(apagar, {'post': 'yes'}).status_code, 403)
        self.assertEqual(RegistroAuditoria.objects.get().entidade, 'tratamento')


class BaseTratamentoTests(TestCase):
    def setUp(self):
        self.ana = criar_profissional('ana', '0211111')
        self.bruno = criar_profissional('bruno', '0222222')
        self.paciente = criar_paciente(self.ana)
        self.tratamento = criar_tratamento(self.paciente)
        self.tratamento_bruno = criar_tratamento(criar_paciente(self.bruno))
        self.client.force_login(self.ana.user)

    def rota(self, nome, tratamento=None):
        return reverse(nome, args=[(tratamento or self.tratamento).pk])

    def ficha(self):
        return reverse('fichaPaciente', args=[self.paciente.pk])

    def dados(self, **mudancas):
        return {
            'data_inicio': '2026-01-10', 'data_fim_prevista': '2026-06-10',
            'frequencia': 'SEMANAL', 'objetivo': 'Reduzir sintomas',
            'versao': 0, **mudancas,
        }

    def editar(self, tratamento=None, **mudancas):
        return self.client.post(
            self.rota('edicaoTratamento', tratamento), self.dados(**mudancas),
        )

    def encerrar(self, tratamento=None, versao=0):
        return self.client.post(
            self.rota('encerramentoTratamento', tratamento), {'versao': versao},
        )

    def foto(self, tratamento=None):
        return Tratamento.objects.filter(pk=(tratamento or self.tratamento).pk).values().get()

    def assertNadaMudou(self, antes, tratamento=None):
        self.assertEqual(self.foto(tratamento), antes)
        self.assertFalse(RegistroAuditoria.objects.exists())


class EdicaoTratamentoTests(BaseTratamentoTests):

    def test_formulario_traz_os_dados_atuais(self):
        """US21-C1: as datas vêm no formato aceito pelo campo date."""
        response = self.client.get(self.rota('edicaoTratamento'))
        self.assertContains(response, 'value="2026-01-10"')
        self.assertContains(response, 'value="2026-06-10"')
        self.assertContains(response, 'Reduzir sintomas')
        self.assertContains(response, 'name="versao" value="0"')
        self.assertNotContains(response, 'name="paciente"')

    def test_edita_os_campos_e_aumenta_a_versao(self):
        """US21-C1: campos editáveis mudam e o paciente permanece."""
        response = self.editar(
            data_inicio='2026-02-01', data_fim_prevista='', frequencia='MENSAL',
            objetivo='Novo plano', paciente=self.tratamento_bruno.paciente_id,
            ativo='', profissional=self.bruno.pk,
        )
        self.assertRedirects(response, self.ficha())
        t = Tratamento.objects.get(pk=self.tratamento.pk)
        self.assertEqual(
            (t.data_inicio, t.data_fim_prevista, t.frequencia, t.objetivo),
            (date(2026, 2, 1), None, 'MENSAL', 'Novo plano'),
        )
        self.assertEqual((t.paciente, t.ativo, t.versao), (self.paciente, True, 1))

    def test_salvar_sem_mudar_nao_aumenta_versao_nem_audita(self):
        """US21-C1: envio idêntico não tem efeito."""
        antes = self.foto()
        self.assertRedirects(self.editar(), self.ficha())
        self.assertNadaMudou(antes)

    def test_quebra_de_linha_do_navegador_nao_conta_como_mudanca(self):
        """US21-C1: CRLF enviado pelo textarea equivale a LF gravado."""
        Tratamento.objects.filter(pk=self.tratamento.pk).update(objetivo='a\nb')
        antes = self.foto()
        self.editar(objetivo='a\r\nb')
        self.assertNadaMudou(antes)

    def test_validacao_na_edicao(self):
        """US21-C2: dados inválidos mostram erro e nada muda."""
        antes = self.foto()
        casos = (
            ('data_fim_prevista', {'data_fim_prevista': '2026-01-09'}),
            ('frequencia', {'frequencia': 'DIARIA'}),
            ('frequencia', {'frequencia': ''}),
            ('data_inicio', {'data_inicio': ''}),
        )
        for campo, mudancas in casos:
            with self.subTest(mudancas=mudancas):
                response = self.editar(**mudancas)
                self.assertEqual(response.status_code, 200)
                self.assertIn(campo, response.context['form'].errors)
                self.assertNadaMudou(antes)

    def test_versao_ausente_ou_adulterada_nao_altera(self):
        """US21-C5: sem versão válida nada é gravado."""
        antes = self.foto()
        for versao in ('', 'abc', '-1'):
            with self.subTest(versao=versao):
                self.assertEqual(self.editar(versao=versao, objetivo='x').status_code, 200)
                self.assertNadaMudou(antes)

    def test_versao_antiga_gera_conflito(self):
        """US21-C5: 409 com os dados atuais no formulário."""
        self.editar(objetivo='Primeira alteração')
        antes = self.foto()
        response = self.editar(objetivo='Segunda, atrasada')
        self.assertContains(response, 'alterado em outro acesso', status_code=409)
        self.assertContains(response, 'Primeira alteração', status_code=409)
        self.assertContains(response, 'name="versao" value="1"', status_code=409)
        self.assertEqual(self.foto(), antes)
        self.assertEqual(RegistroAuditoria.objects.count(), 1)

    def test_tratamento_alheio_ou_inexistente_responde_404(self):
        """US21-C6: ver e editar registro alheio responde 404."""
        antes = self.foto(self.tratamento_bruno)
        for url in (
            self.rota('edicaoTratamento', self.tratamento_bruno),
            reverse('edicaoTratamento', args=[999999]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(
                    self.client.post(url, self.dados(objetivo='x')).status_code, 404,
                )
        self.assertNadaMudou(antes, self.tratamento_bruno)

    def test_exige_login(self):
        """US21-C6: sem sessão, redireciona para a entrada."""
        self.client.logout()
        url = self.rota('edicaoTratamento')
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")

    def test_audita_nomes_dos_campos_sem_valores(self):
        """US21-C7: a trilha registra quais campos mudaram."""
        self.editar(frequencia='MENSAL', objetivo='Conteúdo sigiloso')
        registro = RegistroAuditoria.objects.get()
        self.assertEqual(
            (registro.profissional_id, registro.entidade, registro.registro_id,
             registro.acao, registro.campos),
            (self.ana.pk, 'tratamento', self.tratamento.pk, 'EDICAO',
             ['frequencia', 'objetivo']),
        )
        self.assertIsNotNone(registro.correlation_id)
        gravado = str(RegistroAuditoria.objects.values().get())
        for valor in ('sigiloso', 'MENSAL', 'SEMANAL', 'Reduzir'):
            self.assertNotIn(valor, gravado)

    def test_cada_requisicao_tem_seu_correlation_id(self):
        """US21-C7: requisições distintas não compartilham o identificador."""
        self.editar(objetivo='um')
        self.editar(objetivo='dois', versao=1)
        ids = set(RegistroAuditoria.objects.values_list('correlation_id', flat=True))
        self.assertEqual(len(ids), 2)

    def test_falha_na_auditoria_desfaz_a_edicao(self):
        """US21-C7: fail closed, com resposta 503."""
        antes = self.foto()
        with patch(FALHA_AUDITORIA, side_effect=DatabaseError('falha')):
            with self.assertLogs('agenda.views', level='ERROR'):
                response = self.editar(objetivo='x')
        self.assertEqual(response.status_code, 503)
        self.assertNadaMudou(antes)

    def test_encerrado_nao_pode_ser_editado(self):
        """US21-C8: POST recusado com 409; GET volta para a ficha."""
        Tratamento.objects.filter(pk=self.tratamento.pk).update(ativo=False)
        antes = self.foto()
        for dados in ({'objetivo': 'x'}, {'data_inicio': ''}):
            with self.subTest(dados=dados):
                self.assertContains(self.editar(**dados), 'encerrado', status_code=409)
        response = self.client.get(self.rota('edicaoTratamento'), follow=True)
        self.assertRedirects(response, self.ficha())
        self.assertContains(response, 'somente leitura')
        self.assertNadaMudou(antes)

    def test_paciente_inativo_permite_editar(self):
        """US21-C10: a inativação do paciente não bloqueia a edição."""
        inativar_paciente(profissional=self.ana, paciente_id=self.paciente.pk)
        self.assertTrue(self.foto()['ativo'])
        self.assertRedirects(self.editar(objetivo='x'), self.ficha())
        self.assertEqual(self.foto()['objetivo'], 'x')


class EncerramentoTratamentoTests(BaseTratamentoTests):

    def test_encerra_e_mantem_o_historico(self):
        """US21-C3: só o estado muda; o restante permanece."""
        consulta = Consulta.objects.create(
            paciente=self.paciente, data_hora=timezone.now() + timedelta(days=3),
        )
        ObjetivoTerapeutico.objects.create(tratamento=self.tratamento, descricao='o')
        ObservacaoConsulta.objects.create(consulta=consulta, observacao='obs')
        Atividade.objects.create(consulta=consulta, atividade='ativ')
        modelos = (ObjetivoTerapeutico, Consulta, ObservacaoConsulta, Atividade)
        historico = [list(m.objects.values()) for m in modelos]
        antes = self.foto()

        self.assertRedirects(self.encerrar(), self.ficha())

        self.assertEqual(self.foto(), {**antes, 'ativo': False, 'versao': 1})
        self.assertEqual([list(m.objects.values()) for m in modelos], historico)

    def test_encerramento_repetido_nao_tem_efeito(self):
        """US21-C4: sem erro, sem nova versão e sem nova auditoria."""
        self.encerrar()
        antes = self.foto()
        for versao in (0, 1, 7):
            with self.subTest(versao=versao):
                response = self.client.post(
                    self.rota('encerramentoTratamento'), {'versao': versao}, follow=True,
                )
                self.assertContains(response, 'já está encerrado')
        self.assertEqual(self.foto(), antes)
        self.assertEqual(RegistroAuditoria.objects.count(), 1)

    def test_versao_antiga_gera_conflito(self):
        """US21-C5: encerrar a partir de dados desatualizados responde 409."""
        self.editar(objetivo='x')
        antes = self.foto()
        self.assertContains(self.encerrar(versao=0), 'alterado em outro acesso', status_code=409)
        self.assertEqual(self.foto(), antes)
        self.assertEqual(RegistroAuditoria.objects.count(), 1)

    def test_versao_ausente_ou_adulterada_e_requisicao_invalida(self):
        """US21-C5: sem versão válida nada é gravado."""
        antes = self.foto()
        for versao in ('', 'abc', '-1'):
            with self.subTest(versao=versao):
                self.assertEqual(self.encerrar(versao=versao).status_code, 400)
        self.assertNadaMudou(antes)

    def test_so_aceita_post(self):
        """US21-C3: um GET não encerra."""
        antes = self.foto()
        response = self.client.get(self.rota('encerramentoTratamento'))
        self.assertEqual(response.status_code, 405)
        self.assertNadaMudou(antes)

    def test_tratamento_alheio_ou_inexistente_responde_404(self):
        """US21-C6: encerrar registro alheio responde 404."""
        antes = self.foto(self.tratamento_bruno)
        self.assertEqual(self.encerrar(self.tratamento_bruno).status_code, 404)
        response = self.client.post(
            reverse('encerramentoTratamento', args=[999999]), {'versao': 0},
        )
        self.assertEqual(response.status_code, 404)
        self.assertNadaMudou(antes, self.tratamento_bruno)

    def test_exige_login(self):
        """US21-C6: sem sessão, redireciona para a entrada."""
        self.client.logout()
        url = self.rota('encerramentoTratamento')
        self.assertRedirects(self.encerrar(), f"{reverse('login')}?next={url}")
        self.assertTrue(self.foto()['ativo'])

    def test_audita_o_encerramento(self):
        """US21-C7: ação, autor e campo alterado."""
        self.encerrar()
        registro = RegistroAuditoria.objects.get()
        self.assertEqual(
            (registro.profissional_id, registro.registro_id, registro.acao, registro.campos),
            (self.ana.pk, self.tratamento.pk, 'ENCERRAMENTO', ['ativo']),
        )

    def test_falha_na_auditoria_desfaz_o_encerramento(self):
        """US21-C7: fail closed, com resposta 503."""
        antes = self.foto()
        with patch(FALHA_AUDITORIA, side_effect=DatabaseError('falha')):
            with self.assertLogs('agenda.views', level='ERROR'):
                response = self.encerrar()
        self.assertEqual(response.status_code, 503)
        self.assertNadaMudou(antes)

    def test_paciente_inativo_permite_encerrar(self):
        """US21-C10: a inativação do paciente não bloqueia o encerramento."""
        inativar_paciente(profissional=self.ana, paciente_id=self.paciente.pk)
        self.assertRedirects(self.encerrar(), self.ficha())
        self.assertFalse(self.foto()['ativo'])

    def test_encerrado_deixa_de_contar_como_ativo_na_lista(self):
        """US21-C3: o filtro de pacientes reflete o encerramento."""
        url = reverse('listarPacientes') + '?tratamento_ativo=true'
        self.assertContains(self.client.get(url), self.paciente.nome)
        self.encerrar()
        self.assertNotContains(self.client.get(url), self.paciente.nome)


@skipUnlessDBFeature('has_select_for_update')
class TratamentoConcorrenteTests(TransactionTestCase):
    """Em SQLite (sem SELECT ... FOR UPDATE) esta classe é pulada."""

    def setUp(self):
        self.ana = criar_profissional('ana', '0211111')
        self.tratamento = criar_tratamento(criar_paciente(self.ana))

    def editar(self, objetivo):
        return atualizar_tratamento(
            profissional=self.ana, tratamento_id=self.tratamento.pk, versao=0,
            dados={
                'data_inicio': self.tratamento.data_inicio,
                'data_fim_prevista': None, 'frequencia': 'SEMANAL',
                'objetivo': objetivo,
            },
            correlation_id=uuid4(),
        )

    def encerrar(self):
        return encerrar_tratamento(
            profissional=self.ana, tratamento_id=self.tratamento.pk, versao=0,
            correlation_id=uuid4(),
        )

    def test_edicoes_simultaneas_da_mesma_versao(self):
        """US21-C5: uma vence e a outra recebe conflito."""
        resultados = executar_em_paralelo(
            [lambda: self.editar('a'), lambda: self.editar('b')]
        )
        conflitos = [r for r in resultados if isinstance(r, TratamentoDesatualizado)]
        self.assertEqual(len(conflitos), 1, resultados)
        self.assertEqual(Tratamento.objects.get().versao, 1)
        self.assertEqual(RegistroAuditoria.objects.count(), 1)

    def test_encerramentos_simultaneos(self):
        """US21-C4: apenas um tem efeito e nenhum falha."""
        resultados = executar_em_paralelo([self.encerrar, self.encerrar])
        self.assertEqual(sorted(resultados, key=bool), [False, True], resultados)
        self.assertEqual(Tratamento.objects.get().versao, 1)
        self.assertEqual(RegistroAuditoria.objects.count(), 1)

    def test_objetivo_aguarda_o_encerramento_em_andamento(self):
        """US21-C9: quem escreve objetivo durante o encerramento é recusado."""
        encerrado, tentando = threading.Event(), threading.Event()

        def encerrando():
            with transaction.atomic():
                self.encerrar()
                encerrado.set()
                tentando.wait(timeout=10)
                time.sleep(0.5)  # a outra thread fica esperando o bloqueio

        def escrevendo():
            encerrado.wait(timeout=10)
            tentando.set()
            return cadastrar_objetivo(
                profissional=self.ana, tratamento_id=self.tratamento.pk, descricao='x',
            )

        resultados = executar_em_paralelo([encerrando, escrevendo])
        self.assertIsNone(resultados[0], resultados)
        self.assertIsInstance(resultados[1], TratamentoEncerrado, resultados)
        self.assertFalse(ObjetivoTerapeutico.objects.exists())


class ObjetivosDeTratamentoEncerradoTests(BaseTratamentoTests):

    def setUp(self):
        super().setUp()
        self.objetivo = ObjetivoTerapeutico.objects.create(
            tratamento=self.tratamento, descricao='Reduzir ansiedade',
        )
        self.url = self.rota('cadastroGestaoObjetivo')

    def envios(self):
        return (
            {'acao': 'cadastrar', 'descricao': 'Novo'},
            {'acao': 'cadastrar', 'descricao': ''},
            {'acao': 'status', 'objetivo_id': self.objetivo.pk,
             'status': 'CONCLUIDO', 'versao': 0},
            {'acao': 'status', 'objetivo_id': self.objetivo.pk,
             'status': 'XYZ', 'versao': 0},
        )

    def assertObjetivosIntactos(self):
        self.assertEqual(
            list(ObjetivoTerapeutico.objects.values_list('descricao', 'status', 'versao')),
            [('Reduzir ansiedade', 'PENDENTE', 0)],
        )

    def assertRecusados(self):
        for dados in self.envios():
            with self.subTest(dados=dados):
                response = self.client.post(self.url, dados)
                self.assertContains(response, 'somente leitura', status_code=409)
                self.assertContains(response, 'Reduzir ansiedade', status_code=409)
                self.assertNotContains(response, 'name="acao"', status_code=409)
        self.assertObjetivosIntactos()

    def test_tela_sem_formularios(self):
        """US21-C9: descrições e status aparecem, sem formulários."""
        self.encerrar()
        response = self.client.get(self.url)
        self.assertContains(response, 'Reduzir ansiedade')
        self.assertContains(response, 'Pendente')
        self.assertContains(response, 'somente leitura')
        self.assertNotContains(response, 'name="acao"')

    def test_envios_recusados(self):
        """US21-C9: novo objetivo e novo status respondem 409."""
        self.encerrar()
        self.assertRecusados()

    def test_encerramento_entre_a_abertura_e_o_envio(self):
        """US21-C9: a tela aberta antes do encerramento não grava depois."""
        self.assertContains(self.client.get(self.url), 'name="acao"')
        self.encerrar()
        self.assertRecusados()

    def test_service_recusa_mesmo_sem_passar_pela_tela(self):
        """US21-C9: a regra vale no service."""
        self.encerrar()
        with self.assertRaises(TratamentoEncerrado):
            cadastrar_objetivo(
                profissional=self.ana, tratamento_id=self.tratamento.pk, descricao='x',
            )
        with self.assertRaises(TratamentoEncerrado):
            atualizar_status_objetivo(
                profissional=self.ana, tratamento_id=self.tratamento.pk,
                objetivo_id=self.objetivo.pk, status='CONCLUIDO', versao=0,
            )
        self.assertObjetivosIntactos()

    def test_encerrado_apos_a_leitura_da_view(self):
        """US21-C9: se o service recusar no meio da requisição, responde 409."""
        for nome, dados in (
            ('cadastrar_objetivo', self.envios()[0]),
            ('atualizar_status_objetivo', self.envios()[2]),
        ):
            with self.subTest(nome=nome):
                with patch(f'agenda.views.{nome}', side_effect=TratamentoEncerrado):
                    response = self.client.post(self.url, dados)
                self.assertContains(response, 'somente leitura', status_code=409)


class AcoesNaFichaTests(BaseTratamentoTests):

    def test_tratamento_ativo_oferece_as_acoes(self):
        """US21-C8: editar, encerrar e objetivos no tratamento ativo."""
        response = self.client.get(self.ficha())
        for nome in ('edicaoTratamento', 'encerramentoTratamento', 'cadastroGestaoObjetivo'):
            self.assertContains(response, self.rota(nome))
        self.assertContains(response, 'Confirmar encerramento')
        self.assertContains(response, 'name="versao" value="0"')

    def test_encerrado_so_oferece_os_objetivos(self):
        """US21-C8: a ficha não oferece editar nem encerrar."""
        self.encerrar()
        response = self.client.get(self.ficha())
        self.assertContains(response, '(encerrado)')
        self.assertContains(response, self.rota('cadastroGestaoObjetivo'))
        self.assertNotContains(response, self.rota('edicaoTratamento'))
        self.assertNotContains(response, self.rota('encerramentoTratamento'))


def formulario_do_admin(response):
    """Reproduz o envio da tela do Admin, com os inlines, sem alterações."""
    formularios = [response.context['adminform'].form]
    for inline in response.context['inline_admin_formsets']:
        formularios.append(inline.formset.management_form)
        formularios.extend(inline.formset.forms)
    dados = {}
    for formulario in formularios:
        for campo in formulario:
            valor = campo.value()
            if isinstance(campo.field, SplitDateTimeField):
                valor = timezone.localtime(valor) if valor else None
                dados[f'{campo.html_name}_0'] = f'{valor:%d/%m/%Y}' if valor else ''
                dados[f'{campo.html_name}_1'] = f'{valor:%H:%M:%S}' if valor else ''
                continue
            if valor is None or valor is False:
                continue
            if isinstance(valor, date):
                valor = f'{valor:%d/%m/%Y}'
            dados[campo.html_name] = 'on' if valor is True else valor
    return dados


class AdminTratamentoTests(BaseTratamentoTests):

    def setUp(self):
        super().setUp()
        entrar_como_admin(self.client)
        self.objetivo = ObjetivoTerapeutico.objects.create(
            tratamento=self.tratamento, descricao='Reduzir ansiedade',
        )
        self.url = reverse('admin:agenda_tratamento_change', args=[self.tratamento.pk])
        self.url_paciente = reverse('admin:agenda_paciente_change', args=[self.paciente.pk])

    def encerrar_no_banco(self):
        Tratamento.objects.filter(pk=self.tratamento.pk).update(ativo=False, versao=1)

    def enviar(self, url, **mudancas):
        dados = formulario_do_admin(self.client.get(url))
        dados.update(mudancas)
        return self.client.post(url, dados)

    def prefixo_do_tratamento(self):
        return 'tratamentos-0-'

    def test_ativo_desabilitado_nas_duas_telas(self):
        """US21-C11: no tratamento encerrado o campo é somente leitura."""
        self.encerrar_no_banco()
        form = self.client.get(self.url).context['adminform'].form
        self.assertTrue(form.fields['ativo'].disabled)
        response = self.client.get(self.url_paciente)
        inline = next(
            i for i in response.context['inline_admin_formsets']
            if i.formset.model is Tratamento
        )
        self.assertTrue(inline.formset.forms[0].fields['ativo'].disabled)
        self.assertFalse(inline.formset.empty_form.fields['ativo'].disabled)

    def test_envio_manipulado_nao_reativa_na_tela_do_tratamento(self):
        """US21-C11: ativo=on é ignorado; outros campos seguem editáveis."""
        self.encerrar_no_banco()
        response = self.enviar(self.url, ativo='on', objetivo='Correção')
        self.assertEqual(response.status_code, 302)
        t = Tratamento.objects.get(pk=self.tratamento.pk)
        self.assertEqual((t.ativo, t.objetivo, t.versao), (False, 'Correção', 2))

    def test_envio_manipulado_nao_reativa_na_tela_do_paciente(self):
        """US21-C11: o inline do paciente também ignora ativo=on."""
        self.encerrar_no_banco()
        prefixo = self.prefixo_do_tratamento()
        response = self.enviar(
            self.url_paciente,
            **{prefixo + 'ativo': 'on', prefixo + 'objetivo': 'Correção'},
        )
        self.assertEqual(response.status_code, 302)
        t = Tratamento.objects.get(pk=self.tratamento.pk)
        self.assertEqual((t.ativo, t.objetivo, t.versao), (False, 'Correção', 2))

    def test_alteracao_pelo_admin_aumenta_a_versao(self):
        """US21-C5: um formulário aberto antes passa a conflitar."""
        self.assertEqual(self.enviar(self.url, objetivo='Pelo Admin').status_code, 302)
        self.assertEqual(self.foto()['versao'], 1)
        self.client.force_login(self.ana.user)
        self.assertEqual(self.editar(objetivo='atrasada').status_code, 409)

    def test_salvar_sem_mudar_nao_aumenta_a_versao(self):
        """US21-C5: nas duas telas, envio idêntico mantém a versão."""
        for url in (self.url, self.url_paciente):
            with self.subTest(url=url):
                self.assertEqual(self.enviar(url).status_code, 302)
                self.assertEqual(self.foto()['versao'], 0)

    def test_versao_nao_e_editavel(self):
        """US21-C5: a versão enviada pelo Admin é ignorada."""
        self.enviar(self.url, versao='50')
        self.assertEqual(self.foto()['versao'], 0)

    def test_admin_ainda_encerra_um_tratamento_ativo(self):
        """US21-C11: o bloqueio vale somente depois de encerrado."""
        dados = formulario_do_admin(self.client.get(self.url))
        del dados['ativo']
        self.assertEqual(self.client.post(self.url, dados).status_code, 302)
        self.assertEqual((self.foto()['ativo'], self.foto()['versao']), (False, 1))

    def test_inline_de_objetivos_bloqueado(self):
        """US21-C11: sem incluir, alterar ou apagar objetivos."""
        self.encerrar_no_banco()
        response = self.enviar(self.url, **{
            'objetivos-TOTAL_FORMS': '2',
            'objetivos-0-id': self.objetivo.pk,
            'objetivos-0-tratamento': self.tratamento.pk,
            'objetivos-0-descricao': 'Alterado',
            'objetivos-0-status': 'CONCLUIDO',
            'objetivos-0-DELETE': 'on',
            'objetivos-1-tratamento': self.tratamento.pk,
            'objetivos-1-descricao': 'Incluído',
            'objetivos-1-status': 'PENDENTE',
        })
        self.assertLess(response.status_code, 500)
        self.assertEqual(
            list(ObjetivoTerapeutico.objects.values_list('descricao', 'status')),
            [('Reduzir ansiedade', 'PENDENTE')],
        )

    def test_telas_do_objetivo_bloqueadas(self):
        """US21-C11: alterar e apagar respondem 403."""
        self.encerrar_no_banco()
        base = 'admin:agenda_objetivoterapeutico_'
        alterar = reverse(base + 'change', args=[self.objetivo.pk])
        apagar = reverse(base + 'delete', args=[self.objetivo.pk])
        self.assertEqual(self.client.get(alterar).status_code, 200)
        response = self.client.post(alterar, {
            'tratamento': self.tratamento.pk, 'descricao': 'x', 'status': 'CONCLUIDO',
            'versao': 0,
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.post(apagar, {'post': 'yes'}).status_code, 403)
        response = self.client.post(reverse(base + 'changelist'), {
            'action': 'delete_selected', '_selected_action': [self.objetivo.pk],
            'post': 'yes',
        })
        self.assertEqual(response.status_code, 403)
        self.objetivo.refresh_from_db()
        self.assertEqual(self.objetivo.descricao, 'Reduzir ansiedade')

    def test_nao_inclui_nem_move_objetivo_para_encerrado(self):
        """US21-C11: o tratamento encerrado não é uma opção válida."""
        outro = criar_tratamento(self.paciente)
        movel = ObjetivoTerapeutico.objects.create(tratamento=outro, descricao='Móvel')
        self.encerrar_no_banco()
        base = 'admin:agenda_objetivoterapeutico_'
        dados = {
            'tratamento': self.tratamento.pk, 'descricao': 'x', 'status': 'PENDENTE',
            'versao': 0,
        }
        for url in (reverse(base + 'add'), reverse(base + 'change', args=[movel.pk])):
            with self.subTest(url=url):
                response = self.client.post(url, dados)
                self.assertEqual(response.status_code, 200)
                self.assertIn('tratamento', response.context['adminform'].form.errors)
        self.assertEqual(self.tratamento.objetivos.count(), 1)

    def test_objetivo_de_tratamento_ativo_continua_editavel(self):
        """US21-C11: o bloqueio não atinge tratamentos ativos."""
        url = reverse('admin:agenda_objetivoterapeutico_change', args=[self.objetivo.pk])
        response = self.client.post(url, {
            'tratamento': self.tratamento.pk, 'descricao': 'Ajustado',
            'status': 'ANDAMENTO', 'versao': 0,
        })
        self.assertEqual(response.status_code, 302)
        self.objetivo.refresh_from_db()
        self.assertEqual(self.objetivo.descricao, 'Ajustado')


class AdminForaDeTransacaoTests(TransactionTestCase):
    """US21-C11: sem a transação do TestCase, como em produção.

    No PostgreSQL, um bloqueio de linha fora de transação é um erro.
    """

    def setUp(self):
        entrar_como_admin(self.client)
        self.tratamento = criar_tratamento(
            criar_paciente(criar_profissional('ana', '0211111'))
        )

    def test_acao_em_massa_na_listagem_de_tratamentos(self):
        """US21-C11: a confirmação de exclusão em massa continua funcionando."""
        response = self.client.post(reverse('admin:agenda_tratamento_changelist'), {
            'action': 'delete_selected', '_selected_action': [self.tratamento.pk],
        })
        self.assertEqual(response.status_code, 200)

    def test_envio_nas_telas_de_tratamento_paciente_e_objetivo(self):
        """US21-C11: os envios com bloqueio de linha são aceitos."""
        for url in (
            reverse('admin:agenda_tratamento_change', args=[self.tratamento.pk]),
            reverse('admin:agenda_paciente_change', args=[self.tratamento.paciente_id]),
        ):
            with self.subTest(url=url):
                dados = formulario_do_admin(self.client.get(url))
                self.assertEqual(self.client.post(url, dados).status_code, 302)
        response = self.client.post(reverse('admin:agenda_objetivoterapeutico_add'), {
            'tratamento': self.tratamento.pk, 'descricao': 'x',
            'status': 'PENDENTE', 'versao': 0,
        })
        self.assertEqual(response.status_code, 302)
