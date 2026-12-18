"""GCP KMS envelope encryption helper for customer API keys."""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from google.cloud import kms


@dataclass(frozen=True)
class EncryptedSecret:
    ciphertext_b64: str
    wrapped_dek_b64: str
    nonce_b64: str
    kms_key_version: str


class KmsEnvelopeCipher:
    def __init__(self, key_resource_name: str, client: kms.KeyManagementServiceClient | None = None) -> None:
        self._key_name = key_resource_name
        self._client = client or kms.KeyManagementServiceClient()

    def encrypt(self, plaintext: str, aad: bytes = b"") -> EncryptedSecret:
        dek = os.urandom(32)
        nonce = os.urandom(12)
        ciphertext = AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), aad)

        wrap_resp = self._client.encrypt(
            request={"name": self._key_name, "plaintext": dek, "additional_authenticated_data": aad}
        )
        return EncryptedSecret(
            ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
            wrapped_dek_b64=base64.b64encode(wrap_resp.ciphertext).decode("ascii"),
            nonce_b64=base64.b64encode(nonce).decode("ascii"),
            kms_key_version=wrap_resp.name,
        )

    def decrypt(self, secret: EncryptedSecret, aad: bytes = b"") -> str:
        unwrap_resp = self._client.decrypt(
            request={
                "name": self._key_name,
                "ciphertext": base64.b64decode(secret.wrapped_dek_b64),
                "additional_authenticated_data": aad,
            }
        )
        plaintext = AESGCM(unwrap_resp.plaintext).decrypt(
            base64.b64decode(secret.nonce_b64),
            base64.b64decode(secret.ciphertext_b64),
            aad,
        )
        return plaintext.decode("utf-8")
