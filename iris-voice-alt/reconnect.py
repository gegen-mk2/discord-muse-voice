"""自動再接続の方針（R6）。

現行ブリッジ ${BRIDGE_LEGACY_ROOT}/index.mjs の再接続の実装
（2026-12-24 本番反映・検収済み）から、規則だけを取り出したもの。
実際の接続は持たず、「次の試行まで何秒待つか」「試行してよいか」を
判断する部品。接続側はこの判断に従う。

現行から読み取った規則：
- 遅延は 5／10／20／30 秒。系列の末尾を超えた分は 30 秒を繰り返す
  （現行は delays[min(試行回数, 系列の長さ-1)] で末尾を引いている）。
- 再試行は最大 12 回。在室中のみ。再試行の待ちが既にある間は
  新しい待ちを重ねない。
- 成功の判定は、応答可能状態（Ready）への到達。Ready に成功したら
  再試行回数は 0 に戻る（現行は join 成功時に joinRetryCount = 0）。
- 接続試行には世代を持たせる。新しい試行と退室で世代が進み、古い
  世代の試行の成功・失敗は現在の接続に適用しない。
- 接続試行が Ready を待つ上限は、初回参加 20 秒、確立後の切断の
  復旧 15 秒（現行の entersState の値）。
"""
import config


class ReconnectPolicy:
    def __init__(self):
        self.present = False        # 対象が在室中か
        self.generation = 0         # 接続試行の世代
        self.retry_count = 0        # Ready 成功で 0 に戻る
        self.pending_delay = None   # 予約済みの再試行の遅延（秒）

    def note_present(self):
        self.present = True

    def note_leave(self):
        """退室。世代を進めて、進行中の試行と予約済みの再試行を
        無効にする。接続が無い状態でも即時に呼んでよい。"""
        self.present = False
        self.generation += 1
        self.pending_delay = None

    def begin_attempt(self):
        """新しい接続試行の開始。世代を進めて、その番号を返す。
        予約済みの再試行は消費されたものとして消す。"""
        self.generation += 1
        self.pending_delay = None
        return self.generation

    def note_ready(self, generation):
        """試行が Ready に到達した。現在の世代の試行だけが成功に
        なり、再試行回数を 0 に戻す。古い世代なら False。"""
        if generation != self.generation:
            return False
        self.retry_count = 0
        self.pending_delay = None
        return True

    def note_failure(self, generation):
        """試行の失敗。次に試行してよいまでの遅延（秒）を返す。
        試行しない場合は None（古い世代／不在／上限到達／既に
        再試行の待ちが予約済み）。"""
        if generation != self.generation:
            return None
        if not self.present:
            return None
        if self.pending_delay is not None:
            return None
        if self.retry_count >= config.RECONNECT_MAX:
            return None
        delays = config.RECONNECT_DELAYS
        delay = delays[min(self.retry_count, len(delays) - 1)]
        self.retry_count += 1
        self.pending_delay = delay
        return delay
