from django.urls import path

from . import views

urlpatterns = [
    path('google/', views.google_calendario, name='google_calendar'),
    path('google/conectar/', views.google_conectar, name='google_conectar'),
    path('google/callback/', views.google_callback, name='google_callback'),
    path('google/desconectar/', views.google_desconectar, name='google_desconectar'),
]
