from django.db import migrations


CRIAR = (
    """
    CREATE FUNCTION agenda_auditoria_imutavel() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'registro de auditoria é imutável';
    END;
    $$
    """,
    """
    CREATE TRIGGER agenda_auditoria_imutavel
    BEFORE UPDATE OR DELETE ON agenda_registroauditoria
    FOR EACH ROW EXECUTE FUNCTION agenda_auditoria_imutavel()
    """,
)

REMOVER = (
    'DROP TRIGGER agenda_auditoria_imutavel ON agenda_registroauditoria',
    'DROP FUNCTION agenda_auditoria_imutavel()',
)


def _executar(schema_editor, comandos):
    # O SQLite local fica só com a proteção do modelo.
    if schema_editor.connection.vendor != 'postgresql':
        return
    for comando in comandos:
        schema_editor.execute(comando, params=None)


def criar_gatilho(apps, schema_editor):
    _executar(schema_editor, CRIAR)


def remover_gatilho(apps, schema_editor):
    _executar(schema_editor, REMOVER)


class Migration(migrations.Migration):

    dependencies = [
        ('agenda', '0021_registroauditoria'),
    ]

    operations = [
        migrations.RunPython(criar_gatilho, remover_gatilho),
    ]
