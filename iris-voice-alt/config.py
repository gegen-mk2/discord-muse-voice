"""確定値と未決定の暫定値。"""
import os
from pathlib import Path
ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / 'state/calls.sqlite3'
SPEED = 1.10
SENTENCE_GAP = 0.9
DEATH_SECONDS = 60
SILENCE_SECONDS = 300
# 預かりの上限は確定事項（2026-12-24 利用者決定）：最大8件・確定から60秒、
# 超えた分は古い順に捨てる。
BUFFER_LIMIT = 8
BUFFER_SECONDS = 60
# 合図を送る時点の遅れ（秒）。2026-12-24 21:33 の利用者決定で 0秒に確定
# （合図は保持されるため、遅らせる意味がない）。
SIGNAL_DELAY_SECONDS = 0.0
# 最初のターンが待ちに入るまでの期限（秒）。「開始指示から登録（待受
# 開始）まで」の期限として置かれた 90秒を対応値として採用した。計測
# 区間は入室検知からだが、検知から合図送信までは PC 側の処理で、合図の
# 配送実測は中央値 0.30 秒のため、90秒を入室検知起点に置く。
FIRST_WAIT_SECONDS = 90
# 待機句：
# 文字起こし確定から 7.0 秒で汎用の待機句、長い発話（8秒超または60字超）の
# 時だけ 10.0 秒で話題の語を使った待機句をもう一段。相槌・埋め草とは
# 別のスイッチで有効にする（J1 で締めの段階処理は入れないため、待機句
# は 7秒／10秒の2段まで）。
WAIT_PHRASES = True
WAIT_FIRST_SECONDS = 7.0
WAIT_SECOND_SECONDS = 10.0
WAIT_LONG_DURATION = 8
WAIT_LONG_CHARS = 60
# 自動再接続（R6）。出所は現行ブリッジ index.mjs（2026-12-24 本番反映）：
# 遅延 5／10／20／30 秒、系列を超えた分は末尾の 30 秒を繰り返す、最大
# 12 回、在室中のみ。成功の判定は応答可能状態（Ready）への到達で、
# Ready に成功したら再試行回数は 0 に戻る。接続試行の Ready 待ち上限は
# 初回参加 20 秒、確立後の復旧 15 秒。
RECONNECT_DELAYS = (5, 10, 20, 30)
RECONNECT_MAX = 12
# 仕様値として保持する。現行Pythonコードには未接続（未参照）。
JOIN_READY_SECONDS = 20
# 仕様値として保持する。現行Pythonコードには未接続（未参照）。
RECOVERY_READY_SECONDS = 15
# 誤変換対策（2026-12-24、現行 voice_core.py の STT フィルタを移植。
# bridge-stt-diff.md の突合で、別案の取り込み口に2段の対策が欠けて
# いたことが判明したための復活で、設計変更ではない）。
# 切り替えは現行と同じ環境変数 IRIS_STT_FILTER（既定オン、"0" で切る。
# 現行 voice_app.py と同じ読み方）。
STT_FILTER = (os.environ.get("IRIS_STT_FILTER") or "1") != "0"
# 音量による事前の足切り：録音の平均音量（RMS）がこの値未満なら、
# 文字起こしに出さずに捨てる。現行の実測根拠（本人の声は RMS
# 416〜1151、無音の断片はほぼ0）も現行のまま引き継ぐ。
STT_RMS_MIN = 200
# 既知の誤変換フレーズ：文字起こし結果が一致したら発話として
# 扱わない。5件が本体。Discord 入口の追加2件（はい／うん）は現行の
# DISCORD_EXTRA_HALLUCINATIONS と同じ位置づけで、別案は Discord
# 経路のため取り込み口で常時こちらも適用する。
STT_HALLUCINATIONS = {
    "ご視聴ありがとうございました", "ご清聴ありがとうございました",
    "チャンネル登録よろしくお願いします", "お疲れ様でした",
    "ありがとうございました",
}
DISCORD_EXTRA_HALLUCINATIONS = {"はい", "うん"}
# 以下は未決定の暫定値。実測値ではない。
HISTORY_LIMIT = 8
STT_SECONDS = 30  # 実接続フェーズで実測して確定（2026-12-24）。
# 別案専用STTデーモンの実測：音声5.9秒→0.4秒、21.8秒→0.4秒、
# 41.2秒→0.5秒、82.0秒→1.0秒、120.3秒→最大3.3秒（各2回）。
# 最悪実測（120秒の音声、現実の発話より遥かに長い）の約9倍に置いた。
# これを超えた文字起こしは詰まりとして発話を失敗扱いにする。
# 返答の種類の名前は短答指示の正式名に統一する（J5、2026-12-24決定）。
RESPONSE_TYPES = ('確認・はい/いいえ', '理由・比較・手順', '感情・受け止め',
                  '数字・時刻・約束', '曖昧・確認が正解', '雑談の受け')

# 配送済み合図の待受到達期限と、同じ論理合図の送り直し上限。
SIGNAL_WAIT_SECONDS = 20
FIRST_SIGNAL_WAIT_SECONDS = 70
SIGNAL_RETRY_MAX = 2

# 受領登録の主体。変更後は駆動ループを再起動する。
RECEIPT_MODE = "pc"  # "pc" または "responder"
