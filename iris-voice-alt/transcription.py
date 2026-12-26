import io
import math
import shutil
import struct
import time
import uuid
import wave
from pathlib import Path
import config

"""実STTは注入した関数で接続する。模擬では確定文字列を登録する。"""


# ---------------------------------------------------------- STT filter
# 現行 voice_core.py の誤変換対策を移植（2026-12-24、bridge-stt-diff.md
# の突合で欠けが判明したための復活）。関数の中身と照合規則は現行と
# 同一に保つ。値とフレーズの一覧は config.py に置く。

def wav_rms_bytes(wav_bytes):
    try:
        with wave.open(io.BytesIO(wav_bytes)) as w:
            raw = w.readframes(w.getnframes())
        if len(raw) < 2:
            return 0.0
        samples = struct.unpack("<%dh" % (len(raw) // 2),
                                raw[:len(raw) // 2 * 2])
        return math.sqrt(sum(s * s for s in samples) / len(samples))
    except Exception:
        return 9999.0


def wav_rms(path):
    try:
        with open(path, "rb") as f:
            return wav_rms_bytes(f.read())
    except Exception:
        return 9999.0


def is_stt_hallucination(text, extra=()):
    norm = (text or "").strip().rstrip("。．.!！?？ ")
    return norm in config.STT_HALLUCINATIONS or norm in set(extra)
class Transcription:
    def __init__(self, manager, transcriber=None):
        self.manager, self.transcriber = manager, transcriber

    def begin(self, call_id, entry_id):
        return self.manager.begin(call_id, entry_id)

    def confirm(self, call_id, entry_id, no, text):
        self.manager.confirm(call_id, entry_id, no, text)

    def _drop_quiet(self, call_id, path):
        """音量による事前の足切り。落としたら True を返す。現行の
        Discord 経路と同じく、発話としては数えず、文字起こしにも
        出さない。音量を測れないファイルは wav_rms が大きな値を
        返すため、そのまま通る（現行と同じ意味づけ）。"""
        if not config.STT_FILTER:
            return False
        rms = wav_rms(path)
        if rms >= config.STT_RMS_MIN:
            return False
        with self.manager.edit(call_id) as c:
            self.manager.event(c, 'stt_drop', reason='rms',
                               rms=round(rms, 1))
        return True

    def _drop_hallucination(self, call_id, no, text):
        """既知の誤変換フレーズと空文の除外。落としたら True を
        返す。落とした発話は失敗扱い（理由 hallucination）にして、
        応答役へは渡らないようにする。"""
        if not config.STT_FILTER:
            return False
        if text and not is_stt_hallucination(
                text, extra=config.DISCORD_EXTRA_HALLUCINATIONS):
            return False
        with self.manager.edit(call_id) as c:
            u = c['utterances'][no - 1]
            u.update(state='failed', failure='hallucination',
                     wait_plan=None)
            self.manager.event(c, 'stt_drop', no=no,
                               reason='hallucination',
                               text=(text or '')[:60])
            c['revision'] += 1
        return True

    def from_file(self, call_id, entry_id, path):
        if self.transcriber is None:
            raise RuntimeError('実STTの接続は未設定')
        if self._drop_quiet(call_id, path):
            return None
        n = self.begin(call_id, entry_id)
        text = self.transcriber(path)
        if self._drop_hallucination(call_id, n, text):
            return None
        self.confirm(call_id, entry_id, n, text)
        return n

    def ingest_audio(self, call_id, entry_id, path):
        with wave.open(str(path), 'rb') as wav:
            duration = wav.getnframes() / wav.getframerate()
        if self.transcriber is None:
            raise RuntimeError('実STTの接続は未設定')
        if self._drop_quiet(call_id, path):
            return None
        no = self.begin(call_id, entry_id)
        with self.manager.edit(call_id) as c:
            next(u for u in c['utterances'] if u['no'] == no)['began'] -= duration
        text = self.transcriber(path)
        if self._drop_hallucination(call_id, no, text):
            return None
        self.confirm(call_id, entry_id, no, text)
        return no


class FileQueueTranscriber:
    """一時名でコピーしてから公開し、確定結果だけを待つ。"""
    def __init__(self, in_dir, out_dir, timeout_seconds):
        self.in_dir, self.out_dir = Path(in_dir), Path(out_dir)
        self.timeout_seconds = timeout_seconds

    def __call__(self, path):
        self.in_dir.mkdir(parents=True, exist_ok=True)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        name = uuid.uuid4().hex
        source = self.in_dir / (name + '.wav')
        temp = source.with_suffix('.tmp')
        result = self.out_dir / (name + '.txt')
        try:
            shutil.copyfile(path, temp)
            temp.replace(source)
            deadline = time.monotonic() + self.timeout_seconds
            while not result.exists():
                if time.monotonic() >= deadline:
                    raise RuntimeError('文字起こしが時間切れ')
                time.sleep(0.05)
            return result.read_text(encoding='utf-8')
        finally:
            for item in (temp, source, result):
                item.unlink(missing_ok=True)
