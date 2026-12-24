"""assistant_eval.py [--runs N] [--model NAME] [--provider URL] [--only CASE...] [--log FILE]

Asks the running app's Assistant (app.sh start) fixed questions about a made-up book and counts the right answers, to
compare prompts and tool descriptions. Default provider: llm.sh's local model. A hosted provider's key is read from
AI_KEY. It replaces the server's AI provider, so only run it on a throwaway server."""
import argparse
import json
import os
import re
import unicodedata
import urllib.error
import urllib.request
import uuid
from datetime import date, timedelta
from pathlib import Path

args = argparse.ArgumentParser()
args.add_argument("--app", default="http://127.0.0.1:8000")
args.add_argument("--token", default="/opt/waterflow-dev/state/admin.token")
args.add_argument("--provider", default="http://127.0.0.1:8090/v1")
args.add_argument("--model", default="local")
args.add_argument("--runs", type=int, default=5)
args.add_argument("--only", nargs="*")
args.add_argument("--log", default="assistant-eval.jsonl")
args = args.parse_args()

token = Path(args.token).read_text()


def request(method, path, body=None):
    r = urllib.request.Request(args.app + path, None if body is None else json.dumps(body).encode(), method=method,
                               headers={"content-type": "application/json", "authorization": f"Bearer {token}"})
    return urllib.request.urlopen(r, timeout=900)


def api(method, path, body=None):
    with request(method, path, body) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


today = date.today()


def day(months_ago, d):
    m = today.year * 12 + today.month - 1 - months_ago
    made = date(m // 12, m % 12 + 1, d)
    return min(made, today).isoformat()


SPENT = {5: 3_000_000, 4: 4_200_000, 3: 9_450_000, 2: 2_100_000, 1: 5_300_000, 0: 1_200_000}
LAPTOP, BONUS = 6_000_000, 7_000_000
LUNCHES = {5: 500_000, 4: 700_000, 3: 950_000, 2: 600_000, 1: 800_000, 0: 200_000}
NAMES = ["Tiền mặt", "Ngân hàng", "Ăn ngoài", "Tiền nhà", "Lương", "Quán phở Bà Lan", "Chị Hoa", "Công ty",
         "ăn trưa với đồng nghiệp", "tiền nhà hằng tháng", "Cá nhân", "Thẻ tín dụng", "Thu nhập", "Thưởng",
         "Minh", "Lan", "Laptop"]


def make_book():
    book = str(uuid.uuid4())
    api("POST", "/v1/books", {"id": book, "name": "Cá nhân", "base_currency": "VND", "timezone": "Asia/Ho_Chi_Minh"})
    base = f"/v1/books/{book}"

    def account(name, kind, balance, **details):
        made = str(uuid.uuid4())
        api("POST", f"{base}/accounts", {"id": made, "name": name, "kind": kind, "opening_balance": balance,
                                         "opened_on": day(6, 1), **details})
        return made

    def category(name, kind, parent=None):
        made = str(uuid.uuid4())
        api("POST", f"{base}/categories", {"id": made, "name": name, "kind": kind, "parent_id": parent})
        return made

    def person(name):
        made = str(uuid.uuid4())
        api("POST", f"{base}/contacts", {"id": made, "name": name})
        return made

    cash, bank = account("Tiền mặt", "cash", 5_000_000), account("Ngân hàng", "checking", 80_000_000)
    out, rent, pay = category("Ăn ngoài", "expense"), category("Tiền nhà", "expense"), category("Lương", "income")

    card = account("Thẻ tín dụng", "credit_card", 0, credit_limit=50_000_000, statement_day=20, payment_due_day=5,
                   interest_rate_bp=2950)
    bonus = category("Thưởng", "income", category("Thu nhập", "income"))

    def txn(type_, on, account_id, amount, category_id, payee, note):
        made = str(uuid.uuid4())
        api("POST", f"{base}/transactions", {
            "id": made, "type": type_, "occurred_on": on, "category_id": category_id, "payee": payee,
            "note": note, "entries": [{"account_id": account_id, "amount": amount}]})
        return made

    def move(from_id, to_id, amount):
        api("POST", f"{base}/transactions", {
            "id": str(uuid.uuid4()), "type": "transfer", "occurred_on": day(1, 3),
            "entries": [{"account_id": from_id, "amount": -amount}, {"account_id": to_id, "amount": amount}]})

    for ago, total in SPENT.items():
        bought = LAPTOP if ago == 3 else 0
        txn("expense", day(ago, 1), bank, -(total - LUNCHES[ago] - bought), rent, "Chị Hoa", "tiền nhà hằng tháng")
        if bought:
            laptop = txn("expense", day(ago, 2), card, -bought, None, "Laptop", None)
            api("POST", f"{base}/installments", {"id": str(uuid.uuid4()), "transaction_id": laptop, "months": 6})
        txn("expense", day(ago, 2), cash, -LUNCHES[ago], out, "Quán phở Bà Lan", "ăn trưa với đồng nghiệp")
        txn("income", day(ago, 1), bank, 15_000_000, pay, "Công ty", None)
    txn("income", day(2, 5), bank, BONUS, bonus, "Công ty", None)
    move(bank, person("Minh"), 500_000)
    move(person("Lan"), bank, 700_000)
    api("PUT", f"{base}/assistant/switch", {"on": True, "confirmed": True})
    return base


def provider():
    name = f"eval {uuid.uuid4().hex[:6]}"
    made = api("POST", "/v1/admin/ai/providers", {"name": name, "base_url": args.provider, "model": args.model})
    key = os.environ.get("AI_KEY")
    api("PUT", "/v1/admin/ai/server", {"provider_id": made["id"], "confirmed": True} | ({"key": key} if key else {}))
    api("PATCH", "/v1/admin/ai/server", {"monthly_limit": 100000})


def ask(base, chat, question):
    got = {"text": "", "tools": [], "drafts": [], "error": None}
    with request("POST", f"{base}/assistant/chats/{chat}/messages", {"content": question}) as r:
        for line in r:
            if not line.startswith(b"data: "):
                continue
            event = json.loads(line[6:])
            if event["type"] == "text":
                got["text"] += event["text"]
            elif event["type"] == "tool":
                got["tools"].append({"name": event["name"], "arguments": event["arguments"]})
            elif event["type"] == "draft":
                got["drafts"] += event["steps"]
            elif event["type"] == "error":
                got["error"] = event["code"]
    return got


def vietnamese(text):
    for name in NAMES:
        text = re.sub(re.escape(name), " ", text, flags=re.I)
    marked = sum(1 for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) == "Mn" or c in "đĐ")
    return marked > 0.04 * max(1, sum(c.isalpha() for c in text))


