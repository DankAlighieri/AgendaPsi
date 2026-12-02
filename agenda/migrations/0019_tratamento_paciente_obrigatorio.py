import django.db.models.deletion
from django.db import migrations, models


def checar_tratamentos_sem_paciente(apps, schema_editor):
    Tratamento = apps.get_model('agenda', 'Tratamento')
    ids = list(
        Tratamento.objects.filter(paciente__isnull=True).values_list('pk', flat=True)
    )
    if ids:
        raise RuntimeError(
            'Migração 0019 interrompida: existem tratamentos sem paciente '
            f'(IDs: {ids}). Associe cada um a um paciente ou remova-os e '
            'rode o migrate novamente.'
        )


class Migration(migrations.Migration):

    dependencies = [
        ('agenda', '0018_cadastro_pendente'),
    ]

    operations = [
        migrations.RunPython(checar_tratamentos_sem_paciente, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='tratamento',
            name='paciente',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name='tratamentos',
                to='agenda.paciente',
            ),
        ),
    ]
