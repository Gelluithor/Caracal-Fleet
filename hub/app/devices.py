"""Turns raw heartbeat data into the device model shown in the UI, including attention reasons."""
import json
import time

from .core import AGENT_VERSION, DATA, ONLINE_TIMEOUT, version_key, version_tuple

SCREENSHOTS = DATA / 'screenshots'


def screenshot_time(did):
    """When the last picture of the device's screen arrived (None = never)."""
    try:
        return (SCREENSHOTS / f'{did}.jpg').stat().st_mtime
    except OSError:
        return None

MEDIA_KINDS = ('image', 'video')
COLLECTION_KIND = 'grafana-tag'   # Grafana collections kept as playlist assets on CARACAL nodes


def dicts(value):
    # lists of objects the agent reports; anything that is not a list of objects counts as empty
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def normalize_asset(a):
    a = dict(a or {})
    a['kind'] = str(a.get('kind') or a.get('type') or a.get('mimetype') or 'web').lower()
    if '/' in a['kind']:  # mimetype such as image/png
        a['kind'] = a['kind'].split('/', 1)[0]
    a['source'] = a.get('source') or a.get('url') or a.get('uri') or ''
    a['name'] = a.get('name') or a['source'] or f"#{a.get('id')}"
    a['enabled'] = a.get('enabled', a.get('is_enabled', True)) not in (False, 0, '0', 'false')
    if a['kind'] == COLLECTION_KIND:
        a.update(grafana_config(a['source']))
    elif a['kind'] == 'multi':   # several things on one screen: {"layout", "cells"} as JSON in 'source'
        try:
            cfg = json.loads(a['source'] or '{}')
        except (TypeError, ValueError):
            cfg = {}
        a.update(layout=str(cfg.get('layout') or ''), cells=cfg.get('cells') if isinstance(cfg.get('cells'), list) else [])
    return a


def grafana_config(source):
    """A CARACAL Grafana collection stores {"grafana_url", "tag", "kiosk"} as JSON in 'source'."""
    try:
        cfg = json.loads(source or '{}')
    except (TypeError, ValueError):
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    return {'grafana_url': str(cfg.get('grafana_url') or ''), 'tag': str(cfg.get('tag') or ''),
            'kiosk': bool(cfg.get('kiosk', True))}


def collections_of(status):
    """Grafana collections are the playlist assets of kind grafana-tag ('profiles' are login profiles).
    Nodes from CARACAL 2026.10.10.4 also report the dashboards of each collection, so a single one can be shown."""
    found = {}
    for col in dicts(status.get('collections')):
        if col.get('id') is None:
            continue
        found[str(col['id'])] = {
            'dashboards': [{'id': x['id'], 'name': str(x.get('name') or '')[:300], 'source': str(x.get('source') or '')[:2000]}
                           for x in dicts(col.get('dashboards'))[:500] if isinstance(x.get('id'), int) and not isinstance(x.get('id'), bool)],
            'error': str(col.get('error') or '')[:300]}
    out = []
    for a in dicts(status.get('assets')):
        if str(a.get('kind') or a.get('type')) != COLLECTION_KIND:
            continue
        col = normalize_asset(a)
        extra = found.get(str(col.get('id')))
        col['dashboards'] = extra['dashboards'] if extra else None   # None: the node does not report them
        col['dashboards_error'] = extra['error'] if extra else ''
        out.append(col)
    return out


def dashboards_of(status):
    """All dashboards of all collections (ids the player accepts for show and freeze)."""
    return [x for col in collections_of(status) for x in col.get('dashboards') or []]


def profiles_of(status):
    """Login profiles of web pages on the node (agents from 4.6 report them; never with credentials)."""
    out = []
    for p in status.get('profiles') or []:
        if isinstance(p, dict) and p.get('id') is not None:
            out.append({'id': p['id'], **{k: p.get(k) or '' for k in ('name', 'login_url', 'target_url',
                                                                      'user_selector', 'pass_selector',
                                                                      'submit_selector')},
                        'auth_type': 'http' if p.get('auth_type') == 'http' else 'form'})
    return out


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return 0


def _num(v):
    # a metric the agent reports: a number or None; anything else must not break the device list
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def notifications_of(status):
    """On-screen notifications of the node (agents from 4.7 on CARACAL with notifications); None = not reported."""
    n = status.get('notifications')
    if not isinstance(n, dict):
        return None
    return {'settings': n.get('settings') if isinstance(n.get('settings'), dict) else {},
            'waiting': _int(n.get('waiting')), 'current': n.get('current'), 'tokens': _int(n.get('tokens')),
            'sounds': n.get('sounds') if isinstance(n.get('sounds'), dict) else {},
            'image': {k: n['image'].get(k) for k in ('name', 'size', 'type', 'sha256', 'uploaded')}
                     if isinstance(n.get('image'), dict) and n['image'] else None,
            'watchers': [w for w in n.get('watchers') or [] if isinstance(w, dict)],
            # agents from 4.9: the queue, the size of the history and the audit log, the node's own tokens
            'queue': [x for x in n.get('queue') or [] if isinstance(x, dict)] if 'queue' in n else None,
            'history_count': None if n.get('history_count') is None else _int(n.get('history_count')),
            'audit_count': None if n.get('audit_count') is None else _int(n.get('audit_count')),
            'token_list': [x for x in n.get('token_list') or [] if isinstance(x, dict)] if 'token_list' in n else None}


