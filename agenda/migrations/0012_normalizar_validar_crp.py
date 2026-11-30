import re

import django.core.validators
from django.db import migrations, models


def normalizar_crps(apps, schema_editor):
    Profissional = apps.get_model("agenda", "Profissional")
    db = schema_editor.connection.alias

    atualizacoes = []
    crps_normalizados = {}
    invalidos = []
    duplicados = []

    for pk, crp_original in Profissional.objects.using(db).values_list("pk", "crp"):
        crp = re.sub(r"\D", "", crp_original)
        if not re.fullmatch(r"[0-9]{6,8}", crp):
            invalidos.append(pk)
            continue
        if crp in crps_normalizados:
            duplicados.append((crps_normalizados[crp], pk))
            continue

        crps_normalizados[crp] = pk
        if crp != crp_original:
            atualizacoes.append((pk, crp))

    if invalidos:
        raise RuntimeError(
            "CRPs inválidos após normalização; corrija os registros "
            f"antes de aplicar a migração. IDs: {invalidos[:20]}"
        )
    if duplicados:
        raise RuntimeError(
            "A normalização criaria CRPs duplicados; resolva os conflitos "
            f"antes de aplicar a migração. IDs: {duplicados[:20]}"
        )

    for pk, crp in atualizacoes:
        Profissional.objects.using(db).filter(pk=pk).update(crp=crp)


class Migration(migrations.Migration):

    dependencies = [
        ("agenda", "0011_agenda_automatico_profissional_user_paciente_opcionais"),
    ]

    operations = [
        migrations.RunPython(normalizar_crps, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="profissional",
            name="crp",
            field=models.CharField(
                max_length=20,
                unique=True,
                validators=[
                    django.core.validators.RegexValidator(
                        message=(
                            "Informe um CRP válido: região (2 dígitos) e "
                            "registro (4 a 6 dígitos)."
                        ),
                        regex=r"\A[0-9]{6,8}\Z",
                    )
                ],
            ),
        ),
    ]
