"""Address book tests: synthetic inventory only, no real profiles or UI sessions."""
import contextlib
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from agenthub import console, gateway, store as st


class OperatorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        st.initialize(self.root)
        with contextlib.closing(st.connection(self.root)) as db, st.transaction(db):
            self.first, token = st.add_instance(db, '设备', 'CDX')
            self.second, _ = st.add_instance(db, '设备', 'DSH')
        self.cfg = self.root / 'gateway.json'
        self.cfg.write_text(json.dumps(dict(instance_id=self.first,instance_token=token,listen_port=23456)))
        self.book = console.AddressBook(self.root, [self.cfg])
        self.items = [dict(native='same-dir-1',display='同名',workspace='同目录'),
                      dict(native='same-dir-2',display='同名',workspace='同目录')]
        patcher = patch.object(gateway,'http_json',return_value=dict(sessions=self.items,truncated=False))
        self.mock = patcher.start()
        self.addCleanup(patcher.stop)

    def bad(self, code, fn, *args):
        with self.assertRaises(st.Fault) as err:
            fn(*args)
        self.assertEqual(err.exception.code,code)

    def choose(self):
        page = self.book.discover(self.first)
        return [dict(instance=self.first,native=s['native'],ticket=s['ticket'],name=s['display'],
                     expires=page['expires']) for s in page['sessions']]

    def edit(self, action, **values):
        return self.book.dispatch(action,dict(version=self.book.directory()['version'],**values))

    def test_only_user_selected_identity_registered(self):
        self.assertEqual(self.book.directory()['sessions'],[])
        self.mock.assert_not_called()
        a,b = self.choose()
        self.assertEqual(self.mock.call_count,1)
        self.assertEqual(self.book.directory()['sessions'],[])
        row = self.book.register(b)
        self.assertEqual(self.mock.call_count,2)
        self.assertEqual(row['native'],'same-dir-2')
        self.assertEqual(self.book.directory()['grants'],[])
        self.assertEqual(self.book.directory()['sessions'],[row])
        self.bad('ALREADY_REGISTERED',self.book.register,dict(b,name='冒名改写'))
        self.assertEqual([r['native'] for r in self.choose()],[a['native']])
        self.assertEqual(self.book.directory()['sessions'][0]['display'],'同名')

    def test_no_registration_without_live_verified_choice(self):
        a,b=self.choose()
        for d in [dict(a,ticket=b['ticket']),dict(a,expires=int(time.time())-1),
                  dict(a,native='forged'),dict(a,native=b['native'])]:
            self.bad('STALE_SELECTION',self.book.register,d)
        self.bad('NO_GATEWAY',self.book.register,dict(a,instance=self.second))
        self.bad('INVALID',self.book.register,dict(a,workspace='fake'))
        self.bad('INVALID',self.book.register,dict(a,name='   '))
        self.items[0]['workspace']='已移动'
        self.bad('STALE_SELECTION',self.book.register,a)
        self.items.pop(0)
        self.bad('STALE_SELECTION',self.book.register,a)
        self.mock.side_effect=gateway.TransportError()
        self.bad('GATEWAY_UNAVAILABLE',self.book.register,a)
        self.assertEqual(self.book.directory()['sessions'],[])

    def test_preview_opt_in_and_fresh_registration(self):
        self.book.dispatch('discover',{'instance':self.first})
        self.assertEqual(self.mock.call_args.args[2],{})
        page=self.book.dispatch('discover',{'instance':self.first,'fresh':False})
        self.assertEqual(self.mock.call_args.args[2],{'fresh':False})
        self.assertEqual(self.mock.call_args.kwargs['timeout'],16)
        first=page['sessions'][0]
        payload=dict(name='test',native=first['native'],instance=self.first,
                     ticket=first['ticket'],expires=page['expires'])
        self.bad('INVALID',self.book.register,dict(payload,fresh=False))
        self.mock.side_effect=gateway.RPCError('DISCOVERY_TIMEOUT','DO NOT LOG',504)
        self.bad('DISCOVERY_TIMEOUT',self.book.register,payload)
        self.assertEqual(self.mock.call_args.args[2],{})
        self.assertEqual(self.book.directory()['sessions'],[])
        self.mock.side_effect=None
        self.book.dispatch('discover',{'instance':self.first,'fresh':True})
        self.assertEqual(self.mock.call_args.args[2],{})
        self.book.register(payload)
        self.assertEqual(self.mock.call_args.args[2],{})
        self.assertEqual(self.mock.call_count,5)

    def test_discover_request_rejects_non_bool_or_unexpected_args(self):
        for extra in ({'fresh':1},{'fresh':None},{'fresh':'false'},{'host':'malicious'}):
            self.bad('INVALID',self.book.dispatch,'discover',dict(extra,instance=self.first))
        self.mock.assert_not_called()

    def test_console_discovery_errors_are_safe_and_specific(self):
        for error,code,status in [
            (gateway.TransportTimeout(),'DISCOVERY_TIMEOUT',504),
            (gateway.TransportError(),'GATEWAY_UNAVAILABLE',503),
            (gateway.RPCError('DRIVER_UNAVAILABLE','secret',503),'DRIVER_UNAVAILABLE',503),
            (gateway.RPCError('DISCOVERY_UNAVAILABLE','secret',503),'DISCOVERY_UNAVAILABLE',503),
            (gateway.RPCError('DRIVER_CHANGED','secret',409),'DRIVER_CHANGED',409),
            (gateway.RPCError('UNEXPECTED','secret',502),'DISCOVERY_FAILED',503),
        ]:
            with self.subTest(code=code):
                self.mock.side_effect=error
                with self.assertRaises(st.Fault) as raised:
                    self.book.discover(self.first,fresh=False)
                self.assertEqual((raised.exception.code,raised.exception.status),(code,status))
                self.assertNotIn('secret',str(raised.exception))
        self.assertEqual(self.mock.call_count,6)

    def test_old_gateway_preview_falls_back_only_for_rejected_option(self):
        self.mock.side_effect=[gateway.RPCError('INVALID_REQUEST','old gateway',400),
                               {'sessions':self.items,'truncated':False}]
        self.assertEqual(len(self.book.discover(self.first,fresh=False)['sessions']),2)
        self.assertEqual([c.args[2] for c in self.mock.call_args_list],[{'fresh':False},{}])

    def test_reject_duplicate_identity_and_unexpected_data(self):
        self.items[1]['native']=self.items[0]['native']
        self.bad('BAD_DIRECTORY',self.choose)
        self.items[0]['body']='never expose'
        self.bad('INVALID',self.choose)

    def test_reject_gateway_from_other_hub(self):
        wrong=self.root / 'wrong'
        wrong.write_text(json.dumps(dict(instance_id=self.first,instance_token='other',listen_port=23456)))
        self.bad('WRONG_GATEWAY',console.AddressBook,self.root,[wrong])
        self.bad('WRONG_GATEWAY',console.AddressBook,self.root,[self.cfg,self.cfg])

    def test_grants_rename_revoke_retire_and_stale_directory(self):
        x,y=self.choose()
        a,b=map(self.book.register,[x,y])
        pair=dict(uid=a['uid'],other=b['uid'],outgoing=True,incoming=False)
        v=self.book.directory()['version']
        self.edit('pair',**pair)
        self.bad('STALE_DIRECTORY',self.book.dispatch,'pair',dict(pair,version=v))
        self.edit('rename',uid=a['uid'],name='改名')
        d=self.book.directory()
        self.assertEqual(d['grants'],[[a['uid'],b['uid']]])
        self.assertIn(dict(a,display='改名'),d['sessions'])
        self.edit('pair',**dict(pair,incoming=True))
        self.assertEqual(len(self.book.directory()['grants']),2)
        self.edit('pair',**dict(pair,outgoing=False,incoming=True))
        self.assertEqual(self.book.directory()['grants'],[[b['uid'],a['uid']]])
        self.edit('state',uid=a['uid'],state='archived',confirm='')
        self.bad('BAD_UID',self.edit_pair,pair)
        self.edit('state',uid=a['uid'],state='active',confirm='')
        change=dict(uid=a['uid'],state='retired',confirm=a['short'])
        self.bad('CONFIRM_REQUIRED',self.edit_state,dict(change,confirm=b['short']))
        self.edit_state(change)
        self.assertEqual(self.book.directory()['grants'],[])
        self.assertEqual(self.choose(),[])
        self.bad('ALREADY_REGISTERED',self.book.register,x)
        self.bad('STALE_DIRECTORY',self.edit_state,dict(change,state='active'))

    def edit_pair(self, pair):
        self.edit('pair',**pair)

    def edit_state(self, state):
        self.edit('state',**state)

    def test_atomic_pair_change(self):
        a,b=map(self.book.register,self.choose())
        self.bad('INVALID',self.edit_pair,dict(uid=a['uid'],other=b['uid'],outgoing=True,incoming=1))
        self.assertEqual(self.book.directory()['grants'],[])

    def test_ui_only_serves_approved_files_and_authenticated_requests(self):
        with console.make_server(self.book) as srv:
            thread=threading.Thread(target=srv.serve_forever,daemon=True)
            thread.start()
            try:
                def request(path,method='POST',**overrides):
                    headers={'Host':srv.host,'Authorization':srv.auth.decode(),
                             'Origin':'http://'+srv.host,'Content-Type':'application/json'}
                    headers.update(overrides)
                    with contextlib.closing(http.client.HTTPConnection(*srv.server_address,timeout=3)) as conn:
                        conn.request(method,path,body=b'{}' if method=='POST' else None,headers=headers)
                        response=conn.getresponse()
                        self.assertEqual(response.headers['Cache-Control'],'no-store')
                        return response.status,response.read()
                for name in ['/','/ui.css','/ui.js']:
                    code,data=request(name,'GET',Authorization='')
                    self.assertEqual(code,200)
                    self.assertNotIn(srv.auth,data)
                self.assertEqual(request('/admin.json','GET')[0],404)
                for override in [dict(Host='invalid.local'),dict(Origin='null'),dict(Authorization='')]:
                    self.assertEqual(request('/api/directory',**override)[0],403)
                status,data=request('/api/directory')
                self.assertEqual(status,200)
                self.assertNotIn(b'credential',data)
                self.assertNotIn(b'token',data)
                self.assertEqual(request('/api/arbitrary')[0],404)
                self.mock.assert_not_called()
            finally:
                srv.shutdown()
                thread.join(2)
