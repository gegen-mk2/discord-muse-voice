"""文単位の音声生成（R4）。受理した段の文を文ごとに生成し、できた
文から再生側へ渡せる状態にする。全文を生成して結合してから再生
する形は取らない。

生成の経路は現行と同じ変換層を通す（R2／R3）：
  文 → （本文全体の第一文だけ）感情・演技タグの変換 → 生成 →
  明るい系タグなら声の高さの検査（260Hz超で弱めのタグで1回だけ
  作り直し）→ タグ付き生成が失敗したら無タグで1回だけ再試行。
既定の試験音声は無音のみ。実生成は voice_app.py の tts_generate を
遅延 import する受け口だけを用意する。"""
import os
import importlib.util
import wave
from pathlib import Path
import config
import tag_act


_voice_module = None


def _voice_app():
    """現行 voice_app をこのプロセス専用に読み込む（現行プロセス
    とは状態を共有しない）。常駐ワーカーはこのプロセスの中で立つ。"""
    global _voice_module
    if _voice_module is None:
        adapter = os.environ.get('TTS_ADAPTER_PATH')
        if not adapter:
            raise RuntimeError('TTS_ADAPTER_PATH が未設定または空文字')
        spec = importlib.util.spec_from_file_location(
            "iris_local_voice", Path(adapter))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.SPEED = str(config.SPEED)
        _voice_module = module
    return _voice_module


def local_tts(sentence, path):
    """現行と同じ生成経路（常駐ワーカー→CLI）で1文を生成する。
    出力は TTS_DIR 側の alt-live/ に相対名で作り、指定パスへ写す。
    読み込みに失敗した時だけ、指定CLIの直接生成へ落とす。"""
    import shutil
    try:
        module = _voice_app()
    except Exception:
        from announcements import generate
        return generate(sentence, path)
    wav, ok = module.tts_generate(sentence, "alt-live/" + Path(path).name)
    if not ok:
        return False
    shutil.copyfile(wav, path)
    return True



class AudioWorker:
    def __init__(self, manager, directory=None, dry_run=True, generator=None):
        self.manager, self.dry_run = manager, dry_run
        self.directory = Path(directory or config.ROOT / 'state/audio')
        self.generator = generator or local_tts

    def _call_generator(self, text, path):
        """生成関数を1回呼び、成否を bool で返す。例外は失敗。"""
        try:
            result = self.generator(text, path)
        except Exception:
            return False
        if isinstance(result, bool):
            return result
        if isinstance(result, tuple):
            return bool(result[-1])
        return Path(path).exists()

    def _silent(self, path, seconds=0.2):
        with wave.open(str(path), 'wb') as wav:
            wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\0\0' * int(16000 * seconds))

    def gen_sentence(self, sentence, path, use_tag, tid=None):
        """1文を生成する。現行 _gen_sentence の規則：
        タグ変換 → 生成 → F0ゲート → 失敗時の再試行。
        (成否, タグの種類) を返す。"""
        if use_tag:
            gen_text, category = tag_act.apply_tag_act(sentence, tid=tid)
        else:
            gen_text, category = sentence, 'none'
        if self.dry_run:
            self._silent(path)
            return True, category
        ok = self._call_generator(gen_text, path)
        if ok and category in tag_act.F0_GATE_CATEGORIES and \
                tag_act.f0_gate_enabled():
            f0 = tag_act.f0_median_wav(path)
            if f0 is not None and f0 > tag_act.F0_GATE_HZ:
                if self._call_generator(tag_act.weak_text(sentence), path):
                    category = category + '+f0_retry'
        if not ok and gen_text != sentence:
            # タグ付き生成の失敗：無タグで1回だけ再試行する。
            ok = self._call_generator(sentence, path)
        elif not ok:
            # 無タグの失敗：1回だけ再試行する（現行の再試行に相当）。
            ok = self._call_generator(sentence, path)
        return ok, category

    def _part(self, c, accept_no):
        return next(a for a in c['accepted'] if a['accept_no'] == accept_no)

    def generate(self, k, accept_no):
        """受理した段の文を順に生成する。文ごとに完了を記録する
        ので、先頭の文ができ次第、再生を始められる。"""
        with self.manager.edit(k) as c:
            a = self._part(c, accept_no)
            if c['state'] != 'ACTIVE' or not c['present'] or \
                    a['entry_id'] != c['entry_id']:
                return False
            self.manager.event(c, 'generation_start', accept_no=accept_no)
        self.directory.mkdir(parents=True, exist_ok=True)
        all_ok = True
        for idx, _unit in enumerate(self._units(k, accept_no)):
            with self.manager.edit(k) as c:
                a = self._part(c, accept_no)
                unit = a['units'][idx]
                if c['state'] != 'ACTIVE' or not c['present'] or \
                        a['entry_id'] != c['entry_id'] or \
                        unit['gen'] == 'cancelled':
                    return False
                unit['gen'] = 'running'
                sentence = unit['sentence']
                use_tag = a['part_no'] == 1 and idx == 0
            path = self.directory / f'{k}-{accept_no}-{idx}.wav'
            ok, category = self.gen_sentence(
                sentence, path, use_tag, tid=f'{k}-{a["no"]}')
            with self.manager.edit(k) as c:
                a = self._part(c, accept_no)
                unit = a['units'][idx]
                if c['state'] != 'ACTIVE' or not c['present'] or \
                        a['entry_id'] != c['entry_id']:
                    return False
                unit.update(gen='ready' if ok else 'failed',
                            play='queued' if ok else 'failed',
                            path=str(path) if ok else None,
                            category=category)
                self.manager.event(c, 'generation_unit', accept_no=accept_no,
                                   idx=idx, success=ok, category=category)
            all_ok = all_ok and ok
        with self.manager.edit(k) as c:
            self.manager.event(c, 'generation_complete',
                               accept_no=accept_no, success=all_ok)
        return all_ok

    def _units(self, k, accept_no):
        c = self.manager.store.get(k)
        return self._part(c, accept_no)['units']

    def generate_wait(self, k, wait_id):
        """話題つき待機句の生成（タグは付けない）。"""
        with self.manager.edit(k) as c:
            w = next(w for w in c['waits'] if w['id'] == wait_id)
            if c['state'] != 'ACTIVE' or w['gen'] != 'planned':
                return False
            entry_id, boot_id = c['entry_id'], c['boot_id']
            w['gen'] = 'running'
            text = w['text']
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f'{k}-wait-{wait_id}.wav'
        if self.dry_run:
            self._silent(path)
            ok = True
        else:
            ok = self._call_generator(text, path)
        with self.manager.edit(k) as c:
            w = next(w for w in c['waits'] if w['id'] == wait_id)
            # 生成中の本文受理・期限切れ・通話交代を保存直前に確認する。
            self.manager.expire(c)
            u = next((u for u in c['utterances'] if u['no'] == w['no']), None)
            if (c['state'] != 'ACTIVE' or not c['present']
                    or c['entry_id'] != entry_id or c['boot_id'] != boot_id
                    or boot_id != self.manager.boot_id
                    or u is None or u['state'] not in ('ready', 'claimed')
                    or w['gen'] != 'running' or w['play'] != 'queued'):
                return False
            w.update(gen='ready' if ok else 'failed',
                     play='queued' if ok else 'failed',
                     path=str(path) if ok else None)
            self.manager.event(c, 'wait_generated', wait_id=wait_id,
                               success=ok)
            return ok
