"""Cameras from Elenvar in Fleet: the connection is saved once (Settings -> Elenvar), then a camera item for a device, for
many devices or for a global playlist is picked from a list with pictures. The token goes only to Elenvar and, like the
password of any camera, encrypted to the nodes that show the camera; the browser never gets it."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from . import elenvar_client as elenvar
from .core import audit, cfg, current_user, save_cfg

router = APIRouter()


def connection():
    conn = cfg().get('elenvar')
    return conn if isinstance(conn, dict) and conn.get('token') else None


def _user(r, perm='content'):
    """The cameras of the operator are not for the users of a customer (tenants.py)."""
    u = current_user(r, perm)
    if u.get('tenant_id'):
        raise HTTPException(403, 'forbidden')
    return u


def _required():
    conn = connection()
    if not conn:
        raise HTTPException(409, 'elenvar_not_connected')
    return conn


def _public(conn):
    return {'connected': True, 'url': conn['url'], 'display': conn.get('display', ''), 'verify': conn.get('verify', True)} if conn else {'connected': False}


def resolve(streams):
    """Picked cameras ({'elenvar': id, 'quality', 'name'}) as streams with their address and token."""
    if not isinstance(streams, list) or not any(isinstance(s, dict) and s.get('elenvar') for s in streams):
        return streams
    from .tenants import CURRENT
    if CURRENT.get():
        raise HTTPException(403, 'forbidden')
    conn = _required()
    try:
        return [elenvar.stream(conn, s['elenvar'], s.get('quality'), s.get('name')) if isinstance(s, dict) and s.get('elenvar') else s for s in streams]
    except (TypeError, ValueError):
        raise HTTPException(400, 'invalid_streams')


def _new_token(conn):
    """Cameras of this Elenvar in the global playlists go on with the token of the new code (with the next deployment)."""
    import json

    from .core import db
    with db() as c:
        for row in c.execute("SELECT id, source, secret_json FROM global_playlist_items WHERE kind='camera'").fetchall():
            try:
                streams, secrets = json.loads(row['source'] or '{}').get('streams') or [], json.loads(row['secret_json'] or '[]')
            except ValueError:
                continue
            if any(elenvar.ours(conn, s.get('url')) for s in streams):
                secrets = [{'username': elenvar.USER, 'password': conn['token']} if elenvar.ours(conn, s.get('url'))
                           else secrets[i] if i < len(secrets) else {} for i, s in enumerate(streams)]
                c.execute('UPDATE global_playlist_items SET secret_json=? WHERE id=?', (json.dumps(secrets), row['id']))


@router.get('/api/elenvar')
def state(r: Request):
    _user(r)
    return _public(connection())


@router.put('/api/elenvar')
async def connect(r: Request):
    u = _user(r, 'settings')
    d = await r.json()
    try:
        conn = {**elenvar.decode(d.get('code')), 'verify': not d.get('insecure')}
        conn['display'] = (await run_in_threadpool(elenvar.cameras, conn))['display']
    except elenvar.ElenvarError as e:
        raise HTTPException(400, str(e))
    conf = cfg()
    conf['elenvar'] = conn
    save_cfg(conf)
    _new_token(conn)
    audit(u, 'elenvar.connect', conn['url'], {'display': conn['display'], 'verify': conn['verify']})
    return _public(conn)


@router.delete('/api/elenvar')
def disconnect(r: Request):
    u = _user(r, 'settings')
    conf = cfg()
    old = conf.pop('elenvar', None)
    save_cfg(conf)
    audit(u, 'elenvar.disconnect', (old or {}).get('url', ''))
    return {'ok': True}


@router.get('/api/elenvar/cameras')
def cameras(r: Request):
    _user(r)
    try:
        return elenvar.cameras(_required())
    except elenvar.ElenvarError as e:
        raise HTTPException(400, str(e))


@router.get('/api/elenvar/cameras/{camera_id}/snapshot')
def snapshot(camera_id: int, r: Request):
    _user(r)
    try:
        return Response(elenvar.snapshot(_required(), camera_id), media_type='image/jpeg', headers={'Cache-Control': 'private, max-age=30'})
    except elenvar.ElenvarError as e:
        raise HTTPException(400, str(e))
