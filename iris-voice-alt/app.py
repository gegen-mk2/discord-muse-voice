"""隔離された模擬実行の入口。実動作は明示した --run で起動する。"""
import argparse
import json
import tempfile
from pathlib import Path
from store import Store
from call_manager import CallManager
from discord_adapter import DiscordAdapter
from handoff_server import HandoffServer
from signal_sender import SignalSender
from audio_worker import AudioWorker
from playback import Playback
from after_call import reconcile


def simulate(directory):
    m = CallManager(Store(Path(directory)/'calls.sqlite3'))
    m.recover()
    d, h = DiscordAdapter(m), HandoffServer(m)
    c = d.enter('simulation-entry')
    k, sid = c['call_id'], c['signals'][0]['signal_id']
    m.greeting_done(k)
    SignalSender(m).send(k, sid)
    h.wait_data(dict(op='start', call_id=k, signal_id=sid))
    d.say(k, c['entry_id'], '模擬試験です。二段提出で答えてください。')
    data = h.wait_data(dict(op='wait', call_id=k, signal_id=sid))
    h.wait_data(dict(op='received', session_mark=data['session_mark']))
    marks = data['submission_marks']
    worker = AudioWorker(m, Path(directory)/'audio')
    p = Playback(m)
    # 第1段：第一文だけを先に出し、受理されたら生成と再生を始める。
    first = h.submit_script(dict(session_mark=marks['first'],
        sentences=['模擬試験を受け付けました。'], response_type='確認・はい/いいえ'))
    worker.generate(k, first['accept_no'])
    item = p.start_next(k)
    p.complete(k, item)
    # 最終段：残りを差分提出する。
    result = h.submit_script(dict(session_mark=marks['final'],
        sentences=['二段提出の流れを確認しました。'], response_type='確認・はい/いいえ'))
    c = m.store.get(k)
    SignalSender(m).send(k, c['signals'][-1]['signal_id'])
    worker.generate(k, result['accept_no'])
    item = p.start_next(k)
    p.complete(k, item)
    d.leave(k)
    m.finish_close(k)
    reconcile(m, k, Path(directory)/'summary.json')
    return result


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--simulate', action='store_true')
    modes.add_argument('--run', action='store_true')
    parser.add_argument('--adapter', choices=['mock', 'discord'])
    for name in ('captures', 'events', 'playback-sink'):
        parser.add_argument('--' + name)
    parser.add_argument('--state-dir', default=str(__import__('config').DATABASE.parent))
    args = parser.parse_args()
    if args.run:
        if args.adapter == 'discord':
            parser.error('独立Botの資格情報が未設定')
        if args.adapter is None or not all((args.captures, args.events, args.playback_sink)):
            parser.error('--run には --adapter mock、--captures、--events、--playback-sink が必要')
        from runner import run
        run(args)
    if args.simulate:
        with tempfile.TemporaryDirectory() as directory:
            print(json.dumps(simulate(directory), ensure_ascii=False))

if __name__ == '__main__':
    main()
