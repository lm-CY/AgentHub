"""AgentHub instance gateway, runnable with ``python -m agenthub.gateway --config FILE``.

Only the installed trusted adapter knows the gateway credential. Its authenticated RPC
supplies the verified native session ID, never an asserted user-visible From address.
The single trusted driver is a bearer-protected loopback service. This process stores
local delivery intents/receipts, not message bodies; a started intent is never replayed.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler, HTTPHandler

MAX_REQUEST = 128 * 1024
MAX_BODY = 8192
MAX_POLICY_TTL = 60
RATE_LIMIT = 30
RATE_WINDOW = 60
MAX_CHAIN = 8
CROSS_WORKERS = 3
DISCOVERY_DRIVER_TIMEOUT = 13


class RPCError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code.upper(), message, status


class TransportError(RPCError):
    def __init__(self, message='RPC endpoint unavailable'):
        super().__init__('HUB_UNAVAILABLE', message, 503)


class TransportTimeout(TransportError):
    """The connection opened but the response exceeded the read deadline."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LoopbackConnection(http.client.HTTPConnection):
    def connect(self):
        # Windows can wait seconds on each closed TCP port. A short connect
        # budget avoids serializing offline traffic behind all polling workers.
        # Preserve the full response timeout once a socket is connected.
        normal = self.timeout
        self.timeout = min(0.25, normal)
        try:
            super().connect()
            self.sock.settimeout(normal)
        finally:
            self.timeout = normal


class LoopbackHandler(HTTPHandler):
    def http_open(self, req):
        return self.do_open(LoopbackConnection, req)


def http_json(url, token, data=None, timeout=2):
    opener = build_opener(ProxyHandler({}), NoRedirect(), LoopbackHandler())
    payload = None if data is None else json.dumps(data, ensure_ascii=False).encode()
    req = Request(url, data=payload, headers={'Authorization': 'Bearer ' + token,
                                             'Content-Type': 'application/json'})
    try:
        try:
            response = opener.open(req, timeout=timeout)
        except HTTPError as exc:
            response = exc
        with response:
            status = response.status
            raw = response.read(MAX_REQUEST + 1)
    except TimeoutError as exc:
        raise TransportTimeout() from exc
    except (URLError, OSError, http.client.HTTPException) as exc:
        raise TransportError() from exc
    try:
        if len(raw) > MAX_REQUEST:
            raise ValueError('large response')
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError('invalid response')
        if 200 <= status < 300 and result.get('ok') is True and 'result' in result:
            return result['result']
        if result.get('ok') is False and isinstance(result.get('error'), str):
            raise RPCError(result['error'], str(result.get('message', result['error'])), status)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise TransportError('invalid RPC response') from exc
    raise TransportError('invalid RPC response')


def require_text(value, name, maximum, optional=False):
    if optional and value is None:
        return None
    try:
        valid = isinstance(value, str) and value.strip() and len(value.encode()) <= maximum and '\x00' not in value
    except UnicodeEncodeError:
        valid = False
    if not valid:
        raise RPCError('invalid_argument', 'Invalid ' + name)
    return value


def validate_port(port):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise RPCError('invalid_argument', 'Invalid loopback port')
    return port


def validate_token(token):
    require_text(token, 'token', 256)
    if len(token) < 16 or not token.isascii() or any(c.isspace() or not c.isprintable() for c in token):
        raise RPCError('invalid_argument', 'Invalid token')
    return token


def discovery_token(instance_token: str) -> str:
    """Scope the operator's discovery request to this endpoint and instance."""
    return hmac.new(validate_token(instance_token).encode('ascii'),
                    b'agenthub/v1/operator/discover', hashlib.sha256).hexdigest()


def request_discovery(client, url, token, *, fresh, timeout):
    """Only preview requests may opt into a driver's short-lived cache."""
    if type(fresh) is not bool:
        raise RPCError('INVALID_REQUEST','Invalid discovery mode')
    if not fresh:
        try:
            return client(url,token,{'fresh':False},timeout=timeout)
        except RPCError as exc:
            # A v0.1.1 gateway/driver rejects the new field before enumerating.
            # Only downgrade to its stricter real-time mode on that exact error.
            if exc.status != 400 or exc.code not in ('INVALID','INVALID_REQUEST'):
                raise
    return client(url,token,{},timeout=timeout)


