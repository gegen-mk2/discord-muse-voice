# QUICKSTART（導入手順）

このリポジトリのコードを動かすための手順です。最初は外部送信・録音のない模擬実行（--simulate）で疎通を確認し、実接続はその後に進めます。

> **危険表示**：`--adapter mock` は名前こそ mock ですが、この経路は**実送信・実生成を行います**（合図の送信、音声の生成・再生キューへの投入まで実処理です）。模擬で済ませたい場合は `--simulate` を使ってください。`--adapter discord` は未設定エラーで停止します。

## 対応環境

| 項目 | 要件 |
|---|---|
| OS | Linux（単調増加時計、Unixソケット、`/proc/sys/kernel/random/boot_id` を使います） |
| Python | 3.12（制御部は標準ライブラリのみ。STTデーモンは別環境に numpy と faster-whisper が必要で、同梱デーモンは CUDA・float16 固定） |
| Node.js | 22.12.0 以上（ブリッジ用。@discordjs/voice 0.19.2 の engines 要件）。依存は `iris-discord-bridge-alt/package.json` のとおり（discord.js ^14.28.1、@discordjs/voice ^0.19.2、@discordjs/opus ^0.11.0、prism-media ^1.3.5、https-proxy-agent ^9.1.0）。初回はブリッジのディレクトリで `npm ci` を実行して依存を入れる |
| GPU | 同梱STTデーモンは CUDA・float16 固定のため、NVIDIA GPU と cuBLAS／cuDNN が必要。STT部品を差し替える場合はこの限りではありません |
| ffmpeg | ブリッジの再生・変換に必須。PATH にあること |
| その他 | 合図の送信コマンド `musegadget`（Muse Gadget SDK）が PATH にあること。応答役からPCへ接続するSSH認証 |

## ディレクトリ構成

```
.
├── README.md / QUICKSTART.md / mechanism.md / measurements.md / incidents.md / limitations.md
├── LICENSE（コード：MIT） / LICENSE-docs（資料：CC BY 4.0）
├── iris-voice-alt/          制御部（Python）
│   ├── app.py               入口（--simulate / --run）
│   ├── runner.py            実動作の駆動
│   ├── stt_daemon_alt.py    STTデーモン（ファイルキュー）
│   ├── tools/               応答役との受け渡し道具（wait_data / submit_script）
│   ├── prompts/responder.md 応答役の手順（プロトコル）
│   ├── examples/watcher_live.py 翻訳部品の実装例
│   ├── tests/               単体試験
│   └── state/ queue/        実行時データ（リポジトリには含めません）
└── iris-discord-bridge-alt/ Discordブリッジ（Node.js）
    └── index.mjs
```

## 環境変数（.env.example の項目説明）

実値は各自の環境のものを用意し、リポジトリや公開物には含めないでください。

ブリッジ（`iris-discord-bridge-alt/.env`）：

| 変数 | 説明 |
|---|---|
| DISCORD_TOKEN | 必須。自分のBotトークン |
| GUILD_ID / VOICE_CHANNEL_ID / TARGET_USER_ID | 必須。自分のサーバー、音声チャンネル、通話対象の利用者のID |
| SESSION_DIR | 任意。入退室フラグの共有ディレクトリ（既定は隣接する制御部の queue-discord） |
| SILENCE_MS | 任意。録音を区切る無音の継続時間ミリ秒（既定1000） |
| TEST_WAV | 任意。試験再生用のWAV |

制御部・STT・TTS：

