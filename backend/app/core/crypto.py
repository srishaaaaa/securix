"""Encryption at rest + masking.

* EncryptedText              - randomised Fernet (AES-128-CBC+HMAC); for fields
                               never searched by value (address, DOB, raw
                               device fingerprint).
* DeterministicEncryptedText - AES-SIV; same plaintext -> same ciphertext so
                               equality lookups (duplicate-identity checks)
                               keep working unchanged.
* encrypt_bytes/decrypt_bytes - uploaded KYC images on disk.

Legacy plaintext rows are returned as-is on read (and get encrypted the next
time they are written), so existing databases keep working.
Keys are HKDF-derived from SECURIX_DATA_KEY; production should supply that
from a KMS and rotate it (rotation = re-encrypt; not automated here).
"""
import base64
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESSIV
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy.types import Text, TypeDecorator

from . import config


def _derive(info: bytes, n: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=n, salt=b"securix-v1", info=info).derive(config.DATA_KEY.encode())


_fernet = Fernet(base64.urlsafe_b64encode(_derive(b"fernet", 32)))
_siv = AESSIV(_derive(b"siv", 64))
_PFX_R, _PFX_D = "enc1:", "det1:"
_FILE_MAGIC = b"SXENC1"


class EncryptedText(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None or value == "" or str(value).startswith(_PFX_R):
            return value
        return _PFX_R + _fernet.encrypt(str(value).encode()).decode()

    def process_result_value(self, value, dialect):
        if value and value.startswith(_PFX_R):
            try:
                return _fernet.decrypt(value[len(_PFX_R):].encode()).decode()
            except InvalidToken:
                return "[undecryptable]"
        return value


class DeterministicEncryptedText(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None or value == "" or str(value).startswith(_PFX_D):
            return value
        ct = _siv.encrypt(str(value).encode(), [b"securix-field"])
        return _PFX_D + base64.urlsafe_b64encode(ct).decode()

    def process_result_value(self, value, dialect):
        if value and value.startswith(_PFX_D):
            try:
                return _siv.decrypt(base64.urlsafe_b64decode(value[len(_PFX_D):]), [b"securix-field"]).decode()
            except Exception:
                return "[undecryptable]"
        return value


def encrypt_bytes(data: bytes) -> bytes:
    return _FILE_MAGIC + _fernet.encrypt(data)


def decrypt_bytes(data: bytes) -> bytes:
    if data.startswith(_FILE_MAGIC):
        return _fernet.decrypt(data[len(_FILE_MAGIC):])
    return data  # legacy plaintext upload


def read_secure_file(path: str) -> bytes:
    with open(path, "rb") as f:
        return decrypt_bytes(f.read())


def write_secure_file(path: str, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(encrypt_bytes(data))


# ---- masking ---------------------------------------------------------------
def mask_id(value, keep: int = 4) -> str | None:
    if not value:
        return value
    v = str(value)
    return "X" * max(0, len(v) - keep) + v[-keep:]


def mask_phone(value) -> str | None:
    return mask_id(value, 2)


def mask_account(value) -> str | None:
    return mask_id(value, 4)
