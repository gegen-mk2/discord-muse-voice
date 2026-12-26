"""実送信や音声生成を行わない接続境界の試験。"""
import json
import struct
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch
import config
from store import Store
from call_manager import CallManager
from discord_adapter import DiscordAdapter
from transcription import (FileQueueTranscriber, Transcription,
                           is_stt_hallucination, wav_rms)
from signal_sender import SignalSender, ENTRY_INSTRUCTION, SIGNAL_INSTRUCTION
from carryover import calculate
from after_call import reconcile
from tools.archive_requests import dispatch


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.m = CallManager(Store(self.root / 'calls.sqlite3'))
        self.c = DiscordAdapter(self.m).enter('test')
        self.k = self.c['call_id']
        self.wav = self.root / 'capture.wav'
        with wave.open(str(self.wav), 'wb') as wav:
            wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            # 無音だと誤変換対策の音量の足切りで落ちるため、音量の
            # ある波形にする（一定の振幅1000、平均音量は1000）。
            wav.writeframes(struct.pack('<h', 1000) * 16000 * 9)

    def test_queue(self):
        incoming, outgoing = self.root / 'in', self.root / 'out'
        incoming.mkdir()
        outgoing.mkdir()
        def daemon():
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                jobs = list(incoming.glob('*.wav'))
                if jobs:
                    (outgoing / (jobs[0].stem + '.txt')).write_text('確定', encoding='utf-8')
                    return
                time.sleep(.01)
        thread = threading.Thread(target=daemon)
        thread.start()
        self.assertEqual(FileQueueTranscriber(incoming, outgoing, 2)(self.wav), '確定')
        thread.join()
        self.assertEqual(list(incoming.iterdir()), [])
        self.assertEqual(list(outgoing.iterdir()), [])

    def test_timeout(self):
        with self.assertRaises(RuntimeError):
            FileQueueTranscriber(self.root / 'in', self.root / 'out', 0)(self.wav)
        self.assertEqual(list((self.root / 'in').iterdir()), [])

    def test_duration(self):
        Transcription(self.m, lambda p: '依頼').ingest_audio(self.k, 'test', self.wav)
        u = self.m.store.get(self.k)['utterances'][0]
        self.assertAlmostEqual(u['duration'], 9, delta=.1)

    def test_entry_instruction(self):
        self.assertIn('並列に始めてください', ENTRY_INSTRUCTION)
        self.assertIn('読み込みの完了を開始登録や待受の開始の条件にしない', ENTRY_INSTRUCTION)
        self.assertNotIn('まず ', ENTRY_INSTRUCTION)
        sid = self.c['signals'][0]['signal_id']
        with patch('signal_sender.subprocess.run') as run:
            SignalSender(self.m, False, ['musegadget']).send(self.k, sid)
        self.assertTrue(run.call_args.args[0][-1].startswith(ENTRY_INSTRUCTION + '\n'))

    def test_other_signal(self):
        with self.m.edit(self.k) as c:
            self.m.signal(c, 'next')
        sid = self.m.store.get(self.k)['signals'][-1]['signal_id']
        with patch('signal_sender.subprocess.run') as run:
            SignalSender(self.m, False, ['musegadget']).send(self.k, sid)
        self.assertEqual(run.call_args.args[0][-1], SIGNAL_INSTRUCTION + '\n' +
                         json.dumps(dict(call_id=self.k, signal_id=sid)))

    def test_signal_text_and_json(self):
        # 実送信の境界を模擬し、両方の送信箇所の全文とキーを確認する。
        for reason in ('entry', 'next'):
            with self.subTest(reason=reason):
                with self.m.edit(self.k) as c:
                    self.m.signal(c, reason)
                sid = self.m.store.get(self.k)['signals'][-1]['signal_id']
                with patch('signal_sender.subprocess.run') as run:
                    SignalSender(self.m, False, ['musegadget']).send(self.k, sid)
                message = run.call_args.args[0][-1]
                prefix = ENTRY_INSTRUCTION + '\n' if reason == 'entry' else ''
                instruction, payload = message.removeprefix(prefix).split('\n')
                self.assertEqual(instruction, SIGNAL_INSTRUCTION)
                self.assertEqual(json.loads(payload),
                                 dict(call_id=self.k, signal_id=sid))
                self.assertEqual(list(json.loads(payload)), ['call_id', 'signal_id'])
                self.assertEqual(message, prefix + SIGNAL_INSTRUCTION + '\n' +
                                 json.dumps(dict(call_id=self.k, signal_id=sid)))
                self.assertEqual(run.call_args.args[0][:-1],
                                 ['musegadget', 'send-user-msg', '--session-id',
                                  self.c['destination_id']])

    def test_carryover(self):
        history = [dict(no=1, text='明日必ず予約してください', reply=None, reply_complete=False)]
        self.assertEqual([i['kind'] for i in calculate(history)], ['request', 'promise', 'plan', 'unanswered'])
        self.assertEqual(calculate([dict(no=2, text='こんにちは', reply=['はい'], reply_complete=True)]), [])

    def test_archive(self):
        self.m.close(self.k)
        self.m.finish_close(self.k)
        reconcile(self.m, self.k, self.root / 'summary.json', calculator=calculate)
        self.assertEqual(dispatch(self.m, {'op': 'list'}), [dict(call_id=self.k, destination_id=self.c['destination_id'])])
        self.assertTrue(dispatch(self.m, dict(op='complete', call_id=self.k, executor='test'))['completed'])
        self.assertEqual(dispatch(self.m, {'op': 'list'}), [])


