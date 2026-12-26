"""別案専用の確定STTキュー。CUDA設定・変換・後処理は現行と同じ。"""
import glob
import os
import sys
import time
import wave
from pathlib import Path

def _ensure_cuda_libs():
    if os.environ.get("STT_ENV_OK") == "1":
        return
    paths = [p for p in os.environ.get('STT_CUDA_LIB_DIRS', '').split(os.pathsep) if p]
    if paths:
        cur = os.environ.get("LD_LIBRARY_PATH", "")
        os.environ["LD_LIBRARY_PATH"] = ":".join(paths + ([cur] if cur else []))
    os.environ["STT_ENV_OK"] = "1"
    os.execvpe(sys.executable, [sys.executable] + sys.argv, os.environ)


def load_audio(path):
    with wave.open(path, "rb") as w:
        p = w.getparams()
        frames = w.readframes(w.getnframes())
    audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if p.nchannels > 1:
        audio = audio[:: p.nchannels]
    if p.framerate != 16000:
        n = int(len(audio) * 16000 / p.framerate)
        audio = np.interp(
            np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio
        ).astype(np.float32)
    return audio


def main():
    if not os.environ.get('STT_MODEL'):
        print('STT_MODEL は必須です（未設定または空文字）', file=sys.stderr)
        raise SystemExit(1)
    _ensure_cuda_libs()
    global np
    import numpy as np
    from faster_whisper import WhisperModel
    base = Path(os.environ.get('STT_QUEUE_DIR') or str(Path(__file__).resolve().parent / 'queue'))
    incoming, outgoing = base / 'stt_in', base / 'stt_out'
    incoming.mkdir(parents=True, exist_ok=True)
    outgoing.mkdir(parents=True, exist_ok=True)
    ready, stop = base / 'stt_ready', base / 'stt_stop'
    ready.unlink(missing_ok=True)
    stop.unlink(missing_ok=True)
    model = WhisperModel(os.environ['STT_MODEL'], device='cuda', compute_type='float16')
    segs, _ = model.transcribe(np.zeros(16000, dtype=np.float32), language='ja', beam_size=1, without_timestamps=True)
    ''.join(s.text for s in segs)
    ready.write_text('ready')
    try:
        while not stop.exists():
            jobs = sorted(incoming.glob('*.wav'))
            if not jobs:
                time.sleep(0.1)
                continue
            wav = jobs[0]
            try:
                segs, _ = model.transcribe(load_audio(str(wav)), language='ja', beam_size=1, without_timestamps=True)
                text = ''.join(s.text for s in segs).strip()
            except Exception as exc:
                print(f'確定ジョブ失敗: {exc}', flush=True)
                text = ''
            temp = outgoing / (wav.stem + '.txt.tmp')
            temp.write_text(text, encoding='utf-8')
            temp.replace(outgoing / (wav.stem + '.txt'))
            wav.unlink(missing_ok=True)
    finally:
        ready.unlink(missing_ok=True)

if __name__ == '__main__':
    main()