def validate_candidates(data):
    """Admit only minimal metadata, never a raw provider response or duplicate identity."""
    def invalid():
        raise RPCError('INVALID_DISCOVERY','候选会话信息无效，请检查接入端。',502)

    if not isinstance(data, dict) or set(data) != {'sessions', 'truncated'}:
        invalid()
    if (type(data['truncated']) is not bool or not isinstance(data['sessions'], list)
            or len(data['sessions']) > 100):
        invalid()
    seen = set()
    for candidate in data['sessions']:
        if not isinstance(candidate, dict) or set(candidate) != {'native','display','workspace'}:
            invalid()
        for key, limit in (('native',256),('display',512),('workspace',1500)):
            value = candidate[key]
            try:
                if not isinstance(value,str) or len(value.encode()) > limit or '\x00' in value:
                    invalid()
            except UnicodeEncodeError:
                invalid()
        native = candidate['native']
        if not native or native != native.strip() or not native.isprintable() or native in seen:
            invalid()
        seen.add(native)
    return data


def stable_digest(values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


class Gateway:
    def __init__(self, config, *, hub_client=http_json, driver_client=http_json):
        self.instance_id = require_text(config['instance_id'], 'instance ID', 128)
        self.prefix = require_text(config['prefix'], 'prefix', 64)
        self.hub_url = config['hub_url']
        # v0.1 intentionally has no remote transport, DNS, proxies or URL path.
        match = re.fullmatch(r'http://127\.0\.0\.1:([0-9]{1,5})', self.hub_url) if isinstance(self.hub_url,str) else None
        if not match or not 1024 <= int(match[1]) <= 65535:
            raise RPCError('INVALID_ARGUMENT', 'Hub URL must be http://127.0.0.1:PORT')
        self.instance_token = validate_token(config['instance_token'])
        self.gateway_token = validate_token(config['gateway_token'])
        self.operator_discovery_token = discovery_token(self.instance_token)
        if len({self.instance_token,self.gateway_token,self.operator_discovery_token}) != 3:
            raise RPCError('INVALID_ARGUMENT','Gateway and instance credentials must be distinct')
        self.listen_port = validate_port(config['listen_port'])
        path = Path(config['state_dir'])
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.owner = open(path / 'gateway.lock', 'a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                self.owner.seek(0)
                msvcrt.locking(self.owner.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.owner.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.owner.close()
            raise RPCError('STATE_IN_USE','Gateway state already has an owner',409) from exc
        self.db = sqlite3.connect(path / 'gateway.sqlite', check_same_thread=False)
        try:
            os.chmod(path / 'gateway.sqlite', 0o600)
        except OSError:
            pass
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS policy (singleton INTEGER PRIMARY KEY CHECK(singleton=1), data TEXT NOT NULL, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS plugin_cache (instance TEXT PRIMARY KEY, manifest TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outbound_keys (
            sender TEXT NOT NULL, request_id TEXT NOT NULL, intent TEXT NOT NULL,
            PRIMARY KEY(sender,request_id)
        );
        CREATE TABLE IF NOT EXISTS direct (
            id TEXT PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL,
            request_id TEXT NOT NULL, digest TEXT NOT NULL, parent TEXT UNIQUE,
            depth INTEGER NOT NULL, root_src TEXT NOT NULL, root_dst TEXT NOT NULL, root_version INTEGER, reply_revoked INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, outcome TEXT NOT NULL,
            method TEXT, persisted INTEGER, wake TEXT, reason TEXT,
            UNIQUE(sender,request_id)
        );
        ''')
        if 'root_version' not in {r[1] for r in self.db.execute('PRAGMA table_info(direct)')}:
            self.db.execute('ALTER TABLE direct ADD COLUMN root_version INTEGER')
        self.db.execute('UPDATE direct SET reply_revoked=1 WHERE root_version IS NULL')
        self.db.execute("UPDATE direct SET outcome='uncertain', reason='gateway_restarted_after_intent' WHERE outcome='started'")
        self.db.commit()
        self.hub_client, self.driver_client = hub_client, driver_client
        self.lock = threading.RLock()
        self.cross_inflight = set()
        self.direct_inflight = set()
        self.idle_condition = threading.Condition(self.lock)
        self.epoch = None
        cached=self.db.execute('SELECT manifest FROM plugin_cache WHERE instance=?',(self.instance_id,)).fetchone()
        self.plugin = json.loads(cached[0]) if cached else config.get('plugin')
        self.driver = None
        self.stop = threading.Event()
        self.next_refresh = 0

    def _remember_plugin(self, manifest):
        if manifest==self.plugin:
            return
        self.db.execute('INSERT OR REPLACE INTO plugin_cache VALUES(?,?)',
                        (self.instance_id,json.dumps(manifest)))
        self.db.execute('DELETE FROM policy')
        self.db.commit()
        self.plugin=manifest
        self.next_refresh=0
        self.driver=None

    def _join(self):
        if self.epoch is None:
            joined = self.hub_client(self.hub_url + '/rpc', self.instance_token,
                                     {'op': 'join', 'args': {'protocol':1,'capabilities':['local-direct','queue']}})
            if not isinstance(joined, dict) or 'epoch' not in joined:
                raise TransportError('invalid join response')
            self.epoch = joined['epoch']
            self._remember_plugin(joined.get('plugin'))

    def _hub(self, op, args=None):
        self._join()
        try:
            return self.hub_client(self.hub_url + '/rpc', self.instance_token,
                                   {'op': op, 'args': {**(args or {}), 'epoch': self.epoch}})
        except RPCError as exc:
            if isinstance(exc, TransportError) or exc.code in ('STALE_EPOCH', 'INVALID_EPOCH', 'EPOCH_MISMATCH', 'NOT_JOINED'):
                # Don't retry an operation that might have committed. The next explicit
                # operation / poll reconnects with a fresh epoch.
                self.epoch = None
            raise

    def _validate_policy(self, p):
        if not isinstance(p, dict) or p.get('instance_id') != self.instance_id:
            raise RPCError('INVALID_POLICY','invalid policy owner')
        if not isinstance(p.get('ttl'), (int, float)) or isinstance(p.get('ttl'), bool) or not 0 < p['ttl'] <= 1e8:
            raise RPCError('INVALID_POLICY','invalid policy TTL')
        if not isinstance(p.get('sessions'), list) or not isinstance(p.get('grants'), list):
            raise RPCError('INVALID_POLICY','invalid policy')
        found, local, shorts = set(), set(), set()
        for s in p['sessions']:
            if not isinstance(s, dict) or any(not isinstance(s.get(k), str) or not s[k] for k in ('uid','short','instance','native','state')):
                raise RPCError('INVALID_POLICY','invalid session in policy')
            if s['uid'] in found or s['short'] in shorts or (s['instance'] == self.instance_id and s['native'] in local):
                raise RPCError('INVALID_POLICY','ambiguous identity in policy')
            found.add(s['uid']); shorts.add(s['short'])
            if s['instance'] == self.instance_id:
                local.add(s['native'])
        for g in p['grants']:
            if not isinstance(g, list) or len(g) != 2 or any(not isinstance(x, str) for x in g):
                raise RPCError('INVALID_POLICY','invalid grant in policy')
        versions = p.get('grant_versions')
        if not isinstance(versions,list):
            raise RPCError('INVALID_POLICY','missing grant versions')
        pairs=set()
        for v in versions:
            if not isinstance(v,list) or len(v)!=3 or not isinstance(v[0],str) or not isinstance(v[1],str) or type(v[2]) is not int or v[2]<0 or v[2]>2**63-1 or (v[0],v[1]) in pairs:
                raise RPCError('INVALID_POLICY','invalid grant version')
            pairs.add((v[0],v[1]))
        if pairs != {tuple(g) for g in p['grants']}:
            raise RPCError('INVALID_POLICY','grant versions do not match grants')
        return p

    @staticmethod
    def _grant_versions(p):
        return {(a,b):version for a,b,version in p['grant_versions']}

    def policy(self):
        try:
            p = self._validate_policy(self._hub('snapshot'))
        except TransportError:
            row = self.db.execute('SELECT data,expires FROM policy WHERE singleton=1').fetchone()
            if row and 0 < row['expires'] - time.time() <= MAX_POLICY_TTL:
                return self._validate_policy(json.loads(row['data']))
            raise RPCError('HUB_UNAVAILABLE', 'No valid local policy snapshot', 503)
        except RPCError as exc:
            # An explicit authority rejection cannot be treated as a network partition.
            self.db.execute('DELETE FROM policy')
            self.db.commit()
            raise exc
        self._remember_plugin(p.get('plugin'))
        self.db.execute('INSERT OR REPLACE INTO policy VALUES(1,?,?)',
                        (json.dumps(p), time.time() + min(MAX_POLICY_TTL, p['ttl'])))
        # Permanently invalidate unspent direct reply rights when revocation or
        # retirement is observed; a later re-grant cannot revive such a chain.
        versions = self._grant_versions(p)
        states = {s['uid']:s['state'] for s in p['sessions']}
        for r in self.db.execute('SELECT DISTINCT root_src,root_dst,root_version FROM direct WHERE reply_revoked=0').fetchall():
            pair=(r['root_src'],r['root_dst'])
            if r['root_version'] is None or versions.get(pair)!=r['root_version'] or any(states.get(u)=='retired' for u in pair):
                self.db.execute('UPDATE direct SET reply_revoked=1 WHERE root_src=? AND root_dst=? AND root_version IS ?',(*pair,r['root_version']))
        self.db.commit()
        self.next_refresh = time.monotonic()+min(10,p['ttl']/2)
        return p

    def _resolve(self, p, native, active=True, optional=False):
        own = [s for s in p['sessions'] if s['instance'] == self.instance_id and s['native'] == native]
        if not own:
            if optional:
                return None
            raise RPCError('NOT_REGISTERED','此会话尚未注册。请先显式注册，或让用户从本地通讯录添加。',403)
        if len(own) != 1 or (active and own[0]['state'] != 'active'):
            raise RPCError('DENIED', 'Sender is not an active registered local session', 403)
        return own[0]

    @staticmethod
    def _target(p, sender, target_uid, grant_pair=None):
        target = [s for s in p['sessions'] if target_uid in (s['uid'],s['short']) and s['state'] == 'active']
        if len(target) != 1:
            raise RPCError('DENIED', 'Explicit target is not an active permitted address', 403)
        if (grant_pair or [sender['uid'], target[0]['uid']]) not in p['grants']:
            raise RPCError('DENIED', 'No current sender-to-target grant', 403)
        return target[0]

    def _live_driver(self):
        d = self.driver
        if d is None:
            return None
        try:
            self.driver_client(f'http://127.0.0.1:{d[0]}/health', d[1], timeout=1)
        except RPCError:
            return None
        return d

    def discover(self, *, fresh=True):
        """Operator-only, on demand. Do not touch the hub, policy cache or ledger."""
        if type(fresh) is not bool:
            raise RPCError('INVALID_REQUEST','Invalid discovery mode')
        with self.lock:
            if self.plugin and not self.plugin['capabilities']['discovery']:
                raise RPCError('PLUGIN_UNSUPPORTED','接入插件未声明会话发现能力',409)
            driver = self.driver
        if not driver:
            raise RPCError('DRIVER_UNAVAILABLE','接入端尚未连接，可在会话内主动注册。',503)
        try:
            # No gateway lock while the host enumerates its own conversations.
            data = request_discovery(self.driver_client, f'http://127.0.0.1:{driver[0]}/discover',
                                     driver[1],fresh=fresh,timeout=DISCOVERY_DRIVER_TIMEOUT)
        except (RPCError, OSError, http.client.HTTPException) as exc:
            # Never forward arbitrary error text from a host, which could include secrets.
            with self.lock:
                if driver != self.driver or self.stop.is_set():
                    raise RPCError('DRIVER_CHANGED','接入端已切换，请重新查询。',409) from None
            if isinstance(exc,(TimeoutError,TransportTimeout)) or getattr(exc,'code',None)=='DISCOVERY_TIMEOUT':
                raise RPCError('DISCOVERY_TIMEOUT','读取候选会话超时，请稍后重试。',504) from None
            if isinstance(exc,(TransportError,OSError,http.client.HTTPException)):
                raise RPCError('DRIVER_UNAVAILABLE','无法连接接入端，请检查接收器。',503) from None
            if exc.code == 'DISCOVERY_UNSUPPORTED':
                raise RPCError('DISCOVERY_UNSUPPORTED','接入端不支持列出会话，请在会话内注册。',501) from None
            raise RPCError('DISCOVERY_UNAVAILABLE','无法读取候选会话。请检查接入端，或在会话内注册。',503) from None
        with self.lock:
            if driver != self.driver or self.stop.is_set():
                raise RPCError('DRIVER_CHANGED','接入端已切换，请重新查询。',409)
        return validate_candidates(data)

    def _deliver(self, driver, native, envelope):
        try:
            result = self.driver_client(f'http://127.0.0.1:{driver[0]}/deliver', driver[1],
                                        {'native': native, 'envelope': envelope}, timeout=10)
            if not isinstance(result, dict) or result.get('outcome') not in ('accepted','not_sent','uncertain','rejected') or not isinstance(result.get('method'), str) or not isinstance(result.get('wake'), (str, bool)) or not (result.get('persisted') is None or type(result.get('persisted')) is bool):
                raise TransportError('invalid driver receipt')
            def safe_code(v, fallback):
                return v if isinstance(v,str) and re.fullmatch(r'[a-zA-Z0-9_:. -]{1,60}',v) else fallback
            return dict(outcome=result['outcome'], method=safe_code(result['method'],'unknown'), persisted=result.get('persisted'),
                        wake=safe_code(result.get('wake'),'unknown'), reason=safe_code(result.get('reason'),None))
        except (RPCError, OSError):
            return {'outcome':'uncertain','method':'driver_rpc','persisted':None,'wake':'unknown','reason':'driver_result_unconfirmed'}

    @staticmethod
    def _receipt(row):
        r = {k:row[k] for k in ('id','sender','recipient','outcome','method','wake','reason')}
        r.update(ref=row['id'], from_uid=row['sender'], to_uid=row['recipient'], route='direct',
                 state={'accepted':'delivered','not_sent':'failed','rejected':'failed','started':'uncertain'}.get(row['outcome'],row['outcome']),
                 reply_to=row['parent'], depth=row['depth'], created=row['created'],
                 persisted=None if row['persisted'] is None else bool(row['persisted']))
        return r

    def _reserve_outbound(self, sender_uid, request_id, route, target_uid, ref, body, mode):
        """Commit one canonical metadata-only intent across *both* delivery routes.

        The receipt still comes from the native direct ledger or central hub. A
        reservation means neither accepted nor queued and may safely be followed by
        an exact retry; a modified request with the same key cannot switch route.
        """
        intent = stable_digest([route,target_uid,ref,mode,hashlib.sha256(body.encode()).hexdigest()])
        old = self.db.execute('SELECT intent FROM outbound_keys WHERE sender=? AND request_id=?',
                              (sender_uid,request_id)).fetchone()
        if old:
            if old['intent'] != intent:
                raise RPCError('IDEMPOTENCY_CONFLICT','Request ID was already used for a different intent',409)
            return
        # Preserve deduplication if upgrading a state DB with direct receipts that
        # predate this cross-route ledger. They contain their earlier content digest.
        legacy = self.db.execute('SELECT digest FROM direct WHERE sender=? AND request_id=?',
                                 (sender_uid,request_id)).fetchone()
        if legacy and (route!='direct' or legacy['digest']!=stable_digest([target_uid,body,mode,ref])):
            raise RPCError('IDEMPOTENCY_CONFLICT','Request ID was already used for a different intent',409)
        self.db.execute('INSERT INTO outbound_keys VALUES(?,?,?)',(sender_uid,request_id,intent))
        self.db.commit()

    def _direct(self, sender, target, body, request_id, mode, policy, parent=None):
        parent_id = parent['id'] if parent else None
        digest = stable_digest([target['uid'], body, mode, parent_id])
        old = self.db.execute('SELECT * FROM direct WHERE sender=? AND request_id=?',(sender['uid'],request_id)).fetchone()
        if old:
            if old['digest'] != digest:
                raise RPCError('IDEMPOTENCY_CONFLICT','Request ID was already used for different content',409)
            return self._receipt(old)
        if parent and self.db.execute('SELECT 1 FROM direct WHERE parent=?',(parent_id,)).fetchone():
            raise RPCError('reply_used','Reply reference already consumed',409)
        depth = parent['depth'] + 1 if parent else 0
        if depth > MAX_CHAIN:
            raise RPCError('chain_limit','Reply chain limit reached',429)
        count = self.db.execute('SELECT count(*) FROM direct WHERE sender=? AND recipient=? AND created>?',(sender['uid'],target['uid'],time.time()-RATE_WINDOW)).fetchone()[0]
        if count >= RATE_LIMIT:
            raise RPCError('rate_limit','Local sender rate limit reached',429)
        if target['native'] in self.cross_inflight or target['native'] in self.direct_inflight:
            raise RPCError('TARGET_BUSY','Delivery to this target is in progress; nothing sent',409)
        d = self._live_driver()
        if d is None:
            raise RPCError('driver_unavailable','Local receiver driver unavailable; no message sent or queued',503)
        mid = 'd_' + secrets.token_hex(16)
        root_src,root_dst = (parent['root_src'],parent['root_dst']) if parent else (sender['uid'],target['uid'])
        root_version=self._grant_versions(policy).get((root_src,root_dst))
        if root_version is None or (parent and parent['root_version']!=root_version):
            raise RPCError('DENIED','No matching root grant version',403)
        self.db.execute('INSERT INTO direct(id,sender,recipient,request_id,digest,parent,depth,root_src,root_dst,root_version,created,outcome) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                        (mid,sender['uid'],target['uid'],request_id,digest,parent_id,depth,root_src,root_dst,root_version,time.time(),'started'))
        self.db.commit()
        env = {'id':mid,'from_uid':sender['uid'],'to_uid':target['uid'],'body':body,'reply_to':parent_id,'mode':mode,'depth':depth,'origin':'peer_agent'}
        # The intent has committed. Keep per-destination exclusion but let
        # other sessions use the gateway while the native call is outstanding.
        native = target['native']
        self.direct_inflight.add(native)
        self.lock.release()
        try:
            result = self._deliver(d,native,env)
        finally:
            self.lock.acquire()
            self.direct_inflight.discard(native)
            self.idle_condition.notify_all()
        self.db.execute('UPDATE direct SET outcome=?,method=?,persisted=?,wake=?,reason=? WHERE id=?',
                        (result['outcome'],result['method'],result['persisted'],result['wake'],result['reason'],mid))
        self.db.commit()
        return self._receipt(self.db.execute('SELECT * FROM direct WHERE id=?',(mid,)).fetchone())

    def rpc(self, op, native, args):
        fields={'attach_driver':{'port','token'},'register':{'display','workspace'},'whoami':set(),'list':{'query'},'send':{'to','body','request_id','mode'},'reply':{'ref','body','request_id','mode'},'status':{'ref'}}
        fields['plugin_register']={'manifest'}
        fields['plugin_info']=set()
        fields['resource']={'action','resource_id','lease_id','mode','queue','wake','purpose','note','notification_id','request_id','scope','name','minutes'}
        if not isinstance(op,str) or op not in fields:
            raise RPCError('BAD_OP','Unknown gateway operation',404)
        if not isinstance(args, dict) or set(args)-fields[op]:
            raise RPCError('INVALID','Unknown argument or source override')
        with self.lock:
            if op in ('plugin_register','plugin_info'):
                if native is not None:
                    raise RPCError('INVALID','Plugin registration is instance-level')
                result=self._hub(op,args)
                self._remember_plugin(result['plugin'])
                return result
            if op == 'attach_driver':
                if native is not None:
                    raise RPCError('invalid_argument','Driver attach is instance-level')
                port, token = validate_port(args.get('port')), validate_token(args.get('token'))
                if port == self.listen_port:
                    raise RPCError('invalid_argument','Driver port must differ from gateway port')
                if self.epoch is None:
                    try:
                        self._join()
                    except TransportError:
                        # Standalone discovery is local. Retain the last binding
                        # without ever extending the separate message ACL TTL.
                        pass
                if self.plugin and self.plugin['receiver']=='none':
                    raise RPCError('PLUGIN_UNSUPPORTED','此插件不使用接收驱动',409)
                self.driver = (port,token)
                return {'attached':True}
            native = require_text(native,'native ID',256)
            if op == 'resource':
                # Even local peers must use the sole live allocator. Never
                # synthesize an admission from an offline policy snapshot.
                return self._hub('resource',{'native':native,'data':args})
            if op == 'register':
                display = require_text(args.get('display'),'display',512).strip()
                try:
                    registered=self._hub('register',{**args,'native':native,'display':display})
                except TransportError:
                    raise TransportError('中枢不可达，注册或更名结果未确认。请在恢复连接后查询当前身份。') from None
                # Refresh policy for a registered sender; without an authoritative
                # snapshot a new sender cannot work offline.
                try:
                    self.policy()
                except RPCError:
                    pass
                return registered
            p = self.policy()
            if op == 'whoami':
                own = self._resolve(p,native,active=False,optional=True)
                if not own:
                    return {'registered':False}
                if own['state']=='retired':
                    return {'registered':False,'state':'retired'}
                return {'registered':True,**{k:own[k] for k in ('uid','short','display','workspace','instance','state')}}
            sender = self._resolve(p,native,active=op!='status')
            if op == 'list':
                q = args.get('query','')
                if not isinstance(q,str) or len(q)>256:
                    raise RPCError('invalid_argument','Invalid query')
                return [ {k:v for k,v in s.items() if k != 'native'} for s in p['sessions'] if s['state']=='active' and
                         (s['uid']==sender['uid'] or (s['instance'] not in p.get('no_receive',[]) and
                          (not p.get('plugin') or p['plugin']['capabilities']['send']) and
                          [sender['uid'],s['uid']] in p['grants'])) and
                         (not q or q.casefold() in ' '.join(str(s.get(k,'')) for k in ('uid','short','display','workspace')).casefold()) ]
            if op == 'status':
                ref = require_text(args.get('ref'),'reference',256)
                if ref.startswith('d_'):
                    row = self.db.execute('SELECT * FROM direct WHERE id=? AND (sender=? OR recipient=?)',(ref,sender['uid'],sender['uid'])).fetchone()
                    if not row:
                        raise RPCError('not_found','Unknown reference',404)
                    receipt=self._receipt(row)
                    receipt['reply_received']=bool(self.db.execute("SELECT 1 FROM direct WHERE parent=? AND outcome='accepted'",(ref,)).fetchone())
                    return receipt
                return self._hub('status',{'native':native,'ref':ref})
            if op not in ('send','reply'):
                raise RPCError('unknown_op','Unknown gateway operation',404)
            caps=p['plugin']['capabilities'] if p.get('plugin') else None
            if caps is not None and not caps['send']:
                raise RPCError('PLUGIN_UNSUPPORTED','此插件未声明发送能力',409)
            body = require_text(args.get('body'),'body',MAX_BODY)
            request_id = require_text(args.get('request_id'),'request ID',128)
            mode = args.get('mode','auto')
            if mode not in ('auto','queue','steer'):
                raise RPCError('INVALID_ARGUMENT','Invalid mode')
            parent = None
            ref = None
            if op == 'reply':
                ref = require_text(args.get('ref'),'reference',256)
                if not ref.startswith('d_'):
                    self._reserve_outbound(sender['uid'],request_id,'cross',None,ref,body,mode)
                    return self._hub('send',{'native':native,'body':body,'request_id':request_id,'mode':mode,'ref':ref})
                parent = self.db.execute('SELECT * FROM direct WHERE id=? AND recipient=?',(ref,sender['uid'])).fetchone()
                if not parent or parent['outcome'] != 'accepted':
                    raise RPCError('DENIED','Reply not authorized',403)
                if parent['reply_revoked']:
                    raise RPCError('DENIED','Reply right revoked',403)
                target_uid = parent['sender']
            else:
                target_uid = require_text(args.get('to'),'explicit address',512)
            target = self._target(p,sender,target_uid,[parent['root_src'],parent['root_dst']] if parent else None)
            if target['uid'] == sender['uid']:
                raise RPCError('INVALID_ARGUMENT','Distinct addresses required')
            if target['instance'] == self.instance_id:
                if caps is not None and (not caps['receive'] or (mode=='steer' and not caps['steer'])):
                    raise RPCError('PLUGIN_UNSUPPORTED','本地插件不支持该投递方式',409)
                self._reserve_outbound(sender['uid'],request_id,'direct',target['uid'],ref,body,mode)
                return self._direct(sender,target,body,request_id,mode,p,parent)
            if parent:
                raise RPCError('forbidden','Direct reference cannot route cross-instance',403)
            self._reserve_outbound(sender['uid'],request_id,'cross',target['uid'],None,body,mode)
            return self._hub('send',{'native':native,'to':target['uid'],'body':body,'request_id':request_id,'mode':mode})

    def poll_once(self):
        with self.lock:
            if self.stop.is_set() or len(self.cross_inflight)>=CROSS_WORKERS:
                return False
            d = self._live_driver()
            if not d:
                return False
            if time.monotonic() >= self.next_refresh:
                self.policy()
                if self.driver!=d:
                    return False
            result = self._hub('claim')
            job = result['job']
            if job is None:
                return False
            native = job['native']
            # Central leasing allows one in-flight delivery per target. Defend locally
            # as well: if this is a duplicate lease, don't begin or call the driver.
            if native in self.cross_inflight:
                return False
            if native in self.direct_inflight:
                # No begin yet. Even after waiting we must recheck the lease
                # and authorization at the hub before invoking the driver.
                ready = self.idle_condition.wait_for(
                    lambda: native not in self.direct_inflight or self.stop.is_set(), timeout=11)
                if not ready or self.stop.is_set() or native in self.cross_inflight:
                    return False
                d = self._live_driver()
                if not d:
                    return False
            ident = {'id':job['id'],'lease':job['lease']}
            self._hub('begin',ident)
            epoch = self.epoch
            self.cross_inflight.add(native)
        try:
            # Callback runs outside the shared gateway lock; unrelated native targets
            # can claim/begin/call/ack while this driver call is waiting.
            delivery = self._deliver(d,native,job['envelope'])
            with self.lock:
                if self.epoch != epoch:
                    # Never ack against a new epoch. Central reconciliation handles
                    # started intents whose results were lost on reconnect.
                    return False
                self._hub('ack',{**ident,**delivery})
            return True
        finally:
            with self.idle_condition:
                self.cross_inflight.discard(native)
                self.idle_condition.notify_all()

    def poll(self):
        while not self.stop.is_set():
            try:
                worked = self.poll_once()
            except Exception:
                # A missing/ambiguous acknowledgement is not replayed by this worker.
                worked=False
            self.stop.wait(0.1 if worked else 1)

    def close(self):
        self.stop.set()
        with self.idle_condition:
            while self.cross_inflight or self.direct_inflight:
                self.idle_condition.wait()
            self.db.close()
            self.owner.close()


def serve(gateway):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, *args):
            return

        def respond(self, status, result):
            data = json.dumps(result, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.end_headers()
            self.wfile.write(data)

        def authenticate(self, token):
            auth = self.headers.get_all('Authorization',[])
            return len(auth)==1 and hmac.compare_digest(auth[0].encode(), ('Bearer '+token).encode())

        def do_GET(self):
            if self.path == '/health':
                self.respond(200,{'ok':True,'result':{'running':True}})
            else:
                self.respond(404,{'ok':False,'error':'NOT_FOUND','message':'Unknown path'})

        def do_POST(self):
            try:
                operator = self.path == '/operator/discover'
                if operator and (self.headers.get_all('Host') != [f'127.0.0.1:{gateway.listen_port}']
                                 or 'Origin' in self.headers):
                    raise RPCError('FORBIDDEN','Local requests only',403)
                if not self.authenticate(gateway.operator_discovery_token if operator else gateway.gateway_token):
                    raise RPCError('unauthorized','Invalid gateway credential',401)
                if not operator and self.path != '/rpc':
                    raise RPCError('not_found','Unknown path',404)
                try:
                    lengths = self.headers.get_all('Content-Length',[])
                    if (len(lengths)!=1 or 'Transfer-Encoding' in self.headers or
                            self.headers.get_content_type()!='application/json' or
                            not re.fullmatch(r'[0-9]{1,6}',lengths[0])):
                        raise ValueError('headers')
                    n = int(lengths[0])
                    if not 0 < n <= (256 if operator else MAX_REQUEST):
                        raise ValueError('length')
                    data=json.loads(self.rfile.read(n))
                    allowed = {'fresh'} if operator else {'op','native','args'}
                    if not isinstance(data,dict) or set(data)-allowed:
                        raise ValueError('fields')
                except (ValueError,UnicodeError,RecursionError):
                    raise RPCError('invalid_request','Invalid RPC payload')
                result=gateway.discover(fresh=data.get('fresh',True)) if operator else gateway.rpc(data.get('op'),data.get('native'),data.get('args'))
                self.respond(200,{'ok':True,'result':result})
            except RPCError as exc:
                self.respond(exc.status,{'ok':False,'error':exc.code,'message':exc.message})
            except Exception:
                self.respond(500,{'ok':False,'error':'INTERNAL','message':'Gateway operation failed'})

    class GatewayServer(ThreadingHTTPServer):
        daemon_threads=False
        block_on_close=True
    httpd = GatewayServer(('127.0.0.1',gateway.listen_port),Handler)
    workers=[threading.Thread(target=gateway.poll,name=f'gateway-worker-{i}') for i in range(CROSS_WORKERS)]
    for worker in workers:
        worker.start()
    try:
        httpd.serve_forever()
    finally:
        gateway.stop.set()
        httpd.server_close()
        for worker in workers:
            worker.join()
        gateway.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True)
    args=parser.parse_args()
    with open(args.config,encoding='utf-8') as f:
        config=json.load(f)
    serve(Gateway(config))


if __name__ == '__main__':
    main()
