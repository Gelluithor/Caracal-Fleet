"""Shared configuration, database, security and command-queue helpers of the Fleet hub."""
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException, Request

HUB_VERSION = '5.0.0'
APP_DIR = Path(__file__).resolve().parent
BOOT = APP_DIR.parent / 'bootstrap'
DATA = Path(os.getenv('CARACAL_HUB_DATA', '/var/lib/caracal-hub'))
DB_PATH = DATA / 'hub.db'
CFG_PATH = DATA / 'config.json'
FILES = DATA / 'files'
BRANDING = DATA / 'branding'
RESTORE_DIR = DATA / 'restore-pending'      # backup unpacked by /api/backup/restore, applied at start-up
SETUP_CODE = DATA / 'setup-code'            # one-time code for creating the first administrator

ONLINE_TIMEOUT = 35            # seconds without heartbeat before a node is offline
DELIVERY_TIMEOUT = 900         # delivered command without result -> timeout
FILE_RETENTION = 7 * 86400     # uploaded media are kept for a week
LANGUAGES = ('cs', 'en', 'sk', 'de', 'pl')
USERNAME_RE = re.compile(r'^[A-Za-z0-9._@-]{2,64}$')

# Permissions. A user gets them from a role, for a scope: all devices, or chosen locations, device groups and
# devices. User groups give their members a role with a scope too; a user has everything the user and the groups
# give. The device permissions hold for the devices of the scope; the system ones only with the whole fleet.
DEVICE_PERMISSIONS = (
    'view',       # devices, playlists, schedules, screens
    'control',    # playback, show/freeze, screens on/off, restarts, notifications on the screens
    'content',    # playlists, media, websites, cameras, global playlists
    'approve',    # approving content changes prepared by others (when approval is switched on)
    'schedule',   # screen routines and actions at a set time
    'devices',    # device settings, names, groups and locations, templates, muting alerts
    'updates',    # agent and CARACAL updates (staged updates and the node image need the whole fleet)
    'console',    # the remote terminal of a node
)
SYSTEM_PERMISSIONS = (
    'install',    # adding devices: SSH installation, SD cards, the enrollment token
    'notify_api', # tokens of the notification API
    'audit',      # the audit log
    'users',      # users, roles and user groups
    'settings',   # alerts, single sign-on, download source, appearance, backups, Fleet updates
)
PERMISSIONS = DEVICE_PERMISSIONS + SYSTEM_PERMISSIONS
BUILTIN_ROLES = {
    'admin': set(PERMISSIONS),
    'manager': set(DEVICE_PERMISSIONS) | {'install', 'notify_api', 'audit'},
    'operator': {'view', 'control', 'content'},
    'viewer': {'view'},
}
ROLES = tuple(BUILTIN_ROLES)
ROLE_KEY_RE = re.compile(r'^r[0-9a-f]{8}$')   # custom roles

# Command action -> (permission, ttl seconds for queued state or None = no expiry).
ACTIONS = {
    'next': ('control', 600),
    'unfreeze': ('control', 600),
    'reload': ('control', 600),
    'scroll': ('control', 60),       # the page on the screen moves while its start is being set
    'scroll_to': ('control', 60),
    'show': ('control', 600),
    'freeze': ('control', 600),
    'show_collection': ('control', 600),
    'freeze_collection': ('control', 600),
    'restart_player': ('control', 600),
    'reboot': ('control', 600),
    'snapshot': ('view', 600),
    'add_web': ('content', None),
    'add_multi': ('content', None),
    'update_multi': ('content', None),
    'set_scroll': ('content', None),
    'add_media': ('content', None),
    'update_asset': ('content', None),
    'delete_asset': ('content', None),
    'reorder': ('content', None),
    'add_collection': ('content', None),
    'update_collection': ('content', None),
    'delete_collection': ('content', None),
    'add_profile': ('content', None),
    'update_profile': ('content', None),
    'delete_profile': ('content', None),
    'import_playlist': ('content', None),
    'export_assets': ('content', None),
    'update_agent': ('updates', None),
    'set_hub': ('devices', None),
    'update_caracal': ('updates', 600),
    'convert_to_docker': ('updates', 600),
    # agents from 4.13: install CARACAL again (optionally without its data) and a report of the node's state
    'reinstall_node': ('updates', 600),
    'diagnostics': ('devices', 600),
    # agents from 4.13 with CARACAL 2026.10.12 and newer: websites in dark mode
    'player_settings': ('content', None),
    # agents from 4.14: switch the screen off / on (DPMS, HDMI-CEC)
    'screen': ('control', 600),
    # agents from 4.15 with CARACAL 2026.10.13: cameras (RTSP / HTTP streams, ONVIF)
    'add_camera': ('content', None),
    'update_camera': ('content', None),
    'camera_onvif': ('content', 600),
    'camera_discover': ('content', 600),
    'camera_preview': ('content', 120),   # agents from 4.16 with CARACAL 2026.10.14
    # on-screen notifications of the nodes
    'notify': ('control', 600),
    'notify_clear': ('control', 600),
    'notify_settings': ('content', None),
    'add_watcher': ('content', None),
    'update_watcher': ('content', None),
    'delete_watcher': ('content', None),
    'check_watcher': ('content', 600),
    'notify_sound': ('content', None),
    'set_download_source': ('devices', None),
    # what else the node's web administration offers (CARACAL 2026.10.10 and newer)
    'set_admin': ('devices', None),
    'overlay_settings': ('content', None),
    'notify_skip': ('control', 600),
    'notify_remove': ('control', 600),
    'notify_log': ('view', 600),
    'notify_history_clear': ('content', None),
    'notify_audit_clear': ('devices', None),
    'update_notify_token': ('devices', None),
    'delete_notify_token': ('devices', None),
    'preview_watcher': ('content', 600),
    'grafana_discover': ('content', 600),
    # agents from 4.11 with CARACAL 2026.10.10.4 and newer
    'notify_image': ('content', None),
    'screenshot': ('view', 120),
    # agents from 4.17 with CARACAL 2026.10.23.1: an emergency message on the whole screen (ttl = until its end)
    'takeover': ('control', None),
    'takeover_end': ('control', 3600),
}

