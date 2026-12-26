"""公開前の入力不良・空設定の回帰試験（実アセット不要）。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import config
from runner import Runner, run
from store import Store
from call_manager import CallManager


class FinalTests(unittest.TestCase):
    def test_manifest_failures_are_local(self):
        cases = [None, '{', '{}', '[]', '{"files":{}}',
                 '{"files":[{}]}', '{"files":[null]}',
                 '{"files":[{"type_id":1,"path":"x"}]}',
                 '{"files":[{"type_id":"target","path":false}]}',
                 '{"files":[{"type_id":"target","path":"missing.wav"}]}']
        for manifest in cases:
            with self.subTest(manifest=manifest), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                runner = Runner.__new__(Runner)
                runner.manager = CallManager(Store(root / 'calls.sqlite3'))
                k = runner.manager.join('test')['call_id']
                runner.manager.activate(k)
                other = dict(id='other', gen='planned', play='queued', path=None)
                with runner.manager.edit(k) as c:
                    c['waits'] = [dict(id='target', type_id='target', gen='planned', play='queued', path=None), other]
                if manifest is not None:
                    (root / 'manifest.json').write_text(manifest)
                with patch.dict(os.environ, WAIT_AUDIO_DIR=folder):
                    runner.cache(k, 'target')
                c = runner.manager.store.get(k)
                self.assertEqual(c['waits'][0]['gen'], 'failed')
                self.assertEqual(c['waits'][0]['play'], 'failed')
                self.assertIsNone(c['waits'][0]['path'])
                self.assertEqual(c['waits'][1], other)
                self.assertEqual(c['state'], 'ACTIVE')

    def test_empty_wait_dir_and_valid_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = root / 'assets/wait'
            base.mkdir(parents=True)
            (base / 'test.wav').touch()
            (base / 'manifest.json').write_text(json.dumps(dict(files=[dict(type_id='target', path='test.wav')])))
            runner = Runner.__new__(Runner)
            runner.manager = CallManager(Store(root / 'calls.sqlite3'))
            k = runner.manager.join('test')['call_id']
            runner.manager.activate(k)
            with runner.manager.edit(k) as c:
                c['waits'] = [dict(id='target', type_id='target', gen='planned')]
            with patch.object(config, 'ROOT', root), patch.dict(os.environ, WAIT_AUDIO_DIR=''):
                runner.cache(k, 'target')
            w = runner.manager.store.get(k)['waits'][0]
            self.assertEqual((w['gen'], w['play']), ('ready', 'queued'))
            self.assertEqual(w['path'], str(base / 'test.wav'))

    def test_bad_events_remain_and_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            r = Runner.__new__(Runner)
            r.events = Path(folder)
            r.monitor = Mock()
            r.manager = Mock()
            r.manager.store.all.return_value = []
            r.adapter = Mock()
            r.adapter.enter.return_value = {'call_id': 'test'}
            r.launch = Mock()
            r.current = None
            for name in ('entry', 'leave'):
                (r.events / (name + '.json')).write_text('{')
            r.tick()
            r.adapter.enter.assert_not_called()
            r.adapter.leave.assert_not_called()
            self.assertTrue(all((r.events / (n + '.json')).exists() for n in ('entry', 'leave')))
            (r.events / 'entry.json').write_text('{"entry_id":"test"}')
            (r.events / 'leave.json').write_text('{}')
            r.tick()
            r.adapter.enter.assert_called_once_with('test')
            r.adapter.leave.assert_called_once_with('test')
            self.assertFalse(list(r.events.glob('*.json')))

    def test_empty_defaults_and_zero_flags(self):
        for value, enabled in [('', True), ('0', False)]:
            env = dict(os.environ, TTS_COMMAND='', TTS_WORK_DIR='',
                       RESPONDER_ENTRY_INSTRUCTION='', **{k: value for k in
                       ('IRIS_STT_FILTER', 'IRIS_TAG_ACT', 'IRIS_TAG_F0_GATE', 'IRIS_TOPIC_WAIT2')})
            code = '''import announcements as a, config as c, tag_act as t, wait_phrases as w, signal_sender as s
assert a.SPEECH == 'tts-cli'
assert a.TTS_DIR == c.ROOT / 'state/tts'
assert s.ENTRY_INSTRUCTION
print(c.STT_FILTER, t.TAG_ACT, t.f0_gate_enabled(), w.TOPIC_WAIT2)
'''
            result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), ' '.join([str(enabled)] * 4))

    def test_required_settings(self):
        import announcements
        for value in (None, ''):
            env = dict(os.environ)
            for key in ('STT_MODEL', 'RESPONDER_ENTRY_INSTRUCTION', 'TTS_MODEL', 'TTS_VOICE', 'TTS_CODEC_DECODER'):
                env.pop(key, None)
                if value is not None:
                    env[key] = value
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaisesRegex(RuntimeError, 'RESPONDER_ENTRY_INSTRUCTION'):
                    run(SimpleNamespace())
                with self.assertRaisesRegex(RuntimeError, 'TTS_MODEL.*TTS_VOICE.*TTS_CODEC_DECODER'):
                    announcements.generate('test', 'unused.wav')
                result = subprocess.run([sys.executable, 'stt_daemon_alt.py'], capture_output=True, text=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn('STT_MODEL', result.stderr)
                self.assertIn('必須', result.stderr)

    def test_empty_adapter_uses_cli(self):
        import audio_worker
        with patch.dict(os.environ, TTS_ADAPTER_PATH=''), patch.object(audio_worker, '_voice_module', None), patch('announcements.generate', return_value=True) as generate:
            self.assertTrue(audio_worker.local_tts('test', 'unused.wav'))
            generate.assert_called_once_with('test', 'unused.wav')
