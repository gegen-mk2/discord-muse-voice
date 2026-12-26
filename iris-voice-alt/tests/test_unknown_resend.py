"""配送不明の未取得監視を、模擬時計と送信・生成・再生で確認する。"""
import subprocess
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import config
import test_measure2 as base
from audio_worker import AudioWorker
from playback import Playback
from runner import Runner


class UnknownResendTest(unittest.TestCase):
    setUp = base.Measure2Test.setUp
    row = base.Measure2Test.row
    follow = base.Measure2Test.follow
    say = base.Measure2Test.say
    tick = base.Measure2Test.tick
    get = base.Measure2Test.get
    submit = base.Measure2Test.submit

    def unknown(self):
        from signal_sender import SignalSender
        with patch('signal_sender.subprocess.run', side_effect=subprocess.TimeoutExpired('模擬', 15)):
            SignalSender(self.m, False, ['模擬']).send(self.k, self.sid)
        self.assertEqual(self.row()['signals'][-1]['delivery'], 'unknown')

    def test_boundaries_and_confirmation_origin(self):
        for first, limit in ((True, 70), (False, 20)):
            with self.subTest(first=first):
                self.setUp()
                if not first: self.follow()
                self.unknown()
                self.now=5; self.say()
                self.now=5+limit-.001; self.tick()
                self.assertEqual(self.row()['current_signal_id'], self.sid)
                self.now=5+limit; self.tick()
                self.assertNotEqual(self.row()['current_signal_id'], self.sid)
                if first:
                    self.assertEqual(self.row()['utterances'][0]['failure'], 'buffer_timeout')

    def test_no_transcript_no_retry(self):
        self.follow(); self.unknown(); self.now=80; self.tick()
        self.assertEqual(self.row()['current_signal_id'], self.sid)

    def test_waiting_old_generation_and_exclusive_claim(self):
        self.follow(); self.unknown()
        self.assertIsNone(self.get())
        self.say(); self.now=20; self.tick()
        old=self.sid; self.sid=self.row()['current_signal_id']
        self.assertEqual(self.m.claim(self.k,old,'owner')['reason'], 'stale_signal')
        self.m.start(self.k,self.sid)
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda o:self.m.claim(self.k,self.sid,o), ('a','b')))
        got=next(r for r in results if r['status']=='utterance')
        self.assertEqual(sum(r['status']=='utterance' for r in results),1)
        self.assertEqual(self.submit(got)['status'],'accepted')
        self.assertEqual(self.submit(got)['status'],'accepted')
        self.assertEqual(len(self.row()['accepted']),1)

    def test_claim_before_deadline_stops_retry(self):
        self.follow(); self.unknown(); self.say(); self.now=19.999
        self.get(); self.now=20; self.tick()
        self.assertEqual(self.row()['current_signal_id'], self.sid)

    def test_recovery_generation_playback_next_signal(self):
        self.follow(); self.unknown(); self.say()
        original=self.row()['utterances'][0]['confirmed']
        self.now=20; self.tick(); self.sid=self.row()['current_signal_id']
        got=self.get(); self.assertEqual(self.submit(got)['status'],'accepted')
        worker=AudioWorker(self.m, directory=Path(self.tmp.name)/'audio')
        # 乾いた生成と再生を実装の通常経路で進める。
        worker.generate(self.k, self.row()['accepted'][0]['accept_no'])
        player=Playback(self.m)
        item=player.start_next(self.k)
        self.assertIsNotNone(item); player.complete(self.k,item)
        row=self.row()
        self.assertEqual(len(row['utterances']),1)
        self.assertEqual(row['utterances'][0]['confirmed'],original)
        self.assertNotEqual(row['current_signal_id'],self.sid)

    def test_two_retries_queue_then_close(self):
        self.follow(); self.unknown(); self.say()
        for attempt in range(3):
            self.assertEqual(self.row()['signals'][-1]['attempt'],attempt)
            self.now=(attempt+1)*20; self.tick()
        self.assertEqual(self.row()['reason'],'signal_wait_timeout')
        runner=Runner.__new__(Runner); runner.manager=self.m
        runner.sink=Path(self.tmp.name)/'sink'; runner.sink.mkdir()
        queued=runner.sink/f'signal_wait_timeout-{self.k}.wav'
        outer=self
        class Stop:
            def wait(self, seconds):
                outer.assertTrue(queued.exists())
                outer.assertEqual(outer.row()['state'],'CLOSING')
                return False
            def is_set(self): return False
        asset = Path(self.tmp.name)/'assets/announcements/signal_wait_timeout.wav'
        asset.parent.mkdir(parents=True)
        with wave.open(str(asset), 'wb') as wav:
            wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\0\0' * 1600)
        runner.stop=Stop()
        with patch.object(config, 'ROOT', Path(self.tmp.name)):
            runner.close(self.k,'signal_wait_timeout')
        self.assertEqual(self.row()['state'],'CLOSED')
        self.assertEqual(self.row()['events'][-2]['result'],'done')

    def test_retry_delivery_confirmed_still_requires_claim(self):
        self.follow(); self.unknown(); self.say(); self.now=20; self.tick()
        self.sid=self.row()['current_signal_id']
        base.Measure2Test.deliver(self)
        self.m.start(self.k,self.sid)
        with self.m.edit(self.k) as c:c['signals'][-1]['waiting']='模擬待受'
        self.now=40; self.tick()
        self.assertEqual(self.row()['signals'][-1]['attempt'],2)

    def test_first_wait_timeout_keeps_priority(self):
        self.unknown(); self.say(); self.now=70; self.tick()
        self.assertEqual(self.row()['signals'][-1]['attempt'],1)
        self.now=90; self.tick()
        self.assertEqual(self.row()['reason'],'first_wait_timeout')
