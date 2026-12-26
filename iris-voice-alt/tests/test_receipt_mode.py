"""受領の主体と保存境界を偽時計・一時DBで検証する。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import config
from store import Store
from call_manager import CallManager
from handoff_server import HandoffServer
from monitor import Monitor
from signal_sender import SignalSender

class ReceiptModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 0.0
        self.m = CallManager(Store(Path(self.tmp.name)/'calls.sqlite3'), lambda: self.now, 'test')
        self.k = self.m.join('entry')['call_id']
        self.m.activate(self.k)
        self.m.greeting_done(self.k)
        self.sid = self.row()['current_signal_id']
        self.h = HandoffServer(self.m)
    def row(self): return self.m.store.get(self.k)
    def claim(self):
        self.m.start(self.k,self.sid)
        n=self.m.begin(self.k,'entry')
        self.m.confirm(self.k,'entry',n,'発話')
        return self.h.wait_data(dict(op='wait',call_id=self.k,signal_id=self.sid))
    def submit(self,g,purpose='complete'):
        body=dict(session_mark=g['submission_marks'][purpose],sentences=['返答。'],response_type=config.RESPONSE_TYPES[0])
        return self.h.submit_script(body)
    def test_pc_atomic_and_repeat(self):
        with patch.object(config,'RECEIPT_MODE','pc'):
            self.now=10
            # claimの保存が終了する前にも取得と受領が共存することを観察する。
            original=self.m.record_receipt
            def record(c,u):
                self.assertEqual(u['state'],'claimed')
                self.assertEqual(c['signals'][-1]['claimed'],u['no'])
                self.assertIsNone(self.row()['utterances'][0]['received'])
                original(c,u)
                self.assertEqual(u['received'],10)
            with patch.object(self.m,'record_receipt',side_effect=record): g=self.claim()
            self.assertEqual(g['receipt_mode'],'pc')
            self.now=20
            self.assertEqual(self.m.claim(self.k,self.sid,'owner')['reason'],'invalid_wait')
            for _ in range(2):self.h.wait_data(dict(op='received',session_mark=g['session_mark']))
            u=self.row()['utterances'][0]
            self.assertEqual(u['received'],10)
            self.assertEqual(sum(e['kind']=='transcript_received' for e in self.row()['events']),1)
    def test_atomic_rollback(self):
        with patch.object(config,'RECEIPT_MODE','pc'):
            with patch.object(self.m,'record_receipt',side_effect=RuntimeError('保存中断')):
                with self.assertRaises(RuntimeError): self.claim()
            u=self.row()['utterances'][0]
            self.assertEqual(u['state'],'ready');self.assertIsNone(u['received'])
            self.assertIsNone(self.row()['signals'][-1]['claimed'])
    def test_responder_receipt(self):
        with patch.object(config,'RECEIPT_MODE','responder'):
            g=self.claim();self.assertEqual(g['receipt_mode'],'responder')
            self.assertIsNone(self.row()['utterances'][0]['received'])
            self.assertEqual(self.submit(g)['reason'],'not_received')
            self.now=12;self.h.wait_data(dict(op='received',session_mark=g['session_mark']))
            self.assertEqual(self.row()['utterances'][0]['received'],12)
            self.assertEqual(self.submit(g)['status'],'accepted')
    def test_death_boundaries(self):
        for mode,origin in (('pc',0),('responder',10)):
            for offset in (-.001,0,.001):
                with self.subTest(mode=mode,offset=offset), patch.object(config,'RECEIPT_MODE',mode):
                    self.setUp()
                    g=self.claim();self.now=10
                    self.h.wait_data(dict(op='received',session_mark=g['session_mark']))
                    self.now=origin+60+offset;Monitor(self.m).tick()
                    self.assertEqual(self.row()['state']=='ACTIVE',offset<0)
    def test_two_stage_and_idempotency(self):
        g=self.claim()
        self.assertEqual(self.submit(g,'final')['reason'],'order')
        first=self.submit(g,'first');self.assertEqual(first['status'],'accepted')
        self.assertEqual(self.submit(g,'first'),first)
        final=self.submit(g,'final');self.assertEqual(final['status'],'accepted')
        self.assertEqual(self.submit(g,'final'),final)
        self.assertEqual(len(self.row()['accepted']),2)
    def test_retry_detection_independent_of_receipt(self):
        with patch('signal_sender.subprocess.run'):
            SignalSender(self.m,dry_run=False,command=['模擬']).send(self.k,self.sid)
        # 受領記録があっても、未待受の配送済み合図は期限で送り直す。
        n=self.m.begin(self.k,'entry');self.m.confirm(self.k,'entry',n,'発話')
        with self.m.edit(self.k) as c:c['utterances'][0]['received']=69
        self.now=70;Monitor(self.m).tick()
        new=self.row()['current_signal_id'];self.assertNotEqual(new,self.sid)
        self.assertEqual(self.m.start(self.k,self.sid)['reason'],'stale_signal')
        self.assertEqual(self.m.claim(self.k,self.sid,'late')['reason'],'stale_signal')
        self.sid=new;self.m.start(self.k,new)
        self.m.claim(self.k,new,'owner')
        self.now=91;Monitor(self.m).tick()
        self.assertEqual(self.row()['current_signal_id'],new)
