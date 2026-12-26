import os
"""ファイルによる模擬入退室と実処理を駆動する。importでは起動しない。"""
import json
import shutil
import signal
import socket
import threading
import wave
from datetime import datetime
from pathlib import Path
import config
from store import Store
from call_manager import CallManager
from discord_adapter import DiscordAdapter
from transcription import Transcription, FileQueueTranscriber
from monitor import Monitor
from signal_sender import SignalSender
from audio_worker import AudioWorker
from playback import Playback
from after_call import reconcile
from carryover import calculate


def notify_wake(state_dir):
    """保存後の補助通知。通知不能でもDBの保存結果は変えない。"""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(b'1', str(Path(state_dir) / 'wake.sock'))
    except OSError:
        pass


def duration(path):
    with wave.open(str(path), 'rb') as wav:
        return wav.getnframes() / wav.getframerate()


class Runner:
    def __init__(self, args):
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.state = Path(args.state_dir)
        self.events, self.captures, self.sink = map(Path, (args.events, args.captures, args.playback_sink))
        for folder in (self.state, self.events, self.captures, self.sink):
            folder.mkdir(parents=True, exist_ok=True)
        self.manager = CallManager(Store(self.state / 'calls.sqlite3'))
        self.manager.recover()
        self.adapter = DiscordAdapter(self.manager)
        self.monitor = Monitor(self.manager)
        self.sender = SignalSender(self.manager, dry_run=False, command=['musegadget'])
        self.worker = AudioWorker(self.manager, self.state / 'audio', dry_run=False)
        self.playback = Playback(self.manager, dry_run=False, queue=self.sink)
        self.stt = Transcription(self.manager, FileQueueTranscriber(config.ROOT / 'queue/stt_in', config.ROOT / 'queue/stt_out', config.STT_SECONDS))
        self.started, self.seen, self.summarized = set(), set(), set()
        self.current = None

    def start_wake_listener(self):
        path = self.state / 'wake.sock'
        path.unlink(missing_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            sock.bind(str(path))
            sock.settimeout(0.075)
        except BaseException:
            sock.close()
            raise
        def listen():
            try:
                while not self.stop.is_set():
                    try:
                        sock.recv(1)
                    except socket.timeout:
                        continue
                    self.wake.set()
            finally:
                sock.close()
                path.unlink(missing_ok=True)
        self.wake_thread = threading.Thread(target=listen, daemon=True)
        self.wake_thread.start()

    def launch(self, key, function, *args):
        if key in self.started:
            return
        self.started.add(key)
        def work():
            try:
                function(*args)
            except Exception as exc:
                with self.manager.edit(key[0]) as c:
                    self.manager.event(c, 'runner_error', task=str(key), error=str(exc))
            finally:
                self.wake.set()
        threading.Thread(target=work, daemon=True).start()

    def announcement(self, k, name):
        path = config.ROOT / 'assets/announcements' / (name + '.wav')
        if not path.exists():
            return 'missing_asset'
        try:
            seconds = duration(path)
            shutil.copyfile(path, self.sink / f'{name}-{k}.wav')
            if self.stop.wait(seconds):
                return None
            return 'done'
        except (OSError, wave.Error):
            return 'failed'

    def greet(self, k):
        result = self.announcement(k, 'greeting')
        if not self.stop.is_set():
            self.manager.greeting_done(k)

    def close(self, k, reason):
        name = {'death_timeout': 'death', 'silence_timeout': 'silence', 'first_wait_timeout': 'first_wait', 'signal_wait_timeout': 'signal_wait_timeout'}.get(reason)
        result = self.announcement(k, name) if name else 'missing_asset'
        if not self.stop.is_set():
            self.manager.finish_close(k, announcement_result=result)

    def finish_play(self, k, item):
        c = self.manager.store.get(k)
        rec = self.playback._find(c, item)
        try:
            seconds = duration(rec['path'])
        except (OSError, wave.Error):
            self.playback.complete(k, item, success=False)
            return
        if not self.stop.wait(seconds):
            self.playback.complete(k, item)

    def cache(self, k, wid):
        base = Path(os.environ.get('WAIT_AUDIO_DIR') or str(config.ROOT / 'assets/wait'))
        try:
            manifest = json.loads((base / 'manifest.json').read_text())
            if (not isinstance(manifest, dict)
                    or not isinstance(manifest.get('files'), list)
                    or any(not isinstance(f, dict)
                           or not isinstance(f.get('type_id'), str)
                           or not isinstance(f.get('path'), str)
                           for f in manifest['files'])):
                raise ValueError('待機句 manifest の構造が不正')
        except (OSError, ValueError):
            # アセットを読めなくても本文の生成・再生は継続する。
            with self.manager.edit(k) as c:
                w = next(w for w in c['waits'] if w['id'] == wid)
                if w['gen'] in ('planned', 'ready'):
                    w.update(gen='failed', play='failed', path=None)
            return
        with self.manager.edit(k) as c:
            w = next(w for w in c['waits'] if w['id'] == wid)
            if c['state'] != 'ACTIVE' or w['gen'] not in ('planned', 'ready'):
                return
            match = next((f for f in manifest['files'] if f['type_id'] == w['type_id']), None)
            path = base / match['path'] if match else None
            ok = path is not None and path.is_file()
            w.update(path=str(path) if ok else None, gen='ready' if ok else 'failed', play='queued' if ok else 'failed')

    def tick(self):
        for event in ('entry', 'leave'):
            path = self.events / (event + '.json')
            if path.exists():
                try:
                    data = json.loads(path.read_text(encoding='utf-8'))
                except ValueError:
                    continue
                path.unlink()
                if event == 'entry':
                    c = self.adapter.enter(data['entry_id'])
                    self.current = c['call_id']
                    self.launch((self.current, 'greeting'), self.greet, self.current)
                elif self.current:
                    self.adapter.leave(self.current)
        self.monitor.tick()
        for c in self.manager.store.all():
            k = c['call_id']
            if c['state'] == 'ACTIVE':
                # DBの壁時計を使い、再起動後も通話前の録音を除外する。
                entry_utc = next(e['utc'] for e in c['events'] if e['kind'] == 'entry_detected')
                entry_time = datetime.fromisoformat(entry_utc).timestamp()
                ignored = []
                for s in c['signals']:
                    if s['state'] == 'planned' and s['delivery'] is None:
                        self.launch((k, 'signal', s['signal_id']), self.sender.send, k, s['signal_id'])
                for a in c['accepted']:
                    if any(u['gen'] == 'planned' for u in a['units']):
                        self.launch((k, 'generate', a['accept_no']), self.worker.generate, k, a['accept_no'])
                for w in c['waits']:
                    if w['gen'] == 'planned' or (w['kind'] == 'cache' and w['gen'] == 'ready' and not w.get('path')):
                        fn = self.cache if w['kind'] == 'cache' else self.worker.generate_wait
                        if w['kind'] == 'cache':
                            self.cache(k, w['id'])
                        else:
                            self.launch((k, 'wait', w['id']), fn, k, w['id'])
                item = self.playback.start_next(k)
                if item:
                    self.launch((k, 'play', *item), self.finish_play, k, item)
                for path in sorted(self.captures.glob('*.wav')):
                    if path not in self.seen:
                        self.seen.add(path)
                        if path.stat().st_mtime < entry_time:
                            ignored.append(path.name)
                            continue
                        self.launch((k, 'capture', str(path)), self.stt.ingest_audio, k, c['entry_id'], path)
                if ignored:
                    with self.manager.edit(k) as current:
                        self.manager.event(current, 'captures_ignored', reason='before_entry',
                                           entry_utc=entry_utc, count=len(ignored), files=ignored)
            elif c['state'] == 'CLOSING':
                self.launch((k, 'close'), self.close, k, c['reason'])
            elif c['state'] == 'CLOSED' and k not in self.summarized:
                reconcile(self.manager, k, self.state / f'summary-{k}.json', calculator=calculate)
                self.summarized.add(k)


def run(args):
    if not os.environ.get('RESPONDER_ENTRY_INSTRUCTION'):
        raise RuntimeError('実動作には RESPONDER_ENTRY_INSTRUCTION の設定が必須です（未設定または空文字）')
    runner = Runner(args)
    runner.start_wake_listener()
    def stop(signum, frame):
        runner.stop.set()
        runner.wake.set()
    previous = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        while not runner.stop.is_set():
            runner.tick()
            runner.wake.wait(0.075)
            runner.wake.clear()
    finally:
        runner.stop.set()
        runner.wake_thread.join()
        for s, handler in previous.items():
            signal.signal(s, handler)
