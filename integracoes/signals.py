from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from agenda.models import OutboxEvent


def _processar_evento(evento_id):
    from .management.commands.process_google_outbox import (
        processar_proximo_evento,
    )

    processar_proximo_evento(evento_id=evento_id)


@receiver(post_save, sender=OutboxEvent)
def agendar_processamento_google(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        transaction.on_commit(
            lambda: _processar_evento(instance.pk),
            robust=True,
        )
