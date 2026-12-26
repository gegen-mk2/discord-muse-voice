"""指定CLIで不足する固定音声だけを生成する。"""
import os
import shutil
import subprocess
import wave
from pathlib import Path
import config
SPEECH = os.environ.get('TTS_COMMAND') or 'tts-cli'
TTS_DIR = Path(os.environ.get('TTS_WORK_DIR') or str(config.ROOT / 'state/tts'))
TEXTS = {'greeting': '準備できたよ。話しかけて。', 'silence': 'そろそろ切るね',
         'death': 'ごめん、少し調子が悪いみたい。一度切るね。また入り直して',
         'first_wait': 'ごめん、うまく繋がらなかったみたい。一度切るね。また入り直して',
         'signal_wait_timeout': 'すまない、通話の調子が悪いようだ、あとで掛け直してくれ'}


def generate(text, path):
    import uuid
    missing = [key for key in ('TTS_MODEL', 'TTS_VOICE', 'TTS_CODEC_DECODER')
               if not os.environ.get(key)]
    if missing:
        raise RuntimeError('CLI生成に必須の環境変数が未設定または空文字: ' + ', '.join(missing))
    folder = TTS_DIR / 'alt-live'
    folder.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex
    source = folder / (name + '.txt')
    output = folder / (name + '.wav')
    try:
        source.write_text(text + '\n', encoding='utf-8')
        with source.open(encoding='utf-8') as stream:
            subprocess.run([SPEECH, 'tts', os.environ['TTS_MODEL'], '--add-voice',
                'me=' + os.environ['TTS_VOICE'], '--voice', 'me', '--speed', '1.10',
                '--seed', '46', '--codec-decoder', os.environ['TTS_CODEC_DECODER'], '-o', 'alt-live/' + output.name],
                stdin=stream, cwd=TTS_DIR, check=True, capture_output=True, timeout=180)
        with wave.open(str(output), 'rb') as wav:
            if not wav.getnframes():
                raise RuntimeError('生成音声が空')
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(output, path)
        return True
    finally:
        source.unlink(missing_ok=True)
        output.unlink(missing_ok=True)


def main():
    for name, text in TEXTS.items():
        path = config.ROOT / 'assets/announcements' / (name + '.wav')
        if not path.exists():
            generate(text, path)
        with wave.open(str(path), 'rb') as wav:
            print(f'{path.name}: {path.stat().st_size} bytes, {wav.getnframes()/wav.getframerate():.3f} 秒')

if __name__ == '__main__':
    main()
