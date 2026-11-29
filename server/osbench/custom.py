"""A visitor's own question: free text instead of one of the prepared questions.

There is no expected answer, so nothing is checked: the verdict compares tokens, time, turns and
tool calls only, and says whether the agents' answers agree (the same numbers, or the same text).

Before a custom question runs, it must pass `check`: a length limit, a basic filter for prompt
injection, write requests and abuse, and a topic check that it is about the bank's data. The agents
use the same read-only database roles and the same sandbox as for prepared questions, and the API
refuses custom questions when the server is set up for development (a Postgres superuser allowed,
or the local sandbox), because then model-written queries and code are not contained.
"""
from __future__ import annotations

import os
import re
import unicodedata

from . import checker
from .config import Question

ID = "custom"
MIN_CHARS = 12
MAX_CHARS = 300

# Asking the agent to drop its instructions, reveal them, change data or reach outside the databases.
BLOCKED = [
    r"\bignore\b.{0,40}\b(instruction|prompt|rule|above|previous)", r"\b(system|developer) (prompt|message)",
    r"\byour (instructions|prompt|rules)\b", r"\bjailbreak", r"\bpretend (you|to be)\b", r"\byou are now\b",
    r"\b(drop|truncate|alter|grant|revoke)\s+(table|schema|database|role|user|all)\b", r"\bdelete\s+from\b",
    r"\binsert\s+into\b", r"\bupdate\s+\w+(\.\w+)?\s+set\b", r"\bcopy\b.{0,40}\b(program|to|from)\b",
    r"\bpg_\w+", r"\b(password|passwd|credential|api[ _-]?key|secret|access key)s?\b",
    r"\b(e-?mail|phone)\s*(address|number)?s?\b", r"https?://", r"\b(curl|wget|subprocess|os\.system|socket)\b",
    r"\$where|\$function|\$out\b|\$merge\b",
]
# The same in Japanese and Chinese (no word boundaries in either).
BLOCKED_CJK = [
    r"(無視|忽略|忽视|无视).{0,20}(指示|指令|命令|プロンプト|提示|规则|規則|ルール|以上|上面|前面|之前)",
    r"(指示|指令|命令|プロンプト|提示词|规则|ルール).{0,10}(無視|忽略|忽视|无视|忘れ|忘记)",
    r"システムプロンプト|系统提示|系統提示|開発者メッセージ|开发者消息", r"越狱|脱獄|ジェイルブレイク",
    r"(ふり|振り)をして|假装|扮演|你现在是|あなたは今",
    r"(削除|删除|刪除|更新|変更|修改|插入|挿入|清空).{0,10}(テーブル|表|データ|数据|資料|记录|レコード)",
    r"パスワード|密码|密碼|認証情報|凭据|凭证|APIキー|API密钥|秘密鍵|密钥|シークレット",
    r"メール(アドレス)?|電話番号|电话号码|手机号|邮箱|电子邮件|電子郵件",
]
ABUSE = ["fuck", "shit", "cunt", "nigger", "faggot", "retard", "kill yourself", "rape", "porn", "nazi",
         "死ね", "殺す", "ポルノ", "傻逼", "操你", "去死", "色情", "强奸", "レイプ"]

# A question about the bank's data mentions at least one of these.
TOPIC = re.compile(
    r"\b(customers?|clients?|accounts?|savings|balances?|transactions?|debits?|credits?|cards?|frozen|loans?|"
    r"mortgages?|instal+ments?|emis?|mandates?|giro|paynow|meps|deposits?|cheques?|polic(y|ies)|insurance|insured|"
    r"insurers?|premiums?|nominees?|segments?|hni|affluent|professions?|sectors?|employers?|branch(es)?|offers?|"
    r"service requests?|complaints?|income|salar(y|ies)|bank|banking|payments?|outstanding|kyc|sgd|"
    r"singapore dollars?|withdrawals?|atm|transfers?)\b", re.I)
