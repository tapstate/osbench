"""The visitor's language for the text the server writes: the verdict's sentences and the messages of a
refused run. The server composes these in English; `localize` translates them sentence by sentence
against the templates below, so recorded verdicts (written in English when they were recorded) are
translated the same way. A sentence with no template stays in English. Data values in a sentence
(numbers, dates, ratios) are kept as they are; agent names are translated.

The web page translates its own text (web/src/locales); this covers only what the API sends.
The agents' prompts, questions and answers are never translated.
"""
from __future__ import annotations

import re

LANGS = ("en", "ja", "zh")

# The agents' names as the verdict writes them (verdict.LABELS).
AGENTS = {
    "direct sources": {"ja": "直接ソース", "zh": "直连源系统"},
    "tapstate": {"ja": "Tapstate", "zh": "Tapstate"},
    "nightly warehouse": {"ja": "夜間ウェアハウス", "zh": "夜间数据仓库"},
}

# English sentence -> translations. {a}, {b} are one agent's name, {all}, {good}, {wrong}, {close} a list of
# them; any other placeholder is a value copied as it is.
SENTENCES: dict[str, dict[str, str]] = {
    # verdict.verdict, two agents
    "Only the {a} agent answered correctly.": {
        "ja": "正解したのは{a}エージェントだけでした。",
        "zh": "只有{a}智能体答对了。"},
    "Neither agent answered correctly.": {
        "ja": "どちらのエージェントも正解できませんでした。",
        "zh": "两个智能体都没有答对。"},
    "Both correct; {a} used {r}x fewer tokens.": {
        "ja": "どちらも正解。{a}のトークン使用量は相手の1/{r}でした。",
        "zh": "两者都答对；{a}的 token 用量仅为对方的 1/{r}。"},
    "Both correct, with token use within {r}x of each other.": {
        "ja": "どちらも正解で、トークン使用量の差は{r}倍以内でした。",
        "zh": "两者都答对，token 用量相差在 {r} 倍以内。"},
    # verdict.multi, three agents
    "No agent answered correctly.": {
        "ja": "正解したエージェントはありませんでした。",
        "zh": "没有智能体答对。"},
    "All correct; {close} used tokens within {r}x of each other.": {
        "ja": "すべて正解。{close}のトークン使用量の差は{r}倍以内でした。",
        "zh": "全部答对；{close}的 token 用量相差在 {r} 倍以内。"},
    "{good} correct, {wrong} not; {close} used tokens within {r}x of each other.": {
        "ja": "{good}は正解、{wrong}は不正解。{close}のトークン使用量の差は{r}倍以内でした。",
        "zh": "{good}答对，{wrong}答错；{close}的 token 用量相差在 {r} 倍以内。"},
    "All correct; {a} used {r}x fewer tokens than the next correct agent.": {
        "ja": "すべて正解。{a}のトークン使用量は、次に少ない正解エージェントの1/{r}でした。",
        "zh": "全部答对；{a}的 token 用量仅为次优答对智能体的 1/{r}。"},
    "{good} correct, {wrong} not; {a} used {r}x fewer tokens than the next correct agent.": {
        "ja": "{good}は正解、{wrong}は不正解。{a}のトークン使用量は、次に少ない正解エージェントの1/{r}でした。",
        "zh": "{good}答对，{wrong}答错；{a}的 token 用量仅为次优答对智能体的 1/{r}。"},
    # notes added to the verdict
    "The {a} agent's answer was right as of the nightly load, not now.": {
        "ja": "{a}エージェントの回答は夜間ロード時点では正しかったものの、現時点では正しくありません。",
        "zh": "{a}智能体的答案在夜间加载时是对的，但现在已不对。"},
    "The {a} agent's answer was taken from its final message; it did not submit it.": {
        "ja": "{a}エージェントは回答を提出しなかったため、最後のメッセージから回答を取り出しました。",
        "zh": "{a}智能体没有提交答案，答案取自它的最后一条消息。"},
    "The data this answer depends on changed during the run, so each value it took was accepted.": {
        "ja": "この回答が依存するデータは実行中に変化したため、その間に取りえた値はいずれも正解としました。",
        "zh": "这个答案所依赖的数据在运行期间发生了变化，因此期间出现过的每个值都算正确。"},
    "In {n} recorded runs of this question with this model, the median token ratio was {r}x.": {
        "ja": "このモデルでこの質問を記録した{n}回の実行では、トークン比の中央値は{r}倍でした。",
        "zh": "用这个模型对这个问题录制的 {n} 次运行中，token 比的中位数是 {r} 倍。"},
    "The recorded run of this question with this model ({d}) used {x} and {y} tokens, a ratio of {r}x.": {
        "ja": "このモデルでこの質問を記録した実行（{d}）では、トークン使用量は{x}と{y}、比は{r}倍でした。",
        "zh": "用这个模型对这个问题录制的那次运行（{d}）分别使用了 {x} 和 {y} 个 token，比为 {r} 倍。"},
    "One run is not a median, so treat both as examples.": {
        "ja": "1回の実行は中央値ではないので、どちらも一例として見てください。",
        "zh": "一次运行不代表中位数，请把两者都当作示例。"},
    "No recorded runs of this question with this model and these two agents yet, so there is no median to compare with.": {
        "ja": "このモデルとこの2つのエージェントでこの質問を記録した実行はまだないため、比較できる中央値はありません。",
        "zh": "还没有用这个模型和这两个智能体录制过这个问题，因此没有可供比较的中位数。"},
    "A correct answer beats a wrong one; if both are correct, fewer tokens wins at {r}x or more, otherwise a tie.": {
        "ja": "正解は不正解に勝ちます。どちらも正解なら、トークン使用量が{r}倍以上少ない方の勝ち、そうでなければ引き分けです。",
        "zh": "答对胜过答错；如果都答对，token 少 {r} 倍或以上的一方获胜，否则为平局。"},
    # verdict.unchecked, a visitor's own question
    "This is your own question, so there is no expected answer to check against.": {
        "ja": "これはあなた自身の質問なので、照合できる正解はありません。",
        "zh": "这是你自己的问题，因此没有可供核对的预期答案。"},
    "The {a} agent used {r}x fewer tokens.": {
        "ja": "{a}エージェントのトークン使用量は相手の1/{r}でした。",
        "zh": "{a}智能体的 token 用量仅为对方的 1/{r}。"},
    "Both agents used the same number of tokens.": {
        "ja": "両エージェントのトークン使用量は同じでした。",
        "zh": "两个智能体使用的 token 数量相同。"},
    "Token use can't be compared, because an agent used none.": {
        "ja": "トークンを使用しなかったエージェントがあるため、使用量は比較できません。",
        "zh": "有智能体没有使用 token，因此无法比较用量。"},
    "Your own questions are not checked: there is no expected answer, so no agent wins.": {
        "ja": "自分で書いた質問は採点されません。正解がないので、勝者もいません。",
        "zh": "你自己的问题不做核对：没有预期答案，所以没有智能体获胜。"},
    "Compare the tokens, time, turns and tool calls, and read the answers yourself.": {
        "ja": "トークン、時間、ターン数、ツール呼び出し回数を比べ、回答はご自身で確かめてください。",
        "zh": "请比较 token、时间、轮次和工具调用次数，并自行阅读答案。"},
    # custom.agreement
    "Not every agent gave an answer, so they can't be compared.": {
        "ja": "回答しなかったエージェントがあるため、回答は比較できません。",
        "zh": "并非每个智能体都给出了答案，因此无法比较。"},
    "The answers give the same numbers.": {
        "ja": "回答に含まれる数値は同じです。",
        "zh": "各答案给出的数字相同。"},
    "The answers give different numbers.": {
        "ja": "回答に含まれる数値が異なります。",
        "zh": "各答案给出的数字不同。"},
    "The answers are the same.": {
        "ja": "回答は同じです。",
        "zh": "各答案相同。"},
    "The answers are worded differently and hold no numbers to compare.": {
        "ja": "回答の言い回しが異なり、比較できる数値もありません。",
        "zh": "各答案措辞不同，也没有可比较的数字。"},
    # guards.Refused
    "Today's budget for live runs is used up.": {
        "ja": "本日のライブ実行の予算を使い切りました。",
        "zh": "今天的实时运行预算已用完。"},
    "Live runs come back at 00:00 UTC.": {
        "ja": "ライブ実行は 00:00 UTC に再開します。",
        "zh": "实时运行将于 UTC 00:00 恢复。"},
    "You have used today's {n} live runs.": {
        "ja": "本日のライブ実行{n}回をすべて使いました。",
        "zh": "你今天的 {n} 次实时运行已用完。"},
    "Your live runs reset at 00:00 UTC.": {
        "ja": "ライブ実行の回数は 00:00 UTC にリセットされます。",
        "zh": "你的实时运行次数将于 UTC 00:00 重置。"},
    "Please verify your e-mail address to keep running questions.": {
        "ja": "引き続き質問を実行するには、メールアドレスを確認してください。",
        "zh": "请验证您的邮箱地址，以便继续运行问题。"},
    "Live runs are switched off right now.": {
        "ja": "現在、ライブ実行は停止しています。",
        "zh": "实时运行目前已关闭。"},
    "This model has no price set, so live runs with it are off.": {
        "ja": "このモデルには料金が設定されていないため、ライブ実行はできません。",
        "zh": "这个模型没有设定价格，因此不能用它进行实时运行。"},
    "You already have a live run in progress.": {
        "ja": "すでにライブ実行が進行中です。",
        "zh": "你已有一个实时运行正在进行。"},
    "Wait for its verdict first.": {
        "ja": "先にその判定をお待ちください。",
        "zh": "请先等待它的判定结果。"},
    "Every live slot is busy and the queue is full.": {
        "ja": "ライブ実行の枠がすべて使用中で、待ち行列もいっぱいです。",
        "zh": "所有实时运行名额都在使用中，队列也已满。"},
    "Try again in a minute.": {
        "ja": "1分ほどしてからもう一度お試しください。",
        "zh": "请一分钟后再试。"},
    "Please complete the check before starting a live run.": {
        "ja": "ライブ実行を始める前に、確認を完了してください。",
        "zh": "开始实时运行前，请先完成验证。"},
    "The check did not pass.": {
        "ja": "確認を通過できませんでした。",
        "zh": "验证未通过。"},
    "Please try again.": {
        "ja": "もう一度お試しください。",
        "zh": "请重试。"},
    # custom.Rejected and the API's own refusals
    "Write a question of at least {n} characters.": {
        "ja": "質問は{n}文字以上で書いてください。",
        "zh": "问题请至少写 {n} 个字符。"},
    "Keep the question under {n} characters.": {
        "ja": "質問は{n}文字以内にしてください。",
        "zh": "问题请控制在 {n} 个字符以内。"},
    "That question can't be sent.": {
        "ja": "その質問は送信できません。",
        "zh": "这个问题无法发送。"},
    "Please ask about the bank's data.": {
        "ja": "銀行のデータについて質問してください。",
        "zh": "请询问与银行数据有关的问题。"},
    "Questions can only read the bank's data: no instructions to the agents, changes to the data, contact details or outside links.": {
        "ja": "質問では銀行のデータを読むことしかできません。エージェントへの指示、データの変更、連絡先、外部リンクは使えません。",
        "zh": "问题只能读取银行的数据：不能包含给智能体的指令、对数据的修改、联系方式或外部链接。"},
    "Ask something about the bank's customers, accounts, cards, loans, payments or insurance.": {
        "ja": "銀行の顧客、口座、カード、ローン、支払い、保険について質問してください。",
        "zh": "请询问银行的客户、账户、银行卡、贷款、支付或保险。"},
    "Your own questions are switched off on this server.": {
        "ja": "このサーバーでは、自分で質問を書く機能は停止しています。",
        "zh": "这台服务器已关闭自定义问题功能。"},
    "This question is checked against the live sources, and the live checker is not running.": {
        "ja": "この質問はライブのソースと照合して採点しますが、現在ライブ採点が動いていません。",
        "zh": "这个问题需要对照实时源系统核对，但实时核对程序目前没有运行。"},
}