| 変数 | 説明 |
|---|---|
| STT_MODEL | STT起動時必須。各自の音声認識モデル設定 |
| STT_QUEUE_DIR / STT_CUDA_LIB_DIRS | 任意。STTのキューとCUDAライブラリの場所。ただし制御部側が使うキューは制御部のルート配下 `queue/` に固定のため、デーモン側の STT_QUEUE_DIR はそれと一致させること（不一致だと文字起こしが届きません） |
| TTS_COMMAND | TTS CLIの実行ファイル（既定 tts-cli） |
| TTS_MODEL / TTS_VOICE / TTS_CODEC_DECODER | CLI生成時必須。モデル、声ファイル、デコーダ設定 |
| TTS_ADAPTER_PATH | 任意。通常経路のPythonアダプター。未指定・読込失敗時はCLIへ移行 |
| TTS_WORK_DIR | TTS作業ディレクトリ（既定 state/tts） |
| WAIT_AUDIO_DIR | 待機句音声の配置先（既定 assets/wait） |
| RESPONDER_ENTRY_INSTRUCTION | 実送信時に設定必須。応答役への開始指示の全文 |
| IRIS_STT_FILTER | 0で誤変換フィルタを無効化（既定は有効） |
| IRIS_TAG_ACT / IRIS_TAG_F0_GATE / IRIS_TOPIC_WAIT2 | 0でタグ変換／声の高さ検査／話題語つき待機句を無効化（コードの既定は有効）。ただし IRIS_TAG_ACT は、本システムの正式な運用設定では 0（無効）にして使います。接続するTTS部品がタグに対応しない場合も 0 にしてください |
| IRIS_TOPIC_STOP_WORDS | 任意。話題語の除外語の追加分を空白区切りで指定 |

### .env の読み込み方

ブリッジは起動コマンドの `--env-file=.env` で `.env` を自動で読みます。制御部・STT・TTS 側の Python は `.env` を自動では読みません。使う場合は、起動前にシェルへ読み込んでから各プロセスを起動してください。

```bash
cd iris-voice-alt
set -a; . ./.env; set +a
```

値にスペースが含まれる項目（開始指示の全文など）は、`.env` の中でシングルクォートで囲んでください。

```bash
RESPONDER_ENTRY_INSTRUCTION='応答役への開始指示の全文（スペースを含んでもよい）'
```

`.env.example` では任意項目をコメントアウトしています（必要な場合だけコメントを外して値を入れてください）。必須項目が未設定・空のまま起動すると、理由を表示して停止します。空文字は未設定（既定値）として扱います。

## 最初の実行：模擬（--simulate）

外部送信・録音・実生成のない入口です。一時ディレクトリ、模擬送信、無音生成を使います。

```bash
cd iris-voice-alt
python3 app.py --simulate
```

成功条件：終了コード0で、最後に受理結果のJSONが1件出力されること。出力には `"status": "accepted"` と `"done": true` が含まれます（模擬の発話への二段提出が最終段まで受理された結果です）。あわせて、模擬の入室→開始登録→待受→受領→第1段→最終段→退室→終了時まとめ（summary）までが例外なく通ります。

## 合図の送信部品（Gadget）の用意

合図の送信には Muse Gadget SDK の CLI（`musegadget`）を使います。導入と認証は SDK の配布手順に従い、自分の Muse アカウントで認証を済ませてください。`musegadget send-user-msg --session-id <送信先ID> <本文>` が実行できる状態が、実接続の前提です。PC側のプログラムは Claude の認証情報そのものは保持せず、認証は SDK 側が担います。送信先IDは通話開始時にPCが発行するUUIDで、チャットの生成は Muse 側の接続部（Gadget経由の配送側）が担います（mechanism.md「チャットと宛先」）。

## 音声アセットの用意

音声ファイルそのものは配布しません。実接続の前に、自分のTTS部品で次を用意してください。

- **定型音声**：`iris-voice-alt/` で `python3 announcements.py` を実行すると、不足分だけが生成され `assets/announcements/` に配置されます。対象は5種類（greeting／silence／death／first_wait／signal_wait_timeout）で、生成には TTS CLI の環境変数（TTS_COMMAND／TTS_MODEL／TTS_VOICE／TTS_CODEC_DECODER）が必要です。文面は announcements.py の TEXTS が正本です。
- **待機句の固定音声**：`WAIT_AUDIO_DIR`（既定 `assets/wait`）に、WAVファイルと `manifest.json` を置きます。manifest は `{"files": [{"type_id": "…", "path": "…"}, …]}` の形で、`type_id` は `wait_phrases.py` の WAIT_TEXTS のキー、`path` はそのディレクトリからの相対パスです。manifest が無い場合は、待機句の固定音声だけが無効になり、通話制御は継続します（話題語つき待機句はTTS生成のため manifest は不要です）。

