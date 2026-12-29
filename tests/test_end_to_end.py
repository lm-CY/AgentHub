"""Black-box AgentHub HTTP acceptance tests.

Run from the repo root: python -m unittest discover -s tests -p test_end_to_end.py -v
Uses real central and gateway subprocesses, disposable OS temp root, dynamically
allocated loopback ports, and two framework types plus a second CDX gateway.
Native drivers are simulated, NOT production Codex/DSH runtime integrations.
"""
from __future__ import annotations
import json
import http.client as http_client
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from e2e_helpers import FakeDriver, Service, command, eventually, get_ports, http
from agenthub.gateway import discovery_token


class StorageHealth(unittest.TestCase):
    def test_health_rejects_service_without_readable_database(self):
        from agenthub import server
        with tempfile.TemporaryDirectory() as root, server.Server(('127.0.0.1',0),server.Handler) as httpd:
            httpd.root = root
            thread=threading.Thread(target=httpd.serve_forever,daemon=True)
            thread.start()
            try:
                self.assertEqual(http(httpd.server_port,'/health',''),
                                 {'ok':False,'error':'DATABASE_BUSY_OR_UNAVAILABLE'})
                command('init','--root',root)
                self.assertTrue(http(httpd.server_port,'/health','')['ok'])
            finally:
                httpd.shutdown()
                thread.join(2)