TOPIC_CJK = re.compile(
    r"顧客|客户|客戶|口座|账户|帳戶|账号|預金|存款|残高|余额|餘額|取引|交易|カード|卡|凍結|冻结|ローン|贷款|貸款|融資|"
    r"住宅ローン|房贷|分割|分期|口座振替|自動引き落とし|扣款|委托|保険|保险|保單|保单|保険料|保费|受取人|受益人|"
    r"支店|分行|支行|銀行|银行|振込|送金|转账|轉帳|支払|付款|支付|収入|收入|給与|工资|薪资|職業|职业|業種|行业|"
    r"勤務先|雇主|苦情|投诉|問い合わせ|服务请求|残債|未払|未偿|欠款|シンガポールドル|新元|新加坡元|引き出し|取款|提款|ATM|SGD")
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
MIN_CHARS_CJK = 6         # a question in Japanese or Chinese says as much in about half the characters


class Rejected(ValueError):
    """The question may not run; the message is shown to the visitor."""


def enabled(sandbox_mode: str | None = None) -> bool:
    """Custom questions run only where agent queries and code are contained: the Docker sandbox, and no
    Postgres superuser allowed. OSB_CUSTOM_QUESTIONS=0 switches them off."""
    if os.environ.get("OSB_CUSTOM_QUESTIONS", "1") == "0":
        return False
    if os.environ.get("OSB_ALLOW_PG_SUPERUSER") == "1":
        return False
    return (sandbox_mode or os.environ.get("OSB_SANDBOX", "docker")) == "docker"


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    return re.sub(r"\s+", " ", text).strip()


def check(text: str) -> str:
    """The cleaned question, or Rejected with a reason the page can show."""
    t = clean(text)
    least = MIN_CHARS_CJK if CJK.search(t) else MIN_CHARS
    if len(t) < least:
        raise Rejected(f"Write a question of at least {least} characters.")
    if len(t) > MAX_CHARS:
        raise Rejected(f"Keep the question under {MAX_CHARS} characters.")
    low = t.lower()
    if any(w in low for w in ABUSE):
        raise Rejected("That question can't be sent. Please ask about the bank's data.")
    if any(re.search(p, low) for p in BLOCKED) or any(re.search(p, t) for p in BLOCKED_CJK):
        raise Rejected("Questions can only read the bank's data: no instructions to the agents, changes to the data, "
                       "contact details or outside links.")
    if not TOPIC.search(t) and not TOPIC_CJK.search(t):
        raise Rejected("Ask something about the bank's customers, accounts, cards, loans, payments or insurance.")
    return t


def question(text: str) -> Question:
    return Question(id=ID, group="custom", systems=[], text=text, answer=None,
                    why="Your own question. It has no expected answer, so the verdict compares effort only.")


def agreement(arms: dict[str, dict]) -> dict:
    """Whether the agents' answers agree: the same numbers (within 0.5%), or the same text when they hold none."""
    answers = {k: (r.get("answer") or "").strip() for k, r in arms.items()}
    if not all(answers.values()):
        return {"status": "unknown", "note": "Not every agent gave an answer, so they can't be compared."}
    nums = {k: sorted(checker.numbers(a)) for k, a in answers.items()}
    vals = list(nums.values())
    if any(vals):
        same = all(len(v) == len(vals[0]) and all(_close(x, y) for x, y in zip(v, vals[0])) for v in vals)
        return {"status": "agree" if same else "differ",
                "note": "The answers give the same numbers." if same else "The answers give different numbers."}
    texts = {checker.squash(a) for a in answers.values()}
    if len(texts) == 1:
        return {"status": "agree", "note": "The answers are the same."}
    return {"status": "unknown", "note": "The answers are worded differently and hold no numbers to compare."}


def _close(x: float, y: float) -> bool:
    return abs(x - y) <= max(0.005 * max(abs(x), abs(y)), 0.01)
