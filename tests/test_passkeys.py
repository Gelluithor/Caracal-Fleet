"""Passkeys, and what must not be possible around signing in, the console and the assistant's key (Fleet 5.0)."""
import json

import pytest

from softkey import SoftKey

HOST, ORIGIN = {'Host': 'fleet.example.com'}, 'https://fleet.example.com'
PW = 'admin-password-123'


def add(client, h, key, password=PW):
    b = client.post('/api/me/passkeys/begin', headers={**h, **HOST}, json={'password': password})
    if b.status_code != 200:
        return b
    return client.post('/api/me/passkeys', headers={**h, **HOST}, json={'key': b.json()['key'], 'name': 'Bitwarden', 'response': key.create(b.json()['options'])})


def sign_in(client, key, **kw):
    b = client.post('/api/login/passkey/begin', headers=HOST).json()
    return client.post('/api/login/passkey', headers=HOST, json={'key': b['key'], 'response': key.get(b['options'], **kw)})


@pytest.fixture(autouse=True)
def fresh(hub_app):
    from app import main
    main._login_failures.clear()
    yield
    main._login_failures.clear()


def test_passkey(client, admin_headers):
    h, key = admin_headers, SoftKey(ORIGIN)
    assert add(client, h, key, 'wrong').json()['detail'] == 'wrong_password'
    assert client.post('/api/me/passkeys/begin', headers=HOST, json={'password': PW}).status_code == 401
    assert add(client, h, key).status_code == 200 and client.get('/api/public').json()['passkeys'] is True
    r = sign_in(client, key).json()
    assert r['user']['username'] == 'admin'
    assert client.get('/api/me', headers={'Authorization': 'Bearer ' + r['token']}).status_code == 200
    assert sign_in(client, key, origin='https://fleet.example.com.evil.example').json()['detail'] == 'passkey_invalid'
    assert sign_in(client, SoftKey(ORIGIN)).json()['detail'] == 'passkey_invalid'
    assert client.post('/api/login/passkey/begin', headers={'Host': '10.0.0.5:8090'}).json()['detail'] == 'passkey_host'
    kid = client.get('/api/me/passkeys', headers=h).json()[0]['id']
    assert client.delete(f'/api/me/passkeys/{kid}', headers=h).status_code == 200
    assert sign_in(client, key).status_code == 401


def test_passkey_of_another_user(client, admin_headers):
    """A disabled user, a reset by the administrator and a deleted user: the passkey stops working."""
    h = admin_headers
    uid = client.post('/api/users', headers=h, json={'username': 'pk', 'password': 'pk-password-12', 'role': 'viewer'}).json()['id']
    u = {'Authorization': 'Bearer ' + client.post('/api/login', json={'username': 'pk', 'password': 'pk-password-12'}).json()['token']}
    pw = 'pk-password-12'
    if client.get('/api/devices', headers=u).status_code == 403:   # a one-time password first
        pw = 'pk-password-34'
        u = {'Authorization': 'Bearer ' + client.patch('/api/me', headers=u, json={'current_password': 'pk-password-12', 'new_password': 'pk-password-34'}).json()['token']}
    key = SoftKey(ORIGIN)
    assert add(client, u, key, pw).status_code == 200 and sign_in(client, key).status_code == 200
    mine = client.get('/api/me/passkeys', headers=u).json()[0]['id']
    assert client.delete(f'/api/me/passkeys/{mine}', headers=h).status_code == 404   # not even the administrator, by this way
    assert client.patch(f'/api/users/{uid}', headers=h, json={'enabled': False}).status_code == 200
    assert sign_in(client, key).status_code == 401
    client.patch(f'/api/users/{uid}', headers=h, json={'enabled': True})
    assert sign_in(client, key).status_code == 200
    assert client.post(f'/api/users/{uid}/totp/reset', headers=h).status_code == 200 and sign_in(client, key).status_code == 401
    client.delete(f'/api/users/{uid}', headers=h)


def test_api_token_has_no_account(client, admin_headers):
    r = client.post('/api/api-tokens', headers=admin_headers, json={'name': 'x', 'role': 'admin'})
    if r.status_code != 200:
        pytest.skip('API tokens elsewhere')
    t = {'Authorization': 'Bearer ' + r.json()['token'], **HOST}
    assert client.post('/api/me/passkeys/begin', headers=t, json={'password': ''}).status_code == 403


def test_versions_changed_from_dates_to_numbers():
    from app.core import version_key
    from app.images import sort_versions
    tags = ['2026.12.14', '5.0.0', 'latest', '2026.10.07.7', '5.1.0', '2026.12.10', 'edge', '5.0.10']
    assert sort_versions(tags) == ['5.1.0', '5.0.10', '5.0.0', '2026.12.14', '2026.12.10', '2026.10.07.7', 'latest', 'edge']
    assert version_key('5.0.0') > version_key('2026.12.14') > version_key('2026.12.2')


