"""通話後の外側の処理。再開せず、照合とまとめだけを行う。

チャットのアーカイブは、この処理が「依頼」として記録し、操作の
権限を持つ外側の実行主体が行う（J6）。PC側からはアーカイブを
直接実行しない。持ち越し事項の計算も外側の仕事で、計算器が
渡された時だけ通話の記録から計算する（J4）。"""
import json
from pathlib import Path


def ensure_post(c, manager):
    """通話後の処理の記録を用意する。重ねて呼んでも依頼は1つだけ。"""
    if c.get('post') is None:
        c['post'] = dict(
            archive=dict(status='pending', executor=None),
            carryover_computed=False)
        manager.event(c, 'post_tasks_registered')
    return c['post']


def reconcile(manager, k, output, calculator=None):
    with manager.edit(k) as c:
        if c['state'] != 'CLOSED':
            raise ValueError('終了後のみ照合可能')
        for s in c['signals']:
            s['reconciled'] = 'started' if s['started'] is not None else s['delivery'] or 'not_sent'
        for u in c['utterances']:
            u['acceptance_confirmed'] = any(a['no'] == u['no'] for a in c['accepted'])
        ensure_post(c, manager)
        manager.event(c, 'after_call_saved')
    if calculator is not None:
        from context_worker import ContextWorker
        computed = ContextWorker(manager).compute(k, calculator)
        with manager.edit(k) as c:
            if c.get('post') is not None:
                c['post']['carryover_computed'] = bool(computed)
            manager.event(c, 'carryover_computed', success=bool(computed))
    c = manager.store.get(k)
    Path(output).write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding='utf-8')
    return c


def complete_archive(manager, k, executor):
    """アーカイブの実行主体が、完了を記録する。依頼が無い通話や
    完了済みの依頼には何もしない。"""
    with manager.edit(k) as c:
        post = ensure_post(c, manager)
        if post['archive']['status'] == 'done':
            return False
        post['archive'] = dict(status='done', executor=executor)
        manager.event(c, 'archive_done', executor=executor)
        return True
