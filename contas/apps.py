from django.apps import AppConfig


class ContasConfig(AppConfig):
    """Cadastro, login, logout e perfil do profissional.

    Não tem modelos: `Profissional` e `CadastroPendente` ficam na `agenda`.
    A dependência é só `contas` -> `agenda`.
    """

    name = 'contas'
    verbose_name = 'Contas'
