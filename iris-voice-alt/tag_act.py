"""感情・演技タグの変換層と、生成後の声の高さの検査（F0ゲート）。

タグ付け（apply_tag_act）と声の高さの測定（_f0_median_wav）、生成時の
タグ付けと再試行の規則を、そのままの対応表と値で移したもの。対応表と
言葉の一覧はここでは変更しない。

- タグは本文全体の第一文だけに付ける（呼び出し側が守る）。
- 明るい系のタグ（normal_strong / normal_bright）で生成した後、声の
  高さ（F0）の中央値が 260Hz を超えたら、弱めのタグで1回だけ作り直す。
- タグ付きの生成が失敗したら、無タグで1回だけ再試行する。
- 切り替えは環境変数 IRIS_TAG_ACT=0 / IRIS_TAG_F0_GATE=0。
"""
import os
import re
import wave

# 現行 voice_app.py の TAG_ACT と同じ読み方（import 時点で確定）。
TAG_ACT = (os.environ.get("IRIS_TAG_ACT") or "1") != "0"


def tag_act_enabled():
    return TAG_ACT


def f0_gate_enabled():
    return (os.environ.get("IRIS_TAG_F0_GATE") or "1") != "0"


def strip_tags(text):
    """TTS の指示タグ（[ ... ] と <tag>）を取り除く。現行と同一。"""
    t = re.sub(r"<[^>]*>", "", text)
    t = re.sub(r"\[[^\]]*\]", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" +\n", "\n", t)
    return t.strip()


# --- 現行 voice_app.py のタグ対応表（2026-12-17 耳判定の確定形） ---
# 笑いは弱め（強い笑いは声が高くなりすぎた）。それ以外の感情は強めが
# 既定。驚きは度合いで強弱が分かれる。深刻な話題はタグを付けず、事実・
# 訂正の文は笑いなしの穏やかさに留める。怒り・断定の印は狭く取り、
# 普通の否定を誤読しない。どこにも当たらない文は normal 系へ落とす。
_TAG_LAUGH = ("ふふ", "ふっ", "あはは", "はは", "くす", "笑", "\U0001F92D")
_TAG_SERIOUS = ("死", "病気", "入院", "事故", "痛い", "悲し", "つら",
                "辛い", "謝", "ごめん", "すみません", "申し訳")
_TAG_FACTUAL = ("違う", "じゃない", "ではない", "訂正", "誤り", "間違",
                "円", "％", "%")
_TAG_SURPRISE_HEAD = ("え、", "えっ", "え？", "え?", "まさか", "うそ",
                      "あれ、", "お、", "わ、")
_TAG_SURPRISE_STRONG = ("本当に？", "本当に?", "予想してなかった",
                        "まさか", "信じられない", "びっくり", "驚いた")
_TAG_TIRED = ("疲れた", "限界", "眠い", "休ませて", "へとへと")
_TAG_COMFORT = ("よくやった", "ゆっくり休んで", "無理しないで",
                "頑張ったね", "がんばったね")
_TAG_SHY = ("褒められ", "照れ", "恥ずかし", "困るんだけど")
_TAG_ANGER = ("いい加減にして", "許さない", "許せない", "ふざけるな")
_TAG_FIRM = ("それは違う", "順序が逆", "筋が通らない",
             "はっきり言う", "はっきり言って", "断言する")


def _wrap_head(text, tag):
    """先頭部分（最初の 、 か ？ まで）を <tag> で囲む。現行と同一。"""
    cuts = [i for i in (text.find("、"), text.find("？"),
                        text.find("?")) if i >= 0]
    if cuts:
        i = min(cuts)
        if 0 < i < len(text) - 1:
            return f"<{tag}>{text[:i + 1]}</{tag}>{text[i + 1:]}"
    return f"<{tag}>{text}</{tag}>"


def _soft_head(text):
    return _wrap_head(text, "soft")


def _wrap_tail(text, tag):
    """末尾部分（最後の 、 の後）を <tag> で囲む。現行と同一。"""
    i = text.rfind("、")
    if 0 < i < len(text) - 1:
        return f"{text[:i + 1]}<{tag}>{text[i + 1:]}</{tag}>"
    return f"<{tag}>{text}</{tag}>"


def _split_first_sentence(text):
    """(最初の文（句読点を含む）, 残り)。現行と同一。"""
    for i, ch in enumerate(text):
        if ch in "。！？!?":
            return text[:i + 1], text[i + 1:]
    return text, ""


_SMALL_KANA = set("ゃゅょャュョゎヮ")


def count_mora(text):
    """読み上げ文のおおよそのモーラ数（タグ除去後）。現行と同一。"""
    t = strip_tags(text)
    n = 0
    for ch in t:
        if ch in _SMALL_KANA or ch.isspace() or \
                ch in "。、！？!?,，・…―「」『』（）()：:；;":
            continue
        if "一" <= ch <= "鿿":  # 漢字
            n += 2
        else:
            n += 1
    return n


