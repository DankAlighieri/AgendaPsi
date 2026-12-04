from cryptography.fernet import Fernet
from django.conf import settings

def _fernet():
    return Fernet(settings.TOKEN_ENCRYPTION_KEY)

def cifrar(texto): return _fernet().encrypt(texto.encode()).decode()
def decifrar(texto): return _fernet().decrypt(texto.encode()).decode()