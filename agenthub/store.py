"""Durable directory, policy and mailbox. Open a distinct SQLite connection per request."""
import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from pathlib import Path

PROTOCOL = 1
TERMINAL = ('delivered','failed','cancelled')
class Fault(Exception):
    def __init__(self, code, message=None, status=400):
        super().__init__(message or code)
        self.code, self.message, self.status = code, message or code, status

def need(ok, code, msg=None, status=400):
    if not ok: raise Fault(code,msg,status)

def textfield(value, name, size, allow_empty=False):
    need(type(value) is str and (allow_empty or value.strip()),'INVALID','Missing '+name)
    try: valid=len(value.encode('utf-8')) <= size
    except UnicodeEncodeError: valid=False
    need(valid and '\x00' not in value, 'INVALID', 'Invalid '+name)
    return value

def token():
    return secrets.token_urlsafe(32)
def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()
def ident(prefix):
    return prefix+str(uuid.uuid4())
def dump(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'),sort_keys=True)
def securefile(path, obj):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as f:
        json.dump(obj,f,ensure_ascii=False,indent=2); f.write('\n')
def connection(root):
    from . import resources, plugins
    p=Path(root)/'hub.sqlite3'
    need(p.is_file(),'NOT_INITIALIZED','Run admin init first',503)
    db=sqlite3.connect(str(p),timeout=10,isolation_level=None)
    try:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA busy_timeout=10000')
        db.execute('PRAGMA synchronous=FULL')
        if scalar(db,"SELECT 1 FROM sqlite_schema WHERE type='table' AND name='sessions'"):
            resources.ensure_schema(db)
            if not scalar(db,"SELECT 1 FROM sqlite_schema WHERE type='table' AND name='plugin_bindings'"):
                db.execute(plugins.SCHEMA)
        return db
    except BaseException:
        db.close()
        raise

@contextlib.contextmanager
def transaction(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise

SCHEMA="""
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS instances(
 id TEXT PRIMARY KEY,name TEXT NOT NULL,prefix TEXT NOT NULL,credential TEXT UNIQUE NOT NULL,
 epoch TEXT NOT NULL DEFAULT '',seen REAL NOT NULL DEFAULT 0,driver REAL NOT NULL DEFAULT 0,
 caps TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS sessions(uid TEXT PRIMARY KEY,instance TEXT NOT NULL REFERENCES instances(id),
 native TEXT NOT NULL,short TEXT UNIQUE NOT NULL,display TEXT NOT NULL,workspace TEXT NOT NULL,state TEXT NOT NULL,
 UNIQUE(instance,native));
CREATE TABLE IF NOT EXISTS grants(source TEXT NOT NULL REFERENCES sessions(uid),target TEXT NOT NULL REFERENCES sessions(uid),
 PRIMARY KEY(source,target));
CREATE TABLE IF NOT EXISTS grant_generations(source TEXT NOT NULL,target TEXT NOT NULL,generation INTEGER NOT NULL,
 PRIMARY KEY(source,target));
CREATE TABLE IF NOT EXISTS messages(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE NOT NULL,source TEXT NOT NULL REFERENCES sessions(uid),
 target TEXT NOT NULL REFERENCES sessions(uid), request_id TEXT NOT NULL,signature TEXT NOT NULL,
 body TEXT,mode TEXT NOT NULL,reply_to TEXT,root_src TEXT NOT NULL,root_dst TEXT NOT NULL,depth INTEGER NOT NULL,
 reply_used INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL,updated REAL NOT NULL,expires REAL NOT NULL,
 state TEXT NOT NULL,epoch TEXT,lease TEXT,lease_until REAL,started INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0,retry_at REAL NOT NULL DEFAULT 0,
 method TEXT,persisted INTEGER,wake TEXT,reason TEXT,UNIQUE(source,request_id));
CREATE INDEX IF NOT EXISTS msg_target_state ON messages(target,state,seq);
CREATE INDEX IF NOT EXISTS msg_source_time ON messages(source,target,created);
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,at REAL NOT NULL,
 kind TEXT NOT NULL,ref TEXT,code TEXT NOT NULL);
"""
DEFAULTS={'schema':'1','version':'1','paused':'0','policy_ttl':'60','lease_seconds':'60','queue_ttl':'604800','queue_capacity':'1000','attempt_limit':'5','rate_count':'30','rate_seconds':'60','chain_limit':'8','purge_after':'604800','driver_ttl':'15'}
def initialize(root):
    from . import resources, plugins
    root=Path(root)
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    p=root/'hub.sqlite3'
    fd=os.open(p,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    os.close(fd)
    db=connection(root)
    try:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(SCHEMA)
        db.execute(plugins.SCHEMA)
        resources.ensure_schema(db)
        adm=token()
        with transaction(db):
            db.executemany('INSERT INTO meta VALUES(?,?)',list(DEFAULTS.items())+[('admin_digest',digest(adm))])
        securefile(root/'admin.json',{'credential':adm,'protocol':PROTOCOL})
    finally: db.close()
def scalar(db,q,args=(),default=None):
    row=db.execute(q,args).fetchone()
    return row[0] if row else default
def meta(db,key):
    return scalar(db,'SELECT value FROM meta WHERE key=?',(key,))
def num(db,key): return int(meta(db,key))
def event(db,now,kind,ref,code):
    db.execute('INSERT INTO events(at,kind,ref,code) VALUES(?,?,?,?)',(now,kind,ref,code))
def bump(db):
    db.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='version'")
def add_instance(db,name,prefix,credential=None):
    name=textfield(name,'name',120)
    need(type(prefix) is str and re.fullmatch('[A-Z][A-Z0-9]{1,7}',prefix),'INVALID','Invalid prefix')
    credential=credential or token()
    instance=ident('inst:')
    db.execute('INSERT INTO instances(id,name,prefix,credential) VALUES(?,?,?,?)',(instance,name,prefix,digest(credential)))
    return instance,credential
def registration_label(value):
    label=textfield(value,'display',512).strip()
    need(label.isprintable() and len(label)<=80,'BAD_NAME','通信名称须为 1 至 80 个可打印字符。')
    return label

def register(db,instance,args,now,uid=None):
    native=textfield(args.get('native'),'native',256)
    row=db.execute('SELECT * FROM sessions WHERE instance=? AND native=?',(instance,native)).fetchone()
    need(not row or row['state']!='retired','RETIRED','Address is retired',409)
    label=registration_label(args.get('display'))
    # A rename, including one issued by a different client for this session,
    # must not silently erase its workspace or change its grants.
    work=textfield(args.get('workspace',row['workspace'] if row else ''),'workspace',1500,True)
    if row:
        if row['display']!=label or row['workspace']!=work:
            db.execute('UPDATE sessions SET display=?,workspace=? WHERE uid=?',(label,work,row['uid']));bump(db)
            event(db,now,'session',row['uid'],'labels_updated')
        return dict(db.execute('SELECT * FROM sessions WHERE uid=?',(row['uid'],)).fetchone())
    uid=uid or ident('ah:')
    prefix=scalar(db,'SELECT prefix FROM instances WHERE id=?',(instance,))
    need(prefix,'UNAUTHORIZED',status=403)
    digits=digest(uid).upper()
    short=None
    for length in range(8,65,2):
        candidate=prefix+'-'+digits[:length]
        if not scalar(db,'SELECT 1 FROM sessions WHERE short=?',(candidate,)):
            short=candidate;break
    need(short,'ADDRESS_EXHAUSTED',status=409)
    db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?,?)',(uid,instance,native,short,label,work,'active'))
    bump(db);event(db,now,'session',uid,'registered')
    return dict(db.execute('SELECT * FROM sessions WHERE uid=?',(uid,)).fetchone())
def active_pair(db,a,b):
    return bool(scalar(db,'SELECT 1 FROM grants WHERE source=? AND target=?',(a,b)))
def public(row):
    return {'id':row['id'],'state':row['state'],'from_uid':row['source'],'to_uid':row['target'],
        'reply_to':row['reply_to'],'method':row['method'],'persisted':None if row['persisted'] is None else bool(row['persisted']),
        'wake':row['wake'],'reason':row['reason'],'attempts':row['attempts'],'depth':row['depth'],
        'created':row['created'],'updated':row['updated'],'reply_created':row['reply_used']==1}
def grant(db,a,b,enable,now):
    for uid in [a,b]:
        need(scalar(db,'SELECT state FROM sessions WHERE uid=?',(uid,))=='active','BAD_UID','Active exact UID required')
    need(a!=b,'INVALID','Distinct UIDs required')
    if enable:
        if not active_pair(db,a,b):
            db.execute('INSERT INTO grants VALUES(?,?)',(a,b))
            db.execute('INSERT INTO grant_generations VALUES(?,?,1) ON CONFLICT(source,target) DO UPDATE SET generation=generation+1',(a,b))
    else:
        db.execute('DELETE FROM grants WHERE source=? AND target=?',(a,b))
        # A later re-grant must not resuscitate an unspent reply right from a revoked chain.
        db.execute("UPDATE messages SET reply_used=2 WHERE root_src=? AND root_dst=? AND reply_used=0",(a,b))
        invalidate(db,'root_src=? AND root_dst=?',(a,b),'permission_revoked',now)
    bump(db);event(db,now,'policy',None,'allow' if enable else 'revoke')
def invalidate(db,condition,params,reason,now):
    # If the host call may have started, there is no safe way to retract it.
    db.execute(f"""UPDATE messages SET state=CASE WHEN started=1 THEN 'uncertain' ELSE 'cancelled' END,
        reason=?,lease=NULL,lease_until=NULL,updated=? WHERE ({condition})
        AND state IN ('accepted','waiting_peer','delivering','retry_scheduled')""",(reason,now,*params))
def lifecycle(db,uid,state,now):
    from . import resources
    need(state in ('active','archived','retired'),'INVALID')
    old=scalar(db,'SELECT state FROM sessions WHERE uid=?',(uid,))
    need(old and old!='retired','BAD_UID','Unknown or permanently retired')
    db.execute('UPDATE sessions SET state=? WHERE uid=?',(state,uid))
    resources.session_state(db,uid,state,now)
    if state=='retired':
        db.execute('DELETE FROM grants WHERE source=? OR target=?',(uid,uid))
        invalidate(db,'source=? OR target=? OR root_src=? OR root_dst=?',(uid,uid,uid,uid),'address_retired',now)
        db.execute("UPDATE messages SET reply_used=2 WHERE reply_used=0 AND (source=? OR target=? OR root_src=? OR root_dst=?)",(uid,uid,uid,uid))
    if state=='archived':
        db.execute("""UPDATE messages SET state=CASE WHEN started=1 THEN 'uncertain' ELSE 'waiting_peer' END,
            reason='address_archived',lease=NULL,lease_until=NULL,updated=? WHERE (source=? OR target=?) AND state='delivering'""",(now,uid,uid))
    bump(db);event(db,now,'session',uid,state)
def sweep(db,now):
    from . import resources
    resources.sweep(db,now)
    db.execute("""UPDATE messages SET state=CASE WHEN started=1 THEN 'uncertain' ELSE 'waiting_peer' END,
     reason=CASE WHEN started=1 THEN 'ack_missing' ELSE 'lease_expired_before_begin' END,
     lease=NULL,lease_until=NULL,updated=? WHERE state='delivering' AND lease_until<=?""",(now,now))
    db.execute("""UPDATE messages SET state='failed',reason='retention_expired',updated=? WHERE
       state IN ('accepted','waiting_peer','retry_scheduled') AND expires<=?""",(now,now))
    # Purge payload, keep a deduplication/audit tombstone. Uncertain payloads require operator decision.
    db.execute("""UPDATE messages SET body=NULL WHERE body IS NOT NULL AND state IN ('delivered','failed','cancelled')
        AND updated<=?""",(now-num(db,'purge_after'),))
def reconcile(db,ref,decision,now):
    row=db.execute('SELECT * FROM messages WHERE id=?',(ref,)).fetchone()
    need(row and row['state']=='uncertain','NOT_UNCERTAIN',status=409)
    need(decision in ('host_accepted','abandon'),'INVALID','Must explicitly confirm host acceptance or abandon; no replay')
    state='delivered' if decision=='host_accepted' else 'cancelled'
    db.execute("UPDATE messages SET state=?,reason='operator_reconciled',method=COALESCE(method,'operator'),wake=COALESCE(wake,'unknown'),updated=? WHERE id=?",(state,now,ref))
    event(db,now,'reconcile',ref,decision)

