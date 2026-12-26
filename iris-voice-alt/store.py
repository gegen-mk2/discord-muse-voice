"""通話の関連記録を一つのSQLiteトランザクションで保存する。"""
import json
import sqlite3
import time
import threading
from contextlib import contextmanager
from pathlib import Path
from config import DATABASE

class Store:
    def __init__(self, path=DATABASE):
        self._timing = threading.local()
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, data TEXT NOT NULL)')

    # 計測値は呼び出しスレッドごとに保持する。接続開始から終了までを測る。
    @property
    def last_transaction_ms(self):
        return getattr(self._timing, "last", 0.0)

    @property
    def total_transaction_ms(self):
        return getattr(self._timing, "total", 0.0)

    @property
    def transaction_count(self):
        return getattr(self._timing, "count", 0)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute('PRAGMA synchronous=FULL')
        return db

    @contextmanager
    def transaction(self):
        started = time.perf_counter()
        db = self.connect()
        try:
            db.execute('BEGIN IMMEDIATE')
            original = dict(db.execute('SELECT id,data FROM calls'))
            calls = {k: json.loads(v) for k, v in original.items()}
            yield calls
            for k, v in calls.items():
                encoded = json.dumps(v, ensure_ascii=False)
                if original.get(k) != encoded:
                    db.execute('INSERT OR REPLACE INTO calls VALUES (?,?)', (k, encoded))
            for k in original.keys() - calls.keys():
                db.execute('DELETE FROM calls WHERE id=?', (k,))
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
            elapsed = (time.perf_counter() - started) * 1000
            # 同一Storeを使う作業スレッド同士で計測が混ざらないようにする。
            self._timing.last = elapsed
            self._timing.total = self.total_transaction_ms + elapsed
            self._timing.count = self.transaction_count + 1

    def all(self):
        with self.connect() as db:
            return [json.loads(v) for (v,) in db.execute('SELECT data FROM calls')]

    def get(self, call_id):
        return next(c for c in self.all() if c['call_id'] == call_id)
