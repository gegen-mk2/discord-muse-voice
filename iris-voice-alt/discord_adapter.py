"""実Discord接続なし。入退室イベントと確定ファイルの接続口。

再接続の方針は reconnect.ReconnectPolicy（現行ブリッジの規則を
移したもの）に従う。実接続の段階では、接続試行の開始・Ready到達・
失敗をこの方針へ知らせ、返された遅延だけ待って試行する。"""
from pathlib import Path
from transcription import Transcription
from reconnect import ReconnectPolicy
import config


class DiscordAdapter:
    def __init__(self, manager):
        self.manager = manager
        self.stt = Transcription(manager)
        self.seen = set()
        self.reconnect = ReconnectPolicy()

    def enter(self, entry_id):
        self.reconnect.note_present()
        c = self.manager.join(entry_id)
        self.manager.activate(c['call_id'])
        return self.manager.store.get(c['call_id'])

    def leave(self, k):
        # 接続が無い状態でも、退室は即時に記録する（現行の規則）。
        self.reconnect.note_leave()
        self.manager.close(k, 'left')

    # --- 実接続の段階で接続側から呼ぶ受け口 ---
    def join_attempt(self):
        """接続試行の開始。世代番号を返す。"""
        return self.reconnect.begin_attempt()

    def join_ready(self, generation):
        """試行が応答可能状態（Ready）に到達した。"""
        return self.reconnect.note_ready(generation)

    def join_failed(self, generation):
        """試行の失敗。次の試行までの遅延（秒）、試行しない場合は
        None を返す。"""
        return self.reconnect.note_failure(generation)

    def say(self, k, entry_id, text):
        n = self.stt.begin(k, entry_id)
        self.stt.confirm(k, entry_id, n, text)
        return n

    def poll_captures(self, folder, on_capture):
        # 書込み完了の判断はブリッジ側の確定通知と接続する必要がある。
        for path in sorted(Path(folder).glob('*.wav')):
            if path not in self.seen:
                on_capture(path)
                self.seen.add(path)
