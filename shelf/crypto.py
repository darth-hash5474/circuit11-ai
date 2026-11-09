"""Field-level encryption for end-customer data (transcripts, contact details, summaries).

Values are encrypted with Fernet (AES-128-CBC + HMAC-SHA256) before they reach SQLite, so a copied
database file or backup doesn't expose customer conversations on its own.

Key source, in order:
  1. CORTEXMODS_DATA_KEY: a Fernet key (urlsafe base64, 32 bytes). Recommended in production:
         python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
     CORTEXMODS_DATA_KEY_PREVIOUS may hold old keys (comma separated) during a key rotation;
     they are only used for decrypting.
  2. Otherwise a key file `.data_key` beside the database (created once, mode 0600). This protects
     downloaded copies of the database but not someone with the whole volume, so set the env key.
"""
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

PREFIX = b"enc1:"


class Cipher:
    def __init__(self, keys: list[bytes]):
        if not keys:
            raise ValueError("At least one data key is required.")
        self._fernet = MultiFernet([Fernet(k) for k in keys])

    @classmethod
    def from_env(cls, data_dir: Path) -> "Cipher":
        primary = os.environ.get("CORTEXMODS_DATA_KEY", "").strip()
        previous = [k.strip() for k in os.environ.get("CORTEXMODS_DATA_KEY_PREVIOUS", "").split(",") if k.strip()]
        if primary:
            return cls([primary.encode(), *(k.encode() for k in previous)])
        key_file = Path(data_dir) / ".data_key"
        if not key_file.exists():
            key_file.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(Fernet.generate_key())
        return cls([key_file.read_bytes().strip(), *(k.encode() for k in previous)])

    def encrypt(self, text: str | None) -> bytes | None:
        if text is None:
            return None
        return PREFIX + self._fernet.encrypt(text.encode("utf-8"))

    def decrypt(self, blob) -> str | None:
        """Decrypt a stored value. Plain text from before encryption is returned unchanged."""
        if blob is None:
            return None
        if isinstance(blob, str):
            blob = blob.encode("utf-8")
        if not blob.startswith(PREFIX):
            return blob.decode("utf-8", errors="replace")
        try:
            return self._fernet.decrypt(blob[len(PREFIX):]).decode("utf-8")
        except InvalidToken:
            return "[unreadable: encrypted with a key that is no longer configured]"

    def rotate(self, blob) -> bytes | None:
        """Re-encrypt with the current primary key (used by the key-rotation command)."""
        if blob is None:
            return None
        if isinstance(blob, str) or not bytes(blob).startswith(PREFIX):
            return self.encrypt(self.decrypt(blob))
        return PREFIX + self._fernet.rotate(bytes(blob)[len(PREFIX):])
