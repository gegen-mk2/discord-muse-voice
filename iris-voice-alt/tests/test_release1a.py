"""専用終了音声の順序と、環境変数によるタグ切替の模擬試験。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import config
from call_manager import CallManager
from monitor import Monitor
from runner import Runner
from store import Store


class Release1aTests(unittest.TestCase):
    def test_retry_limit_queues_before_close(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            now = [0.0]
            manager = CallManager(Store(root / 'calls.sqlite3'), lambda: now[0], 'test')
            k = manager.join('模擬入室')['call_id']
            manager.activate(k)
            manager.greeting_done(k)
            with manager.edit(k) as c:
                c['first_wait_at'] = 0
                c['signals'][0]['state'] = 'done'
                manager.signal(c, 'accepted')
            for attempt in range(3):
                with manager.edit(k) as c:
                    s = c['signals'][-1]
                    self.assertEqual(s['attempt'], attempt)
                    s.update(delivery='delivered', delivered_at=now[0],
                             wait_deadline=now[0] + 20)
                now[0] += 20
                Monitor(manager).tick()
            self.assertEqual(manager.store.get(k)['reason'], 'signal_wait_timeout')
            self.assertEqual(manager.store.get(k)['state'], 'CLOSING')
            asset = root / 'assets/announcements/signal_wait_timeout.wav'
            asset.parent.mkdir(parents=True)
            with wave.open(str(asset), 'wb') as wav:
                wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                wav.writeframes(b'\0\0' * 1600)
            # Runnerの入出力だけを一時領域にし、実送信ワーカーは作らない。
            runner = Runner.__new__(Runner)
            runner.manager = manager
            runner.sink = root / 'sink'
            runner.sink.mkdir()
            queued = runner.sink / f'signal_wait_timeout-{k}.wav'
            class Clock:
                def wait(inner, seconds):
                    self.assertAlmostEqual(seconds, 0.1)
                    self.assertEqual(queued.read_bytes(), asset.read_bytes())
                    self.assertEqual(manager.store.get(k)['state'], 'CLOSING')
                    return False
                def is_set(inner):
                    return False
            runner.stop = Clock()
            with patch.object(config, 'ROOT', root):
                runner.close(k, 'signal_wait_timeout')
            row = manager.store.get(k)
            self.assertEqual(row['state'], 'CLOSED')
            self.assertEqual(next(e for e in row['events'] if e['kind'] == 'announcement')['result'], 'done')

    def check_tags(self, switch):
        # import時の環境読み込みを新規Pythonプロセスで検証する。
        code = '''import json
from audio_worker import AudioWorker
seen=[]
w=AudioWorker(None, dry_run=False, generator=lambda text,path: seen.append(text) or True)
for text in ('ふふ、面白いね。', 'えっ、まさか本当に？'):
    ok, category=w.gen_sentence(text, '/tmp/未生成.wav', True)
    assert ok
print(json.dumps(seen, ensure_ascii=False))
'''
        result = subprocess.run([sys.executable, '-c', code],
                                env=dict(os.environ, IRIS_TAG_ACT=switch),
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def test_tags_off(self):
        self.assertEqual(self.check_tags('0'), ['ふふ、面白いね。', 'えっ、まさか本当に？'])

    def test_tags_on(self):
        texts = self.check_tags('1')
        self.assertTrue(texts[0].startswith('[cheerful, amused]'))
        self.assertTrue(texts[1].startswith('[shocked, astonished, disbelieving]'))
