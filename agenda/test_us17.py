"""US17: observações de consulta (tipos, status, auditoria, cifra, idempotência)."""
 
import hashlib
from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4
 
from cryptography.fernet import Fernet
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, NotSupportedError, connection, models
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
 
from . import cifra
from .models import (
    Consulta, ObservacaoConsulta, Paciente, RegistroAuditoria,
    RequisicaoIdempotente,
)
from .services import (
    ChaveIdempotenciaReutilizada, PacienteComRegistrosClinicos,
    ConsultaIndisponivel, ConsultaNaoRealizada, excluir_paciente,
    registrar_observacao,
)
from .tests import criar_profissional, executar_em_paralelo
 
TIPOS = ObservacaoConsulta.Tipo
TEXTO = 'Relato muito sigiloso do paciente sobre a infância'
 
 
def texto_no_banco(observacao_id):
    """O que está gravado de verdade, sem passar pelo campo do modelo."""
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT observacao FROM observacao_consulta WHERE id = %s',
            [observacao_id],
        )
        return cursor.fetchone()[0]
 
 
class ObservacaoBase(TestCase):
    def setUp(self):
        self.ana = criar_profissional('ana', '0211111')
        self.bruno = criar_profissional('bruno', '0222222')
        self.paciente = self.criar_paciente(self.ana, 'Paciente Ana')
        self.alheio = self.criar_paciente(self.bruno, 'Paciente Sigiloso')
        self.consulta = self.criar_consulta(self.paciente)
        self.consulta_alheia = self.criar_consulta(self.alheio)
        self.client.force_login(self.ana.user)
        self.url = reverse('adicionarObservacao', args=[self.consulta.pk])
        self.ficha = reverse('fichaPaciente', args=[self.paciente.pk])
 
    def criar_paciente(self, profissional, nome):
        return Paciente.objects.create(
            profissional=profissional, nome=nome, telefone='87999990000',
        )
 
    def criar_consulta(self, paciente, status=Consulta.Status.REALIZADA, dias=1):
        return Consulta.objects.create(
            paciente=paciente, status=status,
            data_hora=timezone.now() - timedelta(days=dias),
        )
 
    def enviar(self, tipo=TIPOS.EVOLUCAO, texto=TEXTO, url=None, **extras):
        return self.client.post(
            url or self.url, {'tipo': tipo, 'observacao': texto, **extras},
        )
 
    def auditorias(self):
        return RegistroAuditoria.objects.filter(acao=RegistroAuditoria.Acao.OBSERVACAO)
 
    def assert_nada_gravado(self):
        self.assertFalse(ObservacaoConsulta.objects.exists())
        self.assertFalse(self.auditorias().exists())
 
 
