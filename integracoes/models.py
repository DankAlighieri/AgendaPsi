from django.db import models

# Create your models here.
class GoogleCredencial(models.Model):
    profissional = models.OneToOneField(
        'agenda.Profissional', on_delete=models.CASCADE,
        related_name='google_credencial',
    )
    refresh_token_cifrado = models.TextField()
    escopos = models.TextField(blank=True)
    conectado_em = models.DateTimeField(auto_now_add=True)