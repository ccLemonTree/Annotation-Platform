"""Store model API keys encrypted and resolve auth only at the call boundary."""
import os

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from config.settings import settings
from services.credentials import derive_credential_key


def model_credential_cipher():
    # shortcut: JWT-derived key requires resaving credentials after JWT key rotation.
    return Fernet(derive_credential_key(b'data-platform-model-api-key-v1', settings.JWT_SECRET_KEY))


def encrypt_api_key(key: str) -> str:
    return model_credential_cipher().encrypt(key.encode('ascii')).decode('ascii')


def headers(config):
    encrypted = getattr(config, 'api_key_encrypted', None)
    if encrypted:
        try:
            value = model_credential_cipher().decrypt(encrypted.encode('ascii')).decode('ascii')
        except (InvalidToken, ValueError, UnicodeError):
            raise HTTPException(409, '配置的模型鉴权密钥无法解密，请重新保存') from None
    elif config.api_key_env:
        key = config.api_key_env
        value = getattr(settings, key, '') or os.environ.get(key, '')
        if not value:
            raise HTTPException(400, '配置的模型鉴权环境变量未设置')
    else:
        return {}
    return {'Authorization': 'Bearer ' + value}
