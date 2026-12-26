"""待受・保存・通知の削減を外部接続なしで検証する。"""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from store import Store
from call_manager import CallManager
from handoff_server import HandoffServer
from monitor import Monitor
from runner import Runner, notify_wake


class ReductionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'calls.sqlite3')
        self.manager = CallManager(self.store)

    def test_changed_rows_only_and_delete(self):
        with self.store.transaction() as calls:
            calls.update(a={'value': 1}, b={'value': 2})
        # SQLiteの実際の書き込みを数える。SELECTだけでは発火しない。
        with self.store.connect() as db:
            db.executescript('CREATE TABLE writes (id TEXT);'
                'CREATE TRIGGER record_insert AFTER INSERT ON calls '
                'BEGIN INSERT INTO writes VALUES (new.id); END;')
            original = dict(db.execute('SELECT id,data FROM calls'))
        with self.store.transaction():
            pass
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM writes').fetchone()[0], 0)
            self.assertEqual(dict(db.execute('SELECT id,data FROM calls')), original)
        with self.store.transaction() as calls:
            calls['a']['value'] = 3
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT id FROM writes').fetchall(), [('a',)])
        with self.store.transaction() as calls:
            del calls['b']
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT id FROM calls').fetchall(), [('a',)])
        self.assertEqual(self.store.transaction_count, 4)
        self.assertGreater(self.store.last_transaction_ms, 0)
        self.assertGreaterEqual(self.store.total_transaction_ms, self.store.last_transaction_ms)

    def active(self):
        c = self.manager.join('entry')
        k = c['call_id']
        self.manager.activate(k)
        self.manager.greeting_done(k)
        sid = c['signals'][0]['signal_id']
        self.manager.start(k, sid)
        return k, sid

    def test_closed_not_edited(self):
        k, _ = self.active()
        self.manager.close(k)
        self.manager.finish_close(k)
        with patch.object(self.manager, 'edit', wraps=self.manager.edit) as edit:
            Monitor(self.manager).tick()
        edit.assert_not_called()

    def test_wait_metrics_and_accepted_notification(self):
        k, sid = self.active()
        n = self.manager.begin(k, 'entry')
        h = HandoffServer(self.manager)
        def confirm(_):
            self.manager.confirm(k, 'entry', n, '発話')
        with patch('handoff_server.time.sleep', side_effect=confirm):
            result = h.wait_data(dict(op='wait', call_id=k, signal_id=sid))
        event = next(e for e in self.store.get(k)['events'] if e['kind'] == 'claimed')
        self.assertEqual(event['wait_polls'], 2)
        for key in ('wait_elapsed_ms', 'db_ms', 'prior_wait_ms'):
            self.assertGreater(event[key], 0)
        self.assertNotIn('wait_polls', result)
        self.manager.marked(result['session_mark'], 'received')
        data = dict(session_mark=result['submission_marks']['complete'],
                    sentences=['返答。'], response_type='確認・はい/いいえ')
        with patch('handoff_server.notify_wake') as notify:
            self.assertEqual(h.submit_script(data)['status'], 'accepted')
            notify.assert_called_once_with(self.root)
        with patch('handoff_server.notify_wake') as notify:
            rejected = h.submit_script(dict(data, session_mark='invalid'))
            self.assertEqual(rejected['status'], 'rejected')
            notify.assert_not_called()

    def test_wake_listener_and_worker(self):
        # 実処理を初期化せず、通知に必要な状態だけを用意する。
        runner = Runner.__new__(Runner)
        runner.state = self.root
        runner.stop = threading.Event()
        runner.wake = threading.Event()
        runner.started = set()
        runner.start_wake_listener()
        try:
            notify_wake(self.root)
            self.assertTrue(runner.wake.wait(1))
            runner.wake.clear()
            runner.launch(('test',), lambda: None)
            self.assertTrue(runner.wake.wait(1))
        finally:
            runner.stop.set()
            runner.wake_thread.join(1)
        self.assertFalse((self.root / 'wake.sock').exists())
        notify_wake(self.root)
