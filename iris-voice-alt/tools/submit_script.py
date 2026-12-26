"""台本の提出を受け付ける。提出は印・文章・返答の種類の3項目だけ。
段の区別は印の用途で表す（一括提出用／第1段用／最終段用）。
通信失敗時も再送しない。"""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from store import Store
from call_manager import CallManager
from handoff_server import HandoffServer


def main():
    try:
        result = HandoffServer(CallManager(Store())).submit_script(json.load(sys.stdin))
    except Exception as exc:
        result = dict(status='unknown', reason=str(exc))
    print(json.dumps(result, ensure_ascii=False))

if __name__ == '__main__':
    main()
