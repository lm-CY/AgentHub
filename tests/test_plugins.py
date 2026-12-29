"""Manifest v1 contract against a real SQLite hub and the local Node SDK."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from agenthub import core, plugins, store as st
from agenthub.console import AddressBook
from agenthub.gateway import Gateway, RPCError
from e2e_helpers import Service, command, get_ports, eventually, http


class Plugins(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base/'hub'
        st.initialize(self.root)
        self.db = st.connection(self.root)
        self.addCleanup(self.db.close)
        with st.transaction(self.db):
            self.a, self.ak = st.add_instance(self.db, 'One', 'LAB')
            self.b, self.bk = st.add_instance(self.db, 'Two', 'DSH')
            plugins.bind_db(self.db, self.b, plugins.builtin('dsh'))
        self.epochs = {k:core.dispatch(self.db,k,'join',{})['epoch'] for k in [self.ak,self.bk]}
        self.plugin = dict(plugins.builtin('generic'), id='example', name='Example', prefix='LAB')

    def call(self, op, key=None, **args):
        key = key or self.ak
        return core.dispatch(self.db,key,op,dict(epoch=self.epochs[key],**args))

    def reject(self, code, fn, *args, **kwargs):
        with self.assertRaises((st.Fault,RPCError)) as error:
            fn(*args,**kwargs)
        self.assertEqual(code,error.exception.code)

    def users(self):
        a=self.call('register',native='A',display='Alice')['uid']
        b=self.call('register',self.bk,native='B',display='Bob')['uid']
        with st.transaction(self.db):
            for src,dst in [(a,b),(b,a)]:
                st.grant(self.db,src,dst,True,time.time())
        return a,b

    def test_pin_only_this_gateway_without_grants_or_sessions(self):
        self.assertIsNone(self.call('plugin_info')['plugin'])
        r=self.call('plugin_register',manifest=self.plugin)
        self.assertEqual(r['instance_id'],self.a)
        self.assertEqual(self.call('plugin_register',manifest=self.plugin),r)
        self.assertEqual(plugins.lookup(self.root,self.a),self.plugin)
        self.assertEqual(st.scalar(self.db,'SELECT count(*) FROM sessions'),0)
        self.assertEqual(st.scalar(self.db,'SELECT count(*) FROM grants'),0)
        self.reject('PLUGIN_APPROVAL_REQUIRED',self.call,'plugin_register',
                    manifest=dict(self.plugin,version='1.0.1'))
        self.reject('PLUGIN_ID_MISMATCH',plugins.bind,self.root,self.a,dict(self.plugin,id='other'))
        self.reject('PLUGIN_PREFIX_MISMATCH',self.call,'plugin_register',manifest=plugins.builtin('codex'))
        self.reject('INVALID',self.call,'plugin_register',manifest=self.plugin,instance=self.b)
        self.assertEqual(plugins.lookup(self.root,self.b),plugins.builtin('dsh'))

    def test_invalid_declarations_do_not_become_code(self):
        for patch in [dict(protocol=True),dict(protocol=2),dict(id='../other'),dict(name='bad\nlabel'),
                      dict(receiver='command'),dict(command='ignored'),dict(entry='/tmp/p.js'),
                      dict(version='vnext'),dict(capabilities={})]:
            self.reject('INVALID_PLUGIN',self.call,'plugin_register',manifest={**self.plugin,**patch})
        for patch in [dict(send=1),dict(wake=True),dict(identity=False),dict(steer=True),
                      dict(unknown=True),dict(receive=True),dict(discovery=True)]:
            caps=dict(self.plugin['capabilities'],**patch)
            self.reject('INVALID_PLUGIN',self.call,'plugin_register',manifest=dict(self.plugin,capabilities=caps))
        f=self.base/'manifest.json'
        f.write_text('{"name":"A","name":"B"}')
        with self.assertRaisesRegex(ValueError,'Duplicate'): plugins.load(f)
        self.assertIsNone(plugins.lookup(self.root,self.a))

    def test_old_database_legacy_sessions_and_approval(self):
        self.db.execute('DROP TABLE plugin_bindings')
        with st.connection(self.root) as reopened:
            self.assertIsNone(plugins.get(reopened,self.a))
        reopened.close()
        user,peer=self.users()
        self.reject('PLUGIN_APPROVAL_REQUIRED',self.call,'plugin_register',manifest=self.plugin)
        plugins.bind(self.root,self.a,self.plugin)
        self.assertTrue(st.active_pair(self.db,user,peer))
        self.assertEqual(self.call('register',native='A',display='Alice')['uid'],user)
        self.assertEqual(AddressBook(self.root).directory()['instances'][0]['plugin'],self.plugin)

    def test_resource_only_enforced_both_directions(self):
        self.call('plugin_register',manifest=self.plugin)
        a,b=self.users()
        self.reject('PLUGIN_UNSUPPORTED',self.call,'send',native='A',to=b,body='x',request_id='out')
        self.reject('PLUGIN_UNSUPPORTED',self.call,'send',self.bk,native='B',to=a,body='x',request_id='in')
        self.assertEqual(st.scalar(self.db,'SELECT count(*) FROM messages'),0)
        self.assertIn(self.a,self.call('snapshot',self.bk)['no_receive'])
        self.reject('PLUGIN_UNSUPPORTED',AddressBook(self.root).discover,self.a)
        self.reject('PLUGIN_UNSUPPORTED',self.call,'resource',native='A',data=dict(action='acquire',wake=True))
        ticket=self.call('resource',native='A',data=dict(action='post',name='test',purpose='build',request_id='r'))
        self.assertEqual(ticket['lease']['kind'],'temporary')
        restricted=dict(self.plugin,capabilities=dict(self.plugin['capabilities'],resources=False))
        self.reject('PLUGIN_BUSY',plugins.bind,self.root,self.a,restricted)
        self.call('resource',native='A',data=dict(action='release',lease_id=ticket['lease']['id'],request_id='e'))
        plugins.bind(self.root,self.a,restricted)
        self.reject('PLUGIN_UNSUPPORTED',self.call,'resource',native='A',data=dict(action='status'))

    def test_gateway_rejects_forged_receiver_and_discovery(self):
        def hub(url,token,msg,**kwargs):
            return core.dispatch(self.db,token,msg['op'],msg['args'])
        g=Gateway(dict(instance_id=self.a,instance_token=self.ak,gateway_token='G'*32,
                       state_dir=str(self.base/'state'),hub_url='http://127.0.0.1:45678',
                       prefix='LAB',listen_port=45679),hub_client=hub)
        try:
            g.rpc('plugin_register',None,dict(manifest=self.plugin))
            self.reject('PLUGIN_UNSUPPORTED',g.rpc,'attach_driver',None,dict(port=45680,token='d'*32))
            self.reject('PLUGIN_UNSUPPORTED',g.discover)
            self.assertIsNone(g.driver)
        finally:
            g.close()
        from agenthub.gateway import TransportError
        def offline(*args,**kwargs):raise TransportError()
        restarted=Gateway(dict(instance_id=self.a,instance_token=self.ak,gateway_token='G'*32,
                          state_dir=str(self.base/'state'),hub_url='http://127.0.0.1:45678',
                          prefix='LAB',listen_port=45679),hub_client=offline)
        self.addCleanup(restarted.close)
        self.reject('PLUGIN_UNSUPPORTED',restarted.rpc,'attach_driver',None,dict(port=45680,token='d'*32))
        self.reject('PLUGIN_UNSUPPORTED',restarted.discover)

    def test_queue_only_destination_and_offline_policy(self):
        q=dict(plugins.builtin('codex'),id='lab',prefix='LAB')
        plugins.bind(self.root,self.a,q)
        a,b=self.users()
        self.reject('PLUGIN_UNSUPPORTED',self.call,'send',self.bk,native='B',to=a,
                    body='x',mode='steer',request_id='r')
        self.assertEqual(self.call('send',self.bk,native='B',to=a,body='x',mode='queue',
                                  request_id='q')['state'],'waiting_peer')
        self.reject('PLUGIN_BUSY',plugins.bind,self.root,self.a,dict(self.plugin,id='lab'))
        def hub(url,token,msg,**kwargs):
            return core.dispatch(self.db,token,msg['op'],msg['args'])
        g=Gateway(dict(instance_id=self.a,instance_token=self.ak,gateway_token='G'*32,
                       state_dir=str(self.base/'state'),hub_url='http://127.0.0.1:45678',
                       prefix='LAB',listen_port=45679),hub_client=hub)
        self.addCleanup(g.close)
        self.reject('INVALID',g.rpc,'plugin_register','A',dict(manifest=q))
        self.assertEqual(g.rpc('plugin_info',None,{})['plugin'],q)
        c=g.rpc('register','C',dict(display='Carol'))['uid']
        with st.transaction(self.db):st.grant(self.db,a,c,True,time.time())
        g.policy()
        from agenthub.gateway import TransportError
        def offline(*args,**kwargs):raise TransportError()
        g.hub_client=offline
        self.reject('PLUGIN_UNSUPPORTED',g.rpc,'send','A',dict(to=c,body='x',mode='steer',request_id='q2'))

    @unittest.skipUnless(shutil.which('node'),'Node.js unavailable')
    def test_node_plugin_onboarding_and_real_gateway(self):
        hp,gp=get_ports(2)
        cfg,client=self.base/'adapter.json',self.base/'client.json'
        command('add-instance','--root',self.root,'--name','New host','--prefix','NEW',
                '--hub-port',hp,'--gateway-port',gp,'--gateway-file',cfg)
        command('export-client','--root',self.root,'--gateway-file',cfg,'--client-file',client)
        for port,module,args in [(hp,'server',['--root',self.root,'--port',hp]),(gp,'gateway',['--config',cfg])]:
            service=Service(self.base/(module+'.log'),'agenthub.'+module,*args).start()
            self.addCleanup(service.stop)
            eventually(lambda:http(port,'/health','').get('ok'),module)
        setup="""
