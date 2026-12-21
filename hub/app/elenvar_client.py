"""Cameras from Elenvar (https://gelluithor.dev/elenvar/), which looks after Hikvision recorders: an administrator of
Elenvar adds a display, chooses its cameras and copies one code; here the code is pasted once and the cameras are picked
with their pictures. The same file is in CARACAL and in CARACAL Fleet.

The code carries the address of Elenvar and a token of the display. The token opens only the live picture of the chosen
cameras and can be revoked in Elenvar; the password of the recorder never comes here and the TV does not have to reach the
recorder over the network. A camera is an ordinary HTTP stream (MPEG-TS) with the token as its password.
"""
import base64
import json
import re

import requests

PREFIX, USER = 'elenvar1.', 'caracal'
PICTURE_MAX = 5 * 1024 ** 2


class ElenvarError(Exception):
    """elenvar_code (not a connection code), elenvar_unreachable, elenvar_certificate (its certificate is not trusted),
    elenvar_denied (the token was revoked), elenvar_old (Elenvar before 1.4)."""


def decode(code):
    """{'url', 'token'} from a connection code."""
    text = re.sub(r'\s+', '', str(code or ''))[:4000]
    try:
        if not text.startswith(PREFIX):
            raise ValueError
        raw = text[len(PREFIX):]
        d = json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
        url, token = str(d['u']).rstrip('/'), str(d['t'])
        if not re.fullmatch(r'https?://[A-Za-z0-9.\-\[\]:]{1,260}(/[A-Za-z0-9._~/-]*)?', url) or not re.fullmatch(r'elv_[A-Za-z0-9_-]{20,100}', token):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ElenvarError('elenvar_code')
    return {'url': url, 'token': token}


def _get(conn, path, limit):
    try:
        with requests.get(conn['url'] + path, headers={'Authorization': 'Bearer ' + conn['token']}, timeout=12,
                          verify=conn.get('verify', True), allow_redirects=False, stream=True) as r:
            if r.status_code in (401, 403):
                raise ElenvarError('elenvar_denied')
            if r.status_code == 404 and path.endswith('/cameras'):
                raise ElenvarError('elenvar_old')
            if r.status_code != 200:
                raise ElenvarError('elenvar_unreachable')
            return r.raw.read(limit, decode_content=True), r.headers.get('Content-Type', '')
    except requests.exceptions.SSLError:
        raise ElenvarError('elenvar_certificate')
    except (requests.RequestException, OSError):
        raise ElenvarError('elenvar_unreachable')


def cameras(conn):
    """{'display', 'cameras': [{'id', 'name', 'recorder', 'state'}]}: what this display may show."""
    raw, _ = _get(conn, '/api/display/v1/cameras', 2 * 1024 ** 2)
    try:
        d = json.loads(raw)
        return {'display': str(d.get('display') or '')[:200],
                'cameras': [{'id': int(c['id']), 'name': str(c.get('name') or '')[:120], 'recorder': str(c.get('recorder') or '')[:120],
                             'state': str(c.get('state') or '')[:20]} for c in d['cameras']]}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ElenvarError('elenvar_unreachable')


def snapshot(conn, camera_id):
    raw, kind = _get(conn, f'/api/display/v1/cameras/{int(camera_id)}/snapshot', PICTURE_MAX)
    if not raw.startswith(b'\xff\xd8\xff'):
        raise ElenvarError('elenvar_unreachable')
    return raw


def stream(conn, camera_id, quality='sub', name=''):
    """A camera as a stream of a CARACAL camera item."""
    quality = 'main' if quality == 'main' else 'sub'
    return {'name': str(name or '')[:80], 'url': f"{conn['url']}/api/display/v1/cameras/{int(camera_id)}/stream.ts?quality={quality}",
            'username': USER, 'password': conn['token']}


def ours(conn, url):
    """Whether a stream address belongs to this Elenvar (its token changes with a new code)."""
    return str(url or '').startswith(conn['url'] + '/api/display/v1/cameras/')
