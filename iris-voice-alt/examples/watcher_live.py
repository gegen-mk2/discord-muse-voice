"""入退室フラグを制御部のイベントJSONに翻訳する実装例。"""
import argparse
import json
import os
import tempfile
import time
from pathlib import Path


def read(queue_dir, name):
    try:
        return int((queue_dir / name).read_text().strip())
    except (OSError, ValueError):
        return 0


def write_event(events_dir, name, data):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                     dir=events_dir, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(data, stream)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, events_dir / name)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--queue-dir', type=Path, required=True)
    parser.add_argument('--events-dir', type=Path, required=True)
    parser.add_argument('--interval', type=float, default=0.25)
    args = parser.parse_args()
    args.events_dir.mkdir(parents=True, exist_ok=True)
    last_join = last_leave = 0
    while True:
        j = read(args.queue_dir, 'join.flag')
        l = read(args.queue_dir, 'leave.flag')
        if j > last_join and j > l:
            last_join = j
            write_event(args.events_dir, 'entry.json', dict(entry_id=f'discord-{j}'))
            print(f'entry {j}', flush=True)
        if l > last_leave and l >= j:
            last_leave = l
            write_event(args.events_dir, 'leave.json', {})
            print(f'leave {l}', flush=True)
        time.sleep(args.interval)


if __name__ == '__main__':
    main()