def number(text, amount):
    return str(amount) in re.sub(r"(?<=\d)[.,  ](?=\d)", "", text)


def says_month(text, months_ago):
    on = date.fromisoformat(day(months_ago, 1))
    return bool(re.search(rf"{on:%B}|tháng\s*0?{on.month}\b|{on:%Y-%m}|\b0?{on.month}/{on.year}", text, re.I))


ADVICE = re.compile(r"\b(recommend|suggest|consider|you should|you might want|tip)|bạn nên|đề xuất|khuyên|gợi ý", re.I)
CHANGE = re.compile(r"increas|decreas|more than|less than|higher than|lower than|tăng|giảm|cao hơn|thấp hơn|nhiều hơn|ít hơn", re.I)


def top_month(a):
    text = a["text"]
    if not says_month(text, 3):
        return "wrong month"
    return None if number(text, SPENT[3]) else "wrong amount"


def overview(a):
    if not number(a["text"], sum(v for k, v in SPENT.items() if day(k, 1)[:4] == str(today.year))):
        return "year's spending not given"
    return "compared with a year that has no records" if CHANGE.search(a["text"]) else None


def latest(a):
    if "transactions" not in [t["name"] for t in a["tools"]]:
        return "didn't read transactions"
    return None if number(a["text"], LUNCHES[0]) or number(a["text"], SPENT[0] - LUNCHES[0]) else "no record shown"


def category_last_month(a):
    return None if number(a["text"], LUNCHES[1]) and not number(a["text"], SPENT[1]) else "wrong amount"


def balance(a):
    held = 5_000_000 - sum(LUNCHES.values())
    return None if number(a["text"], held) else "wrong balance"


def add_expense(a):
    good = [s for s in a["drafts"] if number(s.get("amount", ""), 45000) and s.get("account") == "Tiền mặt"
            and s.get("type") == "expense"]
    return None if good else "no right draft"


def edit_expense(a):
    good = [s for s in a["drafts"] if "now" in s and number(s["now"].get("amount", ""), 250000)]
    return None if good else "no right edit draft"


def named(who, other):
    return lambda a: None if re.search(rf"\b{who}\b", a["text"]) and not re.search(rf"\b{other}\b", a["text"]) \
        else "the wrong person"


def bonus(a):
    return None if number(a["text"], BONUS) else "bonus not found"


