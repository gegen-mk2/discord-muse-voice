"""配送済み合図の期限と世代交代を、模擬時計・一時保存で調べる。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import config
from call_manager import CallManager
from store import Store
from signal_sender import SignalSender, signal_message
from monitor import Monitor
from playback import Playback


class Measure2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'state/calls.sqlite3'
        self.now = 0.0
        self.m = CallManager(Store(self.path), lambda: self.now, 'test')
        self.k = self.m.join('entry')['call_id']
        self.m.activate(self.k)
        self.m.greeting_done(self.k)
        self.sid = self.row()['current_signal_id']

    def row(self):
        return self.m.store.get(self.k)

    def deliver(self, sid=None):
        with patch('signal_sender.subprocess.run'):
            SignalSender(self.m, dry_run=False, command=['模擬']).send(self.k, sid or self.sid)

    def tick(self):
        Monitor(self.m).tick()

    def follow(self):
        with self.m.edit(self.k) as c:
            c['first_wait_at'] = 0
            c['signals'][0]['state'] = 'done'
            self.sid = self.m.signal(c, 'accepted')['signal_id']

    def say(self):
        n = self.m.begin(self.k, 'entry')
        self.m.confirm(self.k, 'entry', n, '模擬の発話')
        return n

    def get(self, sid=None):
        sid = sid or self.sid
        self.assertEqual(self.m.start(self.k, sid)['status'], 'started')
        return self.m.claim(self.k, sid, 'owner')

    def submit(self, got, purpose='complete', text='模擬の返答。'):
        return self.m.marked(got['submission_marks'][purpose], 'submit',
            dict(session_mark=got['submission_marks'][purpose], sentences=[text],
                 response_type=config.RESPONSE_TYPES[0]))

    def test_deadline_boundaries(self):
        for entry, limit in ((True,70),(False,20)):
            for offset in (-.001,0,.001):
                with self.subTest(entry=entry,offset=offset):
                    # 各境界を独立した通話にする。
                    self.now=0
                    self.k=self.m.join(str((entry,offset)))['call_id']
                    self.m.activate(self.k)
                    self.sid=self.row()['current_signal_id']
                    if not entry: self.follow()
                    self.deliver(); self.now=limit+offset; self.tick()
                    self.assertEqual(len(self.row()['signals']), (1 if entry else 2)+(offset>=0))

    def test_start_alone(self):
        self.follow();self.deliver();self.m.start(self.k,self.sid)
        self.now=20;self.tick()
        self.assertNotEqual(self.row()['current_signal_id'],self.sid)

    def test_wait_before_delivery(self):
        self.follow();self.get();self.deliver();self.now=25;self.tick()
        self.assertEqual(self.row()['current_signal_id'],self.sid)
        self.assertEqual(self.row()['signals'][-1]['waiting_at'],0)

    def test_immediate_claim(self):
        self.follow();self.deliver();self.say();got=self.get()
        self.now=30;self.tick()
        self.assertEqual(self.row()['current_signal_id'],self.sid)
        self.assertEqual(self.row()['utterances'][0]['received'], 0)
        self.assertEqual(got['status'],'utterance')

    def test_wait_wins_before_deadline(self):
        self.follow();self.deliver();self.now=19.999;self.get()
        self.now=20;self.tick();self.assertEqual(self.row()['current_signal_id'],self.sid)

    def test_expiry_wins_and_old_start_not_busy(self):
        self.follow();self.deliver();self.m.start(self.k,self.sid)
        self.now=20;self.tick();new=self.row()['current_signal_id']
        self.assertEqual(self.m.start(self.k,self.sid)['reason'],'stale_signal')
        self.assertEqual(self.m.claim(self.k,self.sid,'late')['reason'],'stale_signal')
        self.assertEqual(self.m.start(self.k,new)['status'],'started')

    def test_claim_itself_expires(self):
        self.follow();self.deliver();self.m.start(self.k,self.sid);self.now=20
        self.assertEqual(self.m.claim(self.k,self.sid,'late')['reason'],'stale_signal')

    def test_parallel_new_wait(self):
        self.follow();self.deliver();self.now=20;self.tick()
        self.sid=self.row()['current_signal_id'];self.say();self.m.start(self.k,self.sid)
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda o:self.m.claim(self.k,self.sid,o),['a','b']))
        self.assertEqual(sum(r['status']=='utterance' for r in results),1)

    def test_process_claim(self):
        self.say();self.m.start(self.k,self.sid)
        code='''import json,sys
from store import Store
from call_manager import CallManager
m=CallManager(Store(sys.argv[1]),lambda:0,'test')
print(json.dumps(m.claim(sys.argv[2],sys.argv[3],sys.argv[4])))
'''
        procs=[subprocess.Popen([sys.executable,'-c',code,str(self.path),self.k,self.sid,o],
             stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for o in ('a','b')]
        results=[]
        for p in procs:
            out,err=p.communicate(timeout=20);self.assertEqual(p.returncode,0,err)
            results.append(json.loads(out))
        self.assertEqual(sum(r['status']=='utterance' for r in results),1)

    def test_retry_limit(self):
        self.follow()
        root=self.sid
        for attempt in range(3):
            self.sid=self.row()['current_signal_id'];self.deliver()
            s=self.row()['signals'][-1]
            self.assertEqual((s['root_signal_id'],s['attempt']),(root,attempt))
            self.now+=20;self.tick()
        self.assertEqual(self.row()['reason'],'signal_wait_timeout')
        self.m.finish_close(self.k)
        self.assertEqual(self.row()['events'][-2]['result'],'missing_asset')

    def test_first_90_priority(self):
        self.deliver();self.now=70;self.tick()
        self.sid=self.row()['current_signal_id'];self.deliver();self.now=90;self.tick()
        self.assertEqual(self.row()['reason'],'first_wait_timeout')

    def test_unknown(self):
        self.follow()
        with self.m.edit(self.k) as c:c['signals'][-1]['delivery']='unknown'
        self.now=100;self.tick()
        self.assertEqual(self.row()['current_signal_id'],self.sid)

    def test_leave_before_send(self):
        self.follow()
        with patch('signal_sender.config.SIGNAL_DELAY_SECONDS',.001), patch(
             'signal_sender.time.sleep',side_effect=lambda _:self.m.close(self.k)), patch(
             'signal_sender.subprocess.run') as run:
            SignalSender(self.m,False,['模擬']).send(self.k,self.sid)
            run.assert_not_called()
        self.assertEqual(self.m.start(self.k,self.sid)['status'],'closed')
        self.assertEqual(self.m.claim(self.k,self.sid,'late')['status'],'closed')
        self.assertIsNone(Playback(self.m).start_next(self.k))

    def test_buffer_time_and_wait_cancel(self):
        self.get();self.say();self.now=7;self.tick()
        with self.m.edit(self.k) as c:
            w=dict(c['waits'][0]);w['id']=999;w['play']='playing';c['waits'].append(w)
        self.now=59.999;self.tick();self.assertEqual(self.row()['utterances'][0]['state'],'ready')
        self.now=60;self.tick();c=self.row()
        self.assertEqual(c['utterances'][0]['failure'],'buffer_timeout')
        self.assertEqual([w['play'] for w in c['waits']],['cancelled','playing'])

    def test_buffer_count_and_recovery_order(self):
        self.follow();self.deliver()
        for _ in range(8):self.say()
        self.now=7;self.tick();self.assertTrue(all(u['state']=='ready' for u in self.row()['utterances']))
        self.say();self.assertEqual(self.row()['utterances'][0]['failure'],'buffer_limit')
        self.assertEqual(self.row()['waits'][0]['play'],'cancelled')
        self.now=20;self.tick();self.sid=self.row()['current_signal_id']
        got=self.get();self.assertEqual(got['utterance']['no'],2)
        self.assertEqual(got['excluded_utterances'],[dict(no=1,reason='buffer_limit')])

    def test_first_accept_and_idempotency(self):
        self.say();got=self.get();self.m.marked(got['session_mark'],'received')
        first=self.submit(got,'first');self.assertEqual(len(self.row()['signals']),1)
        self.assertEqual(first,self.submit(got,'first'))
        self.assertEqual(self.submit(got,'first','別本文')['reason'],'different_body')
        final=self.submit(got,'final');self.assertEqual(len(self.row()['signals']),2)
        self.assertEqual(final,self.submit(got,'final'))
        self.assertEqual(len(self.row()['accepted']),2)

    def test_death_boundary(self):
        self.follow();self.deliver();self.now=19;self.say();got=self.get()
        self.m.marked(got['session_mark'],'received');self.now=78.999;self.tick()
        self.assertEqual(self.row()['state'],'ACTIVE')
        self.now=79;self.tick();self.assertEqual(self.row()['reason'],'death_timeout')

    def test_old_records(self):
        with self.m.edit(self.k) as c:
            del c['current_signal_id']
            for s in c['signals']:
                for key in ('root_signal_id','attempt','generation','supersedes','superseded_by',
                            'boot_id','delivered_at','waiting_at','wait_deadline'):del s[key]
        self.assertEqual(self.m.start(self.k,self.sid)['status'],'started')

    def test_done_and_cancelled_start(self):
        for state in ('done','cancelled'):
            with self.m.edit(self.k) as c:c['signals'][-1]['state']=state
            self.assertEqual(self.m.start(self.k,self.sid)['reason'],'stale_signal')

    def test_received_submit_defense(self):
        self.say();got=self.get()
        with self.m.edit(self.k) as c:self.m.signal(c,'accepted')
        self.assertEqual(self.m.marked(got['session_mark'],'received')['reason'],'stale_signal')
        self.assertEqual(self.submit(got)['reason'],'stale_signal')

    def test_boot_mismatch(self):
        self.deliver();self.m.boot_id='different';self.now=70;self.tick()
        self.assertEqual(self.row()['reason'],'pc_restart')

    def test_wait_during_delivery_save(self):
        self.follow();self.m.start(self.k,self.sid)
        def receive(*args,**kwargs):
            self.assertIsNone(self.m.claim(self.k,self.sid,'early'))
        with patch('signal_sender.subprocess.run',side_effect=receive):
            SignalSender(self.m,False,['模擬']).send(self.k,self.sid)
        self.now=20;self.tick();self.assertEqual(self.row()['current_signal_id'],self.sid)

    def test_late_delivered_after_leave(self):
        self.say();got=self.get()
        with patch('signal_sender.subprocess.run',side_effect=lambda *a,**kw:self.m.close(self.k)):
            SignalSender(self.m,False,['模擬']).send(self.k,self.sid)
        self.assertEqual(self.row()['signals'][0]['delivery'],'delivered')
        self.assertEqual(self.m.marked(got['session_mark'],'received')['reason'],'inactive')
        self.assertEqual(self.submit(got)['reason'],'inactive')
        self.assertEqual(self.row()['accepted'],[])
        self.assertIsNone(Playback(self.m).start_next(self.k))

    def test_retry_preserves_wait_stage_and_confirmed(self):
        self.follow();self.deliver();self.say();self.now=7;self.tick()
        before=self.row()['utterances'][0]
        self.now=20;self.tick();after=self.row()['utterances'][0]
        self.assertEqual(before['wait_stage'],after['wait_stage'])
        self.assertEqual(before['confirmed'],after['confirmed'])
        self.assertIsNone(after['received'])
        self.now=60;self.tick();self.assertEqual(self.row()['utterances'][0]['failure'],'buffer_timeout')

    def test_atomic_expiry_only_one_reservation(self):
        self.follow();self.deliver();self.now=20
        with ThreadPoolExecutor(2) as pool:list(pool.map(lambda _:self.tick(),range(2)))
        self.assertEqual(len(self.row()['signals']),3)
        self.assertEqual(self.row()['signals'][-1]['attempt'],1)