class InclusaoTests(ObservacaoBase):
    def test_registra_vinculada_a_consulta_com_data_do_servidor(self):
        antes = timezone.now()
        resposta = self.enviar(TIPOS.EVOLUCAO)
        depois = timezone.now()
 
        self.assertRedirects(resposta, self.ficha)
        observacao = ObservacaoConsulta.objects.get()
        self.assertEqual(observacao.consulta, self.consulta)
        self.assertEqual(observacao.tipo, TIPOS.EVOLUCAO)
        self.assertEqual(observacao.observacao, TEXTO)
        self.assertTrue(antes <= observacao.data_registro <= depois)
 
    def test_data_enviada_no_corpo_e_ignorada(self):
        self.enviar(data_registro='2000-01-01T00:00:00', consulta=self.consulta_alheia.pk)
        observacao = ObservacaoConsulta.objects.get()
        self.assertGreater(observacao.data_registro.year, 2000)
        self.assertEqual(observacao.consulta, self.consulta)
 
    def test_aceita_cada_um_dos_tres_tipos(self):
        for tipo in (TIPOS.PROBLEMA, TIPOS.EVOLUCAO, TIPOS.OUTRO):
            with self.subTest(tipo=tipo):
                self.assertRedirects(self.enviar(tipo, f'texto {tipo}'), self.ficha)
        self.assertEqual(
            set(ObservacaoConsulta.objects.values_list('tipo', flat=True)),
            {'PROBLEMA', 'EVOLUCAO', 'OUTRO'},
        )
 
    def test_qualquer_outro_tipo_e_rejeitado_com_erro_de_validacao(self):
        for tipo in ('XYZ', '', 'evolucao', 'EVOLUCAO ', 'DIAGNOSTICO'):
            with self.subTest(tipo=tipo):
                resposta = self.enviar(tipo)
                self.assertEqual(resposta.status_code, 200)
                self.assertIn('tipo', resposta.context['form'].errors)
        self.assert_nada_gravado()
 
    def test_servico_tambem_recusa_tipo_invalido(self):
        with self.assertRaises(ValidationError):
            registrar_observacao(
                profissional=self.ana, consulta_id=self.consulta.pk,
                tipo='XYZ', texto=TEXTO, correlation_id=uuid4(),
            )
        self.assert_nada_gravado()
 
    def test_texto_vazio_ou_so_espacos_e_rejeitado(self):
        for texto in ('', '   ', '\n\r\n'):
            with self.subTest(texto=texto):
                resposta = self.enviar(texto=texto)
                self.assertIn('observacao', resposta.context['form'].errors)
        self.assert_nada_gravado()
 
    def test_texto_acima_do_limite_e_rejeitado(self):
        resposta = self.enviar(texto='x' * 5001)
        self.assertIn('observacao', resposta.context['form'].errors)
        self.assert_nada_gravado()
 
    def test_varias_observacoes_na_mesma_consulta_sao_mantidas(self):
        self.enviar(TIPOS.PROBLEMA, 'primeira')
        self.enviar(TIPOS.EVOLUCAO, 'segunda')
        textos = [o.observacao for o in self.consulta.observacoes.order_by('pk')]
        self.assertEqual(textos, ['primeira', 'segunda'])
        self.assertEqual(self.auditorias().count(), 2)
 
    def test_quebras_de_linha_do_navegador_sao_normalizadas(self):
        self.enviar(texto='linha 1\r\nlinha 2')
        self.assertEqual(ObservacaoConsulta.objects.get().observacao, 'linha 1\nlinha 2')
 
    def test_tela_de_inclusao_mostra_a_consulta_e_a_chave(self):
        resposta = self.client.get(self.url)
        self.assertEqual(resposta.status_code, 200)
        self.assertContains(resposta, 'Paciente Ana')
        self.assertContains(resposta, 'name="chave_idempotencia"')
        self.assertNotContains(resposta, 'name="data_registro"')
        self.assertNotContains(resposta, 'name="profissional')
 
    def test_exige_login(self):
        self.client.logout()
        resposta = self.enviar()
        self.assertRedirects(resposta, f"{reverse('login')}?next={self.url}")
        self.assert_nada_gravado()
 
 
class ConsultaNaoRealizadaTests(ObservacaoBase):
    def test_agendada_e_cancelada_sao_rejeitadas(self):
        for status in (Consulta.Status.AGENDADA, Consulta.Status.CANCELADA):
            with self.subTest(status=status):
                consulta = self.criar_consulta(self.paciente, status)
                url = reverse('adicionarObservacao', args=[consulta.pk])
                resposta = self.enviar(url=url)
                self.assertEqual(resposta.status_code, 409)
                self.assertContains(resposta, 'consultas realizadas', status_code=409)
                # A tela abre só para consulta realizada.
                self.assertRedirects(self.client.get(url), self.ficha)
        self.assert_nada_gravado()
 
    def test_servico_le_o_status_dentro_da_transacao(self):
        consulta = self.criar_consulta(self.paciente, Consulta.Status.AGENDADA)
        with self.assertRaises(ConsultaNaoRealizada):
            registrar_observacao(
                profissional=self.ana, consulta_id=consulta.pk,
                tipo=TIPOS.OUTRO, texto=TEXTO, correlation_id=uuid4(),
            )
        # Realizada depois: a mesma chamada passa.
        Consulta.objects.filter(pk=consulta.pk).update(status=Consulta.Status.REALIZADA)
        observacao, criada = registrar_observacao(
            profissional=self.ana, consulta_id=consulta.pk,
            tipo=TIPOS.OUTRO, texto=TEXTO, correlation_id=uuid4(),
        )
        self.assertTrue(criada)
 
    def test_ficha_oferece_o_link_so_para_consulta_realizada(self):
        agendada = self.criar_consulta(self.paciente, Consulta.Status.AGENDADA)
        resposta = self.client.get(self.ficha)
        self.assertContains(resposta, self.url)
        self.assertNotContains(
            resposta, reverse('adicionarObservacao', args=[agendada.pk]),
        )
 
 
