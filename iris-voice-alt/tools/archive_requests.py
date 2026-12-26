"""外側の実行主体へアーカイブ依頼を渡し、完了を記録する。"""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from store import Store
from call_manager import CallManager
from after_call import complete_archive


def dispatch(manager, data):
    if data['op'] == 'list':
        return [dict(call_id=c['call_id'], destination_id=c['destination_id'])
                for c in manager.store.all()
                if (c.get('post') or {}).get('archive', {}).get('status') == 'pending']
    if data['op'] == 'complete':
        return dict(completed=complete_archive(manager, data['call_id'], data['executor']))
    raise ValueError('未対応の操作')


def main():
    try:
        result = dispatch(CallManager(Store()), json.load(sys.stdin))
    except Exception as exc:
        result = dict(status='unknown', reason=str(exc))
    print(json.dumps(result, ensure_ascii=False))

if __name__ == '__main__':
    main()
