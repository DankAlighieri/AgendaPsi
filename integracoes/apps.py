from django.apps import AppConfig


class IntegracoesConfig(AppConfig):
    name = 'integracoes'

    def ready(self):
        from . import signals  # noqa: F401
