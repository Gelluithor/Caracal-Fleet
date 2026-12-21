"""Cameras from Elenvar: the connection code, who may use it, and the token on its way to the nodes only."""
import base64
import http.server
import json
import threading

import pytest

from test_global_camera import CAM_CAPS
from test_maintenance import delivered, enroll

TOKEN, NEW = 'elv_' + 'a' * 30, 'elv_' + 'b' * 30
JPEG = b'\xff\xd8\xff' + b'x' * 50


class FakeElenvar(http.server.BaseHTTPRequestHandler):
    tokens = {TOKEN, NEW}

    def log_message(self, *a):
        pass

    def do_GET(self):
        ok = self.headers.get('Authorization', '').removeprefix('Bearer ') in self.tokens
        body = json.dumps({'display': 'TV', 'cameras': [{'id': 3, 'name': 'Gate', 'recorder': 'NVR', 'state': 'online'}]}).encode()
        if self.path.endswith('/snapshot'):
            body = JPEG
        self.send_response(200 if ok else 401)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def elenvar():
    s = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeElenvar)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{s.server_port}'
    s.shutdown()


def code(url, token=TOKEN):
    return 'elenvar1.' + base64.urlsafe_b64encode(json.dumps({'u': url, 't': token}).encode()).decode().rstrip('=')


def login(client, name):
    r = client.post('/api/login', json={'username': name, 'password': 'long-password-1'}).json()
    return {'Authorization': 'Bearer ' + r['token']}


def test_elenvar(client, admin_headers, elenvar):
    h = admin_headers
    put = lambda c, who=h: client.put('/api/elenvar', headers=who, json={'code': c})
    assert client.get('/api/elenvar').status_code == 401
    assert put('hello').json()['detail'] == 'elenvar_code' and put(code('file:///etc/passwd')).json()['detail'] == 'elenvar_code'
    assert put(code('http://127.0.0.1:9')).json()['detail'] == 'elenvar_unreachable'
    assert put(code(elenvar, 'elv_' + 'z' * 30)).json()['detail'] == 'elenvar_denied'
    assert client.get('/api/elenvar/cameras', headers=h).json()['detail'] == 'elenvar_not_connected'
    r = put(code(elenvar))
    assert r.json() == {'connected': True, 'url': elenvar, 'display': 'TV', 'verify': True}
    assert client.get('/api/elenvar/cameras', headers=h).json()['cameras'][0]['name'] == 'Gate'
    assert client.get('/api/elenvar/cameras/3/snapshot', headers=h).content == JPEG
    # nothing the hub answers carries the token
    for path in ('/api/settings', '/api/elenvar', '/api/audit', '/api/status'):
        assert TOKEN not in client.get(path, headers=h).text, path

    # a device gets the address and the token, the command history loses it after the delivery
    dev = enroll(client, 'elv-tv', version='5.0.0', caps={**CAM_CAPS, 'import_camera': True})
    pick = {'name': 'Gate', 'streams': [{'elenvar': 3, 'name': 'Gate', 'quality': 'main'}]}
    assert client.post(f"/api/devices/{dev['device_id']}/commands", headers=h, json={'action': 'add_camera', 'payload': pick}).status_code == 200
    s = delivered(client, dev)[0]['payload']['streams'][0]
    assert s['url'] == elenvar + '/api/display/v1/cameras/3/stream.ts?quality=main' and s['password'] == TOKEN
    from app.core import db, scrub_secrets
    with db() as c:
        scrub_secrets(c)
        assert not any(TOKEN in x['payload_json'] for x in c.execute("SELECT payload_json FROM commands WHERE action='add_camera'"))

    # a global playlist: hidden in the API, renewed by the next code
    pid = client.post('/api/global-playlists', headers=h, json={'name': 'Elenvar'}).json()['id']
    assert client.post(f'/api/global-playlists/{pid}/items', headers=h, json={'kind': 'camera', **pick}).status_code == 200
    assert TOKEN not in client.get(f'/api/global-playlists/{pid}', headers=h).text
    assert put(code(elenvar, NEW)).status_code == 200
    client.post(f'/api/global-playlists/{pid}/deploy', headers=h, json={'target_ids': [dev['device_id']]})
    got = next(x for x in delivered(client, dev) if x['action'] == 'import_playlist')['payload']['items'][0]
    assert got['streams'][0]['password'] == NEW

    # a manager picks cameras but does not connect; the users of a customer do not see it at all
    client.post('/api/users', headers=h, json={'username': 'elv-manager', 'password': 'long-password-1', 'role': 'manager'})
    e = login(client, 'elv-manager')
    assert client.get('/api/elenvar/cameras', headers=e).status_code == 200 and put(code(elenvar), e).status_code == 403
    tid = client.post('/api/tenants', headers=h, json={'name': 'Elv s.r.o.', 'locations': ['Tn Elv']}).json()['id']
    client.post('/api/users', headers=h, json={'username': 'elv-tenant', 'password': 'long-password-1', 'role': 'manager', 'tenant_id': tid})
    th = login(client, 'elv-tenant')
    for path in ('/api/elenvar', '/api/elenvar/cameras', '/api/elenvar/cameras/3/snapshot'):
        assert client.get(path, headers=th).status_code == 403
    tp = client.post('/api/global-playlists', headers=th, json={'name': 'T'}).json()['id']
    assert client.post(f'/api/global-playlists/{tp}/items', headers=th, json={'kind': 'camera', **pick}).status_code == 403

    assert client.delete('/api/elenvar', headers=h).status_code == 200 and client.get('/api/elenvar', headers=h).json() == {'connected': False}
    assert client.post(f'/api/global-playlists/{pid}/items', headers=h, json={'kind': 'camera', **pick}).json()['detail'] == 'elenvar_not_connected'
