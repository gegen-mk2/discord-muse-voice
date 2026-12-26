import os
"""送信開始を先に保存する。配送不明時の再送判定は取得監視で行う。"""
import subprocess
import json
import time
import config

ENTRY_INSTRUCTION = 'あなたは音声通話の応答役です。この合図IDで開始登録（op=start）してから待受（op=wait）を実行してください。開始登録と、応答役プロトコル（prompts/responder.md）の読み込み・短答指示（公開資料 mechanism.md の「応答役の指示と会話情報」）の読み込みを同じまとまりで並列に始めてください。読み込みの完了を開始登録や待受の開始の条件にしないでください。プロトコルの内容に従ってください。道具の呼び方は次のとおりです：認証済みSSHで制御部の作業ディレクトリへ接続し、標準入力に JSON を1件渡して python3 tools/wait_data.py を実行すると wait_data、tools/submit_script.py に変えると submit_script です。合図はこの後に JSON で届きます。パスの読み直しや探し直しはしないでください。JSON の形は次のとおりです。キー名はこの実例のとおりに使い、道具のソースや過去のチャットを調べて形式を確認しないでください。開始登録 {\"op\": \"start\", \"call_id\": \"合図のcall_id\", \"signal_id\": \"合図のsignal_id\"}／待受 {\"op\": \"wait\", \"call_id\": \"合図のcall_id\", \"signal_id\": \"合図のsignal_id\"}。受領登録と提出のJSON・印の使い分けはプロトコルに従ってください。'
ENTRY_INSTRUCTION = os.environ.get('RESPONDER_ENTRY_INSTRUCTION') or ENTRY_INSTRUCTION

SIGNAL_INSTRUCTION = '合図です。通話は続いています。この合図IDで開始登録（op=start）してから、wait_data で待受（op=wait）を実行してください。返答をチャットの本文に直接書かないでください。開始登録・待受応答の receipt_mode に従い、pc なら受領登録を呼ばず、responder なら待受の後に op=received を呼んでください。'

RETRY_INSTRUCTION = SIGNAL_INSTRUCTION + '待受受付が確認できないための送り直しです。この合図だけを見て返答を書かず、取得した発話への台本を提出してください。受理後は決めた手順どおり台本全文をチャットに記録して閉じてください。旧い合図・重複のエラーなら再待受せず閉じてください。'


def signal_message(k, s):
    message = (RETRY_INSTRUCTION if s.get('attempt', 0) else SIGNAL_INSTRUCTION)
    message += '\n' + json.dumps(dict(call_id=k, signal_id=s['signal_id']))
    if s['reason'] == 'entry':
        message = ENTRY_INSTRUCTION + '\n' + message
    return message

class SignalSender:
    def __init__(self, manager, dry_run=True, command=None):
        self.manager, self.dry_run = manager, dry_run
        self.command = command

    def send(self, k, sid):
        with self.manager.edit(k) as c:
            s = next(s for s in c['signals'] if s['signal_id'] == sid)
            if not self.manager.valid_signal(c, s) or s['delivery'] is not None:
                return
            s['delivery'] = 'unknown'
            self.manager.event(c, 'signal_send_start', signal_id=sid)
            dest = c['destination_id']
            reason = s['reason']
        if config.SIGNAL_DELAY_SECONDS > 0:
            time.sleep(config.SIGNAL_DELAY_SECONDS)
        with self.manager.edit(k) as c:
            s = next(s for s in c['signals'] if s['signal_id'] == sid)
            if not self.manager.valid_signal(c, s):
                return
            message = signal_message(k, s)
        result = 'dry_run'
        if not self.dry_run:
            if self.command is None:
                raise RuntimeError('実送信コマンドは未設定')
            try:
                subprocess.run([*self.command, 'send-user-msg', '--session-id', dest,
                    message], check=True, timeout=15,
                    capture_output=True)
                result = 'delivered'
            except (OSError, subprocess.SubprocessError):
                result = 'unknown'
        with self.manager.edit(k) as c:
            s = next(s for s in c['signals'] if s['signal_id'] == sid)
            s['delivery'] = result
            if result == 'delivered':
                s['delivered_at'] = self.manager.clock()
                seconds = (config.FIRST_SIGNAL_WAIT_SECONDS if s['reason'] == 'entry'
                           else config.SIGNAL_WAIT_SECONDS)
                s['wait_deadline'] = s['delivered_at'] + seconds
            self.manager.event(c, 'signal_delivery', signal_id=sid, result=result)
