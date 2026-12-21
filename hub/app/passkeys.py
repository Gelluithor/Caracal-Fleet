"""Passkeys (WebAuthn): signing in with a key kept in a password manager (Bitwarden, 1Password, iCloud), a phone or a
security key. The same file is in CARACAL and in CARACAL Fleet.

A passkey replaces the password and the second factor at once: the browser signs a random challenge and the
authenticator must verify the person (PIN, fingerprint, the unlocked password manager). It is bound to the host name
it was created for, so a look-alike page cannot use it. Browsers allow it only over HTTPS and never for a bare IP
address; http://localhost works too.
"""
import hashlib
import ipaddress
import secrets
import threading
import time
from urllib.parse import urlsplit

import fido2.features
from fido2.server import Fido2Server, reject_cross_origin
from fido2.webauthn import (AttestedCredentialData, AuthenticationResponse, PublicKeyCredentialRpEntity,
                            PublicKeyCredentialUserEntity)

fido2.features.server_kw_only.enabled = True

TTL, PENDING_MAX = 300, 500       # how long a started registration or sign-in may take; how many wait at once
_pending, _lock = {}, threading.Lock()


class PasskeyError(Exception):
    """The code of the reason: passkey_host (an IP address), passkey_expired, passkey_invalid."""


def rp_id(host):
    """The host name a passkey belongs to, from the Host header."""
    try:
        name = (urlsplit('//' + str(host or '')).hostname or '').lower().rstrip('.')
    except ValueError:
        name = ''
    try:
        ipaddress.ip_address(name)
        name = ''
    except ValueError:
        pass
    if not name:
        raise PasskeyError('passkey_host')
    return name


def _server(rp, name):
    def origin_ok(origin):
        p = urlsplit(origin)
        return (p.hostname or '').lower() == rp and (p.scheme == 'https' or rp == 'localhost')
    return Fido2Server(PublicKeyCredentialRpEntity(id=rp, name=name), verify_origin=origin_ok, verify_top_origin=reject_cross_origin)


def _remember(**data):
    now, key = time.time(), secrets.token_urlsafe(24)
    with _lock:
        for k in [k for k, v in _pending.items() if v['until'] < now]:
            del _pending[k]
        while len(_pending) >= PENDING_MAX:       # started but never finished: the oldest goes
            del _pending[next(iter(_pending))]
        _pending[key] = {**data, 'until': now + TTL}
    return key


def _take(key, kind):
    """A started registration or sign-in; every challenge can be answered once."""
    with _lock:
        p = _pending.pop(str(key or ''), None)
    if not p or p['kind'] != kind or p['until'] < time.time():
        raise PasskeyError('passkey_expired')
    return p


def begin_register(host, app_name, user_id, username, existing):
    """existing: the public data (bytes) of the user's passkeys, so one authenticator is not added twice."""
    rp = rp_id(host)
    handle = hashlib.sha256(f'caracal:{rp}:{user_id}'.encode()).digest()
    options, state = _server(rp, app_name).register_begin(
        PublicKeyCredentialUserEntity(id=handle, name=username, display_name=username),
        credentials=[AttestedCredentialData(x) for x in existing],
        resident_key_requirement='required', user_verification='required')
    return {'key': _remember(kind='register', rp=rp, name=app_name, state=state, user=user_id), 'options': dict(options)['publicKey']}


def finish_register(key, user_id, response):
    p = _take(key, 'register')
    if p['user'] != user_id:
        raise PasskeyError('passkey_invalid')
    try:
        data = _server(p['rp'], p['name']).register_complete(p['state'], response)
        cred = data.credential_data
        return {'credential_id': cred.credential_id.hex(), 'public': bytes(cred), 'rp_id': p['rp'], 'sign_count': data.counter}
    except PasskeyError:
        raise
    except Exception as e:  # noqa: BLE001 - the library raises many kinds for data that do not fit
        print('passkey registration refused:', type(e).__name__, str(e)[:200], flush=True)
        raise PasskeyError('passkey_invalid')


def begin_login(host, app_name):
    """No user name: the authenticator offers the passkeys it has for this host."""
    rp = rp_id(host)
    options, state = _server(rp, app_name).authenticate_begin(None, user_verification='required')
    return {'key': _remember(kind='login', rp=rp, name=app_name, state=state), 'options': dict(options)['publicKey']}


def finish_login(key, response, find):
    """find(credential id as hex) -> the stored row (public, rp_id, sign_count) or None. Returns (row, new count)."""
    p = _take(key, 'login')
    try:
        answer = AuthenticationResponse.from_dict(response)
        row = find(bytes(answer.raw_id).hex())
        if not row or row['rp_id'] != p['rp']:
            raise PasskeyError('passkey_invalid')
        _server(p['rp'], p['name']).authenticate_complete(p['state'], [AttestedCredentialData(row['public'])], answer)
        count = answer.response.authenticator_data.counter
        if (count or row['sign_count']) and count <= row['sign_count']:   # a copied key; synced passkeys always send 0
            print('passkey refused: its counter went back (a copy?)', flush=True)
            raise PasskeyError('passkey_invalid')
        return row, count
    except PasskeyError:
        raise
    except Exception as e:  # noqa: BLE001
        print('passkey sign-in refused:', type(e).__name__, str(e)[:200], flush=True)
        raise PasskeyError('passkey_invalid')
