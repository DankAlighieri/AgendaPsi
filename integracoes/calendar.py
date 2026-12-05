from datetime import timedelta

import requests
from cryptography.fernet import InvalidToken
from django.conf import settings
from django.utils import timezone
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from .cifra import decifrar
from .google_oauth import ESCOPOS


CALENDAR_EVENTS_URL = (
    'https://www.googleapis.com/calendar/v3/calendars/primary/events'
)


class GoogleCalendarError(Exception):
    """Falha ao criar, atualizar ou excluir um evento externo."""

    def __init__(self, message, *, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class GoogleCalendarClient:
    def __init__(self, credencial):
        try:
            refresh_token = decifrar(credencial.refresh_token_cifrado)
        except (InvalidToken, TypeError, ValueError) as exc:
            raise GoogleCalendarError(
                'A credencial Google armazenada não pôde ser decifrada.'
            ) from exc
        self.credentials = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri='https://oauth2.googleapis.com/token',
            client_id=settings.GOOGLE_CLIENT_ID,
            client_secret=settings.GOOGLE_CLIENT_SECRET,
            scopes=ESCOPOS,
        )

    def _headers(self):
        try:
            self.credentials.refresh(Request())
        except (RefreshError, requests.RequestException, ValueError) as exc:
            raise GoogleCalendarError(
                f'Falha ao renovar a autorização Google: {type(exc).__name__}'
            ) from exc
        return {
            'Authorization': f'Bearer {self.credentials.token}',
            'Content-Type': 'application/json',
        }

    def _request(self, method, url, *, payload=None):
        try:
            response = requests.request(
                method, url, headers=self._headers(), json=payload, timeout=15
            )
        except requests.RequestException as exc:
            raise GoogleCalendarError(
                f'Falha de comunicação com o Google: {type(exc).__name__}'
            ) from exc
        if response.status_code >= 400:
            detalhe = response.text[:500]
            raise GoogleCalendarError(
                f'Google respondeu HTTP {response.status_code}: {detalhe}',
                status_code=response.status_code,
            )
        return response

    def create(self, event):
        try:
            return self._request(
                'POST', CALENDAR_EVENTS_URL, payload=event
            ).json()
        except GoogleCalendarError as exc:
            if exc.status_code != 409:
                raise
            return self.update(event['id'], event)

    def update(self, event_id, event):
        return self._request(
            'PATCH', f'{CALENDAR_EVENTS_URL}/{event_id}', payload=event
        ).json()

    def delete(self, event_id):
        response = self._request(
            'DELETE', f'{CALENDAR_EVENTS_URL}/{event_id}'
        )
        if response.status_code not in (200, 204):
            raise GoogleCalendarError(
                f'Google respondeu HTTP {response.status_code} ao excluir evento.'
            )


def evento_da_consulta(consulta):
    inicio = timezone.localtime(consulta.data_hora)
    fim = inicio + timedelta(hours=1)
    return {
        'id': consulta.google_event_id,
        'summary': f'Consulta - {consulta.paciente.nome}',
        'start': {
            'dateTime': inicio.isoformat(),
            'timeZone': settings.TIME_ZONE,
        },
        'end': {
            'dateTime': fim.isoformat(),
            'timeZone': settings.TIME_ZONE,
        },
    }
