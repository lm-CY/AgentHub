"""Resource registry, concurrency, expiry and notification regression tests."""
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from agenthub import core, resources as rs, store as st
from agenthub.gateway import Gateway, RPCError, TransportError


class Resources(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'hub'
        st.initialize(self.root)
        self.db = st.connection(self.root)
        self.addCleanup(lambda: self.db.close())
        self.now = 1000.
        with st.transaction(self.db):
            self.first, self.key = st.add_instance(self.db,'first','DSH')
            self.second, self.other = st.add_instance(self.db,'second','OTH')
        self.epoch = {}
        self.join(self.key)
        self.join(self.other)
        self.uid = {n:self.call(self.key if n in 'ac' else self.other,'register',
                              native=n,display='同名')['uid'] for n in 'abcd'}
        self.members = list(self.uid.values())

    def tearDown(self):
        self.assertEqual(self.db.execute("PRAGMA quick_check").fetchone()[0],'ok')
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(),[])

    def join(self,key):
        self.epoch[key]=core.dispatch(self.db,key,'join',{'protocol':1},lambda:self.now)['epoch']

    def call(self,key,op,**args):
        return core.dispatch(self.db,key,op,dict(args,epoch=self.epoch[key]),lambda:self.now)

    def op(self,who,action,**args):
        if action not in ('status','inbox','ack'):
            args.setdefault('request_id',uuid.uuid4().hex)
        return self.call(self.key if who in 'ac' else self.other,'resource',
                         native=who,data=dict(args,action=action))

    def operator(self,action,**data):
        with st.transaction(self.db):
            return rs.admin(self.db,dict(action=action,**data),self.now)['resources']

    def add(self,name='测试资源',**data):
        data.setdefault('members',self.members)
        rows=self.operator('create',name=name,scope='测试',**data)
        return next(r['id'] for r in rows if r['name']==name)

    def edit(self,rid,action,**data):
        data.setdefault('version',self.get(rid)['version'])
        return self.operator(action,id=rid,**data)

    def get(self,rid):
        return next(r for r in self.operator('status') if r['id']==rid)

    def acquire(self,who,rid,**data):
        return self.op(who,'acquire',resource_id=rid,purpose='private task',**data)['lease']

    def act(self,who,action,ticket,**data):
        return self.op(who,action,lease_id=ticket['id'],**data)['lease']

    def fail_code(self,code,fn,*args,**data):
        with self.assertRaises(st.Fault) as caught:
            fn(*args,**data)
        self.assertEqual(caught.exception.code,code)

    def grant(self,a,b,on=True):
        with st.transaction(self.db):
            st.grant(self.db,self.uid[a],self.uid[b],on,self.now)

    def session(self,who,state):
        with st.transaction(self.db):
            st.lifecycle(self.db,self.uid[who],state,self.now)

    def inbox(self,who):
        return self.op(who,'inbox')['notifications']

    def test_legacy_upgrade_no_mailbox_changes(self):
        self.db.close()
        path=self.root/'hub.sqlite3'
        with closing(sqlite3.connect(path,isolation_level=None)) as db:
            before=list(db.execute("SELECT * FROM sessions"))
            for key, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'resource%'").fetchall():
                db.execute("DROP TABLE "+key)
        self.db=st.connection(self.root)
        self.assertEqual(list(map(tuple,self.db.execute('select * from sessions'))),before)
        self.assertEqual(self.op('a','status')['resources'],[])
        self.assertEqual(self.acquire('a',self.add())['state'],'HELD')

    def test_member_acl_no_ambient_grant_or_identity_override(self):
        rid=self.add(members=self.members[:3])
        self.assertEqual(self.op('d','status')['resources'],[])
        self.fail_code('RESOURCE_DENIED',self.op,'d','status',resource_id=rid)
        self.fail_code('RESOURCE_DENIED',self.acquire,'d',rid)
        self.fail_code('RESOURCE_INVALID',self.op,'a','create',name='rogue')
        self.fail_code('RESOURCE_INVALID',self.op,'a','status',uid=self.uid['b'])
        self.fail_code('NOT_REGISTERED',self.call,self.other,'resource',native='a',data={'action':'status'})
        self.fail_code('INVALID',self.call,self.other,'resource',native='b',uid=self.uid['a'],data={'action':'status'})
        self.fail_code('RESOURCE_WAKE_DISABLED',self.acquire,'b',rid,wake=True)
        mine=self.acquire('a',rid)
        view=self.op('b','status')['resources'][0]
        self.assertNotIn('private task',json.dumps(view))
        self.assertNotIn(mine['id'],json.dumps(view))
        self.assertNotIn(self.uid['a'],json.dumps(view))
        self.assertEqual(st.scalar(self.db,'select count(*) from grants'),0)

    def test_fifo_release_offer_expiry_and_no_queue(self):
        rid=self.add(offer_seconds=15)
        a=self.acquire('a',rid)
        self.fail_code('RESOURCE_BUSY',self.acquire,'b',rid,queue=False)
        self.assertEqual(self.get(rid)['queue'],[])
        b=self.acquire('b',rid)
        c=self.acquire('c',rid)
        self.assertEqual([b['position'],c['position']],[1,2])
        self.act('a','release',a,note='private')
        self.assertEqual(self.get(rid)['offers'][0]['id'],b['id'])
        self.assertEqual(self.inbox('b')[0]['note'],'')
        self.assertEqual(self.acquire('d',rid)['position'],2)
        self.db.close()
        self.db=st.connection(self.root)
        self.now+=15
        rs.tick(self.db,self.now)
        self.assertEqual(self.get(rid)['offers'][0]['id'],c['id'])
        self.assertEqual([r['kind'] for r in self.inbox('b')],['OFFERED','EXPIRED'])
        self.fail_code('RESOURCE_STALE',self.act,'b','confirm',b)
        self.assertEqual(self.act('c','confirm',c)['state'],'HELD')
        self.fail_code('RESOURCE_STALE',self.act,'a','release',a)

    def test_handover_note_revocation_and_exact_inbox(self):
        rid=self.add()
        self.grant('a','b')
        a=self.acquire('a',rid)
        self.acquire('b',rid)
        self.act('a','release',a,note='check test output')
        note,=self.inbox('b')
        self.assertEqual(note['note'],'check test output')
        self.assertEqual(self.inbox('c'),[])
        self.fail_code('RESOURCE_DENIED',self.op,'c','ack',notification_id=note['id'])
        self.grant('a','b',False)
        self.grant('a','b')
        self.assertEqual(self.inbox('b')[0]['note'],'')
        self.assertEqual(self.get(rid)['offers'][0]['note'],'check test output')
        for _ in range(2):
            self.assertTrue(self.op('b','ack',notification_id=note['id'])['acknowledged'])
        self.assertEqual(self.inbox('b'),[])

    def test_queue_cancel_nonce_replay_and_renewal(self):
        rid=self.add(lease_seconds=60)
        a=self.acquire('a',rid,request_id='start')
        self.assertEqual(self.acquire('a',rid,request_id='start')['id'],a['id'])
        self.fail_code('IDEMPOTENCY_CONFLICT',self.acquire,'a',rid,request_id='start',mode='shared')
        self.fail_code('RESOURCE_ALREADY_REQUESTED',self.acquire,'a',rid)
        b=self.acquire('b',rid)
        self.fail_code('RESOURCE_STALE',self.act,'c','cancel',b)
        self.act('b','cancel',b)
        self.now+=15
        self.fail_code('RESOURCE_STALE',self.act,'b','renew',a)
        self.assertEqual(self.act('a','renew',a,request_id='renew')['expires'],1075)
        self.now+=10
        self.assertEqual(self.act('a','renew',a,request_id='renew')['expires'],1075)
        self.act('a','release',a,request_id='release')
        self.act('a','release',a,request_id='release')
        self.assertEqual(self.acquire('a',rid,request_id='start')['state'],'RELEASED')
        self.assertEqual(self.get(rid)['state'],'FREE')
        next_a=self.acquire('a',rid)
        self.assertGreater(next_a['generation'],a['generation'])
        self.fail_code('RESOURCE_STALE',self.act,'a','release',a)

    def test_expired_holder_must_be_cleared_then_waiter_gets_offer(self):
        rid=self.add(lease_seconds=30)
        a=self.acquire('a',rid)
        b=self.acquire('b',rid)
        self.now+=30
        self.db.close()
        self.db=st.connection(self.root)
        rs.tick(self.db,self.now)
        self.assertEqual(self.get(rid)['state'],'SUSPECT')
        self.assertEqual(self.inbox('b'),[])
        self.fail_code('RESOURCE_STALE',self.act,'a','renew',a)
        self.fail_code('CONFIRM_REQUIRED',self.edit,rid,'clear',lease_id=a['id'])
        self.fail_code('RESOURCE_NOT_SUSPECT',self.edit,rid,'clear',lease_id=b['id'],confirmed=True)
        self.edit(rid,'clear',lease_id=a['id'],confirmed=True)
        self.assertEqual(self.get(rid)['state'],'OFFERED')
        self.assertEqual(self.inbox('b')[0]['kind'],'OFFERED')
        self.assertEqual(self.act('b','confirm',b)['state'],'HELD')
        self.fail_code('RESOURCE_STALE',self.act,'a','release',a)

    def test_shared_writer_not_starved(self):
        r=self.add()
        a=self.acquire('a',r,mode='shared')
        b=self.acquire('b',r,mode='shared')
        c=self.acquire('c',r)
        d=self.acquire('d',r,mode='shared')
        self.assertEqual([a['state'],b['state'],c['state'],d['state']],['HELD','HELD','WAITING','WAITING'])
        self.act('a','release',a)
        self.assertEqual(self.get(r)['offers'],[])
        self.act('b','release',b)
        self.assertEqual([o['id'] for o in self.get(r)['offers']],[c['id']])
        self.act('c','cancel',c)
        self.assertEqual(self.get(r)['offers'][0]['id'],d['id'])

    def test_capacity_count_includes_offers_and_suspect(self):
        r=self.add(capacity=2,lease_seconds=30)
        a,b,c,d=(self.acquire(w,r,mode='capacity') for w in 'abcd')
        self.assertEqual([a['state'],b['state'],c['state'],d['state']],['HELD','HELD','WAITING','WAITING'])
        self.now+=25
        self.act('a','release',a)
        self.assertEqual(self.get(r)['offers'][0]['id'],c['id'])
        self.now+=6
        self.assertEqual(self.get(r)['state'],'SUSPECT')
        self.assertEqual(len(self.get(r)['queue']),2)
        self.fail_code('RESOURCE_STALE',self.act,'c','confirm',c)
        self.edit(r,'clear',lease_id=b['id'],confirmed=True)
        self.assertEqual([o['uid'] for o in self.get(r)['offers']],[self.uid['c'],self.uid['d']])

    def test_windows_overlap_segments_directory_file_and_scopes(self):
        left=self.add('父目录',paths=[r'C:\Project\src\.'])
        item=self.add('子文件',paths=['c:/project/other/../SRC/main.ts'])
        adjacent=self.add('相邻',paths=['C:/project/src2/main.ts'])
        a=self.acquire('a',left)
        self.assertEqual(self.acquire('b',item)['state'],'WAITING')
        self.assertEqual(self.acquire('c',adjacent)['state'],'HELD')
        self.assertIn(left,self.get(item)['conflicts'])
        self.fail_code('RESOURCE_SELF_CONFLICT',self.acquire,'a',item)
        self.act('a','release',a)
        self.assertEqual(self.get(item)['state'],'OFFERED')

    def test_separate_requests_reject_circular_wait(self):
        x,y=self.add('X'),self.add('Y')
        self.acquire('a',x)
        self.acquire('b',y)
        self.assertEqual(self.acquire('a',y)['state'],'WAITING')
        self.fail_code('RESOURCE_DEADLOCK',self.acquire,'b',x)
        self.assertEqual(self.get(x)['queue'],[])

    def test_next_waiter_does_not_read_old_note_before_turn(self):
        x=self.add()
        self.grant('a','b')
        self.grant('a','c')
        held=self.acquire('a',x)
        second,third=self.acquire('b',x),self.acquire('c',x)
        self.act('a','release',held,note="Line 1\nLine 2")
        self.assertEqual(self.inbox('b')[0]['note'],"Line 1\nLine 2")
        self.assertNotIn('Line 1',json.dumps(self.op('c','status')))
        self.act('b','confirm',second)
        self.act('b','release',second)
        self.assertEqual(self.inbox('c')[0]['note'],'')
        self.assertEqual(self.get(x)['offers'][0]['id'],third['id'])

    def test_multifile_resource_all_or_none(self):
        a=self.add('A',paths=['D:/test/a'])
        b=self.add('B',paths=['D:/test/b'])
        both=self.add('AB',paths=['D:/test/a','D:/test/b'])
        holder=self.acquire('a',a)
        self.assertEqual(self.acquire('b',both)['state'],'WAITING')
        self.assertEqual(self.acquire('c',b)['state'],'WAITING')
        self.act('a','release',holder)
        self.assertEqual(self.get(both)['state'],'OFFERED')
        self.assertEqual(self.get(b)['offers'],[])

    def test_blocked_resource_preserves_order_invalidates_offer(self):
        rid=self.add()
        a=self.acquire('a',rid)
        b=self.acquire('b',rid)
        self.act('a','release',a)
        self.edit(rid,'block')
        self.assertEqual(self.get(rid)['state'],'BLOCKED')
        self.fail_code('RESOURCE_BLOCKED',self.acquire,'c',rid)
        self.edit(rid,'unblock')
        new=self.get(rid)['offers'][0]
        self.assertNotEqual(new['id'],b['id'])
        self.fail_code('RESOURCE_STALE',self.act,'b','confirm',b)
        self.assertEqual(self.act('b','confirm',new)['state'],'HELD')

    def test_admin_and_session_lifecycle(self):
        rid=self.add()
        old=self.get(rid)
        a,b=self.acquire('a',rid),self.acquire('b',rid)
        self.fail_code('RESOURCE_STALE',self.edit,rid,'update',description='other',version=old['version'])
        self.fail_code('RESOURCE_IN_USE',self.edit,rid,'update',capacity=2)
        self.fail_code('RESOURCE_MEMBER_BUSY',self.edit,rid,'update',members=[])
        self.fail_code('RESOURCE_IN_USE',self.edit,rid,'delete')
        self.edit(rid,'update',members=[self.uid['a'],self.uid['c']])
        self.fail_code('RESOURCE_DENIED',self.op,'b','status',resource_id=rid)
        self.session('a','archived')
        self.assertEqual(self.get(rid)['state'],'SUSPECT')
        self.session('a','active')
        self.fail_code('RESOURCE_STALE',self.act,'a','release',a)
        self.edit(rid,'clear',lease_id=a['id'],confirmed=True)
        self.edit(rid,'delete')
        self.assertEqual(self.operator('status'),[])
        self.assertNotEqual(self.add(),rid)

    def test_invalid_inputs_and_foreign_members(self):
        for kwargs in ({'paths':['relative']},{'paths':['D:/foo/*']},{'paths':['//remote/unsafe']},
                       {'paths':['D:/a:stream']},{'capacity':True},{'lease_seconds':3},{'wake':1}):
            self.fail_code('RESOURCE_INVALID',self.add,**kwargs)
        self.fail_code('RESOURCE_BAD_MEMBER',self.add,members=['unknown'])
        self.add('Case')
        self.fail_code('RESOURCE_EXISTS',self.add,'case')

    def test_simultaneous_exclusive_claims_serialize(self):
        rid=self.add()
        barrier=threading.Barrier(4)
        states,failures=[],[]
        def compete(n):
            try:
                with closing(st.connection(self.root)) as db:
                    barrier.wait(8)
                    result=core.dispatch(db,self.key if n in 'ac' else self.other,'resource',dict(
                       epoch=self.epoch[self.key if n in 'ac' else self.other],native=n,
                       data=dict(action='acquire',request_id='same-key',resource_id=rid,purpose='race')),lambda:self.now)
                states.append(result['lease']['state'])
            except BaseException as error:
                failures.append(error)
        workers=[threading.Thread(target=compete,args=(n,)) for n in 'abcd']
        for w in workers:w.start()
        for w in workers:w.join(12)
        self.assertEqual(failures,[])
        self.assertEqual(sorted(states),['HELD','WAITING','WAITING','WAITING'])
        self.assertEqual([x['position'] for x in self.get(rid)['queue']],[1,2,3])

    def test_notification_only_after_both_opt_in_and_no_arbitrary_agent_text(self):
        rid=self.add(wake=True)
        a=self.acquire('a',rid)
        b=self.acquire('b',rid,wake=True)
        c=self.acquire('c',rid)
        self.act('a','release',a,note='no automated tool')
        j=self.call(self.other,'claim')['job']
        self.assertEqual(j['native'],'b')
        self.assertEqual(j['envelope']['origin'],'resource_notice')
        self.assertNotIn('no automated tool',json.dumps(j))
        self.assertIn(b['id'],j['envelope']['body'])
        self.fail_code('STALE_LEASE',self.call,self.key,'begin',id=j['id'],lease=j['lease'])
        self.call(self.other,'begin',id=j['id'],lease=j['lease'])
        self.call(self.other,'ack',id=j['id'],lease=j['lease'],outcome='accepted')
        self.assertIsNone(self.call(self.other,'claim')['job'])
        self.assertEqual(self.inbox('b')[0]['delivery'],'delivered')
        self.act('b','cancel',b)
        self.assertIsNone(self.call(self.key,'claim')['job'])
        self.assertEqual(self.inbox('c')[0]['delivery'],'inbox')
        self.assertEqual(self.get(rid)['offers'][0]['id'],c['id'])
        self.assertEqual(st.scalar(self.db,'select count(*) from messages'),0)

    def test_notification_retry_before_begin_and_unknown_after_begin(self):
        rid=self.add(wake=True)
        a=self.acquire('a',rid)
        self.acquire('b',rid,wake=True)
        self.act('a','release',a)
        first=self.call(self.other,'claim')['job']
        self.join(self.other)
        second=self.call(self.other,'claim')['job']
        self.assertEqual(first['id'],second['id'])
        self.assertNotEqual(first['lease'],second['lease'])
        self.call(self.other,'begin',id=second['id'],lease=second['lease'])
        self.join(self.other)
        self.assertIsNone(self.call(self.other,'claim')['job'])
        self.assertEqual(self.inbox('b')[0]['delivery'],'uncertain')

    def test_retry_only_known_non_delivery_and_suppress_after_confirmation(self):
        r=self.add(wake=True)
        a=self.acquire('a',r)
        b=self.acquire('b',r,wake=True)
        self.act('a','release',a)
        job=self.call(self.other,'claim')['job']
        credential=dict(id=job['id'],lease=job['lease'])
        self.call(self.other,'begin',**credential)
        self.call(self.other,'ack',**credential,outcome='not_sent')
        self.assertIsNone(self.call(self.other,'claim')['job'])
        self.now+=3
        retry=self.call(self.other,'claim')['job']
        self.assertEqual(retry['id'],job['id'])
        self.assertNotEqual(retry['lease'],job['lease'])
        self.act('b','confirm',b)
        self.fail_code('STALE_LEASE',self.call,self.other,'begin',id=retry['id'],lease=retry['lease'])
        self.assertIsNone(self.call(self.other,'claim')['job'])

    def test_late_wakeup_ack_fenced_and_stale_offer_not_replayed(self):
        r=self.add(wake=True,offer_seconds=10)
        a=self.acquire('a',r)
        self.acquire('b',r,wake=True)
        self.act('a','release',a)
        job=self.call(self.other,'claim')['job']
        credential=dict(id=job['id'],lease=job['lease'])
        self.call(self.other,'begin',**credential)
        self.now+=10
        rs.tick(self.db,self.now)
        self.assertEqual(self.get(r)['state'],'FREE')
        self.fail_code('STALE_LEASE',self.call,self.other,'ack',**credential,outcome='accepted')
        self.assertEqual(self.inbox('b')[0]['delivery'],'uncertain')
        self.assertIsNone(self.call(self.other,'claim')['job'])
        self.fail_code('DENIED',self.call,self.other,'send',native='b',ref=job['id'],body='misuse',request_id='bad')

    def test_disable_wake_after_grant_keeps_offer_in_inbox(self):
        r=self.add(wake=True)
        a=self.acquire('a',r)
        self.acquire('b',r,wake=True)
        self.act('a','release',a)
        self.edit(r,'update',wake=False)
        self.assertIsNone(self.call(self.other,'claim')['job'])
        self.assertEqual(self.inbox('b')[0]['state'],'OFFERED')

    def test_gateway_rejects_spoof_and_fails_closed_when_offline(self):
        config=dict(hub_url='http://127.0.0.1:6401',instance_id=self.first,instance_token=self.key,prefix='DSH',
                    state_dir=str(self.root/'demo'),listen_port=6402,gateway_token='y'*32)
        def offline(*args):
            raise TransportError()
        g=Gateway(config,hub_client=offline)
        try:
            with self.assertRaises(RPCError) as fail:
                g.rpc('resource','a',dict(action='status',uid=self.uid['b']))
            self.assertEqual(fail.exception.code,'INVALID')
            with self.assertRaises(TransportError):
                g.rpc('resource','a',dict(action='status'))
            self.assertFalse(g.db.execute('select 1 from direct').fetchall())
        finally:
            g.close()


if __name__=='__main__':
    unittest.main()
