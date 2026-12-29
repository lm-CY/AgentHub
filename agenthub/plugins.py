"""Versioned, inert descriptions of adapters. No executable or user paths here."""
from contextlib import closing
import hmac
import json
from pathlib import Path
import re
import time
from . import store as st

CAPS = ('identity', 'discovery', 'send', 'receive', 'steer', 'resources', 'wake')
FIELDS = {'protocol', 'id', 'name', 'prefix', 'version', 'receiver', 'capabilities'}
BUILTINS = ('codex', 'dsh', 'antigravity', 'generic')
SCHEMA = """CREATE TABLE IF NOT EXISTS plugin_bindings(
    instance TEXT PRIMARY KEY REFERENCES instances(id), manifest TEXT NOT NULL)"""


def validate(m):
    """Fail closed on unknown keys, protocol drift and stringified flags."""
    if type(m) is not dict or set(m) != FIELDS:
        raise ValueError('Expected exactly ' + ', '.join(sorted(FIELDS)))
    if type(m['protocol']) is not int or m['protocol'] != 1:
        raise ValueError('Unsupported plugin protocol')
    for key, pattern in (
            ('id', r'[a-z][a-z0-9-]{0,47}'),
            ('prefix', r'[A-Z][A-Z0-9]{1,7}'),
            ('version', r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:-[A-Za-z0-9.-]{1,32})?'),
            ('receiver', r'host|managed|none')):
        if type(m[key]) is not str or not re.fullmatch(pattern, m[key]):
            raise ValueError('Invalid plugin ' + key)
    name = m['name']
    if (type(name) is not str or not name.isprintable() or not name.strip()
            or name != name.strip() or len(name.encode('utf-8')) > 120):
        raise ValueError('Invalid plugin name')
    caps = m['capabilities']
    if (type(caps) is not dict or set(caps) != set(CAPS)
            or any(type(caps[k]) is not bool for k in CAPS)):
        raise ValueError('Expected boolean capabilities: ' + ', '.join(CAPS))
    if not caps['identity']:
        raise ValueError('A trusted native session identity is required')
    if (caps['receive'] or caps['discovery']) != (m['receiver'] != 'none'):
        raise ValueError('Receiving or discovery requires a driver')
    if caps['steer'] and not caps['receive']:
        raise ValueError('Steering requires receiving')
    if caps['wake'] and not (caps['resources'] and caps['receive']):
        raise ValueError('Resource reminders require receiving and resources')
    return {**m, 'capabilities': dict(caps)}


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('Duplicate plugin key')
    return data


def load(path):
    with Path(path).open('rb') as f:
        raw = f.read(16385)
    if len(raw) > 16384:
        raise ValueError('Plugin manifest exceeds 16 KiB')
    try:
        return validate(json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique))
    except RecursionError:
        raise ValueError('Invalid plugin manifest') from None


def builtin(name):
    if name not in BUILTINS:
        raise ValueError('Unknown built-in plugin')
    return load(Path(__file__).resolve().parents[1] / 'adapters' / name / 'agenthub.json')


def get(db, instance):
    raw = st.scalar(db, 'SELECT manifest FROM plugin_bindings WHERE instance=?', (instance,))
    return validate(json.loads(raw)) if raw is not None else None


def allows(manifest, capability):
    # Keep the previous v1 contract for instances created without a manifest.
    return manifest is None or manifest['capabilities'][capability]


def require(manifest, capability):
    st.need(allows(manifest, capability), 'PLUGIN_UNSUPPORTED',
            '接入插件未声明此能力：' + capability, 409)


def bind_db(db, instance, manifest, *, operator=True):
    """Pin the first declaration to an authorized instance, never to a model."""
    try:
        new = validate(manifest)
    except ValueError as exc:
        raise st.Fault('INVALID_PLUGIN', str(exc)) from None
    prefix = st.scalar(db, 'SELECT prefix FROM instances WHERE id=?', (instance,))
    st.need(prefix, 'UNKNOWN_INSTANCE', status=404)
    st.need(prefix == new['prefix'], 'PLUGIN_PREFIX_MISMATCH', status=409)
    old = get(db, instance)
    if old == new:
        return new
    st.need(old is None or old['id'] == new['id'], 'PLUGIN_ID_MISMATCH', status=409)
    if not operator:
        st.need(old is None and not st.scalar(db, 'SELECT 1 FROM sessions WHERE instance=?', (instance,)),
                'PLUGIN_APPROVAL_REQUIRED', '已使用的实例或清单变更需管理员确认', 409)
    # Do not strand already accepted mail or active reservations on a downgrade.
    caps = new['capabilities']
    if not caps['receive'] or not caps['steer']:
        pending = st.scalar(db, """SELECT 1 FROM messages m JOIN sessions s ON s.uid=m.target
            WHERE s.instance=? AND m.state NOT IN ('cancelled','delivered','failed')
            AND (?=0 OR m.mode='steer') LIMIT 1""", (instance, caps['receive']))
        st.need(not pending, 'PLUGIN_BUSY', '存在未完成的投递', 409)
    if not caps['resources'] or not caps['wake']:
        busy = st.scalar(db, """SELECT 1 FROM resource_leases l JOIN sessions s ON s.uid=l.uid
            WHERE s.instance=? AND l.state IN ('WAITING','OFFERED','HELD','SUSPECT')
            AND (?=0 OR l.wake=1) LIMIT 1""", (instance, caps['resources']))
        st.need(not busy, 'PLUGIN_BUSY', '存在未结束的占用或预约', 409)
    db.execute("""INSERT INTO plugin_bindings(instance,manifest) VALUES(?,?)
                  ON CONFLICT(instance) DO UPDATE SET manifest=excluded.manifest""",
               (instance, st.dump(new)))
    db.execute('UPDATE instances SET driver=0 WHERE id=?', (instance,))
    st.bump(db)
    st.event(db, time.time(), 'plugin', instance, 'bound:' + new['id'])
    return new


def bind(root, instance_id, manifest):
    with closing(st.connection(root)) as db, st.transaction(db):
        key = json.loads((Path(root) / 'admin.json').read_text(encoding='utf-8'))['credential']
        st.need(hmac.compare_digest(st.digest(key), st.meta(db, 'admin_digest')),
                'ADMIN_UNAVAILABLE', status=403)
        return bind_db(db, instance_id, manifest)


def lookup(root, instance_id):
    with closing(st.connection(root)) as db:
        return get(db, instance_id)