import assert from 'node:assert/strict';
import {registerPlugin} from './adapters/plugin.mjs';
const manifest={protocol:1,id:'new-host',name:'Example',version:'1.0.0',prefix:'NEW',
 receiver:'host',capabilities:{identity:true,send:true,receive:true,discovery:false,
 steer:false,resources:true,wake:false}};
await assert.rejects(registerPlugin({manifest}),/callbacks/);
const seen=[];
const options={manifest,deliver:async (id,e)=>{
  seen.push([id,e.body]);
  return {outcome:'accepted',method:'fixture',persisted:true,wake:false};
}};
const plugin=await registerPlugin(options);
try {
  assert.deepEqual((await plugin.rpc('plugin_info',null)).plugin,manifest);
"""
        src=setup+"""
  assert.deepEqual(await plugin.rpc('whoami','one'),{registered:false});
  const a=await plugin.rpc('register','one',{display:'same'});
  const b=await plugin.rpc('register','two',{display:'same'});
  assert.notEqual(a.uid,b.uid);
  assert(a.short.startsWith('NEW-'));
  await assert.rejects(plugin.rpc('send','one',{to:b.uid,body:'private',request_id:'1'}),{code:'DENIED'});
  assert.deepEqual(seen,[]);
} finally {await plugin.close();}
"""
        env={k:os.environ[k] for k in ('PATH','SystemRoot','WINDIR','TEMP','TMP') if k in os.environ}
        env['AGENTHUB_GATEWAY_FILE']=str(client)
        subprocess.run([shutil.which('node'),'--input-type=module','-e',src],env=env,check=True,timeout=20)
        book=AddressBook(self.root,[cfg])
        item=next(x for x in book.directory()['instances'] if x['prefix']=='NEW')
        self.assertEqual(item['plugin']['id'],'new-host')
        self.assertFalse(item['can_discover'])
        users={s['native']:s for s in book.directory()['sessions']}
        with st.transaction(self.db):st.grant(self.db,users['one']['uid'],users['two']['uid'],True,time.time())
        second=setup+"""
  const b=await plugin.rpc('whoami','two');
  const r=await plugin.rpc('send','one',{to:b.uid,body:'approved',request_id:'2'});
  assert.equal(r.state,'delivered');
  const again=await plugin.rpc('send','one',{to:b.uid,body:'approved',request_id:'2'});
  assert.equal(again.id,r.id);
  assert.deepEqual(seen,[['two','approved']]);
} finally {await plugin.close();}
"""
        subprocess.run([shutil.which('node'),'--input-type=module','-e',second],env=env,check=True,timeout=20)
