"""利用者（claim_db.customers）を介護ソフトの PDF から更新する。

web_report（report_service/models/customer_model.py）と同じ読み取り方をする。
  サ高住: 帳票出力 -> 利用者関係帳票 -> 入退者一覧
"""
import re
import unicodedata
from datetime import date, datetime
from itertools import batched

import pdfplumber

# 元号ごとの基準年（元年 - 1）
ERA_MAP = {
    "明治": 1867, "大正": 1911, "昭和": 1925, "平成": 1988, "令和": 2018,
    "M": 1867, "T": 1911, "S": 1925, "H": 1988, "R": 2018,
}


class ImportError_(Exception):
    """PDF の形式が想定と違うとき"""


# ---------- 値の変換 ----------
def to_int(value):
    """数字だけを取り出して int に（空なら None）"""
    if not value:
        return None
    digits = re.sub(r"[^\d]", "", unicodedata.normalize("NFKC", value.strip()))
    return int(digits) if digits else None


def rank_to_int(value):
    """介護度を数値に（1,2=要支援 3〜7=要介護1〜5、該当なし 0）"""
    return {
        "予１": 1, "要支援１": 1, "予２": 2, "要支援２": 2,
        "Ⅰ": 3, "要介護１": 3, "Ⅱ": 4, "要介護２": 4, "Ⅲ": 5, "要介護３": 5,
        "Ⅳ": 6, "要介護４": 6, "Ⅴ": 7, "要介護５": 7,
    }.get((value or "").strip(), 0)


def western_day(value):
    """「昭和11年4月17日」「S11/4/17」などを date に"""
    if not value:
        return None
    text = unicodedata.normalize("NFKC", value)
    m = re.search(r"(明治|大正|昭和|平成|令和|[MTSHR])\s*(\d{1,2}|元)年\s*(\d{1,2})月\s*(\d{1,2})日",
                  text, re.IGNORECASE)
    if m:
        era, y, mo, d = m.groups()
        try:
            return date(ERA_MAP[era.upper()] + (1 if y == "元" else int(y)), int(mo), int(d))
        except ValueError:
            return None
    m = re.search(r"([MTSHR])(\d+)/(\d+)/(\d+)", value.strip().upper())
    if m:
        era, y, mo, d = m.groups()
        return date(ERA_MAP[era] + int(y), int(mo), int(d))
    return None


# ---------- PDF の読み取り ----------
def read_sakou(stream):
    """サ高住の入退者一覧 → (対象月の末日, [利用者の dict, ...])

    対象月に在籍していた人だけを返す（入居日が月末以前で、退去日がないか月初以降）。
    """
    customers = []
    with pdfplumber.open(stream) as pdf:
        text = pdf.pages[0].extract_text() or ""
        m = re.search(r"～\s*(令和\d+年\d+月\d+日)", text)
        last_date = western_day(m.group(1)) if m else None
        if not last_date:
            raise ImportError_("サ高住の入退者一覧ではないようです（対象期間が読み取れません）")
        first_date = date(last_date.year, last_date.month, 1)

        i = 0
        for page in pdf.pages:
            tables = page.extract_tables()
            if not tables:
                continue
            # 1人分が3行
            for table in batched(tables[0], 3):
                if len(table) < 3 or "No" in (table[0][0] or ""):
                    continue
                start = western_day(table[0][8])
                end = western_day(table[1][8])
                if start and start <= last_date and (not end or first_date <= end):
                    c = dict(
                        index=i,
                        number=table[0][1],
                        name=table[1][1],
                        gender="男" in (table[0][2] or ""),
                        birthday=western_day(table[2][1]),
                        care_rank=rank_to_int(table[0][5]),
                        room_number=to_int(table[2][8]),
                        start_date=start,
                        end_date=end,
                    )
                    customers.append(c)
                i += 1
    return last_date, customers


# ---------- DB の更新 ----------
UPDATE_FIELDS = ["care_rank", "room_number", "start_date", "end_date"]
LABELS = {
    "care_rank": "介護度", "room_number": "居室", "start_date": "入居日", "end_date": "退去日",
}


def same_value(a, b):
    """DB の DATETIME と PDF の date を日付として比べる"""
    if isinstance(a, datetime):
        a = a.date()
    if isinstance(b, datetime):
        b = b.date()
    return a == b


def apply(cur, table, customers):
    """利用者番号と名前が同じ人は更新、いなければ追加する。

    戻り値: {"added": [名前], "updated": [(名前, [変わった項目])], "same": 件数}
    """
    fields = UPDATE_FIELDS
    result = {"added": [], "updated": [], "same": 0}
    for c in customers:
        cur.execute(f"SELECT * FROM {table} WHERE number=%s AND name=%s LIMIT 1", (c["number"], c["name"]))
        row = cur.fetchone()
        if row:
            changed = [k for k in fields if not same_value(row.get(k), c.get(k))]
            if changed:
                sets = ", ".join(f"`{k}`=%s" for k in fields)
                cur.execute(f"UPDATE {table} SET {sets} WHERE id=%s", [c.get(k) for k in fields] + [row["id"]])
                result["updated"].append((c["name"], [LABELS[k] for k in changed]))
            else:
                result["same"] += 1
        else:
            cols = ["number", "name", "gender", "birthday"] + UPDATE_FIELDS
            cur.execute(
                f"INSERT INTO {table} ({', '.join(f'`{k}`' for k in cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                [c.get(k) for k in cols],
            )
            result["added"].append(c["name"])
    return result
