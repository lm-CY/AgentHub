"""Transport-agnostic hub operations. A bearer is scoped to a single issued instance."""
import sqlite3
import time
import re
from . import resources, plugins
from .store import (Fault, need, meta, num, scalar, event, register, active_pair,
    public, sweep, token, ident, digest, dump, transaction, textfield, PROTOCOL)

FIELDS={
 'plugin_register':{'epoch','manifest'},'plugin_info':{'epoch'},
 'resource':{'epoch','native','data'},
 'join':{'protocol','capabilities'},'ping':{'epoch'},'register':{'epoch','native','display','workspace'},
 'snapshot':{'epoch'},'send':{'epoch','native','to','body','request_id','mode','ref'},
 'claim':{'epoch'},'begin':{'epoch','id','lease'},'status':{'epoch','native','ref'},
 'ack':{'epoch','id','lease','outcome','method','persisted','wake','reason'}}
def parse(op,args):
    need(type(op) is str and op in FIELDS,'BAD_OP')
    need(type(args) is dict and set(args)<=FIELDS[op],'INVALID','Unknown argument or source override')
def get_msg(db,mid):
    return db.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
def my_session(db,i,a,active=False):
    native=textfield(a.get('native'),'native',256)
    row=db.execute('SELECT * FROM sessions WHERE instance=? AND native=?',(i,native)).fetchone()
    need(row,'NOT_REGISTERED','此会话尚未注册。请先显式注册，或让用户从本地通讯录添加。',403)
    need(not active or row['state']=='active','DENIED','Source is not active',403)
    return row
def valid_root(db,row):
    return active_pair(db,row['root_src'],row['root_dst'])
def safe_code(value,fallback):
    return value if type(value) is str and re.fullmatch('[a-zA-Z0-9_:. -]{1,60}',value) else fallback
def state_for(db,inst,now):
    when=scalar(db,'SELECT driver FROM instances WHERE id=?',(inst,),0)
    return 'accepted' if when and now-when < num(db,'driver_ttl') else 'waiting_peer'
def snapshot(db,i):
    # The trusted adapter needs both sides of its own ACL edges for local checks.
    # It still filters the model-facing list by the exact authenticated native sender.
    rows=db.execute("""SELECT * FROM sessions WHERE instance=? OR uid IN(
        SELECT g.target FROM grants g JOIN sessions s ON s.uid=g.source WHERE s.instance=?
        UNION SELECT g.source FROM grants g JOIN sessions s ON s.uid=g.target WHERE s.instance=?) ORDER BY short""",(i,i,i))
    grantrows=db.execute("""SELECT g.source,g.target FROM grants g JOIN sessions s ON g.source=s.uid
        JOIN sessions t ON g.target=t.uid WHERE s.instance=? OR t.instance=? ORDER BY g.source,g.target""",(i,i))
    sessions=[dict(r) for r in rows]
    # Omit unavailable routes from the contact picker. Resource sharing can
    # still use the underlying grants, even with a resource-only host.
    unavailable=sorted(j for j in {s['instance'] for s in sessions}
                       if not plugins.allows(plugins.get(db,j),'receive'))
    return {'instance_id':i,'version':num(db,'version'),'ttl':num(db,'policy_ttl'),
            'plugin':plugins.get(db,i),
            'no_receive':unavailable,'sessions':sessions,'grants':[list(r) for r in grantrows],
            'grant_versions':[list(r) for r in db.execute("""SELECT g.source,g.target,v.generation FROM grants g
              JOIN grant_generations v ON v.source=g.source AND v.target=g.target
              JOIN sessions s ON g.source=s.uid JOIN sessions t ON g.target=t.uid
              WHERE s.instance=? OR t.instance=? ORDER BY g.source,g.target""",(i,i))]}
