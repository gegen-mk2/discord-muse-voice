"""待機句の前段：返答の本文が遅れた時に先に流す短い句。

待機句の候補の絞り方、待機句の文面（アセットの manifest.json に載る
検証済みの文面）と、話題の語の抽出をまとめたもの。

- 文字起こし確定から 7.0 秒、本文がまだ来ていない → 汎用の待機句を一度。
- 長い発話（8秒超または60字超）で 10.0 秒でも本文が来ていない →
  話題の語を使った待機句をもう一段。話題の語が取れなければ汎用の
  二段目（wait_mou_sukoshi）へ落とす。
- 締めの段階処理は入れない。ここには待機句だけを置く。
- 待機句は相槌・埋め草とは別の機能で、config.WAIT_PHRASES が
  切り替えスイッチ。
"""
import os
import random
import re

import config

# 話題つき待機句の切り替え（現行 TOPIC_WAIT2 と同じ環境変数）。
TOPIC_WAIT2 = (os.environ.get("IRIS_TOPIC_WAIT2") or "1") != "0"


def wait_plan(duration, chars):
    """(長い発話か, 一段目の秒数, 二段目の秒数または None)。
    現行 degradation_plan の待機句の部分と同一の値。"""
    is_long = bool((duration or 0) > config.WAIT_LONG_DURATION
                   or (chars or 0) > config.WAIT_LONG_CHARS)
    if is_long:
        return (True, config.WAIT_FIRST_SECONDS, config.WAIT_SECOND_SECONDS)
    return (False, config.WAIT_FIRST_SECONDS, None)


# --- 発話の種類の印（現行 voice_core.py の感情・訂正判定から移植） ---
# 待機句の候補の絞り方で、感情・訂正の印だけを使う。
_CORRECTION = ("違う", "ちがう", "じゃなくて", "じゃなく", "ではなく", "じゃない",
               "ではない", "そうじゃ", "そうでは", "やっぱり", "やっぱ", "訂正",
               "間違", "まちが", "キャンセル", "取り消し", "やめて", "止めて",
               "さっきのなし", "前のなし", "なしで")
_EMOTION = ("辛い", "つらい", "苦しい", "悲しい", "泣", "怒", "腹が立", "むかつ",
            "イライラ", "怖い", "こわい", "不安", "心配", "疲れた", "しんどい",
            "きつい", "痛い", "具合", "病気", "病院", "事故", "怪我", "けが",
            "緊急", "助けて", "ごめん", "申し訳", "ありがとう", "嬉しい",
            "うれしい", "！", "!")


def aizuchi_hits(final_text, duration_sec=None):
    """待機句の候補選択に使う感情・訂正の印を返す。"""
    t = " ".join((final_text or "").strip().split())
    hits = []
    if any(m in t for m in _CORRECTION) or t.startswith(("いや", "ううん", "いいえ")):
        hits.append("correction")
    if any(m in t for m in _EMOTION):
        hits.append("emotion")
    return hits


# --- 待機句の文面と重み（現行 manifest と CACHE_TYPE_WEIGHTS） ---
WAIT_TEXTS = {
    "wait_chotto_matte": "ちょっと待って、考えてる",
    "wait_kangaeru_ne": "うん、ちょっと考えるね",
    "wait_matometeru": "少し待って、今まとめてる",
    "wait_sukoshi_matte": "うん、少し待って",
    "wait_mou_sukoshi": "うん、もう少し待って",
}
WAIT_WEIGHTS = {
    "wait_chotto_matte": 0.5,
    "wait_kangaeru_ne": 0.5,
    "wait_matometeru": 2.0,
    "wait_sukoshi_matte": 2.0,
    "wait_mou_sukoshi": 1.0,
}


# receipt_registered は相槌再生の有無ではなく、受領登録済みかを表す。
def candidate_types(stage, hits, receipt_registered):
    """待機句の種類の候補。現行 CacheSelector.candidate_types の
    kind="wait" の規則と同一（在庫は全種類ある前提）。"""
    present = list(WAIT_TEXTS)
    if stage == 2:
        return [t for t in present if t == "wait_mou_sukoshi"]
    pool = [t for t in present if t != "wait_mou_sukoshi"]
    hits = set(hits or [])
    if hits & {"emotion", "correction"}:
        neutral = [t for t in pool if t == "wait_sukoshi_matte"]
        return neutral or pool
    if receipt_registered:
        pref = [t for t in pool if t in
                ("wait_matometeru", "wait_sukoshi_matte")]
    else:
        pref = [t for t in pool if t in
                ("wait_sukoshi_matte", "wait_chotto_matte",
                 "wait_kangaeru_ne")]
    return pref or pool


