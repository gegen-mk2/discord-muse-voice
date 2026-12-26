"""監視専用プロセス。importでは起動しない。"""
import time
import config
from store import Store
from call_manager import CallManager

class Monitor:
    def __init__(self, manager):
        self.manager = manager

    def tick(self):
        for row in self.manager.store.all():
            if row['state'] not in ('PREPARING', 'ACTIVE', 'CLOSING'):
                continue
            with self.manager.edit(row['call_id']) as c:
                self.manager.expire(c)

    def run(self):
        while True:
            self.tick()
            deadlines = []
            now = self.manager.clock()
            for c in self.manager.store.all():
                if c['state'] in ('PREPARING', 'ACTIVE'):
                    if c['first_wait_at'] is None:
                        deadlines.append(c['entered'] + config.FIRST_WAIT_SECONDS)
                    if c['idle'] is not None:
                        deadlines.append(c['idle'] + config.SILENCE_SECONDS)
                    deadlines.extend(u['received'] + config.DEATH_SECONDS
                        for u in c['utterances']
                        if u['received'] is not None and u['state'] not in ('accepted', 'failed'))
                    deadlines.extend(t for u in c['utterances']
                        if u.get('wait_plan')
                        for t in (u['wait_plan']['first_at'],
                                  u['wait_plan']['second_at']) if t is not None)
            time.sleep(max(0.001, min([0.1] + [d-now for d in deadlines])))

if __name__ == '__main__':
    Monitor(CallManager(Store())).run()
