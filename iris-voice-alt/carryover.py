"""利用者の発話の表現を決定的に拾う。解決済みかどうかは推測しない。"""
import re
RULES = [('request', r'ください|してほしい|頼む|お願い|しておいて|買っておいて|予約して'),
         ('promise', r'約束|必ず|絶対に'),
         ('plan', r'明日|あした|来週|今度|後で|あとで|週末|来月|予定')]


def calculate(recent_history):
    items = []
    for u in recent_history:
        kinds = [kind for kind, pattern in RULES if re.search(pattern, u['text'])]
        if not u['reply'] or not u['reply_complete']:
            kinds.append('unanswered')
        items.extend(dict(utterance_no=u['no'], kind=kind, text=u['text']) for kind in kinds)
    return items