def test_key_goes_only_where_it_was_saved(client, admin_headers):
    h = admin_headers
    put = lambda **d: client.put('/api/assistant/settings', headers=h, json=d)
    from app import assistant
    assert put(provider='mistral', api_key='secret-1', external_ack=True).status_code == 200
    assert assistant.settings()['api_key'] == 'secret-1' and assistant._target({'provider': 'mistral', 'api_key': assistant.REDACTED})[1] == 'secret-1'
    assert put(provider='nebius', model='m', api_key=assistant.REDACTED, external_ack=True).json()['detail'] == 'assistant_key_required'
    assert assistant._target({'provider': 'compatible', 'base_url': 'http://evil.example', 'api_key': assistant.REDACTED}) == ('http://evil.example/v1', '')
    assert put(provider='compatible', model='m', base_url='http://ai.lan/v1', api_key='secret-2', external_ack=True).status_code == 200
    assert put(provider='compatible', model='m2', base_url='http://ai.lan/v1', api_key=assistant.REDACTED).status_code == 200
    assert assistant.settings()['api_key'] == 'secret-2'
    assert put(provider='compatible', model='m', base_url='http://other.lan', api_key=assistant.REDACTED, external_ack=True).status_code == 200
    assert assistant.settings()['api_key'] == ''
    assert put(provider='builtin').status_code == 200


def test_thinking_and_addresses():
    from app.assistant import GUIDE, NOTES, _api_base, _system, _without_thinking
    cut = lambda *c: ''.join(_without_thinking(iter(c)))
    assert cut('<think>hm', 'm</th', 'ink>Hello', ' <b') == 'Hello <b' and cut('a <', ' b') == 'a < b' and cut('<think>never ends') == ''
    assert {_api_base(u) for u in ('https://x.ai', 'https://x.ai/v1/', 'https://x.ai/v1/chat/completions')} == {'https://x.ai/v1'}
    s = _system('cs', ['black'])
    assert 'Czech' in s and s.index('Obrazovka je') < s.index('Přidání obrazovky') and all(NOTES[n][1]['cs'][0] in s for n in NOTES)
    assert '</page>' in GUIDE


def test_providers(client, admin_headers, monkeypatch):
    """Trying a provider from the form: its models and one question; errors say what to fix."""
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, StreamingResponse

    from app import assistant
    from conftest import serve
    api, seen = FastAPI(), []

    @api.get('/v1/models')
    def models(r: Request):
        if r.headers.get('authorization') != 'Bearer good':
            return JSONResponse({}, 401)
        return {'data': [{'id': 'chat-b'}, {'id': 'Chat-a', 'capabilities': {'completion_chat': True}}, {'id': 'text-embed'},
                         {'id': 'old', 'capabilities': {'completion_chat': False}}]}

    @api.post('/v1/chat/completions')
    async def chat(r: Request):
        d = await r.json()
        seen.append(d)
        if d['model'] == 'nope':
            return JSONResponse({}, 404)
        return StreamingResponse(('data: ' + json.dumps({'choices': [{'delta': {'content': c}}]}) + '\n\n' for c in ('<think>x</think>', 'Click **Add device**.')), media_type='text/event-stream')
    url, _ = serve(api)
    monkeypatch.setitem(assistant.HOSTED, 'mistral', url + '/v1')
    post = lambda path, **d: client.post('/api/assistant/' + path, headers=admin_headers, json={'provider': 'mistral', 'api_key': 'good', **d})
    assert post('models').json()['models'] == ['Chat-a', 'chat-b']
    assert post('models', api_key='bad').json()['detail'] == 'assistant_key_invalid'
    r = post('test').json()
    assert r['answer'] == 'Click **Add device**.' and r['model'] == 'mistral-small-latest' and 'CARACAL Fleet' in seen[-1]['messages'][0]['content']
    assert post('test', model='nope').json()['detail'] == 'assistant_model_unknown'
    assert post('test', provider='compatible', base_url='http://127.0.0.1:9', model='m').json()['detail'] == 'assistant_unreachable'
    assert client.post('/api/assistant/models', json={'provider': 'mistral'}).status_code == 401


def test_speech_settings(client):
    from fastapi import HTTPException

    from app.main import validate_notification, validate_notify_settings as v
    ok = {'speech': 'all', 'speech_lang': 'cs', 'speech_voice': 'natural', 'quiet_from': '22:00', 'quiet_to': '06:00', 'quiet_tz': 'Europe/Prague'}
    assert v(ok) == ok and v({'quiet_from': '', 'quiet_to': ''}) == {'quiet_from': '', 'quiet_to': '', 'quiet_tz': ''}
    for bad in ({'speech': 'x'}, {'speech_lang': 'fr'}, {'quiet_from': '22:00'}, {'quiet_from': '25:00', 'quiet_to': '06:00'}):
        with pytest.raises(HTTPException):
            v(bad)
    assert validate_notification({'title': 'a', 'speak': '1'})['speak'] is True