class IsolamentoObservacaoTests(ObservacaoBase):
    """RN01: acesso cruzado entre dois profissionais."""
 
    def test_consulta_alheia_responde_404_igual_a_inexistente(self):
        alheia = reverse('adicionarObservacao', args=[self.consulta_alheia.pk])
        inexistente = reverse('adicionarObservacao', args=[999999])
        for url in (alheia, inexistente):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.enviar(url=url).status_code, 404)
        self.assert_nada_gravado()
 
    def test_servico_trata_consulta_alheia_como_indisponivel(self):
        with self.assertRaises(ConsultaIndisponivel):
            registrar_observacao(
                profissional=self.ana, consulta_id=self.consulta_alheia.pk,
                tipo=TIPOS.OUTRO, texto=TEXTO, correlation_id=uuid4(),
            )
        self.assert_nada_gravado()
 
    def test_profissional_no_corpo_ou_na_url_e_ignorado(self):
        self.enviar(profissional=self.bruno.pk, profissional_id=self.bruno.pk)
        self.assertEqual(self.auditorias().get().profissional_id, self.ana.pk)
        self.client.post(
            self.url + f'?profissional_id={self.bruno.pk}',
            {'tipo': TIPOS.OUTRO, 'observacao': 'outra'},
        )
        self.assertEqual(
            set(self.auditorias().values_list('profissional_id', flat=True)),
            {self.ana.pk},
        )
 
    def test_a_ficha_nao_mostra_observacao_de_outro_profissional(self):
        ObservacaoConsulta.objects.create(
            consulta=self.consulta_alheia, tipo=TIPOS.OUTRO, observacao='segredo do bruno',
        )
        self.assertNotContains(self.client.get(self.ficha), 'segredo do bruno')
 
 
class AuditoriaObservacaoTests(ObservacaoBase):
    def test_grava_evento_com_profissional_consulta_acao_e_momento(self):
        antes = timezone.now()
        self.enviar()
        registro = self.auditorias().get()
        self.assertEqual(registro.profissional_id, self.ana.pk)
        self.assertEqual(registro.entidade, 'consulta')
        self.assertEqual(registro.registro_id, self.consulta.pk)
        self.assertEqual(registro.acao, RegistroAuditoria.Acao.OBSERVACAO)
        self.assertGreaterEqual(registro.ocorrido_em, antes)
        self.assertIsNotNone(registro.correlation_id)
 
    def test_o_texto_nao_aparece_na_trilha(self):
        self.enviar()
        registro = self.auditorias().get()
        for valor in (registro.campos, registro.entidade, registro.acao,
                      str(registro), registro.correlation_id):
            self.assertNotIn(TEXTO, str(valor))
        self.assertEqual(registro.campos, ['tipo', 'observacao'])
 
    def test_falha_na_trilha_desfaz_a_observacao(self):
        with patch(
            'agenda.services.RegistroAuditoria.objects.create',
            side_effect=DatabaseError('falha de auditoria'),
        ):
            with self.assertLogs('agenda.views', level='ERROR') as logs:
                resposta = self.enviar()
 
        self.assertEqual(resposta.status_code, 503)
        self.assertNotContains(resposta, TEXTO, status_code=503)
        self.assert_nada_gravado()
        # Nunca o texto nos logs: só ids.
        self.assertNotIn(TEXTO, '\n'.join(logs.output))
        self.assertIn(str(self.consulta.pk), '\n'.join(logs.output))
 
    def test_falha_na_trilha_nao_consome_a_chave(self):
        chave = str(uuid4())
        with patch(
            'agenda.services.RegistroAuditoria.objects.create',
            side_effect=DatabaseError('falha'),
        ):
            with self.assertLogs('agenda.views', level='ERROR'):
                self.enviar(chave_idempotencia=chave)
        self.assertFalse(RequisicaoIdempotente.objects.exists())
        self.assertRedirects(self.enviar(chave_idempotencia=chave), self.ficha)
        self.assertEqual(ObservacaoConsulta.objects.count(), 1)
 
    def test_trilha_continua_append_only(self):
        self.enviar()
        with self.assertRaises(Exception):
            self.auditorias().delete()
 
 
