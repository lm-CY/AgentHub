"""Temporary coordination signs: two local hosts, synthetic sessions, no desktop."""
import json
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from agenthub import core, resources as rs, store as st


class Temporary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        st.initialize(self.root)
        self.db = st.connection(self.root)
        self.addCleanup(lambda: self.db.close())
        self.now = 1000.
        self.uid, self.host = {}, {}
        for prefix, group in [('AAA', 'ac'), ('BBB', 'bd')]:
            with st.transaction(self.db):
                _, token = st.add_instance(self.db, prefix, prefix)
            epoch = core.dispatch(self.db, token, 'join', {'protocol': 1}, lambda: self.now)['epoch']
            for who in group:
                self.host[who] = (token, epoch)
                self.uid[who] = core.dispatch(self.db, token, 'register',
                    dict(epoch=epoch, native=who, display='同名'), lambda: self.now)['uid']
        self.grant('a', 'b')

    def tearDown(self):
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(st.scalar(self.db, 'PRAGMA quick_check'), 'ok')

    def grant(self, a, b, allow=True):
        with st.transaction(self.db):
            st.grant(self.db, self.uid[a], self.uid[b], allow, self.now)

    def call(self, who, action, *, db=None, **data):
        token, epoch = self.host[who]
        if action not in ('status', 'ack', 'inbox'):
            data.setdefault('request_id', uuid.uuid4().hex)
        return core.dispatch(db or self.db, token, 'resource',
            dict(epoch=epoch, native=who, data=dict(action=action, **data)), lambda: self.now)

    def post(self, who='a', name='搜索模块', purpose='更新索引', **data):
        return self.call(who, 'post', name=name, purpose=purpose, **data)['lease']

    def wait(self, who, rid, **data):
        return self.call(who, 'acquire', resource_id=rid, purpose='复查', **data)['lease']

    def change(self, who, action, lease, **data):
        return self.call(who, action, lease_id=lease['id'], **data)['lease']

    def board(self, who='a'):
        return self.call(who, 'status')['resources']

    def admin(self, action='status', **data):
        with st.transaction(self.db):
            return rs.admin(self.db, dict(action=action, **data), self.now)['resources']

    def fails(self, code, fn, *args, **kwargs):
        with self.assertRaises(st.Fault) as error:
            fn(*args, **kwargs)
        self.assertEqual(error.exception.code, code)
        return error.exception.message

    def test_announce_handoff_and_idempotent_retirement(self):
        a = self.post(request_id='post-1')
        rid = a['resource_id']
        self.assertEqual((a['kind'], a['state'], a['expires']), ('temporary', 'HELD', 2800))
        self.assertEqual(self.post(request_id='post-1'), a)
        self.fails('IDEMPOTENCY_CONFLICT', self.post, name='other', request_id='post-1')
        item, = self.board('b')
        self.assertEqual((item['id'], item['name'], item['scope']), (rid, '搜索模块', '临时协作'))
        self.assertEqual(item['holders'][0]['purpose'], '更新索引')
        self.assertNotIn(a['id'], json.dumps(item))
        self.assertNotIn(self.uid['a'], json.dumps(item))
        b = self.wait('b', rid)
        self.assertEqual((b['state'], b['position']), ('WAITING', 1))
        self.change('a', 'release', a, note='已合并')
        notice, = self.call('b', 'inbox')['notifications']
        self.assertEqual((notice['kind'], notice['note'], notice['delivery']), ('OFFERED', '已合并', 'inbox'))
        self.call('b', 'ack', notification_id=notice['id'])
        self.assertEqual(self.change('b', 'confirm', b)['state'], 'HELD')
        self.change('b', 'release', b, request_id='release')
        self.assertFalse(self.board())
        self.assertFalse(self.admin())
        self.assertEqual(self.change('b', 'release', b, request_id='release')['state'], 'RELEASED')
        self.assertEqual(self.post(request_id='post-1')['state'], 'RELEASED')
        self.fails('RESOURCE_STALE', self.wait, 'a', rid)
        self.assertNotEqual(self.post()['resource_id'], rid)
        self.assertEqual(st.scalar(self.db, 'SELECT count(*) FROM grants'), 1)

    def test_overdue_is_advisory_across_restart(self):
        a = self.post(minutes=1)
        b = self.wait('b', a['resource_id'])
        self.db.close()
        self.db = st.connection(self.root)
        self.now += 61
        rs.tick(self.db, self.now)
        item, = self.board('b')
        self.assertEqual(item['state'], 'HELD')
        self.assertTrue(item['holders'][0]['overdue'])
        self.assertFalse(self.call('b', 'inbox')['notifications'])
        renewed = self.change('a', 'renew', a)
        self.assertFalse(renewed['overdue'])
        self.assertEqual(renewed['expires'], self.now + 60)
        self.now += 120
        self.change('a', 'release', a)
        self.assertEqual(self.admin()[0]['offers'][0]['id'], b['id'])
        self.now += 300
        rs.tick(self.db, self.now)
        self.assertFalse(self.admin())
        self.assertIn('EXPIRED', [n['kind'] for n in self.call('b', 'inbox')['notifications']])

    def test_private_scope_revoke_and_no_revival(self):
        self.grant('c', 'a')
        a = self.post()
        rid = a['resource_id']
        self.grant('a', 'c')
        self.assertFalse(self.board('c'))
        self.fails('RESOURCE_DENIED', self.wait, 'c', rid)
        private = self.post('c')
        self.assertNotEqual(private['resource_id'], rid)
        self.assertFalse(self.board('d'))
        b = self.wait('b', rid)
        self.change('a', 'release', a, note='private')
        notice, = self.call('b', 'inbox')['notifications']
        self.grant('a', 'b', False)
        self.fails('RESOURCE_DENIED', self.call, 'b', 'status', resource_id=rid)
        self.grant('a', 'b')
        self.assertFalse(self.board('b'))
        self.assertFalse(self.call('b', 'inbox')['notifications'])
        self.fails('RESOURCE_DENIED', self.call, 'b', 'ack', notification_id=notice['id'])
        self.fails('RESOURCE_DENIED', self.change, 'b', 'confirm', b)
        self.assertEqual([i['id'] for i in self.admin()], [private['resource_id']])

    def test_revoke_holder_and_archive_creator_do_not_strand_waiters(self):
        self.grant('a', 'c')
        a = self.post()
        b = self.wait('b', a['resource_id'])
        c = self.wait('c', a['resource_id'])
        self.change('a', 'release', a)
        self.change('b', 'confirm', b)
        self.grant('a', 'b', False)
        self.assertEqual(self.admin()[0]['offers'][0]['id'], c['id'])
        self.fails('RESOURCE_DENIED', self.change, 'b', 'renew', b)
        with st.transaction(self.db):
            st.lifecycle(self.db, self.uid['a'], 'archived', self.now)
            st.lifecycle(self.db, self.uid['a'], 'active', self.now)
        self.assertFalse(self.admin())
        self.fails('RESOURCE_STALE', self.change, 'c', 'confirm', c)
        fresh = self.post()
        self.wait('c', fresh['resource_id'])
        with st.transaction(self.db):
            st.lifecycle(self.db, self.uid['c'], 'retired', self.now)
        self.assertFalse(self.admin()[0]['queue'])
        self.change('a', 'release', fresh)
        self.assertFalse(self.admin())

    def test_names_and_mode_do_not_interfere_with_fixed_resources(self):
        fixed, = self.admin('create', name='App Store', scope='dev', members=[self.uid['a']])
        self.wait('a', fixed['id'])
        a = self.post(name='App Store', scope='dev')
        rid = a['resource_id']
        msg = self.fails('RESOURCE_EXISTS', self.post, 'b', name='ＡPP  store ', scope='DEV')
        self.assertIn(rid, msg)
        self.assertNotIn(fixed['id'], msg)
        self.assertEqual({i['kind'] for i in self.admin()}, {'fixed', 'temporary'})
        self.fails('RESOURCE_INVALID', self.wait, 'b', rid, mode='shared')
        self.fails('RESOURCE_INVALID', self.wait, 'b', rid, mode='capacity')
        self.fails('RESOURCE_WAKE_DISABLED', self.wait, 'b', rid, wake=True)
        self.change('a', 'release', a)
        self.assertEqual(self.admin()[0]['state'], 'HELD')

    def test_admin_clear_only_confirmed_overdue(self):
        a = self.post(minutes=1)
        self.wait('b', a['resource_id'])
        item, = self.admin()
        args = dict(id=item['id'], version=item['version'])
        for action in ('block', 'unblock', 'delete', 'update'):
            self.fails('RESOURCE_TEMPORARY', self.admin, action, **args)
        args.update(lease_id=a['id'])
        self.fails('RESOURCE_NOT_SUSPECT', self.admin, 'clear', confirmed=True, **args)
        self.now += 60
        self.fails('CONFIRM_REQUIRED', self.admin, 'clear', **args)
        result, = self.admin('clear', confirmed=True, **args)
        self.assertEqual(result['state'], 'OFFERED')
        self.assertEqual(self.call('a', 'inbox')['notifications'][0]['kind'], 'CLEARED')

    def test_bad_input_rolls_back_and_active_limit_recovers(self):
        for args in [dict(name=' '), dict(scope=' '), dict(name='x'*81), dict(minutes=0),
                     dict(minutes=1441), dict(minutes=True), dict(purpose='字'*101),
                     dict(paths=['/tmp']), dict(uid=self.uid['b']), dict(members=[]), dict(wake=True)]:
            self.fails('RESOURCE_INVALID', self.post, **args)
        self.assertFalse(self.admin())
        signs = [self.post(name=str(i)) for i in range(rs.MAX_POSTS)]
        self.fails('RESOURCE_POST_LIMIT', self.post)
        self.change('a', 'release', signs[0])
        self.assertEqual(self.post(minutes=1440)['state'], 'HELD')

    def test_two_simultaneous_posts_yield_one_shared_id(self):
        self.grant('b', 'a')
        barrier = threading.Barrier(2)
        def run(who):
            with closing(st.connection(self.root)) as db:
                barrier.wait(timeout=5)
                try:
                    return self.post(who, db=db)['resource_id']
                except st.Fault as exc:
                    self.assertEqual(exc.code, 'RESOURCE_EXISTS')
                    return exc.message
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(run, 'ab'))
        item, = self.admin()
        self.assertTrue(all(item['id'] in r for r in replies))
        self.assertEqual(replies.count(item['id']), 1)

    def test_upgrade_preserves_fixed_tickets_and_grants(self):
        fixed, = self.admin('create', name='old', scope='local', members=[self.uid['a']])
        holder = self.wait('a', fixed['id'])
        before = self.admin()
        for table in ('resource_version_2', 'resource_temp_grants', 'resource_temporary'):
            self.db.execute('DROP TABLE ' + table)
        self.db.close()
        self.db = st.connection(self.root)
        self.assertEqual(self.admin(), before)
        self.change('a', 'release', holder)
        self.post()
        self.assertEqual(len(self.board('b')), 1)