def apply_tag_act(sentence, tid=None):
    """(タグ付き本文, 種類) を返す。決定的。本文全体の第一文だけに
    使うこと（呼び出し側が守る）。タグが既にある文はそのまま返す。
    現行 voice_app.py の apply_tag_act と同一の規則。"""
    s = (sentence or "").strip()
    if not TAG_ACT or not s:
        return sentence, "off"
    if "[" in s or "<" in s:
        return sentence, "already_tagged"
    if any(w in s for w in _TAG_SERIOUS):
        return sentence, "serious_skip"
    if s.startswith(_TAG_SURPRISE_HEAD):
        if any(w in s for w in _TAG_SURPRISE_STRONG):
            return ("[shocked, astonished, disbelieving]"
                    "[sharp inhale][gasp]"
                    f"{_wrap_head(s, 'fast')}"), "surprise_strong"
        return (f"[surprised][soft inhale]{_wrap_head(s, 'fast')}"
                ), "surprise_weak"
    if s.startswith(("はぁ", "ふぅ", "はあ")) or \
            any(w in s for w in _TAG_TIRED):
        if count_mora(s) > 30:
            return (f"[tired, weary][soft sigh]{_wrap_tail(s, 'soft')}"
                    ), "tired_weak_long"
        head, rest = _split_first_sentence(s)
        body = f"<slow>{head}</slow>" + \
            (f"<whisper>{rest}</whisper>" if rest else "")
        return ("[exhausted, drained, weary][deep sigh][soft inhale]"
                f"{body}"), "tired_strong"
    if s.startswith("大丈夫") or any(w in s for w in _TAG_COMFORT):
        head, rest = _split_first_sentence(s)
        body = f"<soft>{head}</soft>" + \
            (f"<whisper>{rest}</whisper>" if rest else "")
        return ("[gentle, comforting, warm, tender][soft inhale]"
                f"{body}"), "comfort_strong"
    if any(w in s for w in _TAG_SHY):
        return ("[very shy, embarrassed, flustered]"
                f"[soft inhale][soft giggle]<soft>{s}</soft>"
                ), "shy_strong"
    if any(w in s for w in _TAG_ANGER):
        head, rest = _split_first_sentence(s)
        return ("[furious, angry, stern][sharp exhale]"
                f"<forceful>{head}</forceful>{rest}"), "anger_strong"
    if any(w in s for w in _TAG_FIRM):
        head, rest = _split_first_sentence(s)
        return ("[calm, serious, resolute, firm][slow exhale]"
                f"<slow>{head}</slow>{rest}"), "firm_strong"
    if any(w in s for w in _TAG_LAUGH):
        body = s.replace("\U0001F92D", "").strip()
        head, rest = _split_first_sentence(body)
        if rest:
            return (f"[cheerful, amused]{head}"
                    f"[soft giggle]<soft>{rest}</soft>"), "laugh_weak"
        return f"[cheerful, amused][soft giggle]<soft>{body}</soft>", "laugh_weak"
    if re.search(r"[0-9０-９]", s) or any(w in s for w in _TAG_FACTUAL):
        return f"[cheerful, gentle]{_soft_head(s)}", "factual_weak"
    if count_mora(s) <= 4:
        return f"[cheerful, gentle]{_soft_head(s)}", "short_weak"
    # 毎回笑いを入れると声の揺れとして聞こえた（2026-12-18 の通話で
    # normal_strong が 22件中18件）。明るさと柔らかさは常に保ち、
    # 笑いは楽しさの印がある時か、ターンの識別子のハッシュで約1/3。
    _fun = ("楽し", "面白", "いいね", "やった", "嬉しい", "うれしい")
    import zlib
    giggle = any(w in s for w in _fun) or \
        zlib.crc32((tid or s).encode()) % 3 == 0
    if giggle:
        return (f"[bright and cheerful, warm][soft giggle]"
                f"{_soft_head(s)}"), "normal_strong"
    return (f"[bright and cheerful, warm]"
            f"{_soft_head(s)}"), "normal_bright"


def f0_median_wav(path):
    """単声道16ビット wav の声の高さ（F0）の中央値（Hz）。声らしい
    部分が少なすぎる場合は None。現行 voice_app.py の
    _f0_median_wav と同一の方法（自己相関、間引きあり）。
    現行は文字列のパスで呼ぶため、入口で文字列に直す。"""
    path = str(path)
    try:
        with wave.open(path, "rb") as w:
            sr = w.getframerate(); n = w.getnframes()
            raw = w.readframes(n)
        import array as _array
        a = _array.array("h"); a.frombytes(raw[:len(raw) // 2 * 2])
        step = max(1, sr // 8000)
        sr2 = sr / step
        x = [v / 32768.0 for v in a[::step]]
        fl = int(sr2 * 0.04); hop = int(sr2 * 0.06)
        lo = int(sr2 / 500); hi = int(sr2 / 80)
        f0s = []
        for i in range(0, max(1, len(x) - fl), hop):
            fr = x[i:i + fl]
            rms = (sum(v * v for v in fr) / len(fr)) ** 0.5
            if rms < 0.02:
                continue
            mean = sum(fr) / len(fr)
            fr = [v - mean for v in fr]
            c0 = sum(v * v for v in fr)
            if c0 <= 0:
                continue
            best_k, best_c = None, 0.0
            for k in range(lo, hi):
                c = sum(fr[j] * fr[j + k] for j in range(fl - k))
                if c > best_c:
                    best_c, best_k = c, k
            if best_k and best_c / c0 >= 0.3:
                f0s.append(sr2 / best_k)
        if len(f0s) < 5:
            return None
        f0s.sort()
        return f0s[len(f0s) // 2]
    except Exception:
        return None


# F0ゲートの対象になる明るい系の種類と、作り直しに使う弱めの形。
F0_GATE_CATEGORIES = ("normal_strong", "normal_bright")
F0_GATE_HZ = 260


def weak_text(sentence):
    """F0ゲートで作り直す時の弱めのタグ付き本文。現行と同一。"""
    return f"[cheerful, gentle]{_soft_head(sentence)}"