class IdempotenciaObservacaoTests(ObservacaoBase):
    def test_mesma_chave_e_mesmo_corpo_nao_duplicam(self):
        chave = str(uuid4())
        primeira = self.enviar(chave_idempotencia=chave)
        segunda = self.client.post(
            self.url, {'tipo': TIPOS.EVOLUCAO, 'observacao': TEXTO,
                       'chave_idempotencia': chave}, follow=True,
        )
        self.assertRedirects(primeira, self.ficha)
        self.assertContains(segunda, 'já havia sido registrada')
        self.assertEqual(ObservacaoConsulta.objects.count(), 1)
        self.assertEqual(self.auditorias().count(), 1)
 
    def test_cabecalho_idempotency_key_tambem_vale(self):
        cabecalho = {'Idempotency-Key': str(uuid4())}
        dados = {'tipo': TIPOS.OUTRO, 'observacao': TEXTO}
        self.client.post(self.url, dados, headers=cabecalho)
        self.client.post(self.url, dados, headers=cabecalho)
        self.assertEqual(ObservacaoConsulta.objects.count(), 1)
 
    def test_mesma_chave_com_outro_corpo_responde_422(self):
        chave = str(uuid4())
        self.enviar(chave_idempotencia=chave)
        resposta = self.enviar(texto='outro texto', chave_idempotencia=chave)
        self.assertEqual(resposta.status_code, 422)
        self.assertEqual(ObservacaoConsulta.objects.count(), 1)
 
    def test_chave_e_isolada_por_profissional(self):
        chave = str(uuid4())
        self.enviar(chave_idempotencia=chave)
        self.client.force_login(self.bruno.user)
        url = reverse('adicionarObservacao', args=[self.consulta_alheia.pk])
        self.enviar(url=url, chave_idempotencia=chave)
        self.assertEqual(ObservacaoConsulta.objects.count(), 2)
 
    def test_falha_de_validacao_nao_consome_a_chave(self):
        chave = str(uuid4())
        agendada = self.criar_consulta(self.paciente, Consulta.Status.AGENDADA)
        url = reverse('adicionarObservacao', args=[agendada.pk])
        self.assertEqual(self.enviar(url=url, chave_idempotencia=chave).status_code, 409)
        self.assertFalse(RequisicaoIdempotente.objects.exists())
        Consulta.objects.filter(pk=agendada.pk).update(status=Consulta.Status.REALIZADA)
        self.assertRedirects(self.enviar(url=url, chave_idempotencia=chave), self.ficha)
 
    def test_o_registro_aponta_para_a_observacao_e_nao_guarda_hash_simples(self):
        chave = str(uuid4())
        self.enviar(chave_idempotencia=chave)
        registro = RequisicaoIdempotente.objects.get()
        self.assertEqual(registro.observacao, ObservacaoConsulta.objects.get())
        self.assertEqual(registro.escopo, 'registrar_observacao')
        simples = hashlib.sha256(
            f'{self.consulta.pk}|{TIPOS.EVOLUCAO}|{TEXTO}'.encode()
        ).hexdigest()
        self.assertNotEqual(registro.payload_hash, simples)
        self.assertNotEqual(registro.payload_hash, hashlib.sha256(TEXTO.encode()).hexdigest())
        self.assertNotIn(TEXTO, registro.payload_hash)
 
    def test_servico_devolve_a_mesma_observacao_no_reenvio(self):
        dados = dict(
            profissional=self.ana, consulta_id=self.consulta.pk, tipo=TIPOS.OUTRO,
            texto=TEXTO, chave_idempotencia=str(uuid4()),
        )
        primeira, criada1 = registrar_observacao(correlation_id=uuid4(), **dados)
        segunda, criada2 = registrar_observacao(correlation_id=uuid4(), **dados)
        self.assertEqual((criada1, criada2), (True, False))
        self.assertEqual(primeira.pk, segunda.pk)
        with self.assertRaises(ChaveIdempotenciaReutilizada):
            registrar_observacao(
                correlation_id=uuid4(), **{**dados, 'texto': 'diferente'},
            )
 
 