class SttFilterTests(unittest.TestCase):
    """誤変換対策（現行 voice_core.py から移植した2段の対策）の試験。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.m = CallManager(Store(self.root / 'calls.sqlite3'))
        self.c = DiscordAdapter(self.m).enter('test')
        self.k = self.c['call_id']

    def make_wav(self, name, amplitude, seconds=1):
        path = self.root / name
        with wave.open(str(path), 'wb') as wav:
            wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            wav.writeframes(struct.pack('<h', amplitude)
                            * 16000 * seconds)
        return path

    def utterances(self):
        return self.m.store.get(self.k)['utterances']

    def test_rms_values(self):
        self.assertEqual(wav_rms(self.make_wav('zero.wav', 0)), 0.0)
        self.assertAlmostEqual(wav_rms(self.make_wav('a199.wav', 199)),
                               199.0)
        self.assertAlmostEqual(wav_rms(self.make_wav('a200.wav', 200)),
                               200.0)
        self.assertAlmostEqual(wav_rms(self.make_wav('a1000.wav', 1000)),
                               1000.0)
        # 測れないファイルは現行と同じく大きな値を返し、足切りを通る。
        self.assertEqual(wav_rms(self.root / 'missing.wav'), 9999.0)

    def test_rms_gate_boundary(self):
        t = Transcription(self.m, lambda p: '依頼')
        # 199 は足切りで落ち、発話として数えない（文字起こしにも出ない）。
        self.assertIsNone(
            t.ingest_audio(self.k, 'test', self.make_wav('q.wav', 199)))
        self.assertEqual(self.utterances(), [])
        # 200 は境界値で通る（現行は「未満」で落とす）。
        n = t.ingest_audio(self.k, 'test', self.make_wav('v.wav', 200))
        self.assertEqual(n, 1)
        self.assertEqual(self.utterances()[0]['state'], 'ready')

    def test_from_file_quiet_dropped(self):
        t = Transcription(self.m, lambda p: '依頼')
        self.assertIsNone(
            t.from_file(self.k, 'test', self.make_wav('q.wav', 10)))
        self.assertEqual(self.utterances(), [])

    def test_hallucination_matching(self):
        for text in ('ご視聴ありがとうございました',
                     'ご清聴ありがとうございました',
                     'チャンネル登録よろしくお願いします',
                     'お疲れ様でした',
                     'ありがとうございました'):
            self.assertTrue(is_stt_hallucination(text), text)
        # 末尾の句読点と空白は落としてから照合する（現行と同じ規則）。
        self.assertTrue(is_stt_hallucination('ご視聴ありがとうございました。'))
        self.assertTrue(is_stt_hallucination(' ありがとうございました '))
        # 一覧に無い文は通す。
        self.assertFalse(is_stt_hallucination('ありがとう'))
        self.assertFalse(
            is_stt_hallucination('動いたねIRIS通話テストしていこうか'))
        self.assertFalse(is_stt_hallucination(''))
        # Discord 入口の追加2件は、追加分を渡した時だけ一致する。
        self.assertFalse(is_stt_hallucination('はい'))
        self.assertTrue(is_stt_hallucination(
            'はい', extra=config.DISCORD_EXTRA_HALLUCINATIONS))
        self.assertTrue(is_stt_hallucination(
            'うん', extra=config.DISCORD_EXTRA_HALLUCINATIONS))

    def test_hallucination_dropped_at_intake(self):
        t = Transcription(self.m,
                          lambda p: 'ご視聴ありがとうございました')
        self.assertIsNone(
            t.ingest_audio(self.k, 'test', self.make_wav('loud.wav', 1000)))
        u = self.utterances()[0]
        self.assertEqual(u['state'], 'failed')
        self.assertEqual(u['failure'], 'hallucination')
        self.assertIsNone(u['text'])

    def test_discord_extra_dropped_at_intake(self):
        t = Transcription(self.m, lambda p: 'はい')
        self.assertIsNone(
            t.ingest_audio(self.k, 'test', self.make_wav('loud.wav', 1000)))
        self.assertEqual(self.utterances()[0]['failure'], 'hallucination')

    def test_empty_text_dropped_at_intake(self):
        t = Transcription(self.m, lambda p: '')
        self.assertIsNone(
            t.ingest_audio(self.k, 'test', self.make_wav('loud.wav', 1000)))
        self.assertEqual(self.utterances()[0]['failure'], 'hallucination')

    def test_filter_switch_off(self):
        # 切り替えを切ると、無音の断片も誤変換フレーズもそのまま通る。
        with patch.object(config, 'STT_FILTER', False):
            t = Transcription(self.m,
                              lambda p: 'ご視聴ありがとうございました')
            n = t.ingest_audio(self.k, 'test',
                               self.make_wav('silent.wav', 0))
        self.assertEqual(n, 1)
        u = self.utterances()[0]
        self.assertEqual(u['state'], 'ready')
        self.assertEqual(u['text'], 'ご視聴ありがとうございました')
