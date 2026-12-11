"""Who answers Muse's questions.

answer(text) -> reply text. The real brain is the user's own Muse (through a
Muse Gadget bridge, still to come). Until that is connected, a small local
stand-in answers a few things itself so the whole path can be tried:
watch microphone -> Mac (speech to text) -> answer -> Muse's voice -> watch.

Choose with the MUSE_BRAIN environment variable:
  local   (default) the stand-in below
  gadget  the Muse Gadget bridge (not written yet; falls back to local)
"""
import datetime
import os
import re

WEEK = "月火水木金土日"


def local(text):
    t = re.sub(r"\s+", "", text or "")
    now = datetime.datetime.now()
    if not t:
        return "ごめんね、よく聞こえなかったよ。もういちど、おしえて？"
    if re.search(r"何時|なんじ|時間|じかん", t):
        return f"いまは、{now.hour}時{now.minute}分だよ。"
    if re.search(r"何日|なんにち|日付|ひづけ|曜日|ようび|きょうは", t):
        return f"きょうは、{now.month}月{now.day}日、{WEEK[now.weekday()]}曜日だよ。"
    if re.search(r"名前|なまえ|だれ", t):
        return "ぼくは、ミューズだよ。時計のなかで、くらしてるんだ。"
    if re.search(r"疲れ|つかれ", t):
        return "おつかれさま。ちょっと、ひとやすみしようよ。"
    if re.search(r"おはよう", t):
        return "おはよう！ きょうも、いっしょに、がんばろうね。"
    if re.search(r"こんにちは|こんにちわ|やあ|ハロー", t):
        return "こんにちは！ よんでくれて、うれしいな。"
    if re.search(r"こんばんは", t):
        return "こんばんは。きょうも、おつかれさま。"
    if re.search(r"おやすみ", t):
        return "おやすみなさい。いいゆめ、みてね。"
    if re.search(r"ありがとう", t):
        return "どういたしまして！ えへへ。"
    short = t if len(t) <= 24 else t[:24] + "…"
    return f"「{short}」って、いったんだね。ちゃんと、きこえたよ。"


def answer(text):
    mode = os.environ.get("MUSE_BRAIN", "local")
    if mode == "gadget":
        pass        # the Muse Gadget bridge goes here
    return local(text)
