"""Purpose-specific Fernet keys derived from the configured backend secret."""
import base64
import hashlib

def derive_credential_key(purpose: bytes, secret: str) -> bytes:
    return base64.urlsafe_b64encode(hashlib.sha256(
        purpose + b'\0' + secret.encode()).digest())