def pick_wait_type(stage, hits, receipt_registered, recent_types=(), rng=None):
    """候補から種類を1つ選ぶ。現行の pick と同じく、直近2回の種類を
    避け、重みつきで選ぶ。在庫ファイルの選択は実接続側の仕事で、
    ここでは種類までを決める。"""
    types = candidate_types(stage, hits, receipt_registered)
    if not types:
        return None
    recent = list(recent_types)[-2:]
    fresh = [t for t in types if t not in recent]
    if not fresh:
        fresh = types
    weights = [WAIT_WEIGHTS.get(t, 1.0) for t in fresh]
    rng = rng or random.Random()
    return rng.choices(fresh, weights=weights, k=1)[0]


# --- 話題の語の抽出（現行 voice_app.py から同一に移した） ---
# 頻度・長さ・助詞の文脈・後ろの位置で話題らしい語を選ぶ。確信が
# 持てない時は None を返し、汎用の待機句へ落とす（現行の検証：
# 過去の長い発話37件で、選ばれた語は概ね話題に合っていた）。
# 除外語は環境変数 IRIS_TOPIC_STOP_WORDS で追加できる（空白区切り）。
_TOPIC_STOP = set(
    "こと もの 話 時 今 今日 昨日 明日 ここ そこ これ それ あれ 感じ 部分 "
    "ところ 全部 一つ 何 ため 方 後 前 上 下 中 外 内 間 回 "
    "年 月 日 分 秒 今回 本当 結局".split())
_TOPIC_STOP.update(os.environ.get("IRIS_TOPIC_STOP_WORDS", "").split())
_TOPIC_ALPHA_STOP = {"ok", "yes", "no", "ng", "iris"}
_TOPIC_VERB_TAIL = set(
    "入出行情来見言思知使作話聞読書買売会立座歩走止始終続変増減落上下"
    "降開閉切取置持帰戻進決選探調比感考忘覚習教伝答問頼願笑泣怒驚疲"
    "眠起寝食飲")


def _topic_clean_kanji(w):
    for g in sorted(_TOPIC_STOP, key=len, reverse=True):
        w = w.replace(g, "")
    while len(w) > 4 and w[-1] in _TOPIC_VERB_TAIL:
        w = w[:-1]
    while len(w) > 4 and w[0] in _TOPIC_VERB_TAIL:
        w = w[1:]
    return w


def extract_topic_word(text):
    """話題らしい語を (語, 点数) で返す。候補が確信の線に届かなければ
    None。現行 voice_app.py の extract_topic_word と同一。"""
    if not text:
        return None
    cands = {}

    def add(w, kind, pos, end):
        if not w or w in _TOPIC_STOP:
            return
        if kind == "alpha" and w.lower() in _TOPIC_ALPHA_STOP:
            return
        if kind == "kata" and len(w) == 4 and w[:2] == w[2:]:
            return
        c = cands.setdefault(w, {"kind": kind, "n": 0, "first": pos,
                                 "ctx": 0})
        c["n"] += 1
        if re.match(r"(の話|って|とは|とか|は|が|を|に|も|の)",
                    text[end:end + 3]):
            c["ctx"] += 2

    for m in re.finditer(r"[ァ-ヶー]{2,}", text):
        w = m.group().strip("ー")
        if len(w) >= 2:
            add(w, "kata", m.start(), m.end())
    for m in re.finditer(r"[A-Za-z]{2,}", text):
        add(m.group(), "alpha", m.start(), m.end())
    for m in re.finditer(r"[一-龥]{2,}", text):
        w = _topic_clean_kanji(m.group())
        if len(w) >= 2:
            add(w, "kanji", m.start(), m.end())
    scored = []
    for w, c in cands.items():
        score = (c["n"] - 1) * 4 + min(len(w), 6) + c["ctx"]
        if c["kind"] in ("kata", "alpha"):
            score += 3
        if c["kind"] == "kanji" and len(w) < 3 and c["n"] < 2:
            score -= 3
        if c["first"] > len(text) * 0.5:
            score += 1
        if any(o != w and o in w for o in cands):
            score += 2
        scored.append((score, c["first"], w))
    if not scored:
        return None
    scored.sort(reverse=True)
    score, _pos, word = scored[0]
    if score < 8:
        return None
    return (word, score)


_TOPIC_WAIT2_TEMPLATES = (
    "{w}の話ね。少し考える",
    "{w}か。ちょっと待って",
    "うん、{w}の件ね。整理する",
)


def topic_wait2_text(word, tid=None):
    """話題つき待機句の文面。ターンの識別子で型を決定的に回す。
    現行 voice_app.py の topic_wait2_text と同一。"""
    idx = (sum((tid or "").encode("utf-8")) % len(_TOPIC_WAIT2_TEMPLATES))
    return _TOPIC_WAIT2_TEMPLATES[idx].format(w=word)
