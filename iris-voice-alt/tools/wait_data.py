"""標準入力のJSON一件を受け、標準出力にJSON一件を返す。"""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from store import Store
from call_manager import CallManager
from handoff_server import HandoffServer


def main():
    try:
        result = HandoffServer(CallManager(Store())).wait_data(json.load(sys.stdin))
    except Exception as exc:
        result = dict(status='error', reason=str(exc))
    print(json.dumps(result, ensure_ascii=False))

if __name__ == '__main__':
    main()
