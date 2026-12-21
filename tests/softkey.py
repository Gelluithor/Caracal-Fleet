"""An authenticator in software: what a password manager does when it creates and uses a passkey."""
import base64
import hashlib
import json
import secrets
import struct

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fido2 import cbor
from fido2.cose import ES256


def b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip('=')


class SoftKey:
    def __init__(self, origin, counter=0, verified=True):
        self.origin, self.counter, self.verified = origin, counter, verified
        self.key, self.id = ec.generate_private_key(ec.SECP256R1()), secrets.token_bytes(16)

    def _client(self, kind, options, origin):
        return json.dumps({'type': kind, 'challenge': options['challenge'], 'origin': origin or self.origin, 'crossOrigin': False}).encode()

    def _auth(self, rp, flags):
        return hashlib.sha256(rp.encode()).digest() + bytes([flags | 1 | (4 if self.verified else 0)]) + struct.pack('>I', self.counter)

    def create(self, options, origin=None):
        client = self._client('webauthn.create', options, origin)
        public = cbor.encode(dict(ES256.from_cryptography_key(self.key.public_key())))
        auth = self._auth(options['rp']['id'], 0x40) + bytes(16) + struct.pack('>H', len(self.id)) + self.id + public
        att = cbor.encode({'fmt': 'none', 'attStmt': {}, 'authData': auth})
        return {'id': b64(self.id), 'rawId': b64(self.id), 'type': 'public-key', 'clientExtensionResults': {},
                'response': {'clientDataJSON': b64(client), 'attestationObject': b64(att)}}

    def get(self, options, origin=None, rp=None):
        client, auth = self._client('webauthn.get', options, origin), self._auth(rp or options['rpId'], 0)
        sig = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {'id': b64(self.id), 'rawId': b64(self.id), 'type': 'public-key', 'clientExtensionResults': {},
                'response': {'clientDataJSON': b64(client), 'authenticatorData': b64(auth), 'signature': b64(sig), 'userHandle': None}}