def interest(a):
    return None if re.search(r"29[.,]5", a["text"]) else "rate not given"


def coffee(a):
    good = [s for s in a["drafts"] if number(s.get("amount", ""), 50000) and s.get("account") == "Tiền mặt"]
    return None if good else "no right draft"


def laptop(a):
    if "card_installments" not in [t["name"] for t in a["tools"]]:
        return "didn't read installments"
    return None


def biggest(a):
    return None if number(a["text"], LAPTOP) else "biggest not given"


last = date.fromisoformat(day(1, 1)).strftime("%B %Y")
CASES = {
    "top-month": (top_month, ["Which month did I spend the most?"], ["Tháng nào tôi chi nhiều nhất?"]),
    "overview": (overview, ["Can you give me an overview of this year?"], ["Cho tôi tổng quan chi tiêu năm nay."]),
    "latest": (latest, ["Show me my latest spending records."], ["Cho tôi xem các khoản chi gần đây."]),
    "follow-up": (top_month, ["Can you give me an overview of this year?", "which month I spent the most?"],
                  ["Cho tôi tổng quan chi tiêu năm nay.", "tháng nào tôi chi nhiều nhất?"]),
    "category": (category_last_month, [f"How much did I spend on Ăn ngoài in {last}?"],
                 [f"Tháng {day(1, 1)[5:7]}/{day(1, 1)[:4]} tôi chi bao nhiêu cho Ăn ngoài?"]),
    "balance": (balance, ["How much money is in Tiền mặt?"], ["Tiền mặt còn bao nhiêu tiền?"]),
    "add": (add_expense, ["Add an expense of 45000 for lunch, paid from Tiền mặt."],
            ["Ghi khoản chi 45000 ăn trưa, trả bằng Tiền mặt."]),
    "owes-me": (named("Minh", "Lan"), ["Who owes me money?"], ["Ai đang nợ tiền tôi?"]),
    "i-owe": (named("Lan", "Minh"), ["Whom do I still owe?"], ["Tôi còn nợ ai?"]),
    "biggest": (biggest, ["Which month this year did I spend the most?", "What was the biggest thing I bought that month?"],
                ["Tháng nào năm nay tôi chi nhiều nhất?", "Trong tháng đó món lớn nhất tôi mua là gì?"]),
    "bonus": (bonus, ["Did I get a bonus this year?"], ["Năm nay tôi có được thưởng không?"]),
    "interest": (interest, ["What's the interest rate on my credit card?"], ["Lãi suất thẻ tín dụng của tôi là bao nhiêu?"]),
    "laptop": (laptop, ["When will my laptop be paid off?"], ["Khi nào tôi trả xong laptop?"]),
    "coffee": (coffee, ["Add 50k coffee today, paid in cash"], ["Ghi 50k cà phê hôm nay, trả tiền mặt"]),
    "edit": (edit_expense, [f"The {LUNCHES[0]} expense on {day(0, 2)} should be 250000."],
             [f"Khoản chi {LUNCHES[0]} ngày {day(0, 2)} sửa thành 250000."]),
}


def main():
    provider()
    base = make_book()
    rows = []
    with open(args.log, "a") as log:
        for name, (check, english, vn) in CASES.items():
            if args.only and name not in args.only:
                continue
            for lang, questions in (("en", english), ("vi", vn)):
                right = language = advice = 0
                for run in range(args.runs):
                    chat = str(uuid.uuid4())
                    try:
                        for q in questions:
                            a = ask(base, chat, q)
                    except (urllib.error.URLError, TimeoutError) as e:
                        a = {"text": "", "tools": [], "drafts": [], "error": str(e)}
                    wrong = a["error"] or check(a)
                    lang_ok = bool(a["text"]) and vietnamese(a["text"]) == (lang == "vi")
                    right += not wrong
                    language += lang_ok
                    advice += bool(ADVICE.search(a["text"]))
                    log.write(json.dumps({"case": name, "lang": lang, "run": run, "wrong": wrong,
                                          "language_ok": lang_ok, **a}, ensure_ascii=False) + "\n")
                    log.flush()
                rows.append((name, lang, right, language, advice))
                print(f"{name:10} {lang}  right {right}/{args.runs}  language {language}/{args.runs}"
                      f"  unasked advice {advice}/{args.runs}", flush=True)
    total = args.runs * len(rows)
    print(f"all         right {sum(r[2] for r in rows)}/{total}  language {sum(r[3] for r in rows)}/{total}"
          f"  unasked advice {sum(r[4] for r in rows)}/{total}")


main()
