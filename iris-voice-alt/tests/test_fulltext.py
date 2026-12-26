"""全文提出の分割と模擬受付を確認する。"""
import unittest
from call_manager import split_sentences
from test_system import SystemTest as _Base

class SplitTest(unittest.TestCase):
    def test_mixed(self):
        self.assertEqual(split_sentences('一。二？三！'), ['一。', '二？', '三！'])
    def test_tail(self):
        self.assertEqual(split_sentences('一。末尾'), ['一。', '末尾'])
    def test_whitespace(self):
        self.assertEqual(split_sentences(''), [])
        self.assertEqual(split_sentences(' \n\t'), [])
        self.assertEqual(split_sentences(' 一。 \n'), [' 一。'])
        self.assertEqual(split_sentences('一。 二！'), ['一。', ' 二！'])
    def test_single(self):
        self.assertEqual(split_sentences('一文。'), ['一文。'])

class AcceptanceTest(unittest.TestCase):
    setUp = _Base.setUp
    say = _Base.say
    claim = _Base.claim
    received = _Base.received
    row = _Base.row
    def send(self, purpose='complete', **body):
        return self.h.submit_script(dict(session_mark=self.marks[purpose], response_type='雑談の受け', **body))
    def test_units(self):
        self.received()
        result = self.send(text='全文。次の文？最後！末尾')
        self.assertEqual(result['status'], 'accepted')
        expected = ['全文。', '次の文？', '最後！', '末尾']
        self.assertEqual(result['sentences'], expected)
        units = self.row()['accepted'][0]['units']
        self.assertEqual([u['sentence'] for u in units], expected)
        self.assertTrue(all(u['gen'] == 'planned' for u in units))
        self.assertEqual(self.send(text='全文。次の文？最後！末尾'), result)
        self.assertEqual(self.send(text='別。')['status'], 'rejected')
    def test_two_stages(self):
        self.received()
        self.assertEqual(self.send('first', text='第一文。')['status'], 'rejected')
        self.assertEqual(self.send('first', sentences=['第一文。'])['status'], 'accepted')
        self.assertEqual(self.send('final', text='残り。')['status'], 'rejected')
        self.assertEqual(self.send('final', sentences=['残り。'])['status'], 'accepted')
    def assert_input_formats(self, expected):
        row = self.row()
        records = row['accepted']
        events = [e for e in row['events'] if e['kind'] == 'accepted']
        self.assertEqual([a['input_format'] for a in records], expected)
        self.assertEqual([e['input_format'] for e in events], expected)
        self.assertEqual([e['accept_no'] for e in events],
                         [a['accept_no'] for a in records])
        for record in records:
            self.assertEqual(set(record['input']),
                             {'session_mark', 'sentences', 'response_type'})

    def test_text_input_format(self):
        self.received()
        result = self.send(text='全文。次の文？')
        self.assertEqual(result['status'], 'accepted')
        self.assert_input_formats(['text'])
        # 正規化後に同じ本文なら、形式を変えた再提出も同じ結果になる。
        self.assertEqual(self.send(sentences=['全文。', '次の文？']), result)
        self.assert_input_formats(['text'])

    def test_sentences_input_format(self):
        self.received()
        result = self.send(sentences=['全文。', '次の文？'])
        self.assertEqual(result['status'], 'accepted')
        self.assert_input_formats(['sentences'])
        self.assertEqual(self.send(text='全文。次の文？'), result)
        self.assert_input_formats(['sentences'])

    def test_two_stage_input_format(self):
        self.received()
        self.assertEqual(self.send('first', sentences=['第一文。'])['status'], 'accepted')
        self.assert_input_formats(['sentences'])
        self.assertEqual(self.send('final', sentences=['残り。'])['status'], 'accepted')
        self.assert_input_formats(['sentences', 'sentences'])
        self.assertEqual([a['part_no'] for a in self.row()['accepted']], [1, 2])

    def test_invalid(self):
        self.received()
        for text in ['', ' \n', None, 42, ['文。']]:
            self.assertEqual(self.send(text=text)['status'], 'rejected')
        self.assertEqual(self.send(text='全文。', sentences=['文。'])['status'], 'rejected')

del _Base
