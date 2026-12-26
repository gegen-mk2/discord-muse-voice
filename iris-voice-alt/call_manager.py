"""状態変更の唯一の窓口。SQLiteの書込排他で別プロセスとも直列化する。"""
import time
import uuid
from pathlib import Path
from datetime import datetime, timezone
from contextlib import contextmanager
import config
import wait_phrases


def uid():
    return str(uuid.uuid4())


def split_sentences(text):
    """。？！で区切り、区切り文字と断片の空白はそのまま残す。"""
    result = []
    start = 0
    for i, char in enumerate(text):
        if char in '。？！':
            fragment = text[start:i + 1]
            if fragment.strip():
                result.append(fragment)
            start = i + 1
    fragment = text[start:]
    if fragment.strip():
        result.append(fragment)
    return result


class CallManager:
    def __init__(self, store, clock=time.monotonic, boot_id=None):
        self.store, self.clock = store, clock
        self.boot_id = boot_id or Path('/proc/sys/kernel/random/boot_id').read_text().strip()

    def event(self, c, kind, **data):
        c['events'].append(dict(kind=kind, mono=self.clock(),
            utc=datetime.now(timezone.utc).isoformat(), boot_id=self.boot_id, **data))

    @contextmanager
    def edit(self, call_id):
        with self.store.transaction() as calls:
            c = calls[call_id]
            yield c
            self.idle(c)

    def idle(self, c):
        busy = c['greeting'] == 'playing' or any(
            u['state'] not in ('accepted', 'failed') for u in c['utterances']) or any(
            unit['play'] not in ('done', 'failed', 'cancelled')
            for a in c['accepted'] for unit in a['units']) or any(
            w['play'] not in ('done', 'failed', 'cancelled') for w in c['waits'])
        if c['state'] != 'ACTIVE' or busy:
            if c['idle'] is not None:
                self.event(c, 'silence_stop')
            c['idle'] = None
        elif c['idle'] is None:
            c['idle'] = self.clock()
            self.event(c, 'silence_start', deadline=c['idle'] + config.SILENCE_SECONDS)

    def join(self, entry_id):
        with self.store.transaction() as calls:
            old = next((c for c in calls.values() if c['entry_id'] == entry_id), None)
            if old:
                return old
            k = uid()
            c = dict(call_id=k, destination_id=k, entry_id=entry_id, state='PREPARING',
                     boot_id=self.boot_id, present=True, idle=None, reason=None,
                     entered=self.clock(), first_wait_at=None,
                     utterances=[], signals=[], accepted=[], waits=[], seq=0,
                     events=[], revision=0, carryovers=[], greeting='playing',
                     post=None)
            self.event(c, 'entry_detected')
            self.event(c, 'destination_saved')
            self.signal(c, 'entry')
            calls[k] = c
            return c

    def activate(self, k):
        with self.edit(k) as c:
            if c['state'] == 'PREPARING':
                c['state'] = 'ACTIVE'
                self.event(c, 'active')

    def greeting_done(self, k):
        with self.edit(k) as c:
            if c['greeting'] == 'playing':
                c['greeting'] = 'done'
                self.event(c, 'greeting_done', result='dry_run')

    def normalize_signals(self, c):
        """旧記録にも世代と時刻の既定値を補う。"""
        for i, s in enumerate(c['signals']):
            if all(key in s for key in ('root_signal_id', 'attempt', 'generation',
                    'supersedes', 'superseded_by', 'boot_id', 'delivered_at',
                    'waiting_at', 'wait_deadline')):
                continue
            s.setdefault('root_signal_id', s['signal_id'])
            s.setdefault('attempt', 0)
            s.setdefault('generation', i + 1)
            s.setdefault('supersedes', None)
            s.setdefault('superseded_by', None)
            s.setdefault('boot_id', c['boot_id'])
            delivered = next((e['mono'] for e in reversed(c['events'])
                if e['kind'] == 'signal_delivery' and
                e.get('signal_id') == s['signal_id'] and e.get('result') == 'delivered'), None)
            s.setdefault('delivered_at', delivered)
            s.setdefault('waiting_at', next((e['mono'] for e in c['events']
                if e['kind'] == 'wait_start' and e.get('signal_id') == s['signal_id']), None))
            seconds = (config.FIRST_SIGNAL_WAIT_SECONDS if s['reason'] == 'entry'
                       else config.SIGNAL_WAIT_SECONDS)
            s.setdefault('wait_deadline', s['delivered_at'] + seconds
                         if s['delivered_at'] is not None else None)
        if 'current_signal_id' not in c:
            c['current_signal_id'] = c['signals'][-1]['signal_id'] if c['signals'] else None

    def valid_signal(self, c, s):
        self.normalize_signals(c)
        return bool(s and c['state'] == 'ACTIVE' and c['boot_id'] == self.boot_id
            and s['boot_id'] == self.boot_id and
            s['signal_id'] == c['current_signal_id'] and
            s['state'] not in ('done', 'cancelled', 'superseded'))

    def signal(self, c, reason, previous=None):
        self.normalize_signals(c)
        s = dict(signal_id=uid(), reason=reason, state='planned', started=None,
                 claimed=None, waiting=None, delivery=None, delivered_at=None,
                 waiting_at=None, wait_deadline=None, boot_id=self.boot_id,
                 generation=max([x['generation'] for x in c['signals']] + [0]) + 1,
                 attempt=previous['attempt'] + 1 if previous else 0,
                 supersedes=previous['signal_id'] if previous else None,
                 superseded_by=None)
        s['root_signal_id'] = previous['root_signal_id'] if previous else s['signal_id']
        c['signals'].append(s)
        c['current_signal_id'] = s['signal_id']
        if previous:
            previous.update(state='superseded', superseded_by=s['signal_id'])
            self.event(c, 'signal_invalidated', signal_id=previous['signal_id'],
                       superseded_by=s['signal_id'])
            self.event(c, 'signal_retry', signal_id=s['signal_id'],
                       root_signal_id=s['root_signal_id'], attempt=s['attempt'])
        self.event(c, 'signal_planned', signal_id=s['signal_id'])
        return s

    def expire_signals(self, c, now):
        self.normalize_signals(c)
        s = next((s for s in c['signals'] if s['signal_id'] == c['current_signal_id']), None)
        if not self.valid_signal(c, s) or s['claimed'] is not None:
            return
        if s['delivery'] == 'unknown' or s.get('unknown_retry'):
            # 対象は最初の未取得発話に固定する。保持期限後も判定時刻を失わない。
            if s.get('claim_deadline') is None:
                u = next((u for u in c['utterances']
                          if u['state'] == 'ready'), None)
                if u is None:
                    return
                seconds = (config.FIRST_SIGNAL_WAIT_SECONDS if s['reason'] == 'entry'
                           else config.SIGNAL_WAIT_SECONDS)
                s.update(claim_deadline=u['confirmed'] + seconds,
                         unknown_utterance=u['no'])
            deadline = s['claim_deadline']
        elif s['delivery'] == 'delivered':
            if s['waiting'] is not None or s['wait_deadline'] is None:
                return
            deadline = s['wait_deadline']
        else:
            return
        if now < deadline:
            return
        self.event(c, 'signal_wait_expired', signal_id=s['signal_id'],
                   deadline=deadline)
        if s['attempt'] >= config.SIGNAL_RETRY_MAX:
            self.closing(c, 'signal_wait_timeout')
        else:
            new = self.signal(c, s['reason'], previous=s)
            if s['delivery'] == 'unknown' or s.get('unknown_retry'):
                # 再送後の取得待ちは後続合図の20秒。文字起こしは変更しない。
                new.update(unknown_retry=True, unknown_utterance=s['unknown_utterance'],
                           claim_deadline=now + config.SIGNAL_WAIT_SECONDS)

    def next_seq(self, c):
        c['seq'] += 1
        return c['seq']

    def closing(self, c, reason):
        if c['state'] in ('CLOSING', 'CLOSED'):
            return
        c['state'], c['reason'], c['present'], c['idle'] = 'CLOSING', reason, False, None
        self.event(c, 'closing', reason=reason)
        for s in c['signals']:
            s['state'] = 'cancelled'
        for u in c['utterances']:
            u['wait_plan'] = None
            if u['state'] != 'accepted':
                u.update(state='failed', failure='call_closed')
        for a in c['accepted']:
            for unit in a['units']:
                if unit['play'] not in ('done', 'failed'):
                    unit.update(play='cancelled', gen='cancelled',
                                cancel_requested=True)
        for w in c['waits']:
            if w['play'] not in ('done', 'failed'):
                w.update(play='cancelled', gen='cancelled',
                         cancel_requested=True)
        c['greeting'] = 'cancelled'
        self.event(c, 'stop_requested')

    def close(self, k, reason='left'):
        with self.edit(k) as c:
            self.closing(c, reason)

    def finish_close(self, k, announcement_result=None):
        with self.edit(k) as c:
            if c['state'] == 'CLOSING':
                if c['reason'] in ('death_timeout', 'silence_timeout',
                                   'first_wait_timeout', 'signal_wait_timeout'):
                    self.event(c, 'announcement', result=announcement_result or 'missing_asset')
                c['state'] = 'CLOSED'
                self.event(c, 'exit_done', result='simulated')

    def recover(self):
        for c in self.store.all():
            self.close(c['call_id'], 'pc_restart')
            self.finish_close(c['call_id'])

    def expire(self, c):
        now = self.clock()
        if c['boot_id'] != self.boot_id:
            self.closing(c, 'pc_restart')
            return
        self.normalize_signals(c)
        s = next((s for s in c['signals'] if s['signal_id'] == c['current_signal_id']), None)
        if self.valid_signal(c, s) and s['claimed'] is None and s.get('claim_deadline') is None:
            u = next((u for u in c['utterances'] if u['state'] == 'ready'), None)
            if u is not None:
                seconds = (config.FIRST_SIGNAL_WAIT_SECONDS if s['reason'] == 'entry'
                           else config.SIGNAL_WAIT_SECONDS)
                s.update(claim_deadline=u['confirmed'] + seconds, unknown_utterance=u['no'])
        for u in c['utterances']:
            if u['state'] == 'pending' and now - u.get('stt_started', u['began']) >= config.STT_SECONDS:
                u.update(state='failed', failure='transcription_timeout',
                         wait_plan=None)
            if u['state'] == 'ready' and now - u['confirmed'] >= config.BUFFER_SECONDS:
                u.update(state='failed', failure='buffer_timeout',
                         wait_plan=None)
        for u in c['utterances']:
            if u['state'] == 'failed':
                self.cancel_waits(c, u)
        ready = [u for u in c['utterances'] if u['state'] == 'ready']
        for u in ready[:-config.BUFFER_LIMIT]:
            u.update(state='failed', failure='buffer_limit', wait_plan=None)
            self.cancel_waits(c, u)
        if c['state'] in ('PREPARING', 'ACTIVE'):
            # J3：最初のターンが待ちに入るまでの期限（入室検知が起点）。
            if c['first_wait_at'] is None and \
                    now - c['entered'] >= config.FIRST_WAIT_SECONDS:
                self.closing(c, 'first_wait_timeout')
                return
            self.fire_waits(c, now)
        if c['state'] == 'ACTIVE':
            self.expire_signals(c, now)
        if c['state'] == 'ACTIVE':
            if any(u['received'] is not None and u['state'] not in ('accepted', 'failed') and
                   now >= u['received'] + config.DEATH_SECONDS for u in c['utterances']):
                self.closing(c, 'death_timeout')
            elif c['idle'] is not None and now >= c['idle'] + config.SILENCE_SECONDS:
                self.closing(c, 'silence_timeout')

    def fire_waits(self, c, now):
        """待機句の前段（R5）。文字起こし確定からの秒数で、本文がまだ
        来ていない発話にだけ発火する。本文の最初の段が受理された
        発話には出さない。現行と同じく、二段目の時刻を過ぎていれば
        二段目を先に判定する。"""
        if not config.WAIT_PHRASES:
            return
        for u in c['utterances']:
            plan = u.get('wait_plan')
            if not plan or u['state'] not in ('ready', 'claimed'):
                continue
            stage = u['wait_stage']
            if plan['second_at'] is not None and stage < 2 and now >= plan['second_at']:
                self.fire_wait(c, u, 2)
            elif stage < 1 and now >= plan['first_at']:
                self.fire_wait(c, u, 1)

    def fire_wait(self, c, u, stage):
        if stage == 1:
            hits = wait_phrases.aizuchi_hits(u['text'], u['duration'])
            recent = [w['type_id'] for w in c['waits'] if w['type_id']]
            type_id = wait_phrases.pick_wait_type(
                1, hits, u['received'] is not None, recent)
            w = dict(id=self.next_seq(c), no=u['no'], stage=1, kind='cache',
                     type_id=type_id, text=wait_phrases.WAIT_TEXTS[type_id],
                     gen='ready', play='queued', path=None,
                     fired_at=self.clock())
        else:
            got = wait_phrases.extract_topic_word(u['text']) \
                if wait_phrases.TOPIC_WAIT2 else None
            if got:
                word, _score = got
                text = wait_phrases.topic_wait2_text(
                    word, f"{c['call_id']}-{u['no']}")
                w = dict(id=self.next_seq(c), no=u['no'], stage=2,
                         kind='topic', type_id=None, text=text,
                         gen='planned', play='queued', path=None,
                         fired_at=self.clock())
            else:
                type_id = wait_phrases.pick_wait_type(2, [], True, [])
                w = dict(id=self.next_seq(c), no=u['no'], stage=2,
                         kind='cache', type_id=type_id,
                         text=wait_phrases.WAIT_TEXTS[type_id],
                         gen='ready', play='queued', path=None,
                         fired_at=self.clock())
        u['wait_stage'] = stage
        c['waits'].append(w)
        self.event(c, 'wait_fired', no=u['no'], stage=stage,
                   wait_kind=w['kind'], type_id=w['type_id'], text=w['text'])
        return w

    def cancel_waits(self, c, u):
        """本文の最初の段が受理されたら、その発話の未発火・未開始の
        待機句を取り消す。再生中の待機句は止めない（再生の順序で
        本文が後に続く）。"""
        u['wait_plan'] = None
        for w in c['waits']:
            if w['no'] == u['no'] and w['play'] == 'queued':
                w.update(play='cancelled', gen='cancelled')
                self.event(c, 'wait_cancelled', no=u['no'], stage=w['stage'])

    def begin(self, k, entry_id):
        with self.edit(k) as c:
            if c['state'] != 'ACTIVE' or c['entry_id'] != entry_id:
                raise ValueError('入室の印が無効')
            n = len(c['utterances']) + 1
            # beganは録音開始、stt_startedはSTT期限の起点。
            # 旧保存データでは期限判定時にbeganへ戻す。
            now = self.clock()
            c['utterances'].append(dict(no=n, state='pending', began=now,
                stt_started=now,
                ended=None, duration=None,
                text=None, confirmed=None, received=None, mark=None, marks=None,
                claim_id=None, signal_id=None, failure=None,
                wait_stage=0, wait_plan=None))
            c['revision'] += 1
            self.event(c, 'speech_start', no=n)
            return n

    def confirm(self, k, entry_id, n, text):
        with self.edit(k) as c:
            u = c['utterances'][n-1]
            if u['text'] is not None:
                return
            self.expire(c)
            now = self.clock()
            u.update(text=text, confirmed=now, ended=now,
                     duration=now - u['began'],
                     confirmed_at=datetime.now(timezone.utc).isoformat())
            if c['state'] == 'ACTIVE' and c['entry_id'] == entry_id and u['state'] == 'pending':
                u['state'] = 'ready'
                if config.WAIT_PHRASES:
                    _long, first, second = wait_phrases.wait_plan(
                        u['duration'], len(text))
                    u['wait_plan'] = dict(
                        first_at=now + first,
                        second_at=(now + second) if second is not None else None,
                        long=_long)
            c['revision'] += 1
            self.event(c, 'speech_end', no=n)
            self.event(c, 'transcript_confirmed', no=n)
            self.expire(c)

    def start(self, k, sid):
        with self.edit(k) as c:
            self.expire(c)
            if c['state'] != 'ACTIVE':
                return self.closed(c)
            s = next((s for s in c['signals'] if s['signal_id'] == sid), None)
            if not self.valid_signal(c, s):
                return dict(status='error', reason='stale_signal')
            if s['started'] is not None:
                return dict(status='started', receipt_mode=config.RECEIPT_MODE)
            if any(x['started'] is not None and self.valid_signal(c, x) for x in c['signals'] if x is not s):
                return dict(status='error', reason='busy')
            s.update(started=self.clock(), state='started')
            self.event(c, 'started', signal_id=sid)
            return dict(status='started', receipt_mode=config.RECEIPT_MODE)

    def closed(self, c):
        return dict(status='silence_timeout' if c['reason'] == 'silence_timeout' else
                    'error' if c['reason'] == 'pc_error' else 'closed', reason=c['reason'])

    def claim(self, k, sid, owner, wait_metrics=None):
        from context_worker import snapshot
        with self.edit(k) as c:
            self.expire(c)
            if c['state'] != 'ACTIVE':
                return self.closed(c)
            s = next((x for x in c['signals'] if x['signal_id'] == sid), None)
            if not self.valid_signal(c, s):
                return dict(status='error', reason='stale_signal')
            if s['started'] is None or s['claimed'] or s['waiting'] not in (None, owner):
                return dict(status='error', reason='invalid_wait')
            if s['waiting'] is None:
                s['waiting_at'] = self.clock()
                self.event(c, 'wait_start', signal_id=sid)
                if c['first_wait_at'] is None:
                    c['first_wait_at'] = self.clock()
                    self.event(c, 'first_wait', signal_id=sid)
            s['waiting'] = owner
            for u in c['utterances']:
                if u['state'] in ('failed', 'accepted'):
                    continue
                if u['state'] != 'ready':
                    if wait_metrics is not None:
                        wait_metrics['prior_blocked'] = True
                    return None
                u.update(state='claimed', mark=uid(),
                         marks=dict(complete=uid(), first=uid(), final=uid()),
                         signal_id=sid, claim_id=uid())
                s['claimed'] = u['no']
                self.event(c, 'claimed', no=u['no'])
                # 取得と初回受領を同じ保存の排他内で確定する。
                if config.RECEIPT_MODE == 'pc':
                    self.record_receipt(c, u)
                return dict(status='utterance', receipt_mode=config.RECEIPT_MODE, session_mark=u['mark'],
                    submission_marks=u['marks'],
                    utterance=dict(no=u['no'], text=u['text'], confirmed_at=u['confirmed_at']),
                    excluded_utterances=[dict(no=x['no'], reason=x['failure'])
                        for x in c['utterances'] if x['failure']], **snapshot(c, u['no']))
            return None

    def record_receipt(self, c, u):
        """初回だけ記録し、再登録で死亡判定の期限を延ばさない。"""
        if u['received'] is None:
            u['received'] = self.clock()
            self.event(c, 'transcript_received', no=u['no'],
                       deadline=u['received'] + config.DEATH_SECONDS)

    def find_mark(self, calls, mark):
        """印から (通話, 発話, 用途) を引く。用途は receipt（受領登録用）
        か、提出用の complete / first / final。"""
        for c in calls.values():
            for u in c['utterances']:
                if u['mark'] is not None and u['mark'] == mark:
                    return c, u, 'receipt'
                if u['marks']:
                    for purpose, value in u['marks'].items():
                        if value == mark:
                            return c, u, purpose
        return None, None, None

    def marked(self, mark, operation, data=None):
        with self.store.transaction() as calls:
            c, u, purpose = self.find_mark(calls, mark)
            if u is None:
                return dict(status='rejected', reason='invalid_mark')
            if operation == 'received' and purpose != 'receipt':
                return dict(status='rejected', reason='invalid_mark')
            if operation == 'submit' and purpose == 'receipt':
                return dict(status='rejected', reason='invalid_mark')
            result = self._marked(c, u, operation, purpose, data)
            self.idle(c)
            return result

    def _marked(self, c, u, op, purpose, data):
        if op == 'submit':
            input_format = 'text' if 'text' in data else 'sentences'
        if op == 'submit' and purpose == 'complete' and 'text' in data:
            if set(data) != {'session_mark', 'text', 'response_type'} or not isinstance(data['text'], str):
                return dict(status='rejected', reason='invalid_input')
            data = dict(session_mark=data['session_mark'],
                        sentences=split_sentences(data['text']), response_type=data['response_type'])
        if op == 'submit':
            # 同じ印の重複は、保存済みの結果だけを返す（終了後も）。
            for a in c['accepted']:
                if a['no'] == u['no'] and a['mark'] == data.get('session_mark'):
                    if a['input']['sentences'] == data.get('sentences') and \
                            a['input']['response_type'] == data.get('response_type'):
                        return a['result']
                    return dict(status='rejected', reason='different_body')
        self.expire(c)
        if c['state'] != 'ACTIVE' or u['state'] not in ('claimed', 'first_accepted'):
            return dict(status='rejected', reason='inactive')
        s = next((s for s in c['signals'] if s['signal_id'] == u['signal_id']), None)
        if not self.valid_signal(c, s):
            return dict(status='rejected', reason='stale_signal')
        if op == 'received':
            self.record_receipt(c, u)
            return dict(status='received')
        # 提出（二段提出を含む）。段の区別は印の用途で表す。
        part_no, done = {'complete': (1, True), 'first': (1, False),
                         'final': (2, True)}[purpose]
        self.event(c, 'submit_arrived', no=u['no'], part_no=part_no)
        if u['received'] is None:
            return dict(status='rejected', reason='not_received')
        if set(data) != {'session_mark', 'sentences', 'response_type'} or \
                not isinstance(data['sentences'], list) or not data['sentences'] or \
                not all(isinstance(x, str) and x.strip() for x in data['sentences']) or \
                data['response_type'] not in config.RESPONSE_TYPES:
            return dict(status='rejected', reason='invalid_input')
        if purpose == 'first' and len(data['sentences']) != 1:
            return dict(status='rejected', reason='invalid_input')
        parts = [a for a in c['accepted'] if a['no'] == u['no']]
        if any(a['part_no'] == part_no for a in parts):
            return dict(status='rejected', reason='order')
        if purpose == 'final' and not any(
                a['part_no'] == 1 and not a['done'] for a in parts):
            return dict(status='rejected', reason='order')
        if purpose in ('complete', 'first') and parts:
            return dict(status='rejected', reason='order')
        n = len(c['accepted']) + 1
        result = dict(status='accepted', accept_no=n, part_no=part_no,
                      done=done, sentences=data['sentences'])
        units = [dict(sentence=s, gen='planned', play='queued', path=None,
                      category=None, seq=self.next_seq(c))
                 for s in data['sentences']]
        c['accepted'].append(dict(no=u['no'], part_no=part_no, done=done,
            accept_no=n, mark=data['session_mark'], input=data, result=result,
            input_format=input_format,
            entry_id=c['entry_id'], signal_id=u['signal_id'], units=units))
        u['state'] = 'accepted' if done else 'first_accepted'
        if part_no == 1:
            self.cancel_waits(c, u)
        if done:
            next(s for s in c['signals'] if s['signal_id'] == u['signal_id'])['state'] = 'done'
            self.signal(c, 'accepted')
        c['revision'] += 1
        self.event(c, 'accepted', no=u['no'], accept_no=n,
                   part_no=part_no, done=done, input_format=input_format)
        return result
