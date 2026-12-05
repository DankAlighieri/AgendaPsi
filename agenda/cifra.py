"""Cifra de dados clínicos em repouso (RN05).
 
`TextoCifradoField` cifra o valor na hora de gravar e o decifra na leitura.
Isso vale para qualquer caminho que passe pelo ORM (view, Admin, `create`,
`bulk_create` e `update`), então não há como gravar texto puro por ali.
 
A chave é a `CLINICAL_ENCRYPTION_KEY` (Fernet), separada da chave dos tokens
OAuth. Para girar a chave, informe várias separadas por vírgula: a primeira
cifra e todas decifram.
"""
 
import hashlib
import hmac
from functools import lru_cache
 
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import NotSupportedError, models
 
PREFIXO = 'enc:v1:'
 
 
class ErroDeCifra(Exception):
    """O dado não pôde ser decifrado. A mensagem nunca traz o conteúdo."""
 
 
def _chaves_configuradas():
    bruto = getattr(settings, 'CLINICAL_ENCRYPTION_KEY', None)
    if not bruto:
        raise ImproperlyConfigured(
            'Defina CLINICAL_ENCRYPTION_KEY (chave Fernet) para gravar ou ler '
            'dados clínicos. Veja o AGENDA.md.'
        )
    return bruto
 
 
@lru_cache(maxsize=8)
def _fernet(bruto):
    try:
        return MultiFernet([
            Fernet(chave.strip()) for chave in bruto.split(',') if chave.strip()
        ])
    except (ValueError, TypeError):
        # Sem `from exc`: a mensagem original poderia ecoar a chave.
        raise ImproperlyConfigured(
            'CLINICAL_ENCRYPTION_KEY inválida: use chaves Fernet '
            '(32 bytes em base64 url-safe), separadas por vírgula.'
        ) from None
 
 
def cifrar(texto):
    token = _fernet(_chaves_configuradas()).encrypt(texto.encode('utf-8'))
    return PREFIXO + token.decode('ascii')
 
 
def decifrar(valor):
    # Linha gravada antes da cifra: devolvida como está até rodar
    # `manage.py cifrar_observacoes`.
    if not valor.startswith(PREFIXO):
        return valor
    try:
        texto = _fernet(_chaves_configuradas()).decrypt(
            valor[len(PREFIXO):].encode('ascii')
        )
    except (InvalidToken, UnicodeError):
        raise ErroDeCifra(
            'Não foi possível decifrar o dado clínico: chave incorreta ou '
            'dado corrompido.'
        ) from None
    return texto.decode('utf-8')
 
 
def hash_idempotencia(*partes):
    """HMAC das partes, para comparar reenvios sem guardar um hash do texto.
 
    Um SHA-256 simples de um texto clínico curto pode ser adivinhado por quem
    ler a tabela. Com a chave, só quem a tem consegue testar um palpite.
    """
    chave = hashlib.sha256(
        b'agendapsi:idempotencia:'
        + _chaves_configuradas().split(',')[0].strip().encode()
    ).digest()
    mensagem = '|'.join(str(parte) for parte in partes).encode('utf-8')
    return hmac.new(chave, mensagem, hashlib.sha256).hexdigest()
 
 
class TextoCifradoField(models.TextField):
    description = 'Texto cifrado em repouso'
 
    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        return None if value is None else cifrar(value)
 
    def from_db_value(self, value, expression, connection):
        return None if value is None else decifrar(value)
 
    def get_lookup(self, lookup_name):
        # Cada cifra tem um IV novo: comparar ou buscar no texto não funciona
        # e daria a falsa impressão de que funciona.
        if lookup_name != 'isnull':
            raise NotSupportedError(
                'Não é possível filtrar por um campo cifrado.'
            )
        return super().get_lookup(lookup_name)
 