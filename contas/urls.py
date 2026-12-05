from django.urls import path

from . import views

# Sem app_name: os nomes continuam globais ('login', 'logout', ...),
# como antes da separação em aplicações.
urlpatterns = [
    path('cadastroProfissional/', views.cadastroProfissional, name='cadastroProfissional'),
    path('cadastroProfissional/confirmar/', views.confirmarCadastro, name='confirmarCadastro'),
    path('cadastroProfissional/reenviar/', views.reenviarCodigo, name='reenviarCodigo'),
    path('login/', views.loginProfissional, name='login'),
    path('logout/', views.logoutProfissional, name='logout'),
    path('updatePerfil', views.updatePerfilProfissional, name='updatePerfilProfissional'),
    # US25: nomes padrão do Django, usados pelo PasswordResetView e pelo e-mail.
    path('senha/recuperar/', views.RecuperacaoSenhaView.as_view(), name='password_reset'),
    path('senha/recuperar/enviado/', views.RecuperacaoEnviadaView.as_view(), name='password_reset_done'),
    path(
        'senha/redefinir/<uidb64>/<token>/',
        views.RedefinicaoSenhaView.as_view(),
        name='password_reset_confirm',
    ),
]
