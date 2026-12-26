"""外部接続なしで状態と時刻の境界を検証する。"""
import math
import tempfile
import unittest
import wave
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import config
import tag_act
from store import Store
from call_manager import CallManager
from monitor import Monitor
from handoff_server import HandoffServer
from audio_worker import AudioWorker
from playback import Playback
from context_worker import ContextWorker, snapshot
from signal_sender import SignalSender
from reconnect import ReconnectPolicy
from after_call import reconcile, complete_archive

class SystemTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 0.
        self.m = CallManager(Store(Path(self.tmp.name)/'calls.sqlite3'), lambda: self.now, 'test')
        self.c = self.m.join('entry')
        self.k = self.c['call_id']
        self.m.activate(self.k)
        self.m.greeting_done(self.k)
        self.h = HandoffServer(self.m)
        self.sid = self.c['signals'][0]['signal_id']
        self.m.start(self.k, self.sid)

    def row(self):
        return self.m.store.get(self.k)

    def say(self, text='発話'):
        n = self.m.begin(self.k, 'entry')
        self.m.confirm(self.k, 'entry', n, text)
        return n

    def claim(self):
        return self.m.claim(self.k, self.sid, 'owner')

    def received(self):
        self.say()
        data = self.claim()
        self.data = data
        self.marks = data['submission_marks']
        self.mark = data['session_mark']
        self.m.marked(self.mark, 'received')
        return data

    def submit(self, mark=None, sentences=('返答',), response_type='確認・はい/いいえ'):
        return self.h.submit_script(dict(session_mark=mark or self.marks['complete'],
            sentences=list(sentences), response_type=response_type))

    def accepted(self):
        self.received()
        return self.submit()

    def next_signal(self):
        self.sid = self.row()['signals'][-1]['signal_id']
        self.m.start(self.k, self.sid)

    # --- 土台（従来分） ---
    def test_duplicate_entry(self):
        self.assertEqual(self.m.join('entry')['call_id'], self.k)
        self.assertEqual(self.row()['destination_id'], self.k)
        self.assertEqual(len(self.m.store.all()), 1)

    def test_before_wait_and_reverse_confirmation(self):
        n = self.m.begin(self.k, 'entry')
        self.say('後')
        self.assertIsNone(self.claim())
        self.m.confirm(self.k, 'entry', n, '先')
        self.assertEqual(self.claim()['utterance']['text'], '先')

    def test_buffer_limit(self):
        for _ in range(9):
            self.say()
        data = self.claim()
        self.assertEqual(data['utterance']['no'], 2)
        self.assertEqual(data['excluded_utterances'], [dict(no=1, reason='buffer_limit')])

    def test_buffer_boundary(self):
        self.say()
        self.now = 59.999
        self.assertEqual(self.claim()['status'], 'utterance')

    def test_buffer_at_deadline(self):
        self.say()
        self.now = 60
        self.assertIsNone(self.claim())
        self.assertEqual(self.row()['utterances'][0]['failure'], 'buffer_timeout')

    def test_claim_does_not_start_death(self):
        from unittest.mock import patch
        mode = patch.object(config, "RECEIPT_MODE", "responder")
        mode.start()
        self.addCleanup(mode.stop)
        self.say()
        self.claim()
        self.now = 600
        Monitor(self.m).tick()
        self.assertEqual(self.row()['state'], 'ACTIVE')

    def test_duplicate_received(self):
        self.received()
        self.now = 30
        self.m.marked(self.mark, 'received')
        self.assertEqual(self.row()['utterances'][0]['received'], 0)

    def test_death_boundary(self):
        self.received()
        self.now = 59.999
        Monitor(self.m).tick()
        self.assertEqual(self.row()['state'], 'ACTIVE')
        self.now = 60
        Monitor(self.m).tick()
        Monitor(self.m).tick()
        self.assertEqual(self.row()['reason'], 'death_timeout')
        self.assertEqual(self.submit()['status'], 'rejected')
        self.assertEqual(sum(e['kind']=='closing' for e in self.row()['events']), 1)

    def test_submit_checks_deadline_without_monitor(self):
        self.received()
        self.now = 60
        self.assertEqual(self.submit()['status'], 'rejected')
        self.assertEqual(self.row()['reason'], 'death_timeout')

    def test_acceptance_stops_death(self):
        self.accepted()
        self.now = 1000
        Monitor(self.m).tick()
        self.assertEqual(self.row()['state'], 'ACTIVE')

    def test_duplicate_submission(self):
        result = self.accepted()
        self.assertEqual(self.submit(), result)
        self.assertEqual(self.submit(sentences=('別の本文',))['status'], 'rejected')
        self.assertEqual(len(self.row()['accepted']), 1)
        self.assertEqual(len(self.row()['signals']), 2)

    def test_close_race(self):
        self.received()
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(self.m.close, self.k)
            b = pool.submit(self.submit)
            a.result()
            result = b.result()
        self.assertIn(result['status'], ('accepted', 'rejected'))
        self.assertEqual(self.row()['state'], 'CLOSING')
        self.assertTrue(all(u['play']=='cancelled'
            for a in self.row()['accepted'] for u in a['units']))
        self.assertEqual(self.submit(sentences=('新しい本文',))['status'], 'rejected')

    def test_close_before_accept(self):
        self.received()
        self.m.close(self.k)
        self.assertEqual(self.submit()['status'], 'rejected')

    def test_reverse_generation_and_no_interruption(self):
        self.accepted()
        self.next_signal()
        self.accepted()
        worker = AudioWorker(self.m, Path(self.tmp.name)/'audio')
        p = Playback(self.m)
        worker.generate(self.k, 2)
        self.assertIsNone(p.start_next(self.k))
        worker.generate(self.k, 1)
        self.assertEqual(p.start_next(self.k), ('unit', 1, 0))
        self.say('再生中の発話')
        self.assertEqual(self.row()['accepted'][0]['units'][0]['play'], 'playing')
        self.assertIsNone(p.start_next(self.k))
        p.complete(self.k, ('unit', 1, 0))
        self.assertEqual(p.start_next(self.k), ('unit', 2, 0))
        self.m.close(self.k)
        self.assertIsNone(p.start_next(self.k))
        self.assertEqual(self.row()['accepted'][1]['units'][0]['play'], 'cancelled')

    def test_initial_silence(self):
        self.claim()  # 応答役は待ちに入っている前提
        self.now = 299.999
        Monitor(self.m).tick()
        self.assertEqual(self.row()['state'], 'ACTIVE')
        self.now = 300
        Monitor(self.m).tick()
        self.assertEqual(self.row()['reason'], 'silence_timeout')

    def test_silence_restarts_after_playback(self):
        self.claim()  # 最初の待受（J3の期限を満たす）
        self.now = 200
        self.accepted()
        AudioWorker(self.m, Path(self.tmp.name)/'audio').generate(self.k, 1)
        p = Playback(self.m)
        p.start_next(self.k)
        self.now = 1000
        Monitor(self.m).tick()
        self.assertEqual(self.row()['state'], 'ACTIVE')
        p.complete(self.k, ('unit', 1, 0))
        self.assertEqual(self.row()['idle'], 1000)
        self.now = 1300
        Monitor(self.m).tick()
        self.assertEqual(self.row()['reason'], 'silence_timeout')

    def test_context_stale(self):
        worker = ContextWorker(self.m)
        self.assertTrue(worker.publish(self.k, 0, 0, ['保留']))
        self.say()
        self.assertEqual(snapshot(self.row())['carryover'], dict(status='未更新'))
        self.assertFalse(worker.publish(self.k, 0, 0, ['古い結果']))

    def test_reboot_no_resume(self):
        self.accepted()
        self.m.recover()
        self.assertEqual(self.row()['state'], 'CLOSED')
        self.assertTrue(all(s['state']=='cancelled' for s in self.row()['signals']))
        self.assertEqual(self.row()['accepted'][0]['units'][0]['play'], 'cancelled')

    def test_signal_no_retry(self):
        sender = SignalSender(self.m)
        sender.send(self.k, self.sid)
        sender.send(self.k, self.sid)
        self.assertEqual(sum(e['kind']=='signal_send_start' for e in self.row()['events']), 1)

    def test_authorization(self):
        self.assertEqual(HandoffServer(self.m, False).submit_script({})['reason'], 'unauthorized')

    def test_invalid_submission_does_not_stop_death(self):
        self.received()
        data = dict(session_mark=self.marks['complete'], sentences=[], response_type='不正')
        self.assertEqual(self.h.submit_script(data)['status'], 'rejected')
        self.now = 60
        Monitor(self.m).tick()
        self.assertEqual(self.row()['reason'], 'death_timeout')

    def test_no_accept_before_received(self):
        from unittest.mock import patch
        mode = patch.object(config, "RECEIPT_MODE", "responder")
        mode.start()
        self.addCleanup(mode.stop)
        self.say()
        data = self.claim()
        self.marks = data['submission_marks']
        self.assertEqual(self.submit()['reason'], 'not_received')

    def test_transaction_rollback(self):
        with self.assertRaises(RuntimeError):
            with self.m.store.transaction() as calls:
                calls[self.k]['destination_id'] = '破損'
                raise RuntimeError('保存前障害')
        self.assertEqual(self.row()['destination_id'], self.k)

    def test_late_generation_discarded(self):
        self.accepted()
        def generate(sentence, path):
            self.m.close(self.k)
            raise RuntimeError('取消')
        worker = AudioWorker(self.m, self.tmp.name, dry_run=False, generator=generate)
        self.assertFalse(worker.generate(self.k, 1))
        self.assertEqual(self.row()['accepted'][0]['units'][0]['play'], 'cancelled')

    def test_missing_announcement_finishes_once(self):
        self.m.close(self.k, 'death_timeout')
        self.m.finish_close(self.k)
        self.m.finish_close(self.k)
        self.assertEqual(sum(e['kind']=='announcement' for e in self.row()['events']), 1)
        self.assertEqual(self.row()['state'], 'CLOSED')

    def test_current_utterance_excluded_from_history(self):
        self.say()
        self.assertEqual(self.claim()['recent_history'], [])

    def test_boot_changed_invalidates(self):
        other = CallManager(self.m.store, lambda: self.now, 'new-boot')
        Monitor(other).tick()
        self.assertEqual(self.row()['reason'], 'pc_restart')

    # --- 二段提出 ---
    def test_two_stage_flow(self):
        self.received()
        first = self.submit(mark=self.marks['first'], sentences=('第一文。',))
        self.assertEqual(first['status'], 'accepted')
        self.assertEqual(first['part_no'], 1)
        self.assertFalse(first['done'])
        # 第1段では次の合図を作らない
        self.assertEqual(len(self.row()['signals']), 1)
        self.assertEqual(self.row()['utterances'][0]['state'], 'first_accepted')
        # 第1段の受理だけで生成と再生を始められる
        worker = AudioWorker(self.m, Path(self.tmp.name)/'audio')
        self.assertTrue(worker.generate(self.k, first['accept_no']))
        p = Playback(self.m)
        self.assertEqual(p.start_next(self.k), ('unit', first['accept_no'], 0))
        p.complete(self.k, ('unit', first['accept_no'], 0))
        # 最終段：残りだけを差分提出する
        final = self.submit(mark=self.marks['final'], sentences=('残りの文。',))
        self.assertEqual(final['status'], 'accepted')
        self.assertTrue(final['done'])
        self.assertEqual(self.row()['utterances'][0]['state'], 'accepted')
        self.assertEqual(len(self.row()['signals']), 2)
        # 最終受理で死亡判定は止まる
        self.now = 1000
        Monitor(self.m).tick()
        self.assertEqual(self.row()['state'], 'ACTIVE')

    def test_final_before_first_rejected(self):
        self.received()
        result = self.submit(mark=self.marks['final'], sentences=('残り。',))
        self.assertEqual(result['status'], 'rejected')
        self.assertEqual(result['reason'], 'order')

    def test_complete_after_first_rejected(self):
        self.received()
        self.submit(mark=self.marks['first'], sentences=('第一文。',))
        result = self.submit(mark=self.marks['complete'], sentences=('全文。',))
        self.assertEqual(result['status'], 'rejected')

    def test_first_after_complete_rejected(self):
        self.received()
        self.submit()
        result = self.submit(mark=self.marks['first'], sentences=('第一文。',))
        self.assertEqual(result['status'], 'rejected')

    def test_receipt_mark_cannot_submit(self):
        self.received()
        result = self.h.submit_script(dict(session_mark=self.mark,
            sentences=['返答'], response_type='確認・はい/いいえ'))
        self.assertEqual(result['status'], 'rejected')
        self.assertEqual(result['reason'], 'invalid_mark')

    def test_duplicate_first_stage(self):
        self.received()
        first = self.submit(mark=self.marks['first'], sentences=('第一文。',))
        self.assertEqual(self.submit(mark=self.marks['first'], sentences=('第一文。',)), first)
        self.assertEqual(self.submit(mark=self.marks['first'], sentences=('別の文。',))['status'], 'rejected')
        self.assertEqual(len(self.row()['accepted']), 1)

    def test_first_stage_must_be_single_sentence(self):
        self.received()
        result = self.submit(mark=self.marks['first'], sentences=('一文目。', '二文目。'))
        self.assertEqual(result['status'], 'rejected')

    def test_first_stage_does_not_stop_death(self):
        self.received()
        self.submit(mark=self.marks['first'], sentences=('第一文。',))
        self.now = 60
        Monitor(self.m).tick()
        self.assertEqual(self.row()['reason'], 'death_timeout')

    def test_first_stage_only_then_leave(self):
        self.received()
        first = self.submit(mark=self.marks['first'], sentences=('第一文。',))
        AudioWorker(self.m, Path(self.tmp.name)/'audio').generate(self.k, first['accept_no'])
        self.m.close(self.k, 'left')
        row = self.row()
        self.assertEqual(row['utterances'][0]['state'], 'failed')
        self.assertEqual(row['accepted'][0]['units'][0]['play'], 'cancelled')
        self.assertFalse(any(a['done'] for a in row['accepted']))

    # --- 待機句（R5） ---
    def test_wait_phrase_stage1_and_cancel_on_body(self):
        self.say('今日の会議の資料をまとめておいてほしいんだけど、時間がある時でいいよ')
        self.now = 6.999
        Monitor(self.m).tick()
        self.assertEqual(self.row()['waits'], [])
        self.now = 7.0
        Monitor(self.m).tick()
        waits = self.row()['waits']
        self.assertEqual(len(waits), 1)
        self.assertEqual(waits[0]['stage'], 1)
        self.assertEqual(waits[0]['kind'], 'cache')
        self.assertIn(waits[0]['type_id'], (
            'wait_sukoshi_matte', 'wait_chotto_matte', 'wait_kangaeru_ne',
            'wait_matometeru'))
        # 本文が受理されたら、未開始の待機句は取り消される
        data = self.claim()
        self.m.marked(data['session_mark'], 'received')
        self.submit(mark=data['submission_marks']['complete'])
        self.assertEqual(self.row()['waits'][0]['play'], 'cancelled')

    def test_wait_phrase_not_fired_after_body(self):
        self.say()
        data = self.claim()
        self.m.marked(data['session_mark'], 'received')
        self.now = 3
        self.submit(mark=data['submission_marks']['complete'])
        self.now = 30
        Monitor(self.m).tick()
        self.assertEqual(self.row()['waits'], [])

    def test_wait_phrase_stage2_topic(self):
        text = ('パスタの話なんだけど、今度の週末にパスタを作ってみようと'
                '思っていて、必要な材料と作る手順を最初から最後まで'
                '教えてほしいんだよね')
        self.assertGreater(len(text), 60)
        self.say(text)
        self.now = 7.0
        Monitor(self.m).tick()
        self.now = 10.0
        Monitor(self.m).tick()
        waits = self.row()['waits']
        self.assertEqual([w['stage'] for w in waits], [1, 2])
        self.assertEqual(waits[1]['kind'], 'topic')
        self.assertIn('パスタ', waits[1]['text'])
        self.assertEqual(waits[1]['gen'], 'planned')
        worker = AudioWorker(self.m, Path(self.tmp.name)/'audio')
        self.assertTrue(worker.generate_wait(self.k, waits[1]['id']))
        self.assertEqual(self.row()['waits'][1]['gen'], 'ready')

    def test_wait_phrase_stage2_fallback(self):
        n = self.m.begin(self.k, 'entry')
        self.now = 9  # 発話時間9秒＝長い発話。話題の語は取れない文。
        self.m.confirm(self.k, 'entry', n, 'あれどうなった')
        self.now = 16.0
        Monitor(self.m).tick()
        self.now = 19.0
        Monitor(self.m).tick()
        waits = self.row()['waits']
        self.assertEqual([w['stage'] for w in waits], [1, 2])
        self.assertEqual(waits[1]['kind'], 'cache')
        self.assertEqual(waits[1]['type_id'], 'wait_mou_sukoshi')

    def test_wait_phrases_switch_off(self):
        old = config.WAIT_PHRASES
        config.WAIT_PHRASES = False
        try:
            self.say()
            self.now = 30
            Monitor(self.m).tick()
            self.assertEqual(self.row()['waits'], [])
        finally:
            config.WAIT_PHRASES = old

    # --- 入りの最小限の検出（J3） ---
    def test_first_wait_deadline(self):
        # start の登録だけでは期限は解除されない
        self.now = 89.999
        Monitor(self.m).tick()
        self.assertEqual(self.row()['state'], 'ACTIVE')
        self.now = 90
        Monitor(self.m).tick()
        self.assertEqual(self.row()['reason'], 'first_wait_timeout')
        # 期限後に届いた待受では復活しない
        result = self.claim()
        self.assertEqual(result['status'], 'closed')
        self.assertEqual(result['reason'], 'first_wait_timeout')

    def test_first_wait_cleared_by_wait(self):
        self.claim()
        self.now = 200
        Monitor(self.m).tick()
        self.assertEqual(self.row()['state'], 'ACTIVE')
        self.assertIsNone(self.row()['reason'])

    # --- 通話の最大長なし（J2） ---
    def test_no_call_max_length(self):
        self.claim()
        self.accepted()
        self.next_signal()
        self.now = 2000
        self.accepted()
        self.assertEqual(self.row()['state'], 'ACTIVE')
        self.assertIsNone(self.row()['reason'])

    # --- 返答の種類の名前（J5） ---
    def test_response_type_names(self):
        self.received()
        ok = self.submit(response_type='曖昧・確認が正解')
        self.assertEqual(ok['status'], 'accepted')
        self.next_signal()
        self.received()
        ng = self.submit(response_type='曖昧・確認')
        self.assertEqual(ng['status'], 'rejected')

    # --- 通話後の外側の処理（J6） ---
    def test_archive_handoff(self):
        self.accepted()
        self.m.close(self.k)
        self.m.finish_close(self.k)
        out = Path(self.tmp.name)/'summary.json'
        reconcile(self.m, self.k, out)
        self.assertEqual(self.row()['post']['archive']['status'], 'pending')
        self.assertTrue(complete_archive(self.m, self.k, 'external-process'))
        self.assertEqual(self.row()['post']['archive']['status'], 'done')
        self.assertEqual(self.row()['post']['archive']['executor'], 'external-process')
        # 照合を重ねても完了は巻き戻らない。完了の記録も一度だけ。
        reconcile(self.m, self.k, out)
        self.assertEqual(self.row()['post']['archive']['status'], 'done')
        self.assertFalse(complete_archive(self.m, self.k, 'external-process'))

    # --- 自動再接続（R6） ---
    def test_reconnect_delays_and_tail(self):
        p = ReconnectPolicy()
        p.note_present()
        delays = []
        for _ in range(12):
            g = p.begin_attempt()
            delays.append(p.note_failure(g))
        self.assertEqual(delays, [5, 10, 20, 30] + [30]*8)
        g = p.begin_attempt()
        self.assertIsNone(p.note_failure(g))  # 上限12回

    def test_reconnect_only_while_present(self):
        p = ReconnectPolicy()
        g = p.begin_attempt()
        self.assertIsNone(p.note_failure(g))
        p.note_present()
        self.assertEqual(p.note_failure(g), 5)
        p.note_leave()
        g = p.begin_attempt()
        self.assertIsNone(p.note_failure(g))

    def test_reconnect_generation_and_reset(self):
        p = ReconnectPolicy()
        p.note_present()
        g1 = p.begin_attempt()
        self.assertEqual(p.note_failure(g1), 5)
        # 再試行の待ちがある間は重ねない
        self.assertIsNone(p.note_failure(g1))
        g2 = p.begin_attempt()
        # 古い世代の結果は現在の試行に適用しない
        self.assertIsNone(p.note_failure(g1))
        self.assertFalse(p.note_ready(g1))
        self.assertEqual(p.note_failure(g2), 10)
        g3 = p.begin_attempt()
        self.assertTrue(p.note_ready(g3))
        self.assertEqual(p.retry_count, 0)
        g4 = p.begin_attempt()
        self.assertEqual(p.note_failure(g4), 5)

    # --- タグ変換とF0ゲート（R2／R3） ---
    def test_tag_act_rules(self):
        text, category = tag_act.apply_tag_act('大丈夫、ゆっくり休んでね。')
        self.assertEqual(category, 'comfort_strong')
        self.assertTrue(text.startswith('[gentle, comforting, warm, tender]'))
        text, category = tag_act.apply_tag_act('彼が入院したんだ。')
        self.assertEqual(category, 'serious_skip')
        self.assertEqual(text, '彼が入院したんだ。')
        text, category = tag_act.apply_tag_act('明日の会議は3時からです。')
        self.assertEqual(category, 'factual_weak')
        old = tag_act.TAG_ACT
        tag_act.TAG_ACT = False
        try:
            self.assertEqual(tag_act.apply_tag_act('今日はいい天気だね。')[1], 'off')
        finally:
            tag_act.TAG_ACT = old

    def _sine(self, path, freq, seconds=0.5, sr=16000):
        with wave.open(str(path), 'wb') as w:
            w.setparams((1, 2, sr, 0, 'NONE', 'not compressed'))
            frames = b''.join(
                int(8000 * math.sin(2 * math.pi * freq * i / sr)).to_bytes(
                    2, 'little', signed=True)
                for i in range(int(sr * seconds)))
            w.writeframes(frames)

    def test_f0_gate_regenerates_weak(self):
        self.received()
        result = self.submit(sentences=('今日はいい天気だね。',))
        def generate(text, path):
            if 'bright and cheerful' in text:
                self._sine(path, 300)
            else:
                self._sine(path, 150)
            return True
        worker = AudioWorker(self.m, Path(self.tmp.name)/'audio',
                             dry_run=False, generator=generate)
        self.assertTrue(worker.generate(self.k, result['accept_no']))
        unit = self.row()['accepted'][0]['units'][0]
        self.assertTrue(unit['category'].endswith('+f0_retry'))
        self.assertLess(tag_act.f0_median_wav(unit['path']), 260)

    def test_tagged_failure_retries_untagged(self):
        self.received()
        result = self.submit(sentences=('今日はいい天気だね。',))
        calls = []
        def generate(text, path):
            calls.append(text)
            if '[' in text:
                raise RuntimeError('タグで失敗')
            self._sine(path, 150)
            return True
        worker = AudioWorker(self.m, Path(self.tmp.name)/'audio',
                             dry_run=False, generator=generate)
        self.assertTrue(worker.generate(self.k, result['accept_no']))
        self.assertEqual(len(calls), 2)
        self.assertNotIn('[', calls[1])
        self.assertEqual(self.row()['accepted'][0]['units'][0]['gen'], 'ready')

if __name__ == '__main__':
    unittest.main()
