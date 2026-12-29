"""Gateway contract and offline safety tests; no real agents or model endpoints."""
import tempfile
import threading
import unittest
from pathlib import Path
from agenthub.gateway import Gateway, RPCError, TransportError, TransportTimeout, RATE_LIMIT


class FakeHub:
    def __init__(self):
        self.online=True
        self.epoch=0
        self.calls=[]
        self.fail_begin=False
        self.job=None
        self.sessions=[dict(uid='ah:a',short='ABC-A',instance='i',native='a',state='active',display='Alice',workspace=''),
                       dict(uid='ah:b',short='ABC-B',instance='i',native='b',state='active',display='Bob',workspace=''),
                       dict(uid='ah:c',short='XYZ-C',instance='j',native='c',state='active',display='Carol',workspace='')]
        self.grants=[['ah:a','ah:b'],['ah:a','ah:c']]
        self.versions={('ah:a','ah:b'):1,('ah:a','ah:c'):2}
    def __call__(self,url,token,data,timeout=2):
        op=data['op']; args=data['args']; self.calls.append(op)
        if not self.online: raise TransportError()
        if op=='join': self.epoch+=1; return {'epoch':self.epoch,'policy_version':1}
        assert args['epoch']==self.epoch
        if op=='snapshot': return dict(version=1,ttl=60,sessions=self.sessions,grants=self.grants,grant_versions=[[*g,self.versions[tuple(g)]] for g in self.grants],instance_id='i')
        if op=='register': return next(x for x in self.sessions if x['native']==args['native'])
        if op=='claim': return {'job':self.job}
        if op=='begin':
            if self.fail_begin: raise RPCError('STALE_LEASE','no',409)
            return {'begun':True}
        if op=='ack': self.job=None; return {'state':'delivered'}
        if op=='send': return {'state':'waiting_peer','to_uid':args.get('to')}
        raise AssertionError(op)

class FakeDriver:
    def __init__(self):
        self.calls=[]
        self.live=True
        self.ambiguous=False
    def __call__(self,url,token,data=None,timeout=2):
        assert url.startswith('http://127.0.0.1:')
        if not self.live: raise TransportError()
        if url.endswith('/health'): return {'healthy':True}
        self.calls.append(data)
        if self.ambiguous: raise TransportError()
        return dict(outcome='accepted',method='mock_queue',persisted=None,wake='not_requested')

