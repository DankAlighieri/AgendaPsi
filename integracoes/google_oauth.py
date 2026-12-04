from google_auth_oauthlib.flow import Flow
from django.conf import settings

ESCOPOS = ['https://www.googleapis.com/auth/calendar.events']

def criar_flow(state=None, code_verifier=None):
    config = {'web': {
        'client_id': settings.GOOGLE_CLIENT_ID,
        'client_secret': settings.GOOGLE_CLIENT_SECRET,
        'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
        'token_uri': 'https://oauth2.googleapis.com/token',
        'redirect_uris': [settings.GOOGLE_REDIRECT_URI],
    }}
    flow = Flow.from_client_config(
        config,
        scopes=ESCOPOS,
        state=state,
        code_verifier=code_verifier,
    )
    flow.redirect_uri = settings.GOOGLE_REDIRECT_URI
    return flow