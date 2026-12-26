"""受理順の単一再生（R4／R5）。本文の文と待機句を、同じ再生の
制御に通し、重ねずに順に再生する。再生中の発話では止めない。
完了通知はブリッジから明示的に受ける。

再生対象の識別子は ('unit', accept_no, 文の番号) または
('wait', 待機句の番号) の組で返す。"""
import shutil
from pathlib import Path


class Playback:
    def __init__(self, manager, dry_run=True, queue=None, stopper=None):
        self.manager, self.dry_run, self.queue = manager, dry_run, queue
        self.stopper = stopper

    def _items(self, c):
        """再生順の候補一覧。(seq, 識別子, 記録) を seq 順に返す。
        本文の文は受理時に、待機句は発火時に seq を割り当てる。"""
        items = []
        for a in c['accepted']:
            for idx, unit in enumerate(a['units']):
                items.append((unit['seq'], ('unit', a['accept_no'], idx), unit))
        for w in c['waits']:
            items.append((w['id'], ('wait', w['id']), w))
        return sorted(items, key=lambda x: x[0])

    def _find(self, c, item_id):
        if item_id[0] == 'unit':
            a = next(a for a in c['accepted'] if a['accept_no'] == item_id[1])
            return a['units'][item_id[2]]
        return next(w for w in c['waits'] if w['id'] == item_id[1])

    def start_next(self, k):
        with self.manager.edit(k) as c:
            if c['state'] != 'ACTIVE' or not c['present'] or c['greeting'] == 'playing':
                return None
            for _seq, item_id, rec in self._items(c):
                if rec['play'] in ('done', 'failed', 'cancelled'):
                    continue
                if rec['play'] == 'playing' or rec['gen'] != 'ready':
                    return None
                if not self.dry_run and rec.get('path'):
                    if self.queue is None:
                        raise RuntimeError('再生待ちフォルダは未設定')
                    target = Path(self.queue) / Path(rec['path']).name
                    temp = target.with_suffix('.tmp')
                    shutil.copyfile(rec['path'], temp)
                    temp.replace(target)
                rec['play'] = 'playing'
                c['revision'] += 1
                self.manager.event(c, 'play_start', item=item_id,
                                   dry_run=self.dry_run)
                return item_id
            return None

    def complete(self, k, item_id, success=True):
        with self.manager.edit(k) as c:
            rec = self._find(c, item_id)
            if rec['play'] == 'playing':
                rec['play'] = 'done' if success else 'failed'
                c['revision'] += 1
                self.manager.event(c, 'play_end', item=item_id,
                                   success=success)

    def stop(self, k):
        self.manager.close(k)
        if not self.dry_run and self.stopper:
            self.stopper(k)
