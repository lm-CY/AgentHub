"""Transactional resource allocation for one trusted local AgentHub.

All business functions run under the caller's BEGIN IMMEDIATE. One immutable
lease ID identifies a reservation. No exception path silently awards a lock.
"""
from collections import defaultdict
import json
import ntpath
import os
import re
import unicodedata

from . import store as st


# Additive migration only. The marker is committed with the entire schema, so
# multiple processes starting against an older hub can safely race to open it.
SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS resources(
  id TEXT PRIMARY KEY, scope TEXT NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL,
  description TEXT NOT NULL, paths TEXT NOT NULL, capacity INTEGER NOT NULL,
  lease_seconds INTEGER NOT NULL, offer_seconds INTEGER NOT NULL, wake INTEGER NOT NULL,
  blocked INTEGER NOT NULL DEFAULT 0, retired INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS resource_names ON resources(name_key) WHERE retired=0;
CREATE TABLE IF NOT EXISTS resource_members(
  resource TEXT NOT NULL REFERENCES resources(id), uid TEXT NOT NULL REFERENCES sessions(uid),
  PRIMARY KEY(resource,uid)
);
CREATE TABLE IF NOT EXISTS resource_conflicts(
  resource TEXT NOT NULL REFERENCES resources(id), other TEXT NOT NULL REFERENCES resources(id),
  PRIMARY KEY(resource,other)
);
CREATE TABLE IF NOT EXISTS resource_leases(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
  resource TEXT NOT NULL REFERENCES resources(id), uid TEXT NOT NULL REFERENCES sessions(uid),
  mode TEXT NOT NULL, purpose TEXT NOT NULL, state TEXT NOT NULL, wake INTEGER NOT NULL,
  created REAL NOT NULL, expires REAL, generation INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '', note_from TEXT, note_generation INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS resource_one_ticket ON resource_leases(resource,uid)
  WHERE state IN ('HELD','SUSPECT','OFFERED','WAITING');
CREATE INDEX IF NOT EXISTS resource_due ON resource_leases(expires) WHERE expires IS NOT NULL;
CREATE INDEX IF NOT EXISTS resource_state ON resource_leases(state,resource,seq);
CREATE TABLE IF NOT EXISTS resource_requests(
  uid TEXT NOT NULL, request_id TEXT NOT NULL, signature TEXT NOT NULL,
  lease_seq INTEGER NOT NULL REFERENCES resource_leases(seq), PRIMARY KEY(uid,request_id)
);
CREATE TABLE IF NOT EXISTS resource_notices(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
  target TEXT NOT NULL REFERENCES sessions(uid), resource TEXT NOT NULL REFERENCES resources(id),
  lease_id TEXT NOT NULL, kind TEXT NOT NULL, created REAL NOT NULL, read_at REAL,
  delivery TEXT NOT NULL, epoch TEXT, token TEXT, deadline REAL, started INTEGER NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS resource_notice_inbox ON resource_notices(target,read_at,seq);
CREATE INDEX IF NOT EXISTS resource_notice_jobs ON resource_notices(delivery,target);
CREATE INDEX IF NOT EXISTS resource_notice_ticket ON resource_notices(lease_id);
CREATE TABLE IF NOT EXISTS resource_version_1(ready INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS resource_temporary(
  resource TEXT PRIMARY KEY REFERENCES resources(id), creator_uid TEXT NOT NULL REFERENCES sessions(uid),
  topic TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS resource_temp_topic ON resource_temporary(topic);
CREATE TABLE IF NOT EXISTS resource_temp_grants(
  resource TEXT NOT NULL REFERENCES resource_temporary(resource), uid TEXT NOT NULL REFERENCES sessions(uid),
  generation INTEGER NOT NULL, PRIMARY KEY(resource,uid)
);
CREATE TABLE IF NOT EXISTS resource_version_2(ready INTEGER NOT NULL);
COMMIT;
"""


def ensure_schema(db):
    if not st.scalar(db, "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='resource_version_2'"):
        db.executescript(SCHEMA)


AGENT_KEYS = {
    "post": {"name", "scope", "purpose", "minutes", "request_id"},
    "status": {"resource_id"},
    "inbox": set(),
    "ack": {"notification_id"},
    "acquire": {"resource_id", "purpose", "request_id", "mode", "queue", "wake"},
    "renew": {"lease_id", "request_id"},
    "release": {"lease_id", "request_id", "note"},
    "confirm": {"lease_id", "request_id"},
    "cancel": {"lease_id", "request_id"},
}
OPERATOR_OPTIONS = {"members", "capacity", "description", "lease_seconds", "offer_seconds", "wake"}
OPERATOR_KEYS = {
    "status": set(), "create": OPERATOR_OPTIONS | {"scope", "name", "paths"},
    "update": OPERATOR_OPTIONS | {"id", "version"},
    "delete": {"id", "version"}, "block": {"id", "version"}, "unblock": {"id", "version"},
    "clear": {"id", "version", "confirmed", "lease_id", "note"}
}
LIVE = "('HELD','OFFERED','SUSPECT','WAITING')"
RESERVED = "('HELD','OFFERED','SUSPECT')"
LEASE_SQL = """SELECT l.*,s.short,s.display FROM resource_leases l JOIN sessions s ON s.uid=l.uid"""
# Fixed resource membership is managed explicitly. A temporary sign is shared
# only with the creator's outgoing contacts at posting time, while that *same*
# grant is still in force. Neither posting nor joining creates a new grant.
MEMBERS = """(
    SELECT resource,uid FROM resource_members
    UNION ALL
    SELECT t.resource,t.creator_uid FROM resource_temporary t
      JOIN sessions s ON s.uid=t.creator_uid AND s.state='active'
    UNION ALL
    SELECT m.resource,m.uid FROM resource_temp_grants m
      JOIN resource_temporary t ON t.resource=m.resource
      JOIN sessions owner ON owner.uid=t.creator_uid AND owner.state='active'
      JOIN sessions member ON member.uid=m.uid AND member.state='active'
      JOIN grants g ON g.source=t.creator_uid AND g.target=m.uid
      JOIN grant_generations v ON v.source=g.source AND v.target=g.target AND v.generation=m.generation
)"""
MAX_POSTS = 16
# Hide even old handoff notices when their temporary audience is revoked.
NOTICE_VISIBLE = f"""(
    NOT EXISTS (SELECT 1 FROM resource_temporary WHERE resource=n.resource)
    OR EXISTS (SELECT 1 FROM {MEMBERS} m WHERE m.resource=n.resource AND m.uid=n.target)
)"""
MSG = {
    'OFFERED': '轮到你接管。请查看资源状态，在到期前确认接管，未确认前不得使用。',
    'EXPIRED': '已错过接管期限，如仍需要请重新预约。',
    'SUSPECT': '使用期限已过，停止操作并联系管理员核查。',
    'CLEARED': '管理员核实后已解除原占用。旧凭证不再有效。',
    'PAUSED': '管理员暂停资源，原接管资格失效，保留排队位置。',
    'CANCELLED': '预约已取消。',
}


def _require(condition, code="RESOURCE_INVALID", message=None, status=400):
    st.need(condition, code, message, status)


def _fields(data, keys):
    _require(type(data) is dict and type(data.get('action')) is str and data['action'] in keys)
    op = data['action']
    _require(set(data) <= keys[op] | {'action'}, message='未知参数，不能指定其他会话身份')
    return op


def _text(value, limit, *, empty=False, by_bytes=False, multiline=False):
    _require(type(value) is str)
    value = value.strip()
    printable=value.replace('\r','').replace('\n','').replace('\t','') if multiline else value
    _require((empty or value) and printable.isprintable())
    _require((len(value.encode('utf-8')) if by_bytes else len(value)) <= limit)
    return value


def _int(n, lo, hi):
    _require(type(n) is int and lo <= n <= hi)
    return n


def _flag(value):
    _require(type(value) is bool)
    return value


def _path(value):
    raw = _text(value, 1024)
    # Do not probe UNC/network roots, device paths or globs.
    _require(not raw.startswith(('//', '\\')) and not re.search(r'[*?]', raw))
    if os.name == 'nt' or re.match(r'^[A-Za-z]:', raw):
        _require(re.match(r'^[A-Za-z]:[\\/]', raw) and ':' not in raw[2:])
        for part in re.split(r'[\\/]', raw[3:]):
            if part not in ('.', '..'):
                _require(not part.endswith((' ', '.')))
        resolved = ntpath.realpath(raw) if os.name == 'nt' else raw
        _require(re.match(r'^[A-Za-z]:[\\/]', resolved))
        return ntpath.normpath(resolved)
    _require(raw.startswith('/'))
    return os.path.realpath(raw)


def _overlap(left, right):
    def canonical(s):
        s = s.replace('\\', '/').rstrip('/') + '/'
        return s.casefold() if s[1:2] == ':' else s
    aa, bb = map(canonical, left), list(map(canonical, right))
    return any(x.startswith(y) or y.startswith(x) for x in aa for y in bb)


def _member(db, rid, uid):
    return bool(st.scalar(db, f'SELECT 1 FROM {MEMBERS} WHERE resource=? AND uid=?', (rid, uid)))


def _authorized(db, rid, uid):
    _require(_member(db, rid, uid), 'RESOURCE_DENIED', '未获此资源授权，请联系管理员', 403)


def _generation(db, sender, recipient):
    return st.scalar(db, """SELECT generation FROM grants JOIN grant_generations USING(source,target)
           JOIN sessions s ON s.uid=source WHERE source=? AND target=? AND s.state='active'""", (sender, recipient))


def _touch(db, rid):
    db.execute("""UPDATE resources SET version=version+1
               WHERE id=? OR id IN (SELECT other FROM resource_conflicts WHERE resource=?)""", (rid, rid))


def _graphs(db):
    defs = {r['id']:r for r in db.execute("""SELECT r.*,t.creator_uid FROM resources r
             LEFT JOIN resource_temporary t ON t.resource=r.id WHERE retired=0 ORDER BY name_key""")}
    edges = defaultdict(set)
    for rid, other in db.execute('SELECT resource,other FROM resource_conflicts'):
        edges[rid].add(other)
    return defs, edges


def _public_note(db, row, viewer):
    if viewer is None:
        return row['note']
    if (row['uid']==viewer and row['state'] in ('OFFERED','HELD') and row['note']
            and row['note_generation'] is not None):
        if row['note_generation']==_generation(db,row['note_from'],viewer):
            return row['note']
    return ''


def _entry(db,row,viewer,now,temporary,position=None):
    own = viewer is None or viewer==row['uid']
    visible = own or st.active_pair(db, viewer, row['uid'])
    return dict(
        id=row['id'] if own else None, resource_id=row['resource'],
        uid=row['uid'] if visible else None, short=row['short'] if visible else None,
        display=row['display'] if visible else '其他成员',
        state=row['state'], mode=row['mode'], created=row['created'], expires=row['expires'],
        kind='temporary' if temporary else 'fixed',
        overdue=temporary and row['state']=='HELD' and row['expires']<=now,
        purpose=row['purpose'] if own or _generation(db,row['uid'],viewer) is not None else '',
        position=position, generation=row['generation'], note=_public_note(db,row,viewer),
        wake=bool(row['wake']), mine=row['uid']==viewer
    )


def _list(db,now,viewer=None,resource_id=None):
    defs,edges=_graphs(db)
    members=defaultdict(list)
    for rid,uid in db.execute(f"""SELECT m.resource,m.uid FROM {MEMBERS} m
                              JOIN resources r ON m.resource=r.id WHERE r.retired=0 ORDER BY m.resource,m.uid"""):
        members[rid].append(uid)
    leases=defaultdict(list)
    for row in db.execute(LEASE_SQL+f' WHERE l.state IN {LIVE} ORDER BY l.seq'):
        leases[row['resource']].append(row)
    items=[]
    for rid,d in defs.items():
        if resource_id is not None and resource_id!=rid:
            continue
        if viewer is not None and viewer not in members[rid]:
            continue
        item={k:d[k] for k in ('name','scope','id','description','capacity','lease_seconds','offer_seconds','version')}
        creator=d['creator_uid']
        item['kind']='temporary' if creator else 'fixed'
        item['creator_uid']=creator if creator and (viewer is None or viewer==creator or st.active_pair(db,viewer,creator)) else None
        item.update(paths=json.loads(d['paths']),wake=bool(d['wake']),blocked=bool(d['blocked']),
                    holders=[],queue=[],offers=[],conflicts=[])
        if viewer is None:
            item['members']=members[rid]
        for row in leases[rid]:
            key={'WAITING':'queue','OFFERED':'offers'}.get(row['state'],'holders')
            item[key].append(_entry(db,row,viewer,now,bool(creator),len(item[key])+1 if key=='queue' else None))
        blockers=[other for other in edges[rid] if defs[other]['blocked'] or leases[other]]
        item['conflicts']=sorted(other for other in blockers if viewer is None or viewer in members[other])
        item['overlap_busy']=bool(blockers)
        if item['blocked']:
            item['state']='BLOCKED'
        elif any(h['state']=='SUSPECT' for h in item['holders']):
            item['state']='SUSPECT'
        elif item['holders']:
            item['state']='HELD'
        elif item['offers']:
            item['state']='OFFERED'
        else:
            item['state']='FREE'
        items.append(item)
    return {'resources':items,'now':now}


def _offer_active(db,row):
    return st.scalar(db, """SELECT 1 FROM resource_leases l JOIN resources r ON l.resource=r.id
        JOIN resource_members m ON m.resource=l.resource AND m.uid=l.uid
        JOIN sessions s ON s.uid=l.uid WHERE l.id=? AND l.uid=? AND l.state='OFFERED' AND r.blocked=0
        AND r.wake=1 AND l.wake=1 AND s.state='active'""", (row['lease_id'],row['target']))


def _notice(db,row,kind,now):
    push=kind=='OFFERED' and row['wake'] and st.scalar(db,'SELECT wake FROM resources WHERE id=?',(row['resource'],))
    db.execute("""INSERT INTO resource_notices(id,target,resource,lease_id,kind,created,delivery)
            VALUES(?,?,?,?,?,?,?)""",
            (st.ident('rn:'),row['uid'],row['resource'],row['id'],kind,now,'pending' if push else 'inbox'))


def _cancel_push(db,lease_id):
    db.execute("""UPDATE resource_notices SET delivery=CASE WHEN started=1 THEN 'uncertain' ELSE 'cancelled' END,
        epoch=NULL,token=NULL,deadline=NULL WHERE lease_id=? AND delivery IN ('pending','delivering')""",(lease_id,))


def _transition(db,row,state,now):
    rid=row['resource']
    _cancel_push(db,row['id'])
    _touch(db,rid)
    expires=None
    generation=row['generation']
    if state in ('OFFERED','HELD'):
        r=db.execute('SELECT * FROM resources WHERE id=?',(rid,)).fetchone()
        generation=r['version']
        expires=now+r['offer_seconds' if state=='OFFERED' else 'lease_seconds']
    next_id=st.ident('lease:') if state=='WAITING' else row['id']
    db.execute('UPDATE resource_leases SET state=?,expires=?,generation=?,id=? WHERE seq=?',
               (state,expires,generation,next_id,row['seq']))
    if state in MSG:
        _notice(db,row,state,now)
    elif state=='WAITING':
        _notice(db,row,'PAUSED',now)
    st.event(db,now,'resource',row['id'],state)
    if state=='SUSPECT':
        # Reserve no additional slots where an earlier worker might still run.
        _withdraw_offers(db,rid,now)


def _withdraw_offers(db,rid,now):
    for row in db.execute("""SELECT * FROM resource_leases WHERE state='OFFERED'
        AND (resource=? OR resource IN (SELECT other FROM resource_conflicts WHERE resource=?))""",
        (rid,rid)).fetchall():
        _transition(db,row,'WAITING',now)


def _compatible(mode,left,other):
    if left['state']=='SUSPECT' or mode=='exclusive' or left['mode']=='exclusive':
        return False
    return mode==left['mode'] and (mode=='shared' or not other)


def _fits(row,defs,edges,taken,waiting):
    rid=row['resource']
    related=edges[rid] | {rid}
    if any(defs[x]['blocked'] for x in related):
        return False
    # FIFO across intersecting footprints. An earlier writer cannot be starved
    # by newly arriving readers. Mutually disjoint requests continue in parallel.
    if any(w['resource'] in related for w in waiting):
        return False
    count=0
    for h in taken:
        if h['resource'] not in related:
            continue
        if not _compatible(row['mode'],h,h['resource']!=rid):
            return False
        count+=1
    return row['mode']!='capacity' or count<defs[rid]['capacity']


def _schedule(db,now,direct_seq=None):
    defs,edges=_graphs(db)
    rows=list(db.execute(f"SELECT * FROM resource_leases WHERE state IN {LIVE} ORDER BY seq"))
    taken=[r for r in rows if r['state']!='WAITING']
    waiting=[]
    for row in rows:
        if row['state']!='WAITING':
            continue
        if not _fits(row,defs,edges,taken,waiting):
            waiting.append(row)
            continue
        state='HELD' if direct_seq==row['seq'] else 'OFFERED'
        _transition(db,row,state,now)
        taken.append(dict(row,state=state))
    # Hide finished signs. Leave their request records intact so a late retry
    # cannot create a second sign or accidentally claim a namesake.
    occupied={row['resource'] for row in rows}
    db.executemany('UPDATE resources SET retired=1 WHERE id=?',
                   ((rid,) for rid,r in defs.items() if r['creator_uid'] and rid not in occupied))


def _free(db,row,now,note,admin=False):
    rid=row['resource']
    # A release can supply data only to already-waiting members for whom a
    # directional message grant was present at release and remains current.
    db.execute("""UPDATE resource_leases SET note='',note_from=NULL,note_generation=NULL
                  WHERE resource=? AND state='WAITING'""",(rid,))
    if note:
        for w in db.execute("SELECT seq,uid FROM resource_leases WHERE resource=? AND state='WAITING'",(rid,)).fetchall():
            generation=_generation(db,row['uid'],w['uid']) if not admin else None
            if generation is not None:
                db.execute("""UPDATE resource_leases SET note=?,note_from=?,note_generation=? WHERE seq=?""",
                           (note,row['uid'],generation,w['seq']))
    _transition(db,row,'CLEARED' if admin else 'RELEASED',now)
    _schedule(db,now)


def _prune_temporary(db,now):
    """Cancel tickets whose owner or authorizing relationship disappeared."""
    gone=db.execute(f"""SELECT l.* FROM resource_leases l JOIN resource_temporary t ON t.resource=l.resource
         WHERE l.state IN {LIVE} AND NOT EXISTS (
           SELECT 1 FROM {MEMBERS} m WHERE m.resource=l.resource AND m.uid=l.uid
         ) ORDER BY l.seq""").fetchall()
    for row in gone:
        _transition(db,row,'CANCELLED',now)
    return bool(gone)


# The estimate on a temporary HELD sign is advisory. Only offers and fixed
# leases trigger the timer, so an overdue sign never spins the background timer.
DUE = """SELECT l.* FROM resource_leases l WHERE l.expires<=?
         AND (l.state='OFFERED' OR (l.state='HELD' AND NOT EXISTS
              (SELECT 1 FROM resource_temporary t WHERE t.resource=l.resource)))"""


def sweep(db,now):
    """Advance all due timers in the caller's transaction, including after restart."""
    changed=_prune_temporary(db,now)
    rows=list(db.execute(DUE+" ORDER BY l.seq", (now,)))
    for row in rows:
        if row['state']=='OFFERED' and not st.scalar(db,"SELECT 1 FROM resource_leases WHERE id=? AND state='OFFERED'",(row['id'],)):
            continue
        _transition(db,row,'EXPIRED' if row['state']=='OFFERED' else 'SUSPECT',now)
    if changed or rows:
        _schedule(db,now)
    _recover_push(db,now)


def session_state(db,uid,state,now):
    if state=='active':
        return
    _prune_temporary(db,now)
    for row in db.execute(f"SELECT * FROM resource_leases WHERE uid=? AND state IN {LIVE}",(uid,)).fetchall():
        if row['state']=='HELD':
            _transition(db,row,'SUSPECT',now)
        elif row['state']!='SUSPECT':
            _transition(db,row,'CANCELLED',now)
    if state=='retired':
        for rid, in db.execute('SELECT resource FROM resource_members WHERE uid=?',(uid,)).fetchall():
            _touch(db,rid)
        db.execute('DELETE FROM resource_members WHERE uid=?',(uid,))
    _schedule(db,now)

def _settings(data,old=None):
    defaults={'description':'','capacity':1,'lease_seconds':1800,'offer_seconds':300,'wake':False}
    if old:
        defaults.update({k:old[k] for k in defaults})
        defaults['wake']=bool(defaults['wake'])
    merged={**defaults,**data}
    return (_text(merged['description'],300,empty=True),_int(merged['capacity'],1,100),
            _int(merged['lease_seconds'],30,86400),_int(merged['offer_seconds'],10,3600),_flag(merged['wake']))


def _replace_members(db,rid,members,now):
    _require(type(members) is list and len(members)<=256)
    before={r[0] for r in db.execute('SELECT uid FROM resource_members WHERE resource=?',(rid,))}
    for uid in members:
        _require(type(uid) is str and uid.isascii() and st.scalar(db,
                 'SELECT state FROM sessions WHERE uid=?',(uid,)) in (('active','archived') if uid in before else ('active',)),
                 'RESOURCE_BAD_MEMBER')
    _require(len(members)==len(set(members)),'RESOURCE_BAD_MEMBER')
    for uid in before-set(members):
        ticket=db.execute(f'SELECT * FROM resource_leases WHERE resource=? AND uid=? AND state IN {LIVE}',(rid,uid)).fetchone()
        if ticket:
            _require(ticket['state'] in ('WAITING','OFFERED'), 'RESOURCE_MEMBER_BUSY',status=409)
            _transition(db,ticket,'CANCELLED',now)
        db.execute('DELETE FROM resource_members WHERE resource=? AND uid=?',(rid,uid))
    db.executemany('INSERT INTO resource_members VALUES(?,?)',((rid,u) for u in set(members)-before))


def admin(db,data,now):
    """Called only from the authenticated operator's database transaction."""
    op=_fields(data,OPERATOR_KEYS)
    sweep(db,now)
    if op=='status':
        return _list(db,now)
    if op=='create':
        name,scope=(_text(data.get(k),80) for k in ('name','scope'))
        key=st.dump([scope.casefold(),name.casefold()])
        _require(not st.scalar(db,'SELECT 1 FROM resources WHERE name_key=? AND retired=0',(key,)),
                 'RESOURCE_EXISTS',status=409)
        paths=data.get('paths',[])
        _require(type(paths) is list and len(paths)<=32)
        paths=list(dict.fromkeys(_path(p) for p in paths))
        rid=st.ident('res:')
        db.execute("""INSERT INTO resources(id,scope,name,name_key,paths,description,capacity,lease_seconds,offer_seconds,wake)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",(rid,scope,name,key,st.dump(paths),*_settings(data)))
        _replace_members(db,rid,data.get('members',[]),now)
        for other,links in db.execute('SELECT id,paths FROM resources WHERE id<>? AND retired=0',(rid,)).fetchall():
            if _overlap(paths,json.loads(links)):
                db.executemany('INSERT INTO resource_conflicts VALUES(?,?)',[(rid,other),(other,rid)])
    else:
        rid=_text(data.get('id'),128)
        res=db.execute('SELECT * FROM resources WHERE id=? AND retired=0',(rid,)).fetchone()
        _require(res,'RESOURCE_NOT_FOUND',status=404)
        _require(type(data.get('version')) is int and data['version']==res['version'],'RESOURCE_STALE',status=409)
        temporary=st.scalar(db,'SELECT 1 FROM resource_temporary WHERE resource=?',(rid,))
        _require(not temporary or op=='clear','RESOURCE_TEMPORARY','临时挂牌只允许核实解除超时占用',409)
        active=st.scalar(db,f'SELECT 1 FROM resource_leases WHERE resource=? AND state IN {LIVE}',(rid,))
        if op=='update':
            values=_settings(data,res)
            _require(not active or values[1]==res['capacity'],'RESOURCE_IN_USE',status=409)
            db.execute("""UPDATE resources SET description=?,capacity=?,lease_seconds=?,offer_seconds=?,wake=?
                          WHERE id=?""",(*values,rid))
            if 'members' in data:
                _replace_members(db,rid,data['members'],now)
            if not values[-1]:
                for lease_id, in db.execute("SELECT id FROM resource_leases WHERE resource=? AND state='OFFERED'",(rid,)).fetchall():
                    _cancel_push(db,lease_id)
                db.execute("UPDATE resource_leases SET wake=0 WHERE resource=? AND state IN ('WAITING','OFFERED')",(rid,))
        elif op=='delete':
            _require(not active,'RESOURCE_IN_USE',status=409)
            _touch(db,rid)
            db.execute('DELETE FROM resource_members WHERE resource=?',(rid,))
            db.execute('DELETE FROM resource_conflicts WHERE resource=? OR other=?',(rid,rid))
            db.execute('UPDATE resources SET retired=1 WHERE id=?',(rid,))
        elif op in ('block','unblock'):
            db.execute('UPDATE resources SET blocked=? WHERE id=?',(op=='block',rid))
            if op=='block':
                _withdraw_offers(db,rid,now)
        elif op=='clear':
            _require(data.get('confirmed') is True,'CONFIRM_REQUIRED')
            lease_id=_text(data.get('lease_id'),128)
            row=db.execute("""SELECT * FROM resource_leases WHERE id=? AND resource=?
                           AND (state='SUSPECT' OR (? AND state='HELD' AND expires<=?))""",
                           (lease_id,rid,temporary,now)).fetchone()
            _require(row,'RESOURCE_NOT_SUSPECT',status=409)
            # The operator's note is never sent under the old holder's identity.
            note=_text(data.get('note',''),1000,empty=True,by_bytes=True,multiline=True)
            if note:
                db.execute('UPDATE resource_leases SET note=?,note_from=NULL,note_generation=NULL WHERE id=?',(note,lease_id))
            _free(db,row,now,'',admin=True)
    _touch(db,rid)
    _schedule(db,now)
    st.event(db,now,'resource',rid,op)
    return _list(db,now)


def seed_demo(db,members,now):
    """Fixture resources; the demo has no real gateways or native wake capability."""
    if len(members)<3:
        return
    for name,cap in [('登录模块',1),('编译环境',2),('测试数据库',1)]:
        admin(db,dict(action='create',scope='北辰计划',name=name,capacity=cap,members=members),now)
    rid=st.scalar(db,"SELECT id FROM resources WHERE name='登录模块'")
    for n,uid in enumerate(members[:3]):
        agent(db,uid,dict(action='acquire',resource_id=rid,purpose=['修改登录逻辑','回归测试','复查接口'][n],request_id=st.token()),now)
    for name in ('发布环境','结算接口'):
        admin(db,dict(action='create',scope='北辰计划',name=name,members=members,offer_seconds=900),now)
        rid=st.scalar(db,'SELECT id FROM resources WHERE name=?',(name,))
        start=now-1810 if name=='发布环境' else now
        held=agent(db,members[0],dict(action='acquire',resource_id=rid,purpose='发布前验证',request_id=st.token()),start)
        if name=='发布环境':
            sweep(db,now)
        else:
            agent(db,members[1],dict(action='acquire',resource_id=rid,purpose='核对结算金额',request_id=st.token()),now)
            agent(db,members[0],dict(action='release',lease_id=held['lease']['id'],request_id=st.token(),
                                    note='接口更新完成，请验证金额四舍五入。'),now)


def _lease_result(db,seq,uid,now):
    row=db.execute(LEASE_SQL+' WHERE l.seq=? AND l.uid=?',(seq,uid)).fetchone()
    _require(row,'RESOURCE_STALE',status=409)
    _authorized(db,row['resource'],uid)
    position=None
    if row['state']=='WAITING':
        position=st.scalar(db,"SELECT count(*) FROM resource_leases WHERE resource=? AND state='WAITING' AND seq<=?",
                           (row['resource'],row['seq']))
    temporary=bool(st.scalar(db,'SELECT 1 FROM resource_temporary WHERE resource=?',(row['resource'],)))
    return {'now':now,'lease':_entry(db,row,uid,now,temporary,position)}


def _wait_cycle(db,uid):
    # Reject the last dependency in a hold-and-wait cycle instead of letting
    # separate calls deadlock until both owners expire. Multi-slot waits for
    # which some holders are independent do not create a mandatory dependency.
    defs,edges=_graphs(db)
    live=list(db.execute(f"SELECT * FROM resource_leases WHERE state IN {LIVE} ORDER BY seq"))
    reservations=[r for r in live if r['state']!='WAITING']
    if not any(r['uid']==uid for r in reservations):
        return False
    dependencies=defaultdict(set)
    ahead=[]
    for ticket in live:
        if ticket['state']!='WAITING':
            continue
        rid=ticket['resource']
        related=edges[rid] | {rid}
        needed=dependencies[ticket['uid']]
        needed.update(w['uid'] for w in ahead if w['resource'] in related)
        for h in reservations:
            if h['resource'] in related and (not _compatible(ticket['mode'],h,h['resource']!=rid)
                    or (ticket['mode']=='capacity' and defs[rid]['capacity']==1)):
                needed.add(h['uid'])
        ahead.append(ticket)
    todo=list(dependencies[uid])
    seen=set()
    while todo:
        subject=todo.pop()
        if subject==uid:
            return True
        if subject not in seen:
            seen.add(subject)
            todo.extend(dependencies[subject]-seen)
    return False


def _post(db,uid,data,now):
    """Post and take the first turn atomically, without enrolling new contacts."""
    name=_text(data.get('name'),80)
    scope=_text(data.get('scope','临时协作'),80)
    minutes=_int(data.get('minutes',30),1,1440)
    def normalize(text):
        return ' '.join(unicodedata.normalize('NFKC',text).casefold().split())
    topic=st.dump([normalize(scope),normalize(name)])
    # Names are a convenience within one's own visible board. A global unique
    # name would allow probing for private signs (and collide with fixed rows).
    other=st.scalar(db,f"""SELECT t.resource FROM resource_temporary t
        JOIN resources r ON r.id=t.resource AND r.retired=0
        WHERE t.topic=? AND EXISTS (
            SELECT 1 FROM {MEMBERS} m WHERE m.resource=t.resource AND m.uid=?
        ) LIMIT 1""",(topic,uid))
    _require(not other,'RESOURCE_EXISTS',f'同名临时资源已挂牌，请用资源 ID {other} 查询或预约',409)
    count=st.scalar(db,"""SELECT count(*) FROM resources r JOIN resource_temporary t ON r.id=t.resource
                        WHERE t.creator_uid=? AND r.retired=0""",(uid,))
    _require(count<MAX_POSTS,'RESOURCE_POST_LIMIT',f'同时最多挂牌 {MAX_POSTS} 项，请先结束已有工作',409)
    rid=st.ident('res:')
    db.execute("""INSERT INTO resources(id,scope,name,name_key,paths,description,capacity,lease_seconds,offer_seconds,wake)
                  VALUES(?,?,?,?,'[]','',1,?,300,0)""",(rid,scope,name,rid,minutes*60))
    db.execute("INSERT INTO resource_temporary VALUES(?,?,?)",(rid,uid,topic))
    db.execute("""INSERT INTO resource_temp_grants(resource,uid,generation)
                  SELECT ?,g.target,v.generation FROM grants g
                  JOIN grant_generations v ON v.source=g.source AND v.target=g.target
                  JOIN sessions s ON s.uid=g.target AND s.state='active' WHERE g.source=?""",(rid,uid))
    st.event(db,now,'resource',rid,'post')
    return _acquire(db,uid,dict(resource_id=rid,purpose=data.get('purpose'),queue=False),now)


def _acquire(db,uid,data,now):
    rid=_text(data.get('resource_id'),128)
    _authorized(db,rid,uid)
    res=db.execute('SELECT * FROM resources WHERE id=?',(rid,)).fetchone()
    _require(not res['retired'],'RESOURCE_STALE','挂牌已经结束，请重新查询',409)
    _require(not res['blocked'],'RESOURCE_BLOCKED','该资源已暂停',409)
    mode=data.get('mode','exclusive')
    _require(mode in ('shared','exclusive','capacity'))
    _require(mode=='exclusive' or not st.scalar(db,'SELECT 1 FROM resource_temporary WHERE resource=?',(rid,)),
             message='临时资源只接受独占预约')
    wake=_flag(data.get('wake',False))
    queue=_flag(data.get('queue',True))
    _require(not wake or res['wake'],'RESOURCE_WAKE_DISABLED','管理员未启用主动接管提醒',409)
    _require(not st.scalar(db,f'SELECT 1 FROM resource_leases WHERE uid=? AND resource=? AND state IN {LIVE}',
             (uid,rid)),'RESOURCE_ALREADY_REQUESTED','已有占用或预约，请先查询状态',409)
    purpose=_text(data.get('purpose'),300,by_bytes=True,multiline=True)
    lease_id=st.ident('lease:')
    seq=db.execute("""INSERT INTO resource_leases(id,resource,uid,mode,purpose,state,wake,created)
                      VALUES(?,?,?,?,?,'WAITING',?,?)""",(lease_id,rid,uid,mode,purpose,wake,now)).lastrowid
    _schedule(db,now,direct_seq=seq)
    row=db.execute('SELECT * FROM resource_leases WHERE seq=?',(seq,)).fetchone()
    if row['state']=='WAITING':
        _require(queue,'RESOURCE_BUSY','资源正在使用，未加入队列',409)
        # No waiting while holding another incompatible footprint. Atomic
        # bundles of files use one resource with multiple paths.
        _require(not st.scalar(db,f"""SELECT 1 FROM resource_leases WHERE uid=? AND state IN {RESERVED}
                       AND resource IN (SELECT other FROM resource_conflicts WHERE resource=?)""",
                       (uid,rid)),'RESOURCE_SELF_CONFLICT','请先释放已占用的重叠资源',409)
        _require(not _wait_cycle(db,uid),'RESOURCE_DEADLOCK','已有相互等待，请先释放其他占用再预约',409)
        _touch(db,rid)
        st.event(db,now,'resource',lease_id,'WAITING')
    return seq


def _change(db,uid,data,now):
    lease_id=_text(data.get('lease_id'),128)
    row=db.execute('SELECT * FROM resource_leases WHERE id=? AND uid=?',(lease_id,uid)).fetchone()
    _require(row,'RESOURCE_STALE','凭证已失效或归属不符，请重新查询当前状态',409)
    _authorized(db,row['resource'],uid)
    op=data['action']
    allowed={'confirm':('OFFERED',),'renew':('HELD',),'release':('HELD',),'cancel':('WAITING','OFFERED')}
    _require(row['state'] in allowed[op],'RESOURCE_STALE','凭证状态不允许此操作，请重新查询当前状态',409)
    if op=='release':
        _free(db,row,now,_text(data.get('note',''),1000,empty=True,by_bytes=True,multiline=True))
    elif op=='cancel':
        _transition(db,row,'CANCELLED',now)
        _schedule(db,now)
    elif op=='confirm':
        _transition(db,row,'HELD',now)
    else:
        ttl=st.scalar(db,'SELECT lease_seconds FROM resources WHERE id=?',(row['resource'],))
        db.execute('UPDATE resource_leases SET expires=? WHERE id=?',(now+ttl,lease_id))
        _touch(db,row['resource'])
        st.event(db,now,'resource',lease_id,'RENEWED')
    return row['seq']


def agent(db,uid,data,now):
    op=_fields(data,AGENT_KEYS)
    _require(st.scalar(db,'SELECT state FROM sessions WHERE uid=?',(uid,))=='active','DENIED',status=403)
    if op=='status':
        rid=None
        if 'resource_id' in data:
            rid=_text(data['resource_id'],128)
            _authorized(db,rid,uid)
        return _list(db,now,uid,rid)
    if op=='inbox':
        return _inbox(db,uid,now)
    if op=='ack':
        notice_id=_text(data.get('notification_id'),128)
        _require(db.execute(f"""UPDATE resource_notices AS n SET read_at=COALESCE(read_at,?)
                            WHERE id=? AND target=? AND {NOTICE_VISIBLE}""",
                            (now,notice_id,uid)).rowcount,'RESOURCE_DENIED',status=403)
        db.execute("""UPDATE resource_notices SET delivery='cancelled',epoch=NULL,token=NULL,deadline=NULL
                      WHERE id=? AND started=0 AND delivery IN ('pending','delivering')""",(notice_id,))
        return {'now':now,'acknowledged':True,'notification_id':notice_id}
    key=st.textfield(data.get('request_id'),'request_id',128)
    signature=st.digest(st.dump(data))
    prior=db.execute('SELECT * FROM resource_requests WHERE uid=? AND request_id=?',(uid,key)).fetchone()
    if prior:
        _require(signature==prior['signature'],'IDEMPOTENCY_CONFLICT',status=409)
        return _lease_result(db,prior['lease_seq'],uid,now)
    handler={'post':_post,'acquire':_acquire}.get(op,_change)
    seq=handler(db,uid,data,now)
    db.execute('INSERT INTO resource_requests VALUES(?,?,?,?)',(uid,key,signature,seq))
    return _lease_result(db,seq,uid,now)


def _inbox(db,uid,now):
    records=db.execute(f"""SELECT n.*,r.name FROM resource_notices n JOIN resources r ON r.id=n.resource
                          WHERE target=? AND read_at IS NULL AND {NOTICE_VISIBLE}
                          ORDER BY seq LIMIT 25""",(uid,)).fetchall()
    result=[]
    for row in records:
        linked=db.execute("SELECT * FROM resource_leases WHERE id=? AND uid=?",(row['lease_id'],uid)).fetchone()
        item={k:row[k] for k in ('id','kind','created','lease_id','delivery')}
        item.update(body=MSG[row['kind']],resource_id=row['resource'],name=row['name'],
                    state=linked['state'] if linked else 'INVALIDATED',expires=linked['expires'] if linked else None,
                    note=_public_note(db,linked,uid) if linked and _member(db,row['resource'],uid) else '')
        result.append(item)
    return {'notifications':result,'now':now}

# System notifications use a separate durable outbox. A wake never includes
# user-provided prose or carries a right to reply or to confirm automatically.
def _recover_push(db,now):
    db.execute("""UPDATE resource_notices SET delivery=CASE WHEN started=1 THEN 'uncertain' ELSE 'pending' END,
                  epoch=NULL,token=NULL,deadline=NULL WHERE delivery='delivering' AND deadline<=?""",(now,))


def new_epoch(db,instance):
    db.execute("""UPDATE resource_notices SET delivery=CASE WHEN started=1 THEN 'uncertain' ELSE 'pending' END,
                  epoch=NULL,token=NULL,deadline=NULL WHERE delivery='delivering'
                  AND target IN (SELECT uid FROM sessions WHERE instance=?)""",(instance,))


def claim_notice(db,instance,epoch,now):
    row=db.execute("""SELECT n.*,s.native FROM resource_notices n JOIN sessions s ON n.target=s.uid
        WHERE s.instance=? AND n.delivery='pending' AND n.retry_at<=? AND s.state='active' AND n.read_at IS NULL
        AND NOT EXISTS(SELECT 1 FROM messages m WHERE m.target=n.target AND m.state IN ('delivering','uncertain'))
        AND NOT EXISTS(SELECT 1 FROM resource_notices p WHERE p.target=n.target AND p.delivery='delivering')
        ORDER BY n.seq LIMIT 1""",(instance,now)).fetchone()
    if not row:
        return None
    if not _offer_active(db,row):
        _cancel_push(db,row['lease_id'])
        return None
    token=st.token()
    db.execute("""UPDATE resource_notices SET epoch=?,token=?,deadline=?,delivery='delivering'
                  WHERE id=?""",(epoch,token,now+st.num(db,'lease_seconds'),row['id']))
    body=(MSG['OFFERED']+' 资源 '+row['resource']+'，预约 '+row['lease_id']+
          '。此为系统通知，请先查询资源状态或通知收件箱，无需回信。')
    env=dict(id=row['id'],from_uid='system:agenthub-resources',to_uid=row['target'],body=body,
             origin='resource_notice',mode='queue',depth=0,reply_to=None)
    return dict(id=row['id'],native=row['native'],lease=token,envelope=env)


def notice_dispatch(db,instance,op,args,now):
    row=db.execute("""SELECT n.* FROM resource_notices n JOIN sessions s ON n.target=s.uid
        WHERE n.id=? AND s.instance=? AND n.token=? AND n.epoch=? AND n.deadline>?
        AND n.delivery='delivering'""",
        (st.textfield(args.get('id'),'id',128),instance,st.textfield(args.get('lease'),'lease',128),args['epoch'],now)).fetchone()
    _require(row,'STALE_LEASE',status=409)
    if op=='begin':
        _require(not row['started'],'ALREADY_BEGUN',status=409)
        _require(not st.num(db,'paused'),'PAUSED',status=409)
        _require(_offer_active(db,row),'STALE_LEASE',status=409)
        db.execute('UPDATE resource_notices SET started=1,attempts=attempts+1 WHERE id=?',(row['id'],))
        return {'begun':True}
    _require(row['started'],'NOT_BEGUN',status=409)
    outcome=args.get('outcome')
    _require(outcome in ('accepted','not_sent','uncertain','rejected'))
    state={'accepted':'delivered','rejected':'failed','uncertain':'uncertain','not_sent':'failed'}[outcome]
    if outcome=='not_sent' and row['read_at'] is None and row['attempts']<st.num(db,'attempt_limit'):
        state='pending'
    db.execute("""UPDATE resource_notices SET delivery=?,started=0,epoch=NULL,token=NULL,deadline=NULL,
                  retry_at=? WHERE id=?""",(state,now+2**min(8,row['attempts']),row['id']))
    st.event(db,now,'resource_notice',row['id'],state)
    return {'state':state,'id':row['id']}


def tick(db,now):
    """Progress offers and expirations even when no gateway is polling."""
    if st.scalar(db,DUE+' LIMIT 1',(now,)) or st.scalar(
        db,"SELECT 1 FROM resource_notices WHERE delivery='delivering' AND deadline<=? LIMIT 1",(now,)):
        with st.transaction(db):
            sweep(db,now)