@skipUnlessDBFeature('has_select_for_update')
class IdempotenciaConcorrenteTests(TransactionTestCase):
    """Em SQLite (sem SELECT ... FOR UPDATE) esta classe é pulada."""
 
    def test_mesma_chave_simultanea_cria_uma_so_observacao(self):
        ana = criar_profissional('ana', '0211111')
        paciente = Paciente.objects.create(
            profissional=ana, nome='P', telefone='87999990000',
        )
        consulta = Consulta.objects.create(
            paciente=paciente, status=Consulta.Status.REALIZADA,
            data_hora=timezone.now(),
        )
        chave = str(uuid4())
        resultados = executar_em_paralelo([
            (lambda: registrar_observacao(
                profissional=ana, consulta_id=consulta.pk, tipo=TIPOS.OUTRO,
                texto=TEXTO, correlation_id=uuid4(), chave_idempotencia=chave,
            ))
            for _ in range(2)
        ])
        self.assertTrue(all(isinstance(r, tuple) for r in resultados), resultados)
        self.assertEqual(resultados[0][0].pk, resultados[1][0].pk)
        self.assertEqual(sorted(r[1] for r in resultados), [False, True])
        self.assertEqual(ObservacaoConsulta.objects.count(), 1)
        self.assertEqual(
            RegistroAuditoria.objects.filter(acao=RegistroAuditoria.Acao.OBSERVACAO).count(), 1,
        )
 
 
