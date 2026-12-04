import requests
from django.contrib import messages
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from agenda.decorators import profissional_required
from .models import GoogleCredencial
from .cifra import cifrar, decifrar
from .google_oauth import criar_flow

# Create your views here.
@profissional_required
def google_conectar(request):
    flow = criar_flow()
    url, state = flow.authorization_url(access_type='offline', prompt='consent')
    request.session['google_oauth_state'] = state
    request.session['google_oauth_code_verifier'] = flow.code_verifier
    return redirect(url)

@profissional_required
def google_callback(request):
    state = request.session.pop('google_oauth_state', None)
    code_verifier = request.session.pop('google_oauth_code_verifier', None)
    if (
        not state
        or state != request.GET.get('state')
        or not code_verifier
    ):
        return HttpResponseBadRequest('Requisição inválida.')
    if 'error' in request.GET:  # o usuário negou o acesso
        messages.error(request, 'A conexão com o Google Agenda não foi autorizada.')
        return redirect('updatePerfilProfissional')

    flow = criar_flow(state=state, code_verifier=code_verifier)
    flow.fetch_token(authorization_response=request.build_absolute_uri())
    creds = flow.credentials
    if not creds.refresh_token:
        messages.error(request, 'O Google não devolveu a autorização. Tente de novo.')
        return redirect('updatePerfilProfissional')

    GoogleCredencial.objects.update_or_create(
        profissional=request.profissional,
        defaults={
            'refresh_token_cifrado': cifrar(creds.refresh_token),
            'escopos': ' '.join(creds.scopes or []),
        },
    )
    messages.success(request, 'Google Agenda conectado.')
    return redirect('updatePerfilProfissional')

@profissional_required
@require_POST
def google_desconectar(request):
    cred = getattr(request.profissional, 'google_credencial', None)
    if cred:
        try:
            requests.post('https://oauth2.googleapis.com/revoke',
                          params={'token': decifrar(cred.refresh_token_cifrado)}, timeout=10)
        except requests.RequestException:
            pass  # mesmo se a revogação falhar, remova a credencial local
        cred.delete()
    return redirect('updatePerfilProfissional')