def admin_of(status):
    """The node's web administrator: {'configured', 'username'}; None when the node does not report it."""
    a = status.get('admin')
    return {'configured': bool(a.get('configured')), 'username': str(a.get('username') or '')} \
        if isinstance(a, dict) else None


def overlay_of(status):
    """The countdown bar on the TV: {'enabled', 'size'}; None when the node does not report it."""
    o = status.get('overlay')
    return {'enabled': bool(o.get('enabled', True)), 'size': _int(o.get('size')) or 16} if isinstance(o, dict) else None


def player_settings_of(status):
    """Settings of the node's player: {'web_dark'}; None when the node does not report them."""
    s = status.get('player_settings')
    if not isinstance(s, dict):
        return None
    out = {'web_dark': s.get('web_dark') if s.get('web_dark') in ('off', 'dark', 'force') else 'off'}
    if isinstance(s.get('layout'), dict):   # CARACAL 2026.10.25: zones next to the playlist
        out['layout'] = s['layout']
    return out


def screen_of(status):
    """{'screen': 'on'|'off'|None, 'display_down_since': ts|None, 'black_since': ts|None}"""
    disp = status.get('display') if isinstance(status.get('display'), dict) else {}
    watch = status.get('screen_watch') if isinstance(status.get('screen_watch'), dict) else {}
    num = lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return {'screen': status.get('screen') if status.get('screen') in ('on', 'off') else None,
            'display_down_since': num(disp.get('since')) if disp.get('state') == 'down' else None,
            'display_restarts': int(num(disp.get('restarts')) or 0),
            'black_since': num(watch.get('black_since'))}


def player_of(status):
    """Agent 4 sends a nested player object, agent 3 sent flat keys."""
    p = status.get('player')
    if isinstance(p, dict):
        return p
    return {k: status.get(k) for k in ('current_id', 'current_name', 'remaining', 'duration', 'frozen',
                                       'player_online')}


