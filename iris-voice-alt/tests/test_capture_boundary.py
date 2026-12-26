"""通話開始時刻による録音の除外を検証する。"""
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from call_manager import CallManager
from store import Store
from runner import Runner


class CaptureBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manager = CallManager(Store(self.root / 'calls.sqlite3'))
        c = self.manager.join('entry')
        self.k = c['call_id']
        self.manager.activate(self.k)
        self.start = datetime.fromisoformat(c['events'][0]['utc']).timestamp()

    def runner(self):
        r = Runner.__new__(Runner)
        r.manager = CallManager(Store(self.root / 'calls.sqlite3'))
        r.events = self.root / 'events'
        r.events.mkdir(exist_ok=True)
        r.captures = self.root
        r.monitor = Mock()
        r.playback = Mock()
        r.playback.start_next.return_value = None
        r.sender = Mock()
        r.stt = Mock()
        r.launch = Mock()
        r.seen = set()
        return r

    def capture(self, name, offset):
        p = self.root / name
        p.touch()
        os.utime(p, (self.start + offset, self.start + offset))
        return p

    def test_old_ignored_after_runner_recreation(self):
        p = self.capture('old.wav', -10)
        for _ in range(2):
            r = self.runner()
            r.tick()
            r.tick()
            self.assertFalse(any(c.args[1] == r.stt.ingest_audio for c in r.launch.call_args_list))
        events = [e for e in self.manager.store.get(self.k)['events'] if e['kind'] == 'captures_ignored']
        self.assertEqual(len(events), 2)
        self.assertTrue(all(e['count'] == 1 and e['files'] == [p.name] for e in events))

    def test_at_and_after_entry_processed(self):
        paths = [self.capture('equal.wav', 0), self.capture('new.wav', 10)]
        r = self.runner()
        r.tick()
        r.tick()
        calls = [c for c in r.launch.call_args_list if c.args[1] == r.stt.ingest_audio]
        self.assertEqual([c.args[-1] for c in calls], paths)
        self.assertFalse(any(e['kind'] == 'captures_ignored' for e in self.manager.store.get(self.k)['events']))