# Payload keys that must not stay in the hub: login credentials of web pages and of notification watchers travel
# only to the node.
SECRET_KEYS = ('username', 'password', 'secret', 'client_secret', 'refresh_token')
SECRET_ACTIONS = ('add_profile', 'update_profile', 'add_watcher', 'update_watcher', 'preview_watcher', 'set_admin',
                  'convert_to_docker', 'reinstall_node',   # optionally with the node's web administrator
                  'add_camera', 'update_camera', 'camera_onvif', 'camera_preview',   # credentials of camera streams
                  'import_playlist')   # cameras of a global playlist
# installing CARACAL (apt, pip, image downloads) takes much longer than other commands
INSTALL_ACTIONS = ('update_caracal', 'convert_to_docker', 'reinstall_node')
DARK_MODES = ('off', 'dark', 'force')
REDACTED = '•••'


ADMIN_USER_RE = re.compile(r'[^\s]{1,64}')


def validate_admin(d):
    """The web administrator of the node (CARACAL's own admin UI): like the node's first-run setup."""
    username, password = str(d.get('username') or '').strip(), str(d.get('password') or '')
    if not ADMIN_USER_RE.fullmatch(username):
        raise HTTPException(400, 'invalid_admin_user')
    if not 10 <= len(password) <= 200:
        raise HTTPException(400, 'admin_password_short')
    return {'username': username, 'password': password}


def redact(action, payload):
    """Copy of a command payload without credentials (for the history, the audit and the stored command)."""
    if action not in SECRET_ACTIONS or not isinstance(payload, dict):
        return payload

    def clean(v):   # also inside lists of objects (the streams of a camera)
        if isinstance(v, dict):
            return {k: (REDACTED if k in SECRET_KEYS and x and not isinstance(x, (dict, list)) else clean(x)) for k, x in v.items()}
        return [clean(x) for x in v] if isinstance(v, list) else v
    return clean(payload)


def redact_json(action, payload_json):
    if action not in SECRET_ACTIONS:
        return payload_json
    try:
        return json.dumps(redact(action, json.loads(payload_json or '{}')), ensure_ascii=False)
    except ValueError:
        return '{}'


def _agent_version():
    try:
        m = re.search(r"^VERSION\s*=\s*'([^']+)'", (BOOT / 'agent.py').read_text(encoding='utf-8'), re.M)
        return m.group(1) if m else '0'
    except OSError:
        return '0'


AGENT_VERSION = _agent_version()


def version_tuple(v):
    return tuple(int(x) for x in re.findall(r'\d+', str(v or ''))[:3]) or (0,)


def version_key(v):
    """The order of versions of CARACAL: until December 2026 they were dates (2026.12.14), since then they are numbers
    like in the other projects (5.0.0). A date is always older, whatever its number says."""
    t = version_tuple(v)
    return (0 if t[0] >= 2000 else 1, *t)


# ---------------------------------------------------------------- database

@contextmanager
def db():
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, token_hash TEXT, name TEXT, ip TEXT, version TEXT,
  last_seen REAL, status_json TEXT, device_group TEXT DEFAULT '', location TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS commands(id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, action TEXT,
  payload_json TEXT DEFAULT '{}', state TEXT, result TEXT, created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, password_hash TEXT,
  role TEXT DEFAULT 'viewer', language TEXT DEFAULT 'en', enabled INTEGER DEFAULT 1, created REAL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, action TEXT, target TEXT,
  detail TEXT, created REAL);
