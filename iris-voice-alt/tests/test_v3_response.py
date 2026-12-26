"""公開レビュー第3回の欠損アセット・生成競合・STT期限を模擬する。"""
import json
import os
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import config
import test_system as base
from audio_worker import AudioWorker
from monitor import Monitor
from playback import Playback
from runner import Runner
from signal_sender import SIGNAL_INSTRUCTION, RETRY_INSTRUCTION
from transcription import Transcription


class Review3Tests(base.unittest.TestCase):
    setUp = base.SystemTest.setUp
    row = base.SystemTest.row
    say = base.SystemTest.say
    claim = base.SystemTest.claim

    def runner(self):
        r = Runner.__new__(Runner)
        r.manager = self.m
        r.monitor = Monitor(self.m)
        r.events = Path(self.tmp.name)/'events'
        r.captures = Path(self.tmp.name)/'captures'
        r.events.mkdir(); r.captures.mkdir()
        r.worker = AudioWorker(self.m, Path(self.tmp.name)/'audio')
        r.playback = Playback(self.m)
        r.seen = set()
        r.launch = lambda key, fn, *args: fn(*args)
        return r

    def test_missing_or_unreadable_manifest_continues_body(self):
        self.say('今日の会議の資料をまとめておいてほしいんだけど、時間がある時でいいよ')
        self.now = 7
        r = self.runner()
        empty = Path(self.tmp.name)/'no-assets'; empty.mkdir()
        with patch.dict('os.environ', {'WAIT_AUDIO_DIR': str(empty)}):
            r.tick()
        self.assertEqual(self.row()['waits'][0]['gen'], 'failed')
        got = self.claim()
        result = self.m.marked(got['submission_marks']['complete'], 'submit',
            dict(session_mark=got['submission_marks']['complete'], sentences=['模擬の本文。'], response_type=config.RESPONSE_TYPES[0]))
        self.assertEqual(result['status'], 'accepted')
        r.worker.generate(self.k, result['accept_no'])
        item = r.playback.start_next(self.k)
        self.assertIsNotNone(item)
        r.playback.complete(self.k, item)
        self.assertTrue(self.row()['accepted'][0]['done'])

    def test_unreadable_manifest(self):
        self.say()
        self.now = 7
        Monitor(self.m).tick()
        r = Runner.__new__(Runner); r.manager = self.m
        with patch('runner.Path.read_text', side_effect=PermissionError('模擬読取拒否')):
            r.cache(self.k, self.row()['waits'][0]['id'])
        self.assertEqual(self.row()['waits'][0]['play'], 'failed')

    def test_existing_wait_asset(self):
        self.say(); self.now = 7; Monitor(self.m).tick()
        w = self.row()['waits'][0]
        folder = Path(self.tmp.name)/'wait-assets'; folder.mkdir(parents=True)
        AudioWorker(None)._silent(folder/'wait.wav')
        (folder/'manifest.json').write_text(json.dumps(dict(files=[dict(type_id=w['type_id'], path='wait.wav')])))
        r = Runner.__new__(Runner); r.manager = self.m
        with patch.dict('os.environ', {'WAIT_AUDIO_DIR': str(folder)}):
            r.cache(self.k, w['id'])
        self.assertEqual(self.row()['waits'][0]['gen'], 'ready')
        self.assertIsNotNone(Playback(self.m).start_next(self.k))

    def race(self, accept):
        self.say('パスタの話なんだけど、今度の週末にパスタを作ってみようと思っていて、必要な材料と作る手順を最初から最後まで教えてほしいんだよね')
        self.now = 10; Monitor(self.m).tick()
        w = self.row()['waits'][-1]
        self.assertEqual(w['kind'], 'topic')
        entered, release = threading.Event(), threading.Event()
        def generate(text, path):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('模擬生成の解除待ちが期限切れ')
            AudioWorker(None)._silent(path)
            return True
        worker = AudioWorker(self.m, Path(self.tmp.name)/'audio', False, generator=generate)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(worker.generate_wait, self.k, w['id'])
            try:
                self.assertTrue(entered.wait(5))
                if accept:
                    got = self.claim()
                    result = self.m.marked(got['submission_marks']['complete'], 'submit',
                        dict(session_mark=got['submission_marks']['complete'], sentences=['本文。'], response_type=config.RESPONSE_TYPES[0]))
                    self.assertEqual(result['status'], 'accepted')
                else:
                    self.now = 60; Monitor(self.m).tick()
                    self.assertEqual(self.row()['utterances'][0]['failure'], 'buffer_timeout')
                self.assertEqual(self.row()['waits'][-1]['gen'], 'cancelled')
            finally:
                release.set()
            self.assertFalse(future.result(timeout=5))
        w = self.row()['waits'][-1]
        self.assertEqual((w['gen'], w['play']), ('cancelled', 'cancelled'))
        self.assertIsNone(Playback(self.m).start_next(self.k))

    def test_wait_cancelled_during_generation_by_body(self):
        self.race(True)

    def test_wait_cancelled_during_generation_by_expiry(self):
        self.race(False)

    def stt(self, elapsed):
        path = Path(self.tmp.name)/'long.wav'
        with wave.open(str(path), 'wb') as wav:
            wav.setparams((1, 2, 100, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\0\0' * 3100)
        def transcribe(path):
            self.now += elapsed
            Monitor(self.m).tick()
            return '長い録音の模擬文字起こし'
        with patch.object(config, 'STT_FILTER', False):
            Transcription(self.m, transcribe).ingest_audio(self.k, 'entry', path)
        return self.row()['utterances'][0]

    def test_long_recording_short_stt(self):
        u = self.stt(1)
        self.assertEqual(u['state'], 'ready')
        self.assertEqual(u['began'], -31)
        self.assertEqual(u['stt_started'], 0)

    def test_stt_processing_timeout(self):
        u = self.stt(30.001)
        self.assertEqual(u['state'], 'failed')
        self.assertEqual(u['failure'], 'transcription_timeout')

    def test_signal_start_then_wait_once(self):
        for instruction in (SIGNAL_INSTRUCTION, RETRY_INSTRUCTION):
            self.assertEqual(instruction.count('op=start'), 1)
            self.assertLess(instruction.index('op=start'), instruction.index('op=wait'))
            self.assertIn('receipt_mode', instruction)
