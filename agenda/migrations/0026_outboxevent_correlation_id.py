from django.db import migrations, models
import uuid


class Migration(migrations.Migration):

    dependencies = [
        ('agenda', '0025_consulta_consulta_pac_data_status_idx'),
    ]

    operations = [
        migrations.AddField(
            model_name='outboxevent',
            name='correlation_id',
            field=models.UUIDField(
                db_index=True, default=uuid.uuid4, editable=False
            ),
        ),
    ]