def attention(d, failed_commands=0):
    """List of {code, level, detail}; level is critical, warning or info."""
    out = []
    add = lambda code, level, detail='': out.append({'code': code, 'level': level, 'detail': detail})
    if not d['online']:
        add('offline', 'critical', d['last_seen'])
        return out
    if d.get('maintenance'):
        # CARACAL is being updated: its API and player are down on purpose
        add('maintenance', 'info', d['maintenance'])
        return out
    if d.get('api_ok') is False:
        add('local_api', 'critical', d.get('api_error') or '')
    elif d.get('player_online') is False:
        add('player', 'critical', d.get('player_error') or '')
    temp = d.get('temp')
    if temp is not None:
        if temp >= 80:
            add('temperature', 'critical', temp)
        elif temp >= 70:
            add('temperature', 'warning', temp)
    disk = d.get('disk')
    if disk is not None:
        if disk >= 95:
            add('disk', 'critical', disk)
        elif disk >= 85:
            add('disk', 'warning', disk)
    if (d.get('ram') or 0) >= 90:
        add('ram', 'warning', d['ram'])
    if (d.get('cpu') or 0) >= 95:
        add('cpu', 'warning', d['cpu'])
    now = time.time()
    if d.get('display_down_since') and now - d['display_down_since'] >= 120:
        add('display_down', 'critical', d.get('display_restarts') or 0)
    elif d.get('black_since') and now - d['black_since'] >= 180 and d.get('screen') != 'off':
        add('screen_black', 'warning', int((now - d['black_since']) // 60))
    if d.get('admin') and not d['admin']['configured']:
        # anyone who opens the node's web administration first could create the administrator
        add('admin_missing', 'warning')
    if failed_commands:
        add('commands_failed', 'warning', failed_commands)
    if d.get('api_ok') and d.get('active_count') == 0 and d.get('playlist_count'):
        add('playlist_ran_out', 'warning', d['playlist_count'])   # every item is outside its validity
    elif d.get('api_ok') and d.get('playlist_count') == 0 and d.get('reports_assets'):
        add('playlist_empty', 'info')
    if version_tuple(d.get('version')) < version_tuple(AGENT_VERSION):
        add('agent_outdated', 'info', d.get('version') or '?')
    return out


def tags_of(row):
    try:
        tags = json.loads(row['tags_json'] or '[]') if 'tags_json' in row.keys() else []
    except (TypeError, ValueError):
        tags = []
    return [str(t) for t in tags if isinstance(t, str)] if isinstance(tags, list) else []


def build(row, failed_commands=0, full=False, latest_caracal=None):
    status = json.loads(row['status_json'] or '{}')
    player = player_of(status)
    now = time.time()
    online = now - (row['last_seen'] or 0) < ONLINE_TIMEOUT
    assets = [normalize_asset(a) for a in dicts(status.get('assets'))]
    collections = collections_of(status)
    profiles = profiles_of(status)
    notifications = notifications_of(status)
    d = {
        'id': row['id'], 'name': row['name'] or row['id'], 'ip': status.get('ip') or row['ip'] or '',
        'version': row['version'] or '', 'last_seen': row['last_seen'], 'online': online,
        'group': row['device_group'] or '', 'location': row['location'] or '', 'notes': row['notes'] or '',
        'hostname': status.get('hostname', ''), 'model': status.get('model', ''),
        'cpu': _num(status.get('cpu')), 'ram': _num(status.get('ram')), 'disk': _num(status.get('disk')),
        'temp': _num(status.get('temp')), 'uptime': _num(status.get('uptime')), 'load': status.get('load'),
        'api_ok': status.get('api_ok'), 'api_error': status.get('api_error', ''),
        'player_online': player.get('player_online'), 'player_error': player.get('error', ''),
        'current_id': player.get('current_id'), 'current_name': player.get('current_name') or '',
        'current_kind': player.get('current_kind') or '',
        'remaining': player.get('remaining'), 'duration': player.get('duration'),
        'frozen': bool(player.get('frozen')), 'frozen_until': status.get('frozen_until'),
        'scroll': player.get('scroll') if isinstance(player.get('scroll'), dict) else None,
        'playlist_count': len(assets), 'collection_count': len(collections), 'profile_count': len(profiles),
        'notify_waiting': notifications['waiting'] if notifications else None,
        'watcher_count': len(notifications['watchers']) if notifications else 0,
        # the node reports the look of its notifications (and the agent passes it on): the look editor works
        'notify_style': bool(notifications and isinstance(notifications['settings'].get('style'), dict)),
        'status_age': now - (row['last_seen'] or now),
        'capabilities': status.get('capabilities') if isinstance(status.get('capabilities'), dict) else {},
        'caracal_version': status.get('caracal_version') or '', 'maintenance': status.get('maintenance') or '',
        # agents before 4.5 do not report the runtime; they only ran on classic installations
        'runtime': status['runtime'] if 'runtime' in status else ('host' if status.get('caracal_version') else ''),
        'caracal_image': status.get('caracal_image') or '',
        # where the node downloads CARACAL and system packages ('' = agent too old to report it)
        'download_source': status.get('download_source') or '', 'arch': status.get('arch') or '',
        'screenshot_at': screenshot_time(row['id']),
        'supports_enabled': any('enabled' in a or 'is_enabled' in a for a in dicts(status.get('assets'))),
        'admin': admin_of(status), 'overlay': overlay_of(status), 'player_settings': player_settings_of(status),
        # agents from 4.14: the screen (on / off), the display watch and the node's black screen watch
        **screen_of(status),
        'tags': tags_of(row),
        # agents from 4.17: the emergency message on the screen
        'takeover': status.get('takeover') if isinstance(status.get('takeover'), dict) else None,
    }
    d['current_asset_id'] = None
    if d['current_id'] is not None:
        match = next((a for a in assets if str(a.get('id')) == str(d['current_id'])), None)
        if not match and str(d['current_id']).isdigit() and int(d['current_id']) >= 100000:
            # dashboards of a Grafana collection play as <collection id> * 100000 + index
            parent = int(d['current_id']) // 100000
            match = next((a for a in assets if str(a.get('id')) == str(parent) and a['kind'] == COLLECTION_KIND),
                         None)
        if match:
            d['current_asset_id'] = match.get('id')
            d['current_name'] = d['current_name'] or match['name']
            d['current_kind'] = d['current_kind'] or match['kind']
    d['reports_assets'] = 'assets' in status
    d['active_count'] = sum(1 for a in assets if (not a.get('valid_from') or a['valid_from'] <= now)
                            and (not a.get('valid_until') or now < a['valid_until']))
    d['attention'] = attention(d, failed_commands)
    if isinstance(latest_caracal, dict):   # latest version per runtime: Docker image / classic release
        latest_caracal = latest_caracal.get(d['runtime'])
    if latest_caracal and d['online'] and not d['maintenance'] and 'caracal_version' in status \
            and d['caracal_version'] != latest_caracal and version_key(d['caracal_version']) <= version_key(latest_caracal):
        d['attention'].append({'code': 'caracal_outdated', 'level': 'info', 'detail': d['caracal_version'] or '?'})
    d['needs_attention'] = any(x['level'] in ('critical', 'warning') for x in d['attention'])
    if full:
        d['assets'] = assets
        d['collections'] = collections
        d['profiles'] = profiles
        d['notifications'] = notifications
    return d