CREATE TABLE IF NOT EXISTS device_groups(name TEXT PRIMARY KEY, description TEXT DEFAULT '', created REAL);
CREATE TABLE IF NOT EXISTS device_locations(name TEXT PRIMARY KEY, description TEXT DEFAULT '',
  address TEXT DEFAULT '', created REAL);
CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY, name TEXT, kind TEXT, size INTEGER, sha256 TEXT,
  origin TEXT, created REAL);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, target TEXT, username TEXT,
  state TEXT, log TEXT DEFAULT '', device_id TEXT DEFAULT '', created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS global_playlists(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
  description TEXT DEFAULT '', created REAL, updated REAL, updated_by TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS global_playlist_items(id INTEGER PRIMARY KEY AUTOINCREMENT, playlist_id INTEGER,
  position INTEGER DEFAULT 0, kind TEXT, name TEXT, source TEXT DEFAULT '', duration INTEGER DEFAULT 30,
  scale REAL DEFAULT 1, file_id TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS node_releases(id INTEGER PRIMARY KEY AUTOINCREMENT, version TEXT, notes TEXT DEFAULT '',
  file_id TEXT, filename TEXT, size INTEGER, sha256 TEXT, username TEXT, created REAL);
CREATE TABLE IF NOT EXISTS global_deployments(id INTEGER PRIMARY KEY AUTOINCREMENT, playlist_id INTEGER,
  batch TEXT, mode TEXT, targets_json TEXT, username TEXT, created REAL);
CREATE TABLE IF NOT EXISTS notify_tokens(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, token_hash TEXT UNIQUE,
  prefix TEXT, scope_json TEXT DEFAULT '{}', rate_per_min INTEGER DEFAULT 30, enabled INTEGER DEFAULT 1, created REAL,
  created_by TEXT DEFAULT '', last_used REAL);
CREATE INDEX IF NOT EXISTS idx_commands_device_state ON commands(device_id, state);
-- monitoring: metrics in five-minute buckets, problems that are going on, and the timeline of events
CREATE TABLE IF NOT EXISTS metrics(device_id TEXT, ts INTEGER, cpu REAL, ram REAL, disk REAL, temp REAL,
  PRIMARY KEY(device_id, ts));
CREATE TABLE IF NOT EXISTS issues(device_id TEXT, code TEXT, level TEXT, detail TEXT DEFAULT '', since REAL,
  alerted INTEGER DEFAULT 0, PRIMARY KEY(device_id, code));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, ts REAL, kind TEXT, code TEXT,
  level TEXT, detail TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_events_device ON events(device_id, ts);
-- node templates: parts of a node's setup applied to many nodes (hub/app/templates.py)
CREATE TABLE IF NOT EXISTS node_templates(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, description TEXT DEFAULT '',
  data_json TEXT DEFAULT '{}', image_file_id TEXT DEFAULT '', created REAL, updated REAL, updated_by TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS node_schedules(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, enabled INTEGER DEFAULT 1,
  data_json TEXT DEFAULT '{}', created REAL, updated REAL, updated_by TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS rollouts(id INTEGER PRIMARY KEY AUTOINCREMENT, version TEXT, image TEXT, state TEXT,
  stages_json TEXT DEFAULT '[]', current INTEGER DEFAULT 0, wait INTEGER DEFAULT 30, auto INTEGER DEFAULT 0, username TEXT,
  created REAL, updated REAL, log_json TEXT DEFAULT '[]');
-- custom roles (the built-in ones are in BUILTIN_ROLES) and user groups with a role for a scope
CREATE TABLE IF NOT EXISTS roles(key TEXT PRIMARY KEY, name TEXT, description TEXT DEFAULT '', permissions_json TEXT DEFAULT '[]',
  created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS user_groups(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, description TEXT DEFAULT '',
  role TEXT DEFAULT '', scope_json TEXT DEFAULT '', created REAL);
CREATE TABLE IF NOT EXISTS user_group_members(group_id INTEGER, user_id INTEGER, PRIMARY KEY(group_id, user_id));
-- what the screens showed (proof of play), reported by the agents
CREATE TABLE IF NOT EXISTS plays(id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, node_id INTEGER, asset_id INTEGER,
  name TEXT, kind TEXT, started REAL, ended REAL, UNIQUE(device_id, node_id, started));
CREATE INDEX IF NOT EXISTS idx_plays_started ON plays(started);
-- emergency messages on the whole screen
CREATE TABLE IF NOT EXISTS takeovers(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, message TEXT, level TEXT,
  targets_json TEXT DEFAULT '{}', devices_json TEXT DEFAULT '[]', until REAL, created REAL, username TEXT, ended REAL,
  ended_by TEXT DEFAULT '');
-- content changes waiting for approval, and earlier versions of global playlists
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, playlist_id INTEGER,
  payload_json TEXT DEFAULT '{}', summary TEXT DEFAULT '', username TEXT, created REAL, state TEXT DEFAULT 'pending',
  decided_by TEXT DEFAULT '', decided REAL, comment TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS global_playlist_versions(id INTEGER PRIMARY KEY AUTOINCREMENT, playlist_id INTEGER,
  items_json TEXT DEFAULT '[]', username TEXT, created REAL, note TEXT DEFAULT '');
-- tokens of other systems for the REST API (a role for a scope, like a user)
CREATE TABLE IF NOT EXISTS api_tokens(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, token_hash TEXT UNIQUE, prefix TEXT,
  role TEXT, scope_json TEXT DEFAULT '', created REAL, created_by TEXT DEFAULT '', last_used REAL, expires REAL,
  enabled INTEGER DEFAULT 1);
-- passkeys (hub/app/passkeys.py)
CREATE TABLE IF NOT EXISTS passkeys(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, credential_id TEXT UNIQUE, public BLOB,
  rp_id TEXT, sign_count INTEGER DEFAULT 0, name TEXT, created REAL, last_used REAL);
-- customers in one Fleet (hub/app/tenants.py): they own locations
CREATE TABLE IF NOT EXISTS tenants(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, created REAL);
CREATE TABLE IF NOT EXISTS scheduled_tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, enabled INTEGER DEFAULT 1,
  data_json TEXT DEFAULT '{}', last_run REAL, last_day TEXT DEFAULT '', last_result TEXT DEFAULT '', created REAL,
  updated REAL, updated_by TEXT DEFAULT '');
"""

# Columns added after the first releases; existing databases are migrated in place.
COLUMNS = [
    ('devices', 'device_group', "TEXT DEFAULT ''"),
    ('devices', 'location', "TEXT DEFAULT ''"),
    ('devices', 'notes', "TEXT DEFAULT ''"),
    ('devices', 'created', 'REAL'),
    ('commands', 'payload_json', "TEXT DEFAULT '{}'"),
    ('commands', 'updated', 'REAL'),
    ('commands', 'username', "TEXT DEFAULT ''"),
    ('commands', 'batch', "TEXT DEFAULT ''"),
    ('commands', 'expires', 'REAL'),
    ('commands', 'followup_json', "TEXT DEFAULT ''"),
    ('files', 'pinned', 'INTEGER DEFAULT 0'),
    ('jobs', 'result_json', "TEXT DEFAULT ''"),
    ('devices', 'pending_template', 'INTEGER'),   # template of a new node, applied after its first report
    ('global_playlist_items', 'dark', "TEXT DEFAULT ''"),   # dark mode of a website: '' = as the node, off, dark, force
    ('devices', 'schedule_key', "TEXT DEFAULT ''"),
    # two-factor sign-in (TOTP) and single sign-on
    ('users', 'totp_secret', "TEXT DEFAULT ''"),
    ('users', 'totp_pending', "TEXT DEFAULT ''"),
    ('users', 'totp_recovery', "TEXT DEFAULT ''"),
    ('users', 'totp_last', 'INTEGER DEFAULT 0'),
    ('users', 'sso_subject', "TEXT DEFAULT ''"),
    ('users', 'must_change_password', 'INTEGER DEFAULT 0'),   # a one-time password set by an administrator
    ('users', 'prefs_json', "TEXT DEFAULT '{}'"),   # the user's own view: simple / pro mode, collapsed menu groups, guide
    ('users', 'scope_json', "TEXT DEFAULT ''"),   # the devices the user's role holds for ('' = all)
    ('global_playlist_items', 'valid_from', 'REAL'),    # shown only from / until (Unix time), CARACAL 2026.10.14
    ('global_playlist_items', 'valid_until', 'REAL'),
    ('global_playlist_items', 'secret_json', "TEXT DEFAULT ''"),   # credentials of a camera's streams, never returned
    ('global_playlist_items', 'scroll_y', 'REAL DEFAULT 0'),   # where a website starts (CSS px), CARACAL 2026.11.13
    ('devices', 'tags_json', "TEXT DEFAULT '[]'"),   # free labels of a device
    ('files', 'library', 'INTEGER DEFAULT 0'),       # kept in the media library
    ('device_locations', 'lat', 'REAL'),             # the place on the map
    ('device_locations', 'tenant_id', 'INTEGER'),    # the customer who owns the location (NULL = the operator)
    ('users', 'tenant_id', 'INTEGER'),
    ('global_playlists', 'tenant_id', 'INTEGER'),
    ('files', 'tenant_id', 'INTEGER'),
    ('node_templates', 'tenant_id', 'INTEGER'),
    ('api_tokens', 'tenant_id', 'INTEGER'),
    ('device_locations', 'lon', 'REAL'),
]


def cfg():
    return json.loads(CFG_PATH.read_text())


def save_cfg(c):
    tmp = CFG_PATH.with_suffix('.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(json.dumps(c, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(CFG_PATH)


def init():
    # everything the hub creates (database, configuration, media, backups) is readable by the hub only
    os.umask(0o077)
    DATA.mkdir(parents=True, exist_ok=True)
    FILES.mkdir(parents=True, exist_ok=True)
    BRANDING.mkdir(parents=True, exist_ok=True)
    restored_from = apply_pending_restore()
    env_token = os.getenv('CARACAL_HUB_ENROLL_TOKEN')
    if not CFG_PATH.exists():
        save_cfg({'enroll_token': env_token or secrets.token_hex(24), 'secret': secrets.token_hex(32)})
    config = cfg()
    changed = False
    if env_token and config.get('enroll_token') != env_token:
        config['enroll_token'] = env_token
        changed = True
    if not config.get('secret'):
        config['secret'] = secrets.token_hex(32)
        changed = True
    if changed:
        save_cfg(config)
    for path in (CFG_PATH, DB_PATH):   # data from older versions
        try:
            if path.exists():
                os.chmod(path, 0o600)
        except OSError:   # e.g. owned by another user after a manual restore; the hub still starts
            pass

    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript(SCHEMA)
        for table, col, ddl in COLUMNS:
            cols = {r['name'] for r in c.execute(f'PRAGMA table_info({table})')}
            if col not in cols:
                c.execute(f'ALTER TABLE {table} ADD COLUMN {col} {ddl}')
        # indexes on migrated columns can only be created after the migration
        c.execute('CREATE INDEX IF NOT EXISTS idx_commands_batch ON commands(batch)')
        # Groups/locations that exist only as text on devices become managed entries.
        for table, col in (('device_groups', 'device_group'), ('device_locations', 'location')):
            c.execute(f"INSERT OR IGNORE INTO {table}(name, created) SELECT DISTINCT {col}, ? FROM devices "
                      f"WHERE {col} IS NOT NULL AND {col} != ''", (time.time(),))
        c.execute("UPDATE jobs SET state='interrupted', updated=? WHERE state IN ('queued','running')", (time.time(),))
        _sync_admin(c, config)
        if restored_from:
            c.execute("INSERT INTO audit(username, action, target, detail, created) VALUES('system', "
                      "'system.restore_applied', '', ?, ?)", (json.dumps({'previous_data': restored_from}), time.time()))
    cleanup_files()


def _sync_admin(c, config):
    env_password = os.getenv('CARACAL_HUB_ADMIN_PASSWORD')
    legacy_hash = config.get('admin_hash')
    row = c.execute("SELECT id, password_hash FROM users WHERE username='admin'").fetchone()
    has_users = c.execute('SELECT COUNT(*) FROM users').fetchone()[0] > 0
    if not row and (env_password or legacy_hash):
        if env_password:
            pw_hash, shown = hash_password(env_password), 'password from CARACAL_HUB_ADMIN_PASSWORD'
        else:
            pw_hash, shown = 'legacy$' + legacy_hash, 'existing legacy administrator password'
        c.execute("INSERT INTO users(username, password_hash, role, language, enabled, created) "
                  "VALUES('admin', ?, 'admin', 'en', 1, ?)", (pw_hash, time.time()))
        print('INITIAL ADMIN USER: admin', flush=True)
        print('INITIAL ADMIN PASSWORD:', shown, flush=True)
    elif not has_users:
        # First start without CARACAL_HUB_ADMIN_PASSWORD: the administrator is created in the web UI.
        # The one-time setup code (only in the container log) stops strangers from claiming the hub first.
        if not SETUP_CODE.exists():
            SETUP_CODE.write_text(secrets.token_hex(4).upper())
            os.chmod(SETUP_CODE, 0o600)
        print('=' * 60, flush=True)
        print('CARACAL Fleet: no administrator yet. Open the web UI and create one.', flush=True)
        print('SETUP CODE:', SETUP_CODE.read_text().strip(), flush=True)
        print('=' * 60, flush=True)
    elif env_password and not check_password(env_password, row['password_hash']):
        c.execute("UPDATE users SET password_hash=?, role='admin', enabled=1 WHERE username='admin'",
                  (hash_password(env_password),))
    elif env_password:
        c.execute("UPDATE users SET role='admin', enabled=1 WHERE username='admin'")


def cleanup_files():
    """Temporary uploads expire after FILE_RETENTION; files of global playlists and CARACAL releases stay."""
    limit = time.time() - FILE_RETENTION
    with db() as c:
        old = [r['id'] for r in c.execute(
            "SELECT id FROM files WHERE created<? AND COALESCE(pinned, 0)=0 AND COALESCE(library, 0)=0 "
            "AND id NOT IN (SELECT file_id FROM global_playlist_items WHERE file_id != '') "
            "AND id NOT IN (SELECT file_id FROM node_releases) "
            "AND id NOT IN (SELECT image_file_id FROM node_templates)", (limit,))]
        versions = ' '.join(r[0] for r in c.execute('SELECT items_json FROM global_playlist_versions'))
        for fid in old:
            if fid in versions:   # an earlier version of a global playlist can still bring it back
                continue
            (FILES / fid).unlink(missing_ok=True)
            c.execute('DELETE FROM files WHERE id=?', (fid,))


def refresh_pin(c, fid):
    """A file stays pinned while a global playlist item, a CARACAL release or a node template uses it."""
    used = c.execute('SELECT 1 FROM global_playlist_items WHERE file_id=? UNION SELECT 1 FROM node_releases '
                     'WHERE file_id=? UNION SELECT 1 FROM node_templates WHERE image_file_id=? '
                     'UNION SELECT 1 FROM files WHERE id=? AND library=1', (fid, fid, fid, fid)).fetchone()
    c.execute('UPDATE files SET pinned=? WHERE id=?', (1 if used else 0, fid))


def setup_required():
    with db() as c:
        return c.execute('SELECT COUNT(*) FROM users').fetchone()[0] == 0


def apply_pending_restore():
    """Replace the database, configuration, branding and media with an uploaded backup.

    The backup is validated and unpacked by the restore endpoint; it is applied here, before any database
    connection is opened, and the previous data are kept in DATA/pre-restore-<timestamp>.
    """
    if not (RESTORE_DIR / 'hub.db').exists():
        return None
    meant_for = RESTORE_DIR / 'for-version'
    if meant_for.exists() and meant_for.read_text().strip() != HUB_VERSION:
        # data for going back to an older version: this version started instead (the update failed)
        print(f'Pending restore for {meant_for.read_text().strip()} dropped', flush=True)
        shutil.rmtree(RESTORE_DIR, ignore_errors=True)
        return None
    keep = DATA / time.strftime('pre-restore-%Y%m%d-%H%M%S')
    keep.mkdir()
    for name in ('hub.db', 'hub.db-wal', 'hub.db-shm', 'config.json'):
        if (DATA / name).exists():
            shutil.move(str(DATA / name), str(keep / name))
    for folder in ('branding', 'files'):
        if (DATA / folder).exists():
            shutil.move(str(DATA / folder), str(keep / folder))
    for name in ('hub.db', 'config.json'):
        if (RESTORE_DIR / name).exists():
            shutil.move(str(RESTORE_DIR / name), str(DATA / name))
    for folder in ('branding', 'files'):
        src = RESTORE_DIR / folder
        shutil.move(str(src), str(DATA / folder)) if src.exists() else (DATA / folder).mkdir(exist_ok=True)
    shutil.rmtree(RESTORE_DIR, ignore_errors=True)
    print(f'Backup restored, previous data kept in {keep}', flush=True)
    return keep.name


# ---------------------------------------------------------------- passwords and sessions

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + '$' + hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 240000).hex()


def check_password(password, stored):
    if not stored:
        return False
    if stored.startswith('legacy$'):
        return hmac.compare_digest(stored[7:], hashlib.sha256(password.encode()).hexdigest())
    try:
        salt, _ = stored.split('$', 1)
    except ValueError:
        return False
    return hmac.compare_digest(stored, hash_password(password, salt))


SESSION_TTL = 12 * 3600


def _sign(body):
    return hmac.new(cfg()['secret'].encode(), body.encode(), hashlib.sha256).hexdigest()


def _pw_fingerprint(pw_hash):
    return hashlib.sha256((pw_hash or '').encode()).hexdigest()[:12]


def make_session(u):
    body = f"{u['username']}:{int(time.time()) + SESSION_TTL}:{_pw_fingerprint(u['password_hash'])}"
    return body + ':' + _sign(body)


# A user with a one-time password can only read their account, set a new password and sign out.
PASSWORD_CHANGE_PATHS = ('/api/me', '/api/logout')


def current_user(r: Request, perm='view'):
    return user_from_token(r.headers.get('Authorization', '').removeprefix('Bearer ').strip(), perm, r.url.path)


def user_from_token(raw, perm='view', path=None):
    """User of a session token (also used by WebSockets, which cannot send the Authorization header), or of an API
    token of another system."""
    if raw.startswith('cfa_'):
        from .integrations import token_user
        u = token_user(raw)
        if not u:
            raise HTTPException(401, 'invalid_token')
        from .tenants import CURRENT
        CURRENT.set(u.get('tenant_id') or None)
        if perm and not u['access'].has(perm):
            raise HTTPException(403, 'forbidden')
        return u
    try:
        name, exp, fp, sig = raw.rsplit(':', 3)
        body = f'{name}:{exp}:{fp}'
        if int(exp) < time.time() or not hmac.compare_digest(sig, _sign(body)):
            raise ValueError
        with db() as c:
            u = c.execute('SELECT * FROM users WHERE username=? AND enabled=1', (name,)).fetchone()
            if not u or not hmac.compare_digest(fp, _pw_fingerprint(u['password_hash'])):
                raise ValueError
            u = dict(u)
            u['access'] = load_access(c, u)
            if u.get('tenant_id'):   # a customer's user sees only the customer's part of the fleet
                from .tenants import restrict
                u['access'] = restrict(c, u['access'], u['tenant_id'])
    except (ValueError, TypeError):
        raise HTTPException(401, 'session_expired')
    from .tenants import CURRENT
    CURRENT.set(u.get('tenant_id') or None)
    if u.get('must_change_password') and path not in PASSWORD_CHANGE_PATHS:
        raise HTTPException(403, 'password_change_required')
    if perm and not u['access'].has(perm):   # perm None: any signed-in user (the own account)
        raise HTTPException(403, 'forbidden')
    return u


def public_user(u):
    x = dict(u)
    with db() as c:
        access = x.get('access') or load_access(c, x)
        named = c.execute('SELECT name FROM roles WHERE key=?', (x['role'],)).fetchone() if x['role'] not in BUILTIN_ROLES else None
    return {'id': x['id'], 'username': x['username'], 'role': x['role'], 'role_name': named['name'] if named else '',
            'language': x['language'] or 'en',
            'permissions': access.permissions(), 'everywhere': access.everywhere_list(), 'scoped': access.scoped(),
            'totp': bool(x.get('totp_secret')), 'sso': str(x.get('password_hash') or '').startswith('sso$'),
            'must_change_password': bool(x.get('must_change_password')), 'prefs': user_prefs(x),
            'tenant_id': x.get('tenant_id') or None, 'tenant': _tenant_name(x.get('tenant_id'))}


def _tenant_name(tid):
    if not tid:
        return ''
    with db() as c:
        row = c.execute('SELECT name FROM tenants WHERE id=?', (tid,)).fetchone()
    return row['name'] if row else ''


UI_MODES = ('simple', 'pro')
NAV_GROUPS = ('screens', 'content', 'planning', 'admin')


def user_prefs(u):
    """What the user chose for their own view (unknown keys and values are left out)."""
    try:
        raw = json.loads(dict(u).get('prefs_json') or '{}')
    except (TypeError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    return {'ui_mode': raw.get('ui_mode') if raw.get('ui_mode') in UI_MODES else 'pro',
            'nav_closed': [g for g in raw.get('nav_closed') or [] if g in NAV_GROUPS],
            'guide_hidden': bool(raw.get('guide_hidden'))}


# ---------------------------------------------------------------- roles, scopes and what a user may do

def parse_scope(raw):
    """None = all devices, otherwise {'locations': [...], 'groups': [...], 'devices': [...]}."""
    try:
        s = json.loads(raw) if isinstance(raw, str) and raw else raw
    except ValueError:
        return {'locations': [], 'groups': [], 'devices': []}   # unreadable: nothing rather than everything
    if not s or not isinstance(s, dict) or s.get('all'):
        return None
    return {k: [str(x) for x in s.get(k) or [] if isinstance(x, (str, int))] for k in ('locations', 'groups', 'devices')}


def in_scope(scope, d):
    if scope is None:
        return True
    group = d.get('device_group') if 'device_group' in d.keys() else d.get('group')
    return (d.get('id') in scope['devices'] or (d.get('location') or '') in scope['locations']
            or (group or '') in scope['groups'])


def role_permissions(c, key):
    if key in BUILTIN_ROLES:
        return set(BUILTIN_ROLES[key])
    row = c.execute('SELECT permissions_json FROM roles WHERE key=?', (key,)).fetchone() if key else None
    try:
        return {p for p in json.loads(row['permissions_json'] or '[]') if p in PERMISSIONS} if row else set()
    except ValueError:
        return set()


class Access:
    """What one user may do: grants of (permissions, scope) from the user and the user's groups."""

    def __init__(self, grants):
        self.grants = [(frozenset(p), s) for p, s in grants if p]

    def has(self, perm):
        """The permission somewhere (system permissions: with the whole fleet)."""
        if perm in SYSTEM_PERMISSIONS:
            return self.everywhere(perm)
        return any(perm in p for p, _ in self.grants)

    def everywhere(self, perm):
        return any(perm in p and s is None for p, s in self.grants)

    def on(self, perm, device):
        """The permission for one device (a database row or a built device)."""
        if perm in SYSTEM_PERMISSIONS:
            return self.everywhere(perm)
        d = dict(device) if not isinstance(device, dict) else device
        return any(perm in p and in_scope(s, d) for p, s in self.grants)

    def permissions(self):
        return [p for p in PERMISSIONS if self.has(p)]

    def everywhere_list(self):
        return [p for p in PERMISSIONS if self.everywhere(p)]

    def scoped(self):
        """True when the user sees only some of the devices."""
        return not any(s is None and 'view' in p for p, s in self.grants)


def load_access(c, u):
    grants = [(role_permissions(c, u.get('role') or ''), parse_scope(u.get('scope_json') or ''))]
    for g in c.execute('SELECT g.role, g.scope_json FROM user_groups g JOIN user_group_members m ON m.group_id=g.id '
                       'WHERE m.user_id=?', (u['id'],)):
        grants.append((role_permissions(c, g['role'] or ''), parse_scope(g['scope_json'] or '')))
    return Access(grants)


def require_device(u, perm, device):
    """403 for a device the user sees but may not do this with, 404 for one outside the user's scope."""
    if not u['access'].on(perm, device):
        raise HTTPException(403 if u['access'].on('view', device) else 404,
                            'forbidden' if u['access'].on('view', device) else 'device_not_found')


def audit(u, action, target='', detail=''):
    if not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False)
    with db() as c:
        c.execute('INSERT INTO audit(username, action, target, detail, created) VALUES(?,?,?,?,?)',
                  (u['username'] if u else 'system', action, target, detail[:4000], time.time()))


# ---------------------------------------------------------------- device auth and command queue

def token_hash(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def device_auth(r: Request, did):
    with db() as c:
        row = c.execute('SELECT token_hash FROM devices WHERE id=?', (did,)).fetchone()
    tok = r.headers.get('X-Device-Token', '')
    if not row or not tok or not hmac.compare_digest(row['token_hash'] or '', token_hash(tok)):
        raise HTTPException(401, 'invalid_device_token')


# A counter per device, raised by every queued command: an agent waiting for commands (long poll) looks at it
# instead of asking the database again and again.
COMMAND_SEQ = {}


def queue_command(c, device_id, action, payload, username, batch='', followup=None, expires=None):
    now = time.time()
    COMMAND_SEQ[device_id] = COMMAND_SEQ.get(device_id, 0) + 1
    ttl = (expires - now) if expires else ACTIONS[action][1]
    cur = c.execute(
        'INSERT INTO commands(device_id, action, payload_json, state, result, created, updated, username, batch, '
        'expires, followup_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
        (device_id, action, json.dumps(payload or {}, ensure_ascii=False), 'queued', '', now, now, username, batch,
         now + ttl if ttl else None, json.dumps(followup) if followup else ''))
    return cur.lastrowid


def scrub_secrets(c):
    """Credentials stay in the queue only until the agent fetched the command (or it was cancelled/expired)."""
    # rows with a key still holding a real value (not empty, not redacted yet), anywhere in the payload: a camera
    # has one password per stream, and an empty one must not hide the others
    marks = ' OR '.join(f"payload_json GLOB '*\"{k}\": \"[^\"{REDACTED[0]}]*'" for k in SECRET_KEYS)
    for row in c.execute(f"SELECT id, action, payload_json FROM commands WHERE state != 'queued' AND action IN "
                         f"({','.join('?' * len(SECRET_ACTIONS))}) AND ({marks})", SECRET_ACTIONS).fetchall():
        clean = redact_json(row['action'], row['payload_json'])
        if clean != row['payload_json']:
            c.execute('UPDATE commands SET payload_json=? WHERE id=?', (clean, row['id']))


def sweep_commands(c):
    now = time.time()
    c.execute("UPDATE commands SET state='expired', updated=?, result='not delivered in time' "
              "WHERE state='queued' AND expires IS NOT NULL AND expires<?", (now, now))
    marks = ','.join('?' * len(INSTALL_ACTIONS))
    c.execute("UPDATE commands SET state='timeout', updated=?, result='no result from agent' "
              f"WHERE state='delivered' AND action NOT IN ({marks}) AND updated<?",
              (now, *INSTALL_ACTIONS, now - DELIVERY_TIMEOUT))
    c.execute("UPDATE commands SET state='timeout', updated=?, result='no result from agent' "
              f"WHERE state='delivered' AND action IN ({marks}) AND updated<?",
              (now, *INSTALL_ACTIONS, now - 4 * 3600))
    scrub_secrets(c)


def new_batch():
    return secrets.token_hex(6)