## 実接続の前に（運用条件）

- **対象利用者の事前同意**を得てください。録音は、対象利用者の入室をブリッジが検知した時点で始まります（limitations.md「安全とプライバシー」参照）。
- **異常時の停止は運用者の仕事**です。異常終了時に Bot の実退出と録音の停止は自動では行われません。異常時は運用者がブリッジを停止し、Bot の退出と録音の停止を確認してください。
- **Muse 側に残る履歴**：発話の文字起こし・会話の文脈・台本は応答役のチャット（Muse 側）に送られ、履歴に残り得ます。PC側のデータを削除しても消えません。

## 実接続の起動順

実物の起動順序（駆動スクリプト drive.py に照合）：

0. 起動前の掃除：`queue-discord/` の残存する join.flag／leave.flag と、イベントディレクトリの残存する entry.json／leave.json を削除する。翻訳部品は既読値0から始めるため、残存があると過去の入退室を再取り込みします。
1. STTデーモン：専用Pythonで `stt_daemon_alt.py` を起動し、`queue/stt_ready` が現れるのを待つ（これがSTTの ready 条件）。
2. ブリッジ：初回のみ `npm ci` で依存を入れてから、`node --env-file=.env index.mjs`（`iris-discord-bridge-alt/`）を起動し、ログでログインを確認する（これがブリッジの ready 条件）。
3. 制御部：`python3 app.py --run --adapter mock --captures <録音ディレクトリ> --events <イベントディレクトリ> --playback-sink <再生キュー>`（**実送信・実生成を行います**。上記の危険表示を参照）。
4. 翻訳部品：ブリッジの join.flag／leave.flag を制御部の entry.json／leave.json へ変換する常駐処理を起動する。変換の契約は mechanism.md「再現環境と処理の接続」にあり、実装例は `iris-voice-alt/examples/watcher_live.py` に同梱しています。起動用スクリプト一式はリポジトリに含まれないため、各自の環境に合わせて用意してください。実装例の起動は次の形です（パスは自分の配置に合わせてください）。

```bash
python3 iris-voice-alt/examples/watcher_live.py --queue-dir <ブリッジの queue-discord> --events-dir <イベントディレクトリ>
```

正常時の見え方：対象利用者が音声チャンネルに入るとイベントディレクトリに entry.json が現れ、通話状態が state/calls.sqlite3 に記録され始めます。通話が終わると state に summary-<通話ID>.json が保存されます。

## 停止手順

各プロセスを通常の方法（Ctrl-Cまたはシグナル）で止めます。ブリッジと制御部が止まれば録音と再生は止まります。途中で止めた通話の状態は state/calls.sqlite3 に残り、次回起動時に未完了の通話は「PC再起動」として閉じられます。状態を完全に消す場合は state/ と録音・キューのディレクトリを削除してください（保持と削除の考え方は limitations.md「安全とプライバシー」参照）。

## うまくいかない時

- `--state-dir` は既定のままにしてください。変えると、応答役の道具（tools/wait_data.py／tools/submit_script.py）が参照する通話状態DBの場所とずれて、受け渡しが成立しません。
- `--adapter discord` で止まる：仕様です。実接続は `--adapter mock` 経路を使います。
- STTが始まらない：STT_MODEL と CUDA ライブラリの場所（STT_CUDA_LIB_DIRS）、`queue/stt_ready` の有無を確認してください。
- 合図が届かない：`musegadget` が PATH にあること、RESPONDER_ENTRY_INSTRUCTION が設定されていることを確認してください。送信CLIの成功は応答役の起動保証ではありません（mechanism.md「接続契約」参照）。
