"""Offline plugin binding and explicitly approved, isolated receiver workers."""
from contextlib import closing, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from agenthub import console, plugins, store, supervisor as sv


class PluginSupervisorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='agenthub-plugins-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'private'
        self.manifest = self.root.parent / 'agenthub.json'
        self.entry = self.root.parent / '独立 receiver.mjs'
        self.entry.write_text('// synthetic', encoding='utf-8')
        self.spec = dict(plugins.builtin('codex'), id='test-adapter', prefix='LAB', name='Lab')
        sv.save(self.manifest, self.spec)
        sv.setup(self.root)

    def cli(self, *args):
        argv = ['supervisor', *map(str, args), '--data', str(self.root)]
        with patch.object(sys, 'argv', argv):
            sv.main()

    def reject(self, *args):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as ex:
            self.cli(*args)
        self.assertEqual(ex.exception.code, 2)

    def binding(self, tag):
        return plugins.lookup(self.root/'hub', sv.read(self.root/(tag+'.gateway.json'))['instance_id'])

    def test_add_and_bind_preserve_identity_without_auto_launch(self):
        self.assertEqual(self.binding('dsh'), plugins.builtin('dsh'))
        self.cli('add','--tag','generic','--builtin','generic')
        self.assertEqual(self.binding('generic'), plugins.builtin('generic'))
        self.cli('add','--tag','unbound','--name','Existing profile','--prefix','LAB')
        self.assertIsNone(self.binding('unbound'))
        self.cli('add','--tag','lab','--plugin',self.manifest)
        self.assertEqual(self.binding('lab'), self.spec)
        self.assertEqual(sv.read(self.root/'lab.gateway.json')['name'], 'Lab')
        self.assertNotIn('receiver:lab', sv.Host(self.root).workers)
        before = (self.root/'unbound.gateway.json').read_bytes()
        self.cli('bind','--tag','unbound','--plugin',self.manifest)
        sv.save(self.manifest, dict(self.spec,version='1.2.3'))
        self.cli('bind','--tag','unbound','--plugin',self.manifest)
        self.assertEqual(self.binding('unbound')['version'], '1.2.3')
        self.assertEqual((self.root/'unbound.gateway.json').read_bytes(), before)
        sv.save(self.manifest, dict(self.spec,id='different'))
        self.reject('bind','--tag','unbound','--plugin',self.manifest)
        self.assertEqual(self.binding('unbound')['id'], self.spec['id'])

    def test_rejections_precede_instance_creation(self):
        args = ('add','--tag','lab','--plugin',self.manifest)
        for bad in ('relative.mjs',self.manifest,self.root/'missing.mjs',r'\\server\share\file.mjs'):
            self.reject(*args,'--receiver',bad)
        self.reject(*args,'--prefix','OTH')
        self.reject(*args,'--codex','auto')
        self.reject('add','--tag','lab','--builtin','dsh','--receiver',self.entry)
        self.reject('bind','--tag','../outside','--plugin',self.manifest)
        self.reject('start','--receiver',self.entry)
        with sv.lock(self.root):
            self.reject(*args)
        sv.save(self.manifest, dict(self.spec,command='should never execute'))
        self.reject(*args)
        self.assertFalse((self.root/'lab.gateway.json').exists())
        self.assertFalse((self.root/'lab.client.json').exists())
        with closing(store.connection(self.root/'hub')) as db:
            self.assertEqual(store.scalar(db,'SELECT COUNT(*) FROM instances'), 1)

    def test_per_instance_worker_and_revocation(self):
        for tag in ('a','b'):
            self.cli('add','--tag',tag,'--plugin',self.manifest,'--receiver',self.entry)
        with patch.object(sv,'NODE',Path(sys.executable)):
            host = sv.Host(self.root)
            for tag in ('a','b'):
                worker = host.workers['receiver:'+tag]
                self.assertEqual(worker.gateway,tag)
                command,env,error = worker.command()
                self.assertEqual(error,'')
                self.assertEqual(command,[sys.executable,'--',str(self.entry)])
                self.assertEqual(env,dict(AGENTHUB_GATEWAY_FILE=str(self.root/(tag+'.client.json'))))
            sv.save(self.root/'a.client.json', sv.read(self.root/'b.client.json'))
            self.assertIsNone(host.workers['receiver:a'].command()[0])
            self.assertTrue(host.workers['receiver:b'].command()[0])
            self.entry.write_text('// changed',encoding='utf-8')
            self.assertIsNone(host.workers['receiver:b'].command()[0])
            self.cli('bind','--tag','b','--plugin',self.manifest,'--receiver',self.entry)
            plugins.bind(self.root/'hub',sv.checked_instance(self.root,'b'),dict(self.spec,version='1.2.3'))
            self.assertIsNone(sv.Host(self.root).workers['receiver:b'].command()[0])
            self.cli('bind','--tag','b','--plugin',self.manifest)
            self.assertNotIn('receiver:b',sv.Host(self.root).workers)

    def test_builtin_codex_and_legacy_compatibility(self):
        self.cli('add','--tag','codex','--name','Offline','--prefix','CDX','--codex','auto')
        self.assertEqual(self.binding('codex'),plugins.builtin('codex'))
        self.assertIn('receiver',sv.Host(self.root).workers)
        # Reproduce a legacy installation without a binding or an external worker map.
        with closing(store.connection(self.root/'hub')) as db:
            db.execute('DELETE FROM plugin_bindings')
        settings = sv.read(self.root/sv.STATE)
        settings.pop('receivers',None)
        sv.save(self.root/sv.STATE,settings)
        with patch.object(sv,'find_codex',return_value=None) as find:
            self.assertIsNone(sv.Host(self.root).workers['receiver'].command()[0])
            find.assert_called_once_with('auto')
        self.cli('bind','--tag','codex','--builtin','codex')
        self.assertNotIn('receiver',sv.Host(self.root).workers)

    def test_supervised_synthetic_driver_discovers_through_real_node_and_gateway(self):
        node = sv.NODE if sv.NODE.is_file() else shutil.which('node')
        if not node:self.skipTest('Node.js unavailable')
        common = json.dumps((sv.APP/'adapters/common.mjs').as_uri())
        self.entry.write_text("import { makeClient, serveDriver } from "+common+";\n"+"""
import { writeFileSync } from 'node:fs';
const result = {client:process.env.AGENTHUB_GATEWAY_FILE, names:Object.keys(process.env)};
const discover = async () => ({
  sessions:[{native:'sample-1',display:'Test',workspace:'isolated'}],truncated:false
});
await serveDriver(makeClient(result.client),async ()=>{throw Error('No real delivery')},{discover});
writeFileSync(new URL('./report.json',import.meta.url),JSON.stringify(result));
""",encoding='utf-8')
        self.cli('add','--tag','lab','--plugin',self.manifest,'--receiver',self.entry)
        host = sv.Host(self.root)
        gateway = self.root/'lab.gateway.json'
        book = console.AddressBook(self.root/'hub',[gateway])
        ident = sv.read(gateway)['instance_id']
        thread = threading.Thread(target=host.run,kwargs=dict(show_tray=False),daemon=True)
        report = self.root.parent/'report.json'
        with patch.object(sv,'NODE',Path(node)), patch.dict(os.environ,dict(
                AGENTHUB_GATEWAY_FILE='wrong',OPENAI_API_KEY='dummy',NODE_OPTIONS='--invalid')):
            thread.start()
            try:
                deadline = time.monotonic()+20
                while not report.exists() and thread.is_alive() and time.monotonic()<deadline:
                    time.sleep(.1)
                self.assertTrue(report.exists(), host.summary())
                page = book.discover(ident)
                self.assertEqual([row['native'] for row in page['sessions']],['sample-1'])
                self.assertEqual(book.directory()['sessions'],[])
                data = sv.read(report)
                self.assertEqual(data['client'],str(self.root/'lab.client.json'))
                self.assertTrue(set(data['names']) <=
                                {'AGENTHUB_GATEWAY_FILE','SystemRoot','WINDIR','TEMP','TMP'})
            finally:
                host.commands.put('stop')
                thread.join(12)
                self.assertFalse(thread.is_alive())
