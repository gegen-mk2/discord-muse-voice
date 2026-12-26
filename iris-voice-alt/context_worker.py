"""持ち越し事項は外側の計算結果を履歴の版とともに保存する。

計算と保存は応答役の外側が担う（J4）。応答役からの申告は受けない。
計算器は通話の記録（確定発話・受理済みの返答・再生状態）を受け取る
形で差し込み、確かな更新結果を作れない場合は「未更新」のままにする。"""
from config import HISTORY_LIMIT


def _reply_of(c, no):
    """発話への返答の集約。段ごとの文章と、完了したか、各文の
    再生状態を返す。受理が無ければ None。"""
    parts = [a for a in c['accepted'] if a['no'] == no]
    if not parts:
        return None
    parts.sort(key=lambda a: a['part_no'])
    sentences = [s for a in parts for s in a['result']['sentences']]
    plays = [unit['play'] for a in parts for unit in a['units']]
    if all(p == 'done' for p in plays):
        playback = 'done'
    elif any(p == 'playing' for p in plays):
        playback = 'playing'
    elif any(p in ('failed', 'cancelled') for p in plays):
        playback = 'interrupted'
    else:
        playback = 'pending'
    return dict(sentences=sentences,
                complete=any(a['done'] for a in parts),
                playback=playback)


def snapshot(c, before_no=None):
    current = next((v for v in reversed(c['carryovers']) if v['input_revision'] == c['revision']), None)
    history = []
    for u in [u for u in c['utterances'] if u['text'] is not None and (before_no is None or u['no'] < before_no)][-HISTORY_LIMIT:]:
        reply = _reply_of(c, u['no'])
        history.append(dict(no=u['no'], text=u['text'],
            reply=reply['sentences'] if reply else None,
            reply_complete=reply['complete'] if reply else None,
            playback=reply['playback'] if reply else None))
    return dict(carryover=dict(status='updated', version=current['version'],
        through_utterance_no=current['through'], items=current['items']) if current else
        dict(status='未更新'), recent_history=history)


class ContextWorker:
    def __init__(self, manager):
        self.manager = manager

    def compute(self, k, calculator):
        c = self.manager.store.get(k)
        items = calculator(snapshot(c)['recent_history'])
        return self.publish(k, c['revision'], len(c['utterances']), items)

    def publish(self, k, revision, through, items):
        with self.manager.edit(k) as c:
            if revision != c['revision'] or any(v['input_revision'] >= revision for v in c['carryovers']):
                return False
            c['carryovers'].append(dict(version=len(c['carryovers'])+1,
                input_revision=revision, through=through, items=items))
            return True