class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.hub=FakeHub(); self.driver=FakeDriver()
        self.config=dict(hub_url='http://127.0.0.1:6401',instance_id='i',instance_token='x'*32,prefix='ABC',
                         state_dir=self.tmp.name,listen_port=6402,gateway_token='y'*32)
        self.g=Gateway(self.config,hub_client=self.hub,driver_client=self.driver)
        self.g.rpc('attach_driver',None,{'port':6403,'token':'z'*32})
        self.assertEqual(self.hub.calls,['join'])
        self.hub.calls.clear()  # subsequent discovery itself must stay local
    def tearDown(self):
        self.g.close(); self.tmp.cleanup()
    def send(self,key='k',body='marker-not-stored',to='ABC-B'):
        return self.g.rpc('send','a',{'to':to,'request_id':key,'body':body})
    def assertCode(self, code, fn):
        with self.assertRaises(RPCError) as e: fn()
        self.assertEqual(e.exception.code,code)
    def test_direct_offline_dedup_and_reply(self):
        self.g.rpc('list','a',{})
        self.hub.online=False
        self.assertEqual(self.g.rpc('whoami','a',{})['uid'],'ah:a')
        r=self.send(); self.assertEqual(r['state'],'delivered'); self.assertIsNone(r['persisted'])
        self.assertEqual(r['id'],self.send()['id']); self.assertEqual(len(self.driver.calls),1)
        self.assertCode('IDEMPOTENCY_CONFLICT',lambda:self.send(body='different'))
        self.assertCode('DENIED',lambda:self.g.rpc('send','b',dict(to='ah:a',body='no',request_id='r')))
        reply=dict(ref=r['id'],body='yes',request_id='r')
        rr=self.g.rpc('reply','b',reply); self.assertEqual(rr['state'],'delivered'); self.assertEqual(rr['to_uid'],'ah:a')
        self.assertEqual(rr['id'],self.g.rpc('reply','b',reply)['id'])
        self.assertCode('REPLY_USED',lambda:self.g.rpc('reply','b',dict(reply,request_id='different')))
        self.assertNotIn('marker-not-stored', '\n'.join(str(tuple(row)) for row in self.g.db.execute('SELECT * FROM direct')))
        self.assertEqual(self.g.rpc('status','a',{'ref':r['id']})['reply_received'],True)
    def test_expire_revoke_archive(self):
        r=self.send(); self.hub.online=False
        self.g.db.execute('UPDATE policy SET expires=0'); self.g.db.commit()
        self.assertCode('HUB_UNAVAILABLE',lambda:self.send(key='new'))
        self.hub.online=True; self.hub.grants=[]; self.g.rpc('list','a',{})
        self.hub.grants=[['ah:a','ah:b']]
        self.assertCode('DENIED',lambda:self.g.rpc('reply','b',dict(ref=r['id'],body='no',request_id='r')))
        self.hub.sessions[1]['state']='archived'
        self.assertCode('DENIED',lambda:self.send(key='new'))
        self.assertEqual(len(self.driver.calls),1)
    def test_ambiguous_never_replayed(self):
        self.driver.ambiguous=True
        r=self.send(); self.assertEqual(r['state'],'uncertain')
        self.g.db.execute("UPDATE direct SET outcome='started' WHERE id=?",(r['id'],)); self.g.db.commit()
        self.g.close()
        self.g=Gateway(self.config,hub_client=self.hub,driver_client=self.driver)
        self.assertEqual(self.send()['state'],'uncertain'); self.assertEqual(len(self.driver.calls),1)
    def test_cross_uses_hub_and_begin_gates_driver(self):
        self.assertEqual(self.send(to='XYZ-C')['to_uid'],'ah:c')
        self.assertFalse(self.driver.calls)
        self.hub.job={'id':'msg:cross','native':'b','lease':'L','envelope':{'id':'msg:cross'}}
        self.hub.fail_begin=True
        self.assertCode('STALE_LEASE',self.g.poll_once); self.assertFalse(self.driver.calls)
        self.hub.fail_begin=False
        self.assertTrue(self.g.poll_once()); self.assertEqual(self.hub.calls[-3:],['claim','begin','ack'])
        self.assertEqual(len(self.driver.calls),1)
    def test_driver_unavailable_no_fake_mailbox(self):
        self.driver.live=False
        self.assertCode('DRIVER_UNAVAILABLE',self.send)
        self.assertEqual(self.g.db.execute('SELECT count(*) FROM direct').fetchone()[0],0)
        self.assertFalse(self.g.poll_once()); self.assertNotIn('claim',self.hub.calls)
    def test_rate_bound(self):
        for i in range(RATE_LIMIT): self.send(key=str(i))
        self.assertCode('RATE_LIMIT',lambda:self.send(key='last'))
        self.assertEqual(len(self.driver.calls),RATE_LIMIT)
    def test_unobserved_regrant_invalidates_reply(self):
        r=self.send(); self.hub.online=False
        self.hub.versions[('ah:a','ah:b')]=3
        # Gateway misses both revoke and regrant. Authoritative generation still differs.
        self.hub.online=True
        self.assertCode('DENIED',lambda:self.g.rpc('reply','b',dict(ref=r['id'],body='stale',request_id='r')))
        new=self.send(key='new')
        self.assertEqual(self.g.rpc('reply','b',dict(ref=new['id'],body='ok',request_id='new-r'))['state'],'delivered')
    def test_loopback_only(self):
        for url in ('https://127.0.0.1:6401','http://localhost:6401','https://example.org:6401',
                    'http://127.0.0.2:6401','http://127.0.0.1:6401/','http://127.0.0.1:6401/x',
                    'http://127.0.0.1:99999','http://127.0.0.1:6401?x=y','http://127.0.0.1:6401#x'):
            with self.subTest(url=url):
                self.assertCode('INVALID_ARGUMENT',lambda:Gateway(dict(self.config,hub_url=url),hub_client=self.hub))
    def test_missing_versions_fail_closed(self):
        self.send()
        self.g.db.execute("UPDATE policy SET data=json_remove(data,'$.grant_versions')"); self.g.db.commit()
        self.hub.online=False
        self.assertCode('INVALID_POLICY',lambda:self.send(key='new'))
        self.assertEqual(len(self.driver.calls),1)
    def test_cross_different_target_independence(self):
        entered=threading.Event(); release=threading.Event(); completed=threading.Event()
        jobs=[dict(id='msg:slow',native='a',lease='L1',envelope={'id':'msg:slow'}),
              dict(id='msg:fast',native='b',lease='L2',envelope={'id':'msg:fast'})]
        acked=[]; original_hub=self.hub; original_driver=self.driver
        def hub(url,token,data,timeout=2):
            if data['op']=='claim': return {'job':jobs.pop(0) if jobs else None}
            if data['op']=='ack': acked.append(data['args']['id']); return {'state':'delivered'}
            return original_hub(url,token,data,timeout)
        def driver(url,token,data=None,timeout=2):
            if data is not None and data['native']=='a':
                entered.set()
                if not release.wait(3): raise AssertionError('test did not release slow target')
            return original_driver(url,token,data,timeout)
        self.g.hub_client=hub; self.g.driver_client=driver
        failures=[]
        def run(finish=None):
            try: self.g.poll_once()
            except Exception as exc: failures.append(exc)
            finally:
                if finish: finish.set()
        slow=threading.Thread(target=run); fast=threading.Thread(target=run,args=(completed,))
        slow.start()
        try:
            self.assertTrue(entered.wait(1),'slow target did not reach driver')
            fast.start()
            self.assertTrue(completed.wait(1),'fast unrelated target blocked by slow target')
            self.assertEqual(acked,['msg:fast'])
        finally:
            release.set(); slow.join(4)
            if fast.ident is not None: fast.join(4)
        self.assertEqual(failures,[])
        self.assertEqual(acked,['msg:fast','msg:slow'])
        self.assertEqual(self.g.cross_inflight,set())
    def test_direct_independent_targets_and_exclusion(self):
        entered, release = threading.Event(), threading.Event()
        self.hub.grants.append(['ah:b','ah:a'])
        self.hub.versions['ah:b','ah:a']=1
        def driver(url,token,data=None,timeout=2):
            if data and data['native']=='b':
                entered.set()
                if not release.wait(5):
                    raise AssertionError('slow target blocked unrelated traffic')
            return self.driver(url,token,data,timeout)
        self.g.driver_client=driver
        result=[]
        slow=threading.Thread(target=lambda:result.append(self.send()))
        slow.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertCode('TARGET_BUSY',lambda:self.send(key='busy'))
            fast=self.g.rpc('send','b',{'to':'ah:a','request_id':'fast','body':'ok'})
            self.assertEqual(fast['state'],'delivered')
            self.assertEqual([x['native'] for x in self.driver.calls],['a'])
        finally:
            release.set()
            slow.join(6)
        self.assertEqual(result[0]['state'],'delivered')
        self.assertFalse(self.g.direct_inflight)

    def test_cross_waits_for_local_delivery_to_same_target(self):
        entered, release, claimed = threading.Event(), threading.Event(), threading.Event()
        def driver(url,token,data=None,timeout=2):
            if data and data['envelope']['id'].startswith('d_'):
                entered.set()
                release.wait(5)
            return self.driver(url,token,data,timeout)
        def hub(url,token,data,timeout=2):
            if data['op']=='claim': claimed.set()
            return self.hub(url,token,data,timeout)
        self.g.driver_client=driver
        self.g.hub_client=hub
        self.hub.job=dict(id='msg:cross',native='b',lease='L',envelope={'id':'msg:cross'})
        slow=threading.Thread(target=self.send)
        cross=threading.Thread(target=self.g.poll_once)
        slow.start()
        try:
            self.assertTrue(entered.wait(2))
            cross.start()
            self.assertTrue(claimed.wait(2))
            self.assertNotIn('begin',self.hub.calls)
        finally:
            release.set()
            slow.join(6)
            if cross.ident is not None: cross.join(6)
        self.assertEqual(len(self.driver.calls),2)
        self.assertEqual(self.driver.calls[-1]['envelope']['id'],'msg:cross')
        self.assertEqual(self.hub.calls[-1],'ack')

    def test_cross_route_request_keys_and_canonical_address(self):
        local=self.send(key='local',to='ABC-B')
        self.assertEqual(self.send(key='local',to='ah:b')['id'],local['id'])
        prior=self.hub.calls.count('send'); driver_prior=len(self.driver.calls)
        self.assertCode('IDEMPOTENCY_CONFLICT',lambda:self.send(key='local',to='XYZ-C'))
        self.assertEqual(self.hub.calls.count('send'),prior)
        self.send(key='cross',to='XYZ-C'); self.send(key='cross',to='ah:c')
        self.assertCode('IDEMPOTENCY_CONFLICT',lambda:self.send(key='cross',to='ABC-B'))
        self.assertEqual(len(self.driver.calls),driver_prior)
        self.assertEqual(self.hub.calls.count('send'),prior+2)
    def test_unavailable_cross_intent_reserved_without_body(self):
        self.g.rpc('list','a',{})
        self.hub.online=False
        self.assertCode('HUB_UNAVAILABLE',lambda:self.send(key='partition',to='XYZ-C'))
        self.assertCode('IDEMPOTENCY_CONFLICT',lambda:self.send(key='partition',to='ABC-B'))
        self.assertFalse(self.driver.calls)
        self.hub.online=True
        self.assertEqual(self.send(key='partition',to='ah:c')['state'],'waiting_peer')
        self.assertNotIn('marker-not-stored',' '.join(str(tuple(r)) for r in self.g.db.execute('SELECT * FROM outbound_keys')))
    def test_legacy_direct_key_cannot_switch_route(self):
        old=self.send(key='legacy')
        self.g.db.execute('DELETE FROM outbound_keys'); self.g.db.commit()
        self.assertCode('IDEMPOTENCY_CONFLICT',lambda:self.send(key='legacy',to='XYZ-C'))
        self.assertEqual(self.send(key='legacy')['id'],old['id'])
        self.assertEqual(len(self.driver.calls),1)
    def test_identity_owner_and_spoof(self):
        self.assertCode('INVALID',lambda:self.g.rpc('send','a',{'to':'ABC-B','body':'hi','request_id':'r','from':'b'}))
        self.assertCode('NOT_REGISTERED',lambda:self.g.rpc('list','forged',{}))
        self.assertCode('STATE_IN_USE',lambda:Gateway(self.config,hub_client=self.hub,driver_client=self.driver))

    def test_whoami_unregistered_no_side_effects_and_missing_identity(self):
        self.assertEqual(self.g.rpc('whoami','new',{}),{'registered':False})
        # Same native ID on another instance cannot take on that instance's identity.
        self.assertEqual(self.g.rpc('whoami','c',{}),{'registered':False})
        self.assertCode('INVALID',lambda:self.g.rpc('whoami','new',{'native':'a'}))
        self.assertCode('INVALID_ARGUMENT',lambda:self.g.rpc('whoami',None,{}))
        self.assertCode('INVALID_ARGUMENT',lambda:self.g.rpc('register','new',{}))
        for op in ['list','send','reply','status']:
            self.assertCode('NOT_REGISTERED',lambda:self.g.rpc(op,'new',{}))
        self.assertNotIn('register',self.hub.calls)
        self.assertNotIn('send',self.hub.calls)
        self.assertFalse(self.driver.calls)
        self.assertEqual(self.g.db.execute('select count(*) from outbound_keys').fetchone()[0],0)

    def test_local_identity_state_and_offline_rename(self):
        own=self.g.rpc('whoami','a',{})
        self.assertTrue(own['registered'])
        self.assertNotIn('native',own)
        self.hub.online=False
        self.assertCode('HUB_UNAVAILABLE',lambda:self.g.rpc('register','a',{'display':'rename'}))
        self.assertEqual(self.g.rpc('whoami','a',{}),own)
        self.g.db.execute('UPDATE policy SET expires=0');self.g.db.commit()
        self.assertCode('HUB_UNAVAILABLE',lambda:self.g.rpc('whoami','a',{}))
        self.hub.online=True
        self.hub.sessions[0]['state']='archived'
        self.assertEqual(self.g.rpc('whoami','a',{}),dict(own,state='archived'))
        self.assertCode('DENIED',lambda:self.g.rpc('list','a',{}))
        self.hub.sessions[0]['state']='retired'
        self.assertEqual(self.g.rpc('whoami','a',{}),{'registered':False,'state':'retired'})

    def test_discovery_validation_and_driver_replacement(self):
        row={'native':'a','display':'customer','workspace':'test'}
        valid={'sessions':[row],'truncated':False}
        invalid=[{},dict(valid,truncated=1),dict(valid,secret='extra'),dict(valid,sessions=[row,row])]
        invalid.append(dict(valid,sessions=[dict(row,native=str(i)) for i in range(101)]))
        for malformed in [None,{},dict(row,native=' a'),dict(row,native=''),dict(row,native='a\nb'),
                          dict(row,native='z'*257),dict(row,workspace=None),dict(row,display='\ud800'),
                          dict(row,display='一'*171),dict(row,body='not allowed')]:
            invalid.append(dict(valid,sessions=[malformed]))
        for bad in invalid:
            with self.subTest(bad=bad):
                self.g.driver_client=lambda *a,**kw:bad
                self.assertCode('INVALID_DISCOVERY',self.g.discover)
        def switch(*a,**kw):
            self.g.rpc('attach_driver',None,dict(port=6404,token='q'*32))
            return valid
        self.g.driver_client=switch
        self.assertCode('DRIVER_CHANGED',self.g.discover)
        self.g.driver_client=lambda *a,**kw:valid
        self.assertEqual(self.g.discover(),valid)
        self.g.driver=None
        self.assertCode('DRIVER_UNAVAILABLE',self.g.discover)
        self.assertFalse(self.hub.calls)
        self.assertEqual(self.g.db.execute('select count(*) from policy').fetchone()[0],0)
        self.assertCode('BAD_OP',lambda:self.g.rpc('discover','a',{}))

    def test_discovery_fresh_and_legacy_driver_support(self):
        calls=[]
        result={'sessions':[],'truncated':False}
        def driver(url,token,data,timeout):
            self.assertTrue(url.endswith('/discover'))
            self.assertEqual(timeout,13)
            calls.append(data)
            if data:
                raise RPCError('INVALID','legacy driver',400)
            return result
        self.g.driver_client=driver
        self.assertEqual(self.g.discover(fresh=False),result)
        self.assertEqual(self.g.discover(fresh=True),result)
        self.assertEqual(self.g.discover(),result)
        self.assertCode('INVALID_REQUEST',lambda:self.g.discover(fresh='true'))
        self.assertEqual(calls,[{'fresh':False},{},{},{}])

    def test_discovery_error_mapping_never_replays_or_leaks_driver_details(self):
        for error,code,status in [
            (TimeoutError('secret'),'DISCOVERY_TIMEOUT',504),
            (TransportTimeout('secret'),'DISCOVERY_TIMEOUT',504),
            (TransportError('secret'),'DRIVER_UNAVAILABLE',503),
            (RPCError('DISCOVERY_TIMEOUT','secret',504),'DISCOVERY_TIMEOUT',504),
            (RPCError('DISCOVERY_UNSUPPORTED','secret',501),'DISCOVERY_UNSUPPORTED',501),
            (RPCError('internal','secret',503),'DISCOVERY_UNAVAILABLE',503),
            (RPCError('UNAUTHORIZED','secret',401),'DISCOVERY_UNAVAILABLE',503),
        ]:
            with self.subTest(code=code):
                calls=[]
                def driver(url,token,data,timeout):
                    calls.append(data)
                    raise error
                self.g.driver_client=driver
                with self.assertRaises(RPCError) as raised:
                    self.g.discover(fresh=False)
                self.assertEqual((raised.exception.code,raised.exception.status),(code,status))
                self.assertNotIn('secret',raised.exception.message)
                self.assertEqual(calls,[{'fresh':False}])
        self.assertEqual(self.hub.calls,[])

if __name__=='__main__': unittest.main()