class AgentHubHTTP(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='agenthub-e2e-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'hub'
        self.hub_port, *ports = get_ports(7)
        self.services = []
        self.drivers = []
        self.addCleanup(self.diagnostics_then_stop)
        command('init','--root',self.root)
        self.g = {}
        for n, prefix, gateway_port, driver_port in zip(('codex1','dsh1','codex2'),('CDX','DSH','CDX'), ports[::2], ports[1::2]):
            conf = self.base / f'{n}.json'
            command('add-instance','--root',self.root,'--name',n,'--prefix',prefix,'--gateway-file',conf,'--hub-port',self.hub_port,'--gateway-port',gateway_port)
            config = json.loads(conf.read_text(encoding='utf-8'))
            self.assertEqual(config['listen_port'], gateway_port)
            driver = FakeDriver(driver_port).start()
            self.drivers.append(driver)
            service = Service(self.base / f'{n}.log','agenthub.gateway','--config',conf)
            self.services.append(service)
            self.g[n] = {'port':gateway_port,'token':config['gateway_token'],'driver':driver,'service':service}
        self.hub = Service(self.base/'hub.log','agenthub.server','--root',self.root,'--port',self.hub_port)
        self.services.append(self.hub)
        self.hub.start()
        eventually(lambda: http(self.hub_port,'/health','').get('ok'), 'central health')
        for n, r in self.g.items():
            r['service'].start()
            self.health(n)
            self.rpc(n, 'attach_driver', None, port=r['driver'].port, token=r['driver'].token)

    def diagnostics_then_stop(self):
        # Expose subprocess logs if there is a failure; do not leak credential files.
        failed = any(test is self for test,_ in (self._outcome.result.failures + self._outcome.result.errors))
        for svc in reversed(self.services):
            svc.stop()
            if failed:
                print(svc.diagnostics())
        for driver in self.drivers:
            driver.stop()

    def health(self, n):
        eventually(lambda: http(self.g[n]['port'],'/health',self.g[n]['token']).get('ok'), f'{n} gateway health')

    def raw(self, n, op, native, **args):
        g = self.g[n]
        return http(g['port'], '/rpc',g['token'],{'op':op,'native':native,'args':args})

    def rpc(self,n,op,native,**args):
        result = self.raw(n,op,native,**args)
        self.assertTrue(result.get('ok'), f'{n} {op}: {result}')
        self.assertIn('result', result)
        return result['result']

    def denied(self,n,op,native,**args):
        result = self.raw(n,op,native,**args)
        self.assertIs(result.get('ok'), False, f'expected denial, got {result}')
        self.assertIn('error',result)
        return result

    def register(self, n, native, display='Agent', workspace='/tmp/same-directory'):
        return self.rpc(n,'register',native,display=display,workspace=workspace)

    def allow(self, a, b):
        command('allow','--root',self.root,a['uid'],b['uid'])

    def messages(self):
        with closing(sqlite3.connect((self.root / 'hub.sqlite3').as_uri()+'?mode=ro',uri=True)) as conn:
            return conn.execute('SELECT id, source, target, state FROM messages ORDER BY id').fetchall()

    def send(self,n,native,target,body,request=None,**more):
        return self.rpc(n,'send',native,to=target,body=body,request_id=request or uuid.uuid4().hex,**more)

    def reply(self,n,native,original,body,request=None):
        return self.rpc(n,'reply',native,ref=original,body=body,request_id=request or uuid.uuid4().hex)

    def delivered(self,n,native,msg_id,from_uid,to_uid,body,reply_to=None):
        driver = self.g[n]['driver']
        attempt = eventually(lambda: next((r for r in driver.snapshot() if r['envelope']['id']==msg_id),None), f'{n} native receipt {msg_id}')
        self.assertEqual(attempt['native'],native)
        env = attempt['envelope']
        for key, value in [('from_uid',from_uid),('to_uid',to_uid),('body',body),('reply_to',reply_to)]:
            self.assertEqual(env.get(key),value, f'delivery envelope {key}')
        return attempt

    def status(self,n,native,ref):
        return self.rpc(n,'status',native,ref=ref)

    def ack(self,n,native,ref):
        def checked():
            receipt = self.status(n,native,ref)
            if receipt.get('persisted') is True:
                return receipt
        receipt = eventually(checked,f'{n} persisted native ack {ref}')
        self.assertEqual(receipt['id'],ref)
        self.assertEqual(receipt['method'],'fake-native-queue')
        self.assertEqual(receipt['wake'],'requested')
        self.assertEqual(receipt['state'],'delivered','native acceptance must be distinguished from agent processing/read/completion')
        return receipt

    def assert_unique_native_receipt(self,n,msg_id):
        records = [r for r in self.g[n]['driver'].snapshot() if r['envelope']['id']==msg_id]
        self.assertEqual(len(records),1, f'expected exactly one native receipt: {msg_id}')

    def test_missed_revoke_regrant_invalidates_old_direct_reply(self):
        a = self.register('codex1','generation-a')
        b = self.register('codex1','generation-b')
        self.allow(a,b)
        msg = self.send('codex1','generation-a',b['uid'],'pre-revoke direct')
        self.delivered('codex1','generation-b',msg['id'],a['uid'],b['uid'],'pre-revoke direct')
        self.ack('codex1','generation-a',msg['id'])
        # No gateway can observe the revoke before regrant. Central admin operates
        # on the disposable database, not through the running HTTP process.
        self.hub.stop()
        command('revoke','--root',self.root,a['uid'],b['uid'])
        self.allow(a,b)
        self.hub.start()
        eventually(lambda: http(self.hub_port,'/health','').get('ok'), 'central after missed revoke/regrant')
        self.rpc('codex1','list','generation-a')
        self.denied('codex1','reply','generation-b',ref=msg['id'],body='stale reply right',request_id='stale-generation')
        fresh = self.send('codex1','generation-a',b['uid'],'post-regrant direct')
        self.delivered('codex1','generation-b',fresh['id'],a['uid'],b['uid'],'post-regrant direct')
        reply = self.reply('codex1','generation-b',fresh['id'],'fresh reply right')
        self.delivered('codex1','generation-a',reply['id'],b['uid'],a['uid'],'fresh reply right',fresh['id'])
        self.assertEqual(self.messages(),[])

    def test_slow_receiver_does_not_block_other_native_target(self):
        source = self.register('codex1','parallel-source')
        slow = self.register('dsh1','slow-receiver')
        fast = self.register('dsh1','fast-receiver')
        self.allow(source,slow)
        self.allow(source,fast)
        driver = self.g['dsh1']['driver']
        gate = threading.Event()
        with driver.lock:
            driver.hold_native['slow-receiver'] = gate
        try:
            slow_msg = self.send('codex1','parallel-source',slow['uid'],'blocked target')
            eventually(lambda: any(x['envelope']['id']==slow_msg['id'] for x in driver.attempts),'slow callback began')
            fast_msg = self.send('codex1','parallel-source',fast['uid'],'independent target')
            eventually(lambda: any(x['envelope']['id']==fast_msg['id'] for x in driver.snapshot()),'fast callback while slow blocked',timeout=4)
            self.assertFalse(any(x['envelope']['id']==slow_msg['id'] for x in driver.snapshot()), 'fast callback must truly overlap outstanding slow callback')
            self.ack('codex1','parallel-source',fast_msg['id'])
        finally:
            gate.set()
        self.delivered('dsh1','slow-receiver',slow_msg['id'],source['uid'],slow['uid'],'blocked target')
        self.ack('codex1','parallel-source',slow_msg['id'])

    def test_full_flow(self):
        self.assertEqual(self.rpc('codex1','whoami','cx-e2e-0'),{'registered':False})
        for op in ('list','status','reply','send'):
            denied=self.denied('codex1',op,'cx-e2e-0')
            self.assertEqual(denied['error'],'NOT_REGISTERED')
            self.assertIn('注册',denied['message'])
        self.assertEqual(json.loads(command('directory','--root',self.root)),[])
        c = [self.register('codex1',f'cx-e2e-{i}') for i in range(5)]
        d = [self.register('dsh1',f'ds-e2e-{i}') for i in range(5)]
        # Same native ID on two distinct Codex instances must remain distinct.
        c2 = self.register('codex2','cx-e2e-0')
        all_sessions = c+d+[c2]
        self.assertEqual(len({s['uid'] for s in all_sessions}),11)
        self.assertEqual(len({s['short'] for s in all_sessions}),11)
        self.assertTrue(all(s['short'].startswith('CDX-') for s in c+[c2]))
        self.assertTrue(all(s['short'].startswith('DSH-') for s in d))
        self.assertTrue(all(s['display']=='Agent' and s['workspace']=='/tmp/same-directory' for s in all_sessions))
        for a,b in [(c[0],c[1]),(d[0],d[1]),(c[0],d[0]),(d[2],c[2]),(c[0],c2),(c2,c[0])]:
            self.allow(a,b)
        renamed = self.register('codex1','cx-e2e-0',display='Renamed')
        self.assertEqual((renamed['uid'],renamed['short']),(c[0]['uid'],c[0]['short']))
        self.assertEqual(renamed['display'],'Renamed')
        who=self.rpc('codex1','whoami','cx-e2e-0')
        self.assertEqual(who['uid'],c[0]['uid'])
        self.assertTrue(who['registered'])
        self.assertEqual(who['display'],'Renamed')
        self.assertNotIn('native',who)
        fork = self.register('codex1','cx-e2e-fork',display='Renamed')
        self.assertNotEqual(fork['uid'],c[0]['uid'])
        self.denied('codex1','send','cx-e2e-fork',to=d[0]['uid'],body='fork inherits?',request_id='fork-denied')
        self.denied('codex1','send','cx-e2e-0',to=d[4]['uid'],body='unauthorized',request_id='forbidden')
        self.denied('codex1','send','cx-e2e-2',to=c[0]['uid'],body='unauthorized',request_id='forbidden-direct')
        self.denied('dsh1','send','ds-e2e-0',to=c[0]['uid'],body='unsolicited reverse denied',request_id='reverse-denied')
        self.denied('codex1','send','cx-e2e-1',to=c[0]['uid'],body='unsolicited local reverse denied',request_id='reverse-local-denied')
        self.assertEqual(self.messages(),[])
        before = [len(x.snapshot()) for x in self.drivers]
        self.assertEqual(before,[0,0,0])
        self.denied('codex1','send','cx-e2e-4',to=d[0]['uid'],body='pretending',request_id='spoof',**{'from':c[0]['uid']})
        self.assertEqual(self.messages(),[])
        # Cross-gateway token is not a source gateway credential.
        wrong = http(self.g['codex1']['port'],'/rpc',self.g['dsh1']['token'],{'op':'list','native':'cx-e2e-0','args':{}})
        self.assertFalse(wrong.get('ok'))
        # Refresh authorized listing/cache before central outage.
        listing = self.rpc('codex1','list','cx-e2e-0')
        dlisting = self.rpc('dsh1','list','ds-e2e-0')
        self.assertEqual({s['uid'] for s in listing},{c[0]['uid'],c[1]['uid'],d[0]['uid'],c2['uid']})
        self.assertEqual({s['uid'] for s in dlisting},{d[0]['uid'],d[1]['uid']})
        self.assertTrue(all('native' not in s for s in listing+dlisting), 'directory must not expose native IDs')
        self.hub.stop()
        s1 = self.send('codex1','cx-e2e-0',c[1]['short'],'direct CODEx during hub offline',request='c-direct')
        s2 = self.send('dsh1','ds-e2e-0',d[1]['short'],'direct DSH during hub offline',request='d-direct')
        self.delivered('codex1','cx-e2e-1',s1['id'],c[0]['uid'],c[1]['uid'],'direct CODEx during hub offline')
        self.delivered('dsh1','ds-e2e-1',s2['id'],d[0]['uid'],d[1]['uid'],'direct DSH during hub offline')
        self.assertIs(self.ack('codex1','cx-e2e-0',s1['id'])['reply_received'],False)
        self.assertIs(self.ack('dsh1','ds-e2e-0',s2['id'])['reply_received'],False)
        self.assertEqual(self.messages(),[],'same-instance direct traffic must never be stored centrally')
        r1 = self.reply('codex1','cx-e2e-1',s1['id'],'direct reply 1')
        r2 = self.reply('dsh1','ds-e2e-1',s2['id'],'direct reply 2')
        self.delivered('codex1','cx-e2e-0',r1['id'],c[1]['uid'],c[0]['uid'],'direct reply 1',s1['id'])
        self.delivered('dsh1','ds-e2e-0',r2['id'],d[1]['uid'],d[0]['uid'],'direct reply 2',s2['id'])
        self.assertIs(self.status('codex1','cx-e2e-0',s1['id'])['reply_received'], True)
        self.assertIs(self.status('dsh1','ds-e2e-0',s2['id'])['reply_received'], True)
        self.denied('codex1','reply','cx-e2e-1',ref=s1['id'],body='second reply denied',request_id='second-direct-reply')
        self.assertEqual(self.messages(),[])
        self.hub.start()
        eventually(lambda: http(self.hub_port,'/health','').get('ok'), 'central recovered')
        # Opposite peer gateway down: central persists exact origin message; then both restart.
        self.g['dsh1']['service'].stop()
        cross1 = self.send('codex1','cx-e2e-0',d[0]['uid'],'cross CDX to DSH',request='cross-one')
        self.assertIsNot(cross1.get('persisted'),True, 'broker acceptance is not native persistence')
        self.assertEqual(len(self.messages()),1)
        self.assertEqual(self.messages()[0][:3],(cross1['id'],c[0]['uid'],d[0]['uid']))
        self.hub.stop(); self.hub.start()
        eventually(lambda: http(self.hub_port,'/health','').get('ok'), 'central durable restart')
        self.g['dsh1']['service'].start(); self.health('dsh1')
        self.rpc('dsh1','attach_driver',None,port=self.g['dsh1']['driver'].port,token=self.g['dsh1']['driver'].token)
        self.delivered('dsh1','ds-e2e-0',cross1['id'],c[0]['uid'],d[0]['uid'],'cross CDX to DSH')
        self.assertIs(self.ack('codex1','cx-e2e-0',cross1['id'])['reply_received'], False)
        self.g['codex1']['service'].stop()
        cross2 = self.reply('dsh1','ds-e2e-0',cross1['id'],'cross DSH reply to CDX',request='cross-two')
        self.assertIsNot(cross2.get('persisted'),True)
        self.assertNotEqual(cross1['id'],cross2['id'])
        reverse = self.send('dsh1','ds-e2e-2',c[2]['uid'],'independent DSH to CDX')
        self.assertIsNot(reverse.get('persisted'),True)
        self.g['codex1']['service'].start(); self.health('codex1')
        self.rpc('codex1','attach_driver',None,port=self.g['codex1']['driver'].port,token=self.g['codex1']['driver'].token)
        self.delivered('codex1','cx-e2e-0',cross2['id'],d[0]['uid'],c[0]['uid'],'cross DSH reply to CDX',cross1['id'])
        self.ack('dsh1','ds-e2e-0',cross2['id'])
        self.assertTrue(self.status('codex1','cx-e2e-0',cross1['id'])['reply_received'], 'actual delivered reply is distinct from mere queue ack')
        self.delivered('codex1','cx-e2e-2',reverse['id'],d[2]['uid'],c[2]['uid'],'independent DSH to CDX')
        self.ack('dsh1','ds-e2e-2',reverse['id'])
        self.denied('dsh1','reply','ds-e2e-0',ref=cross1['id'],body='duplicate reply denied',request_id='second-cross-reply')
        # Exact idempotency replay: no duplicate native delivery and same ID.
        again = self.send('codex1','cx-e2e-0',d[0]['uid'],'cross CDX to DSH',request='cross-one')
        self.assertEqual(again['id'],cross1['id'])
        self.assert_unique_native_receipt('dsh1',cross1['id'])
        self.assert_unique_native_receipt('codex1',cross2['id'])
        # Cross-instance same framework routes to the distinct gateway, not local native ID.
        same_framework = self.send('codex1','cx-e2e-0',c2['uid'],'separate CDX instance')
        self.delivered('codex2','cx-e2e-0',same_framework['id'],c[0]['uid'],c2['uid'],'separate CDX instance')
        self.ack('codex1','cx-e2e-0',same_framework['id'])
        # A confirmed not-sent handoff is retried once, without minting a second ID.
        with self.g['dsh1']['driver'].lock:
            self.g['dsh1']['driver'].outcomes.append('not_sent')
        retry = self.send('codex1','cx-e2e-0',d[0]['uid'],'safe retry')
        self.delivered('dsh1','ds-e2e-0',retry['id'],c[0]['uid'],d[0]['uid'],'safe retry')
        self.ack('codex1','cx-e2e-0',retry['id'])
        attempts = [a for a in self.g['dsh1']['driver'].attempts if a['envelope']['id']==retry['id']]
        self.assertEqual(len(attempts),2)
        self.assert_unique_native_receipt('dsh1',retry['id'])
        # Native uncertainty must not imply confirmed persistence or silently retry.
        with self.g['dsh1']['driver'].lock:
            self.g['dsh1']['driver'].outcomes.append('uncertain')
        uncertain = self.send('codex1','cx-e2e-0',d[0]['uid'],'ambiguous native response')
        self.delivered('dsh1','ds-e2e-0',uncertain['id'],c[0]['uid'],d[0]['uid'],'ambiguous native response')
        def is_uncertain():
            status = self.status('codex1','cx-e2e-0',uncertain['id'])
            return status if 'uncertain' in status['state'] else None
        status = eventually(is_uncertain,'ambiguous native outcome')
        self.assertIsNot(status.get('persisted'),True)
        time.sleep(2)
        self.assert_unique_native_receipt('dsh1',uncertain['id'])
        print('PASS: identities, directed grants, unauthorized/spoof rejected, four flows, central outage direct, peer outage/restarts, idempotency, instance isolation, truthful ack/uncertainty; native endpoints SIMULATED')

class OperatorDiscoveryHTTP(unittest.TestCase):
    def test_separate_auth_and_on_demand_candidates(self):
        """A standalone gateway discovers only when requested, without a hub or any grant."""
        with tempfile.TemporaryDirectory(prefix='agenthub-operator-') as tmp:
            base = Path(tmp)
            port,hub_port = get_ports(2)
            config = dict(instance_id='isolated', prefix='TST',
                          hub_url=f'http://127.0.0.1:{hub_port}',listen_port=port,
                          gateway_token=secrets.token_urlsafe(32),instance_token=secrets.token_urlsafe(32),
                          state_dir=str(base/'state'))
            cfg = base/'standalone.json'
            cfg.write_text(json.dumps(config),encoding='utf-8')
            operator = discovery_token(config['instance_token'])
            driver_key = secrets.token_urlsafe(32)
            calls = []
            result = {'sessions':[{'native':'one','display':'同名','workspace':'test'},
                                  {'native':'two','display':'同名','workspace':'test'}],'truncated':True}
            class Driver(BaseHTTPRequestHandler):
                failure = None
                def log_message(self,*args): pass
                def do_GET(self):
                    self.reply({'ready':True})
                def do_POST(self):
                    if self.path!='/discover' or self.headers.get('Authorization')!='Bearer '+driver_key:
                        self.send_error(401);return
                    body=json.loads(self.rfile.read(int(self.headers.get('Content-Length'))))
                    calls.append(body)
                    if self.failure is not None:
                        status,code=self.failure
                        payload=json.dumps({'ok':False,'error':code,'message':'secret host context'}).encode()
                        self.send_response(status)
                        self.send_header('Content-Length',str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload)
                        return
                    self.reply(result)
                def reply(self,data):
                    payload=json.dumps({'ok':True,'result':data}).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Length',str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
            path='/operator/discover'
            with ThreadingHTTPServer(('127.0.0.1',0),Driver) as server:
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                service=Service(base/'gateway.log','agenthub.gateway','--config',cfg).start()
                try:
                    eventually(lambda:http(port,'/health','',timeout=.3)['ok'],'gateway online')
                    response=http(port,'/rpc',config['gateway_token'],{
                        'op':'attach_driver','native':None,
                        'args':{'port':server.server_port,'token':driver_key}})
                    self.assertTrue(response['ok'])
                    for key in (config['gateway_token'],config['instance_token'],driver_key,
                                discovery_token(secrets.token_urlsafe(32))):
                        self.assertEqual(http(port,path,key,{})['error'],'UNAUTHORIZED')
                    self.assertEqual(http(port,'/rpc',operator,{})['error'],'UNAUTHORIZED')
                    self.assertEqual(http(port,path,operator,{'native':'one'})['error'],'INVALID_REQUEST')
                    for option in (1,None,'false'):
                        self.assertEqual(http(port,path,operator,{'fresh':option})['error'],'INVALID_REQUEST')
                    for extra in ({'Origin':'null'},{'Host':'not-local.invalid'}):
                        with closing(http_client.HTTPConnection('127.0.0.1',port,timeout=3)) as conn:
                            conn.request('POST',path,b'{}',{'Authorization':'Bearer '+operator,
                                         'Content-Type':'application/json',**extra})
                            self.assertEqual(conn.getresponse().status,403)
                    self.assertEqual(calls,[])
                    self.assertEqual(http(port,path,operator,{}),{'ok':True,'result':result})
                    self.assertEqual(http(port,path,operator,{'fresh':False}),{'ok':True,'result':result})
                    self.assertEqual(http(port,path,operator,{'fresh':True}),{'ok':True,'result':result})
                    self.assertEqual(calls,[{},{'fresh':False},{}])
                    Driver.failure=(504,'DISCOVERY_TIMEOUT')
                    with closing(http_client.HTTPConnection('127.0.0.1',port,timeout=3)) as conn:
                        conn.request('POST',path,b'{}',{'Authorization':'Bearer '+operator,
                                                       'Content-Type':'application/json'})
                        error=conn.getresponse()
                        self.assertEqual(error.status,504)
                        data=json.load(error)
                        self.assertEqual(data['error'],'DISCOVERY_TIMEOUT')
                        self.assertNotIn('secret',data['message'])
                    Driver.failure=None
                    self.assertEqual(http(port,path,operator,{}),{'ok':True,'result':result})
                    self.assertEqual(calls[-2:],[{},{}])
                    with closing(sqlite3.connect(base/'state'/'gateway.sqlite')) as conn:
                        for table in ('policy','outbound_keys','direct'):
                            self.assertEqual(conn.execute('SELECT count(*) FROM '+table).fetchone()[0],0)
                finally:
                    service.stop()
                    server.shutdown()
                    thread.join(2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
