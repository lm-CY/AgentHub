"""Isolated deterministic evidence for durable routing, retries and failure boundaries."""
import contextlib, json, os, sqlite3, tempfile, unittest
from unittest import mock
from pathlib import Path
from agenthub import core, store as st

class Hub(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'state';st.initialize(self.root)
        self.db=st.connection(self.root);self.addCleanup(lambda:self.db.close())
        self.now=10000.
        with st.transaction(self.db):
            self.a,self.ak=st.add_instance(self.db,'desktop one','DSH')
            self.b,self.bk=st.add_instance(self.db,'desktop two','CDX')
            self.c,self.ck=st.add_instance(self.db,'desktop three','CDX')
        self.epoch={}
        for k in (self.ak,self.bk,self.ck):self.join(k)
        self.A=self.call(self.ak,'register',native='s1',display='same',workspace='same')
        self.A2=self.call(self.ak,'register',native='s2',display='same',workspace='same')
        self.B=self.call(self.bk,'register',native='t1',display='same',workspace='same')
        self.C=self.call(self.ck,'register',native='t1',display='same',workspace='same')
        self.allow(self.A,self.B)
    def join(self,k):
        self.epoch[k]=core.dispatch(self.db,k,'join',{'protocol':1,'capabilities':['receive','queue']},lambda:self.now)['epoch']
    def call(self,k,op,**a):
        return core.dispatch(self.db,k,op,{'epoch':self.epoch[k],**a},lambda:self.now)
    def allow(self,s,t,on=True):
        with st.transaction(self.db):st.grant(self.db,s['uid'],t['uid'],on,self.now)
    def checkfail(self,code,f,*args,**kw):
        with self.assertRaises(st.Fault) as ex: f(*args,**kw)
        self.assertEqual(ex.exception.code,code)
    def send(self,key='q',body='hello',target=None):
        return self.call(self.ak,'send',native='s1',to=(target or self.B)['uid'],request_id=key,body=body)
    def claim(self,k=None):
        return self.call(k or self.bk,'claim')['job']
    def begin(self,j,k=None):
        return self.call(k or self.bk,'begin',id=j['id'],lease=j['lease'])
    def ack(self,j,out='accepted',k=None,**kw):
        return self.call(k or self.bk,'ack',id=j['id'],lease=j['lease'],outcome=out,
                         **{'method':'native_queue','persisted':None,'wake':'not_requested',**kw})
    def deliver(self):
        j=self.claim();self.begin(j);self.ack(j);return j
    def test_initial_offline_and_honest_evidence(self):
        self.assertEqual(self.send()['state'],'waiting_peer')
        j=self.claim();self.assertEqual(j['native'],'t1');self.assertEqual(j['envelope']['body'],'hello')
        self.assertEqual(j['envelope']['origin'],'peer_agent');self.begin(j)
        r=self.ack(j,persisted=False,wake='failed')
        self.assertEqual((r['state'],r['persisted'],r['wake']),('delivered',False,'failed'));self.assertIsNone(self.claim())
    def test_idempotency_conflict_duplicates_after_restart(self):
        first=self.send();self.assertEqual(first,self.send())
        self.checkfail('IDEMPOTENCY_CONFLICT',self.send,'q','different')
        self.db.close();self.db=st.connection(self.root);self.join(self.ak)
        self.assertEqual(self.send()['id'],first['id']);self.assertEqual(st.scalar(self.db,'SELECT count(*) FROM messages'),1)
    def test_strict_address_name_and_identity(self):
        self.checkfail('DENIED',self.call,self.ak,'send',native='s1',to='same',body='x',request_id='r')
        self.checkfail('DENIED',self.call,self.ak,'send',native='s1',to=self.B['short'][:-1],body='x',request_id='r')
        self.checkfail('INVALID',self.call,self.ak,'send',native='s1',to=self.B['uid'],body='x',request_id='r',**{'from':'s2'})
        self.checkfail('NOT_REGISTERED',self.call,self.ak,'send',native='t1',to=self.B['uid'],body='x',request_id='r')
        self.checkfail('DENIED',self.call,self.ak,'send',native='s2',to=self.B['uid'],body='x',request_id='r')
        self.checkfail('UNAUTHORIZED',core.dispatch,self.db,'not-valid','join',{})
        self.assertEqual(self.call(self.ak,'send',native='s1',to=self.B['short'],body='x',request_id='r')['to_uid'],self.B['uid'])
        self.assertEqual(st.scalar(self.db,'SELECT count(*) FROM messages'),1)
    def test_same_instance_forbidden_on_central(self):
        self.allow(self.A,self.A2)
        self.checkfail('LOCAL_ONLY',self.send,'x','body',self.A2)
        self.assertEqual(st.scalar(self.db,'SELECT count(*) FROM messages'),0)
    def test_address_stability_collision_and_retirement(self):
        old=self.call(self.ak,'register',native='s1',display='rename')
        self.assertEqual((old['uid'],old['short']),(self.A['uid'],self.A['short']))
        h1='a'*8+'b'*56;h2='a'*8+'c'*56;h3='a'*8+'d'*56
        with st.transaction(self.db),mock.patch.object(st,'digest',side_effect=[h1,h2,h3]):
            r1=st.register(self.db,self.a,{'native':'c1','display':'same'},self.now)
            r2=st.register(self.db,self.a,{'native':'c2','display':'same'},self.now)
            st.lifecycle(self.db,r1['uid'],'retired',self.now)
            r3=st.register(self.db,self.a,{'native':'c3','display':'same'},self.now)
        self.assertEqual([r['short'] for r in [r1,r2,r3]],['DSH-AAAAAAAA','DSH-AAAAAAAACC','DSH-AAAAAAAADD'])
        self.checkfail('RETIRED',self.call,self.ak,'register',native='c1',display='reuse')
    def test_explicit_registration_preserves_identity_permissions_and_workspace(self):
        version=st.num(self.db,'version')
        for fields in ({},{'display':None},{'display':''},{'display':'   '},{'display':'你'*171}):
            self.checkfail('INVALID',self.call,self.ak,'register',native='new',**fields)
        for name in ('名'*81,'name\nspoof','\u200b'):
            self.checkfail('BAD_NAME',self.call,self.ak,'register',native='new',display=name)
        self.assertEqual(self.call(self.ak,'register',native='s1',display=' same '),self.A)
        self.assertEqual(st.num(self.db,'version'),version)
        renamed=self.call(self.ak,'register',native='s1',display='架构师')
        self.assertEqual(renamed,dict(self.A,display='架构师'))
        self.assertTrue(st.active_pair(self.db,self.A['uid'],self.B['uid']))
        duplicate_label=self.call(self.ak,'register',native='new',display='架构师')
        self.assertNotEqual(duplicate_label['uid'],renamed['uid'])
        self.assertFalse(st.active_pair(self.db,duplicate_label['uid'],self.B['uid']))
        self.assertEqual(st.num(self.db,'version'),version+2)
    def test_replies_one_use_reference_fenced_and_deduped(self):
        m=self.send()['id']
        self.checkfail('DENIED',self.call,self.bk,'send',native='t1',ref=m,body='r',request_id='r')
        self.deliver()
        self.checkfail('DENIED',self.call,self.ck,'send',native='t1',ref=m,body='bad',request_id='r')
        self.checkfail('DENIED',self.call,self.bk,'send',native='t1',ref=m,to=self.A2['uid'],body='bad',request_id='r')
        args=dict(native='t1',ref=m,body='reply',request_id='r')
        r=self.call(self.bk,'send',**args);self.assertEqual(r['to_uid'],self.A['uid'])
        self.assertEqual(r['id'],self.call(self.bk,'send',**args)['id'])
        self.checkfail('REPLY_USED',self.call,self.bk,'send',**{**args,'request_id':'r2'})
        self.assertFalse(self.call(self.ak,'status',native='s1',ref=m)['reply_received'])
        j=self.claim(self.ak);self.begin(j,self.ak);self.ack(j,k=self.ak)
        self.assertTrue(self.call(self.ak,'status',native='s1',ref=m)['reply_received'])
    def test_revoke_pre_begin_no_side_effect_and_no_resurrection(self):
        m=self.send();j=self.claim()
        self.allow(self.A,self.B,False)
        self.checkfail('STALE_LEASE',self.begin,j)
        self.assertEqual(self.call(self.ak,'status',native='s1',ref=m['id'])['state'],'cancelled')
        self.allow(self.A,self.B);self.assertIsNone(self.claim())
        m=self.send('two');self.deliver();self.allow(self.A,self.B,False);self.allow(self.A,self.B)
        self.checkfail('REPLY_USED',self.call,self.bk,'send',native='t1',ref=m['id'],body='x',request_id='r')
    def test_source_and_target_visibility(self):
        m=self.send()['id']
        self.checkfail('DENIED',self.call,self.ak,'status',native='s2',ref=m)
        self.checkfail('DENIED',self.call,self.ck,'status',native='t1',ref=m)
        got=self.call(self.ak,'snapshot')
        self.assertNotIn(self.C['uid'],[r['uid'] for r in got['sessions']])
    def test_globally_fenced_peer_epoch_and_lease(self):
        self.send();j=self.claim();ep=self.epoch[self.bk];self.join(self.bk)
        self.checkfail('STALE_EPOCH',core.dispatch,self.db,self.bk,'begin',{'epoch':ep,'id':j['id'],'lease':j['lease']})
        j2=self.claim();self.assertEqual(j2['id'],j['id']);self.assertNotEqual(j2['lease'],j['lease'])
        self.checkfail('STALE_LEASE',self.begin,j);self.begin(j2)
        self.join(self.bk);self.assertIsNone(self.claim())
        self.assertEqual(self.call(self.ak,'status',native='s1',ref=j['id'])['state'],'uncertain')
    def test_fifo_uncertain_no_replay_unblocks_other_session(self):
        x=self.send('one');y=self.send('two')
        b2=self.call(self.bk,'register',native='t2',display='same');self.allow(self.A,b2)
        z=self.send('three','third',b2)
        j=self.claim();self.assertEqual(x['id'],j['id']);self.begin(j)
        k=self.claim();self.assertEqual(z['id'],k['id']);self.begin(k);self.ack(k)
        self.now+=61;self.assertIsNone(self.claim())
        self.checkfail('STALE_LEASE',self.ack,j)
        with st.transaction(self.db):st.reconcile(self.db,j['id'],'abandon',self.now)
        self.assertEqual(self.claim()['id'],y['id'])
    def test_lease_ends_before_begin_safe_reclaim_without_attempt(self):
        self.send();j=self.claim();self.now+=61;k=self.claim()
        self.assertEqual(j['id'],k['id']);self.assertNotEqual(j['lease'],k['lease'])
        self.assertEqual(self.call(self.ak,'status',native='s1',ref=j['id'])['attempts'],0)
        self.checkfail('NOT_BEGUN',self.ack,k)
    def test_bounded_retry_only_not_sent(self):
        self.db.execute("UPDATE meta SET value='2' WHERE key='attempt_limit'")
        self.send();j=self.claim();self.begin(j)
        self.assertEqual(self.ack(j,'not_sent')['state'],'retry_scheduled')
        self.assertIsNone(self.claim());self.now+=1.01
        j=self.claim();self.begin(j)
        self.assertEqual(self.ack(j,'not_sent')['state'],'failed');self.assertIsNone(self.claim())
    def test_archive_wait_and_retire_cancel(self):
        m=self.send()
        with st.transaction(self.db):st.lifecycle(self.db,self.B['uid'],'archived',self.now)
        self.assertIsNone(self.claim())
        with st.transaction(self.db):st.lifecycle(self.db,self.B['uid'],'active',self.now)
        self.assertEqual(self.claim()['id'],m['id'])
        with st.transaction(self.db):st.lifecycle(self.db,self.B['uid'],'retired',self.now)
        self.assertEqual(self.call(self.ak,'status',native='s1',ref=m['id'])['state'],'cancelled')
    def test_retention_capacity_rate_pause_and_reconcile(self):
        self.db.execute("UPDATE meta SET value='1' WHERE key='queue_capacity'")
        m=self.send()
        self.checkfail('QUEUE_CAPACITY',self.send,'two')
        self.db.execute("UPDATE meta SET value='1' WHERE key='paused'");self.assertIsNone(self.claim())
        self.db.execute("UPDATE meta SET value='0' WHERE key='paused'");self.deliver()
        self.db.execute("UPDATE meta SET value='1' WHERE key='rate_count'")
        self.checkfail('RATE_LIMIT',self.send,'three')
        self.now+=604801
        self.call(self.ak,'snapshot')
        self.assertIsNone(st.scalar(self.db,'SELECT body FROM messages WHERE id=?',(m['id'],)))
        self.assertEqual(m['id'],self.send()['id'])
    def test_revoke_after_native_started_is_uncertain(self):
        m=self.send();j=self.claim();self.begin(j);self.allow(self.A,self.B,False)
        self.checkfail('STALE_LEASE',self.ack,j)
        self.assertEqual(self.call(self.ak,'status',native='s1',ref=m['id'])['state'],'uncertain')
    def test_chain_limit_quota_does_not_burn_reply_right(self):
        self.db.execute("UPDATE meta SET value='1' WHERE key='chain_limit'")
        orig=self.send();self.deliver()
        reply=self.call(self.bk,'send',native='t1',ref=orig['id'],body='ok',request_id='r')
        j=self.claim(self.ak);self.begin(j,self.ak);self.ack(j,k=self.ak)
        self.checkfail('CHAIN_LIMIT',self.call,self.ak,'send',native='s1',ref=reply['id'],body='ok',request_id='r2')
        self.assertEqual(st.scalar(self.db,'SELECT reply_used FROM messages WHERE id=?',(reply['id'],)),0)

if __name__=='__main__':unittest.main()