class CifraEmRepousoTests(ObservacaoBase):
    def test_o_banco_guarda_o_texto_cifrado_e_a_leitura_devolve_o_claro(self):
        self.enviar()
        observacao = ObservacaoConsulta.objects.get()
        gravado = texto_no_banco(observacao.pk)
        self.assertTrue(gravado.startswith('enc:v1:'))
        self.assertNotIn(TEXTO, gravado)
        self.assertNotIn('sigiloso', gravado)
        self.assertEqual(observacao.observacao, TEXTO)
 
    def test_ficha_mostra_o_texto_decifrado(self):
        self.enviar()
        self.assertContains(self.client.get(self.ficha), TEXTO)
 
    def test_todos_os_caminhos_do_orm_gravam_cifrado(self):
        criada = ObservacaoConsulta.objects.create(
            consulta=self.consulta, tipo=TIPOS.OUTRO, observacao='via create',
        )
        em_massa = ObservacaoConsulta.objects.bulk_create([ObservacaoConsulta(
            consulta=self.consulta, tipo=TIPOS.OUTRO, observacao='via bulk',
        )])[0]
        atualizada = ObservacaoConsulta.objects.create(
            consulta=self.consulta, tipo=TIPOS.OUTRO, observacao='antes',
        )
        ObservacaoConsulta.objects.filter(pk=atualizada.pk).update(observacao='via update')
 
        for observacao, claro in ((criada, 'via create'), (em_massa, 'via bulk'),
                                  (atualizada, 'via update')):
            with self.subTest(claro=claro):
                gravado = texto_no_banco(observacao.pk)
                self.assertTrue(gravado.startswith('enc:v1:'))
                self.assertNotIn(claro, gravado)
                observacao.refresh_from_db()
                self.assertEqual(observacao.observacao, claro)
 
    def test_cifras_diferentes_para_o_mesmo_texto(self):
        a = ObservacaoConsulta.objects.create(consulta=self.consulta, observacao='igual')
        b = ObservacaoConsulta.objects.create(consulta=self.consulta, observacao='igual')
        self.assertNotEqual(texto_no_banco(a.pk), texto_no_banco(b.pk))
 
    def test_nao_ha_filtro_pelo_texto_cifrado(self):
        with self.assertRaises(NotSupportedError):
            list(ObservacaoConsulta.objects.filter(observacao='x'))
        with self.assertRaises(NotSupportedError):
            list(ObservacaoConsulta.objects.filter(observacao__icontains='x'))
        self.assertEqual(ObservacaoConsulta.objects.filter(observacao__isnull=True).count(), 0)
 
    def test_texto_com_acentos_e_emoji_ida_e_volta(self):
        texto = 'Ação: ansiedade ↑, sono ↓ 😴 — “aspas”'
        observacao = ObservacaoConsulta.objects.create(
            consulta=self.consulta, observacao=texto,
        )
        observacao.refresh_from_db()
        self.assertEqual(observacao.observacao, texto)
 
    def test_chave_errada_falha_sem_vazar_conteudo(self):
        observacao = ObservacaoConsulta.objects.create(
            consulta=self.consulta, observacao=TEXTO,
        )
        with override_settings(CLINICAL_ENCRYPTION_KEY=Fernet.generate_key().decode()):
            with self.assertRaises(cifra.ErroDeCifra) as contexto:
                ObservacaoConsulta.objects.get(pk=observacao.pk)
        self.assertNotIn(TEXTO, str(contexto.exception))
 
    def test_sem_chave_ou_chave_invalida_nao_grava_nem_le(self):
        for valor in (None, '', 'nao-e-uma-chave'):
            with self.subTest(chave=valor), override_settings(CLINICAL_ENCRYPTION_KEY=valor):
                with self.assertRaises(ImproperlyConfigured) as contexto:
                    ObservacaoConsulta.objects.create(consulta=self.consulta, observacao='x')
                if valor:
                    self.assertNotIn(valor, str(contexto.exception))
 
    def test_giro_de_chave_novas_cifram_com_a_nova_e_as_antigas_abrem(self):
        antiga = Fernet.generate_key().decode()
        nova = Fernet.generate_key().decode()
        with override_settings(CLINICAL_ENCRYPTION_KEY=antiga):
            velha = ObservacaoConsulta.objects.create(consulta=self.consulta, observacao='velha')
        with override_settings(CLINICAL_ENCRYPTION_KEY=f'{nova},{antiga}'):
            recente = ObservacaoConsulta.objects.create(consulta=self.consulta, observacao='recente')
            self.assertEqual(ObservacaoConsulta.objects.get(pk=velha.pk).observacao, 'velha')
        with override_settings(CLINICAL_ENCRYPTION_KEY=nova):
            self.assertEqual(ObservacaoConsulta.objects.get(pk=recente.pk).observacao, 'recente')
            with self.assertRaises(cifra.ErroDeCifra):
                ObservacaoConsulta.objects.get(pk=velha.pk)
 
    def test_texto_puro_legado_continua_legivel_ate_ser_cifrado(self):
        observacao = ObservacaoConsulta.objects.create(consulta=self.consulta, observacao='x')
        with connection.cursor() as cursor:
            cursor.execute(
                'UPDATE observacao_consulta SET observacao = %s WHERE id = %s',
                ['texto antigo em claro', observacao.pk],
            )
        self.assertEqual(
            ObservacaoConsulta.objects.get(pk=observacao.pk).observacao, 'texto antigo em claro',
        )
 
    def test_comando_cifra_o_legado_e_pode_ser_repetido(self):
        cifrada = ObservacaoConsulta.objects.create(consulta=self.consulta, observacao='ja cifrada')
        legado = ObservacaoConsulta.objects.create(consulta=self.consulta, observacao='x')
        with connection.cursor() as cursor:
            cursor.execute(
                'UPDATE observacao_consulta SET observacao = %s WHERE id = %s',
                ['legado em claro', legado.pk],
            )
        antes = texto_no_banco(cifrada.pk)
 
        saida = StringIO()
        call_command('cifrar_observacoes', stdout=saida)
        self.assertIn('1 observação(ões) cifrada(s)', saida.getvalue())
        self.assertTrue(texto_no_banco(legado.pk).startswith('enc:v1:'))
        self.assertNotIn('legado em claro', texto_no_banco(legado.pk))
        self.assertEqual(ObservacaoConsulta.objects.get(pk=legado.pk).observacao, 'legado em claro')
        self.assertEqual(texto_no_banco(cifrada.pk), antes)
 
        saida = StringIO()
        call_command('cifrar_observacoes', stdout=saida)
        self.assertIn('0 observação(ões) cifrada(s)', saida.getvalue())
 
 