def send(db,i,a,now):
    s=my_session(db,i,a,True)
    fu=s['uid']
    body=textfield(a.get('body'),'body',8192)
    key=textfield(a.get('request_id'),'request_id',128)
    mode=a.get('mode','auto')
    need(mode in ('auto','queue','steer'),'INVALID','Invalid mode')
    ref=a.get('ref') or None
    addr=a.get('to') or None
    if addr is not None: textfield(addr,'to',256)
    if ref is not None: textfield(ref,'ref',256)
    need(addr is not None or ref is not None,'INVALID','Specify exact target or reply reference')
    sig=digest(dump([addr,body,mode,ref]))
    old=db.execute('SELECT * FROM messages WHERE source=? AND request_id=?',(fu,key)).fetchone()
    if old:
        need(old['signature']==sig,'IDEMPOTENCY_CONFLICT',status=409)
        return public(old)
    depth=0
    if ref:
        parent=get_msg(db,ref)
        need(parent and parent['target']==fu and parent['state']=='delivered' and valid_root(db,parent),'DENIED','Reply not authorized',403)
        need(parent['reply_used']==0,'REPLY_USED',status=409)
        tu=parent['source']; root_s=parent['root_src'];root_t=parent['root_dst'];depth=parent['depth']+1
        need(depth<=num(db,'chain_limit'),'CHAIN_LIMIT',status=409)
        target=db.execute('SELECT * FROM sessions WHERE uid=?',(tu,)).fetchone()
        need(not addr or addr in (tu,target['short']),'DENIED','Reply target cannot be changed',403)
    else:
        target=db.execute('SELECT * FROM sessions WHERE uid=? OR short=?',(addr,addr)).fetchone()
        need(target and active_pair(db,fu,target['uid']),'DENIED','Not an exact authorized address',403)
        tu=target['uid']; root_s=fu;root_t=tu
    need(target['state']=='active','DENIED','Target not active',403)
    need(target['instance']!=i,'LOCAL_ONLY','Same-instance delivery belongs to the native adapter',409)
    destination=plugins.get(db,target['instance'])
    plugins.require(destination,'receive')
    if mode=='steer': plugins.require(destination,'steer')
    count=scalar(db,"SELECT COUNT(*) FROM messages WHERE target=? AND state IN ('accepted','waiting_peer','retry_scheduled','delivering','uncertain')",(tu,))
    need(count < num(db,'queue_capacity'),'QUEUE_CAPACITY',status=429)
    rate=scalar(db,'SELECT COUNT(*) FROM messages WHERE source=? AND target=? AND created>?',(fu,tu,now-num(db,'rate_seconds')))
    need(rate<num(db,'rate_count'),'RATE_LIMIT',status=429)
    mid=ident('msg:')
    db.execute("""INSERT INTO messages(id,source,target,request_id,signature,body,mode,reply_to,root_src,root_dst,depth,
       created,updated,expires,state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
       (mid,fu,tu,key,sig,body,mode,ref,root_s,root_t,depth,now,now,now+num(db,'queue_ttl'),state_for(db,target['instance'],now)))
    if ref: db.execute('UPDATE messages SET reply_used=1 WHERE id=?',(ref,))
    event(db,now,'send',mid,'committed')
    return public(get_msg(db,mid))
def claim(db,i,epoch,now):
    db.execute('UPDATE instances SET driver=? WHERE id=?',(now,i))
    if num(db,'paused'): return {'job':None}
    plugin=plugins.get(db,i)
    if not plugins.allows(plugin,'receive'): return {'job':None}
    notice=resources.claim_notice(db,i,epoch,now) if plugins.allows(plugin,'wake') else None
    if notice is not None: return {'job':notice}
    row=db.execute("""SELECT m.*,t.native AS dest_native FROM messages m
      JOIN sessions t ON t.uid=m.target JOIN sessions s ON s.uid=m.source
      WHERE t.instance=? AND t.state='active' AND s.state='active'
       AND m.state IN ('accepted','waiting_peer','retry_scheduled') AND m.retry_at<=?
       AND EXISTS(SELECT 1 FROM grants WHERE source=m.root_src AND target=m.root_dst)
       AND NOT EXISTS(SELECT 1 FROM resource_notices n WHERE n.target=m.target AND n.delivery='delivering')
       AND NOT EXISTS(SELECT 1 FROM messages p WHERE p.target=m.target AND p.seq<m.seq
        AND p.state IN ('accepted','waiting_peer','retry_scheduled','delivering','uncertain'))
      ORDER BY m.seq LIMIT 1""",(i,now)).fetchone()
    if not row: return {'job':None}
    lease=token()
    db.execute("""UPDATE messages SET state='delivering',epoch=?,lease=?,lease_until=?,started=0,updated=?
       WHERE id=?""",(epoch,lease,now+num(db,'lease_seconds'),now,row['id']))
    event(db,now,'claim',row['id'],'leased')
    env={'id':row['id'],'from_uid':row['source'],'to_uid':row['target'],'body':row['body'],
         'reply_to':row['reply_to'],'mode':row['mode'],'depth':row['depth'],'origin':'peer_agent'}
    return {'job':{'id':row['id'],'native':row['dest_native'],'lease':lease,'envelope':env}}
def job_for(db,i,a,now):
    mid=textfield(a.get('id'),'id',256);ls=textfield(a.get('lease'),'lease',256)
    row=db.execute("""SELECT m.*,t.instance,t.state AS tstate,s.state AS sstate FROM messages m
        JOIN sessions t ON t.uid=m.target JOIN sessions s ON s.uid=m.source WHERE m.id=?""",(mid,)).fetchone()
    need(row and row['instance']==i and row['state']=='delivering' and row['epoch']==a['epoch'] and row['lease']==ls and row['lease_until']>now,'STALE_LEASE',status=409)
    return row
def acknowledge(db,i,a,now):
    row=job_for(db,i,a,now)
    need(row['started']==1,'NOT_BEGUN',status=409)
    outcome=a.get('outcome')
    need(outcome in ('accepted','not_sent','uncertain','rejected'),'INVALID')
    p=a.get('persisted')
    need(p is None or type(p) is bool,'INVALID','Persisted must be true, false or null')
    method=safe_code(a.get('method'),'unknown')
    wake=safe_code(a.get('wake'),'unknown')
    reason=safe_code(a.get('reason'),None)
    if outcome=='accepted':
        state='delivered';retry=0
    elif outcome=='uncertain':
        state='uncertain';retry=0;reason=reason or 'native_result_unknown'
    elif outcome=='rejected' or row['attempts']>=num(db,'attempt_limit'):
        state='failed';retry=0;reason=reason or ('host_rejected' if outcome=='rejected' else 'attempt_limit')
    else:
        state='retry_scheduled';retry=now+min(300,2**min(8,max(0,row['attempts']-1)));reason=reason or 'confirmed_not_sent'
    db.execute("""UPDATE messages SET state=?,retry_at=?,reason=?,method=?,persisted=?,wake=?,
         lease=NULL,lease_until=NULL,started=0,updated=? WHERE id=?""",
       (state,retry,reason,method,None if p is None else int(p),wake,now,row['id']))
    event(db,now,'ack',row['id'],state)
    return public(get_msg(db,row['id']))
def dispatch(db,credential,op,a,clock=time.time):
    parse(op,a)
    need(type(credential) is str and len(credential)<=200,'UNAUTHORIZED',status=401)
    with transaction(db):
        now=clock()
        inst=db.execute('SELECT * FROM instances WHERE credential=?',(digest(credential),)).fetchone()
        need(inst,'UNAUTHORIZED','Unknown instance credential',401)
        i=inst['id']
        sweep(db,now)
        if op=='join':
            need(a.get('protocol',1)==PROTOCOL,'PROTOCOL',status=409)
            caps=a.get('capabilities',[])
            need(type(caps) is list and len(caps)<=32 and all(type(c) is str and re.fullmatch('[a-z0-9_-]{1,60}',c) for c in caps),'INVALID')
            ep=token()
            db.execute('UPDATE instances SET epoch=?,caps=?,seen=?,driver=0 WHERE id=?',(ep,dump(caps),now,i))
            resources.new_epoch(db,i)
            db.execute("""UPDATE messages SET state=CASE WHEN started=1 THEN 'uncertain' ELSE 'waiting_peer' END,
               reason=CASE WHEN started=1 THEN 'session_changed_after_begin' ELSE 'session_changed_before_begin' END,
               lease=NULL,lease_until=NULL,updated=? WHERE state='delivering'
               AND target IN (SELECT uid FROM sessions WHERE instance=?)""",(now,i))
            return {'epoch':ep,'protocol':PROTOCOL,'policy_version':num(db,'version'),
                    'instance_id':i,'plugin':plugins.get(db,i)}
        need(inst['epoch'] and a.get('epoch')==inst['epoch'],'STALE_EPOCH',status=409)
        db.execute('UPDATE instances SET seen=? WHERE id=?',(now,i))
        if op=='ping': return {'protocol':PROTOCOL,'policy_version':num(db,'version')}
        if op in ('plugin_register','plugin_info'):
            info=(plugins.bind_db(db,i,a.get('manifest'),operator=False)
                  if op=='plugin_register' else plugins.get(db,i))
            return {'instance_id':i,'prefix':inst['prefix'],'plugin':info}
        if op=='register': return register(db,i,a,now)
        if op=='snapshot': return snapshot(db,i)
        if op=='resource':
            manifest=plugins.get(db,i)
            plugins.require(manifest,'resources')
            if type(a.get('data')) is dict and a['data'].get('wake') is True:
                plugins.require(manifest,'wake')
            return resources.agent(db,my_session(db,i,a,True)['uid'],a.get('data'),now)
        if op=='send':
            plugins.require(plugins.get(db,i),'send')
            return send(db,i,a,now)
        if op=='status':
            s=my_session(db,i,a)
            r=get_msg(db,textfield(a.get('ref'),'ref',256))
            need(r and s['uid'] in (r['source'],r['target']),'DENIED','No accessible message',403)
            ans=public(r)
            ans['reply_received']=bool(scalar(db,"SELECT 1 FROM messages WHERE reply_to=? AND state='delivered'",(r['id'],)))
            return ans
        if op=='claim': return claim(db,i,a['epoch'],now)
        if op in ('begin','ack') and isinstance(a.get('id'),str) and a['id'].startswith('rn:'):
            return resources.notice_dispatch(db,i,op,a,now)
        if op=='begin':
            r=job_for(db,i,a,now)
            need(not r['started'],'ALREADY_BEGUN',status=409)
            need(not num(db,'paused'),'PAUSED',status=409)
            need(r['tstate']=='active' and r['sstate']=='active' and valid_root(db,r),'DENIED',status=403)
            db.execute('UPDATE messages SET started=1,attempts=attempts+1,updated=? WHERE id=?',(now,r['id']))
            event(db,now,'begin',r['id'],'before_native_call')
            return {'begun':True}
        if op=='ack': return acknowledge(db,i,a,now)
        raise Fault('BAD_OP')