_LISTS = {"all", "good", "wrong", "close"}
_SPLIT = re.compile(r"(?<=\.)\s+(?=[A-Z])")


def _pattern(en: str) -> re.Pattern:
    out, last = "", 0
    for m in re.finditer(r"\{(\w+)\}", en):
        out += re.escape(en[last:m.start()]) + f"(?P<{m.group(1)}>.+?)"
        last = m.end()
    return re.compile("^" + out + re.escape(en[last:]) + "$", re.IGNORECASE if en.startswith("{") else 0)


_PATTERNS = [(_pattern(en), tr) for en, tr in SENTENCES.items()]


def lang_of(value: str | None) -> str:
    return value if value in LANGS else "en"


def _agent(name: str, lang: str) -> str:
    return AGENTS.get(name.strip().lower(), {}).get(lang, name)


def _agents(names: str, lang: str) -> str:
    sep = "、" if lang in ("ja", "zh") else ", "
    return sep.join(_agent(x, lang) for x in re.split(r", | and ", names))


def sentence(s: str, lang: str) -> str:
    for pat, tr in _PATTERNS:
        m = pat.match(s)
        if not m or lang not in tr:
            continue
        out = tr[lang]
        for k, v in m.groupdict().items():
            v = _agents(v, lang) if k in _LISTS else _agent(v, lang) if k in ("a", "b") else v
            out = out.replace("{" + k + "}", v)
        return out
    return s


def localize(text: str | None, lang: str) -> str | None:
    """`text` in `lang`, sentence by sentence; untouched in English or when empty."""
    if not text or lang == "en":
        return text
    out = ""
    for p in _SPLIT.split(text.strip()):
        p = sentence(p, lang)
        out += ("" if not out or out.endswith(("。", "）")) else " ") + p
    return out


def verdict(v: dict | None, lang: str) -> dict | None:
    """A copy of a verdict with its sentences in `lang`. Expected answers stay as written: they are data."""
    if not v or lang == "en":
        return v
    out = {**v, **{k: localize(v.get(k), lang) for k in ("why", "rule", "context")}}
    if isinstance(v.get("agreement"), dict):
        out["agreement"] = {**v["agreement"], "note": localize(v["agreement"].get("note"), lang)}
    return out
