"""Testes do #71 – Humanização nas telas (RO07)."""
from datetime import datetime, time, timedelta
from unittest.mock import PropertyMock, patch

from django.apps import apps as django_apps
from django.core.paginator import Paginator
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from .models import Agenda, Consulta, ObservacaoConsulta, Paciente
from .tests import criar_profissional


def _faltam_menos_de_10_minutos_para_meia_noite():
    agora = timezone.localtime()
    meia_noite = timezone.make_aware(
        datetime.combine(agora.date() + timedelta(days=1), time.min)
    )
    return meia_noite - agora < timedelta(minutes=10)


class HumanizacaoTests(TestCase):
    def setUp(self):
        if _faltam_menos_de_10_minutos_para_meia_noite():
            self.skipTest('Perto da meia-noite, "hoje" muda durante o teste.')
        self.ana = criar_profissional('ana', '111111')
        self.paciente = Paciente.objects.create(
            profissional=self.ana, nome='Paciente Humano', telefone='87999990000',
        )
        self.client.force_login(self.ana.user)
        self.daqui_a_pouco = timezone.localtime() + timedelta(minutes=5)

    def abrir_agenda(self, dia):
        return self.client.get(
            reverse('agendaProfissional'), {'semana': dia.isoformat()}
        ).content.decode()

    def test_app_instalada(self):
        """#71-C1: django.contrib.humanize está no INSTALLED_APPS."""
        self.assertTrue(django_apps.is_installed('django.contrib.humanize'))

    def test_agenda_mostra_hoje_e_amanha(self):
        """#71-C2: títulos dos dias mostram "hoje" e "amanhã"; os demais, o formato antigo."""
        amanha = self.daqui_a_pouco + timedelta(days=1)
        depois = self.daqui_a_pouco + timedelta(days=2)
        for data_hora in (self.daqui_a_pouco, amanha, depois):
            Agenda.objects.get_or_create(profissional=self.ana, data_hora=data_hora)

        self.assertIn('<strong>hoje</strong>', self.abrir_agenda(self.daqui_a_pouco.date()))
        self.assertIn('<strong>amanhã</strong>', self.abrir_agenda(amanha.date()))
        self.assertIn(
            f"<strong>{date_format(depois.date(), 'l, d/m')}</strong>",
            self.abrir_agenda(depois.date()),
        )

    def test_consulta_de_hoje_na_agenda_e_na_ficha(self):
        """#71-C3: consulta de hoje aparece como "hoje às HH:MM" na agenda e na ficha."""
        Consulta.objects.create(
            paciente=self.paciente,
            data_hora=self.daqui_a_pouco,
            status=Consulta.Status.REALIZADA,
        )
        esperado = f"hoje às {self.daqui_a_pouco:%H:%M}"

        self.assertIn(f'<td>{esperado}</td>', self.abrir_agenda(self.daqui_a_pouco.date()))
        ficha = self.client.get(
            reverse('fichaPaciente', args=[self.paciente.pk])
        ).content.decode()
        self.assertIn(f'<h3>{esperado} — Realizada</h3>', ficha)

    def test_observacao_recente_relativa_com_title(self):
        """#71-C4: observação recente em tempo relativo, com a data completa no title."""
        consulta = Consulta.objects.create(
            paciente=self.paciente,
            data_hora=timezone.now() - timedelta(hours=1),
            status=Consulta.Status.REALIZADA,
        )
        registro = timezone.now() - timedelta(minutes=5)
        ObservacaoConsulta.objects.create(
            consulta=consulta, observacao='Texto', data_registro=registro,
        )

        ficha = self.client.get(
            reverse('fichaPaciente', args=[self.paciente.pk])
        ).content.decode()

        self.assertIn('5\xa0minutos atrás', ficha)
        self.assertIn(
            f'title="{timezone.localtime(registro):%d/%m/%Y %H:%M}"', ficha
        )

    def test_total_com_separador_de_milhar(self):
        """#71-C5: o total de pacientes aparece com separador de milhar ("1.234")."""
        with patch.object(
            Paginator, 'count', new_callable=PropertyMock, return_value=1234
        ):
            pagina = self.client.get(reverse('listarPacientes')).content.decode()

        self.assertIn('1.234', pagina)
        self.assertNotIn('1234', pagina)
