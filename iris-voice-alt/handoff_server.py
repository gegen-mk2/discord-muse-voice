"""ローカル道具のデータ受付。ネットワーク公開はしない。"""
import time
from call_manager import uid
from pathlib import Path
from runner import notify_wake

class HandoffServer:
    def __init__(self, manager, authorized=True):
        self.manager, self.authorized = manager, authorized

    def wait_data(self, data):
        if not self.authorized:
            return dict(status='error', reason='unauthorized')
        op = data['op']
        if op == 'received':
            return self.manager.marked(data['session_mark'], 'received')
        if op == 'start':
            return self.manager.start(data['call_id'], data['signal_id'])
        if op != 'wait':
            return dict(status='error', reason='invalid_op')
        owner = uid()
        started = time.perf_counter()
        polls, db_ms, prior_ms = 0, 0.0, 0.0
        while True:
            attempt = time.perf_counter()
            before = self.manager.store.total_transaction_ms
            metrics = {}
            polls += 1
            result = self.manager.claim(data['call_id'], data['signal_id'], owner, metrics)
            db_ms += self.manager.store.total_transaction_ms - before
            if metrics.get('prior_blocked'):
                prior_ms += (time.perf_counter() - attempt) * 1000
            if result is not None:
                if result['status'] == 'utterance':
                    elapsed = (time.perf_counter() - started) * 1000
                    with self.manager.edit(data['call_id']) as c:
                        event = next(e for e in reversed(c['events'])
                                     if e['kind'] == 'claimed' and e['no'] == result['utterance']['no'])
                        event.update(wait_polls=polls, wait_elapsed_ms=elapsed,
                                     db_ms=db_ms, prior_wait_ms=prior_ms)
                return result
            time.sleep(0.05)

    def submit_script(self, data):
        if not self.authorized:
            return dict(status='rejected', reason='unauthorized')
        result = self.manager.marked(data.get('session_mark'), 'submit', data)
        if result['status'] == 'accepted':
            notify_wake(Path(self.manager.store.path).parent)
        return result