class ProtecaoContraExclusaoTests(ObservacaoBase):
    def setUp(self):
        super().setUp()
        self.enviar()
        self.observacao = ObservacaoConsulta.objects.get()
 
    def test_a_fk_da_consulta_e_protect(self):
        campo = ObservacaoConsulta._meta.get_field('consulta')
        self.assertIs(campo.remote_field.on_delete, models.PROTECT)
 
    def test_apagar_a_consulta_nao_apaga_as_observacoes(self):
        with self.assertRaises(ProtectedError):
            self.consulta.delete()
        self.assertTrue(ObservacaoConsulta.objects.filter(pk=self.observacao.pk).exists())
        self.assertTrue(Consulta.objects.filter(pk=self.consulta.pk).exists())
 
    def test_excluir_o_paciente_e_bloqueado_e_nada_e_apagado(self):
        with self.assertRaises(PacienteComRegistrosClinicos):
            excluir_paciente(profissional=self.ana, paciente_id=self.paciente.pk)
        resposta = self.client.post(reverse('exclusaoPaciente', args=[self.paciente.pk]))
        self.assertContains(resposta, '1 observação de consulta', status_code=409)
        self.assertTrue(Paciente.objects.filter(pk=self.paciente.pk).exists())
        self.assertTrue(ObservacaoConsulta.objects.filter(pk=self.observacao.pk).exists())
 
    def test_exclusao_em_cascata_do_paciente_pelo_orm_tambem_e_barrada(self):
        with self.assertRaises(ProtectedError):
            self.paciente.delete()
        self.assertTrue(ObservacaoConsulta.objects.filter(pk=self.observacao.pk).exists())
 
 
class AdminObservacaoTests(ObservacaoBase):
    def setUp(self):
        super().setUp()
        self.admin = get_user_model().objects.create_superuser(
            username='root', email='root@example.com', password='Zx9!kLmQ2#vT',
        )
        self.client.force_login(self.admin)
        self.observacao = ObservacaoConsulta.objects.create(
            consulta=self.consulta, tipo=TIPOS.OUTRO, observacao=TEXTO,
        )
 
    def test_nao_ha_como_incluir_editar_ou_excluir_pelo_admin(self):
        base = 'admin:agenda_observacaoconsulta_'
        self.assertEqual(self.client.get(reverse(base + 'add')).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse(base + 'change', args=[self.observacao.pk]),
                {'tipo': 'PROBLEMA', 'observacao': 'adulterada'},
            ).status_code, 403,
        )
        self.assertEqual(
            self.client.post(
                reverse(base + 'delete', args=[self.observacao.pk]), {'post': 'yes'},
            ).status_code, 403,
        )
        self.observacao.refresh_from_db()
        self.assertEqual(self.observacao.observacao, TEXTO)
 
    def test_listagem_nao_mostra_o_texto(self):
        resposta = self.client.get(reverse('admin:agenda_observacaoconsulta_changelist'))
        self.assertEqual(resposta.status_code, 200)
        self.assertNotContains(resposta, TEXTO)
 
    def test_inline_da_consulta_e_somente_leitura(self):
        from .admin import ObservacaoConsultaInline
        inline = ObservacaoConsultaInline(Consulta, admin.site)
        pedido = self.client.get(reverse('admin:agenda_consulta_changelist')).wsgi_request
        self.assertFalse(inline.has_add_permission(pedido))
        self.assertFalse(inline.has_change_permission(pedido))
        self.assertFalse(inline.has_delete_permission(pedido))
 