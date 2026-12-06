"""食事箋管理アプリ (Flask + MySQL)

利用者は claim_db.customers から読み取り（登録・更新は利用者登録アプリ /customer/ で行う）、
食事箋は同じ claim_db の meal_orders / meal_stops などのテーブルに保存する。
設定（主食のグラム数）だけ職員ログイン（web_auth）で保護し、一般（staff）以外が変更できる。
それ以外の画面（食事箋・食止めの登録・変更・削除・印刷を含む）はログインなしで使える。
"""
import time as _time
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

import jwt
import pymysql
from flask import Flask, abort, flash, g, redirect, render_template, request, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
import config

app = Flask(__name__)
app.config["SECRET_KEY"] = config.SECRET_KEY
# 同じサーバーの他のアプリと Cookie を取り合わないよう、アプリごとに名前を変える
app.config["SESSION_COOKIE_NAME"] = "meal_session"
app.config["MAX_CONTENT_LENGTH"] = 30 * 1024 * 1024  # PDF の取り込み用（30MB まで）
app.wsgi_app = ProxyFix(app.wsgi_app,x_for=1, x_proto=1, x_host=1, x_prefix=1)


# ---------- ログイン（web_auth） ----------
# ログインが必要な画面（一般以外だけ）。それ以外はログインなしで使える
PROTECTED_ENDPOINTS = {"gram_settings", "gram_save", "cancel_fee_days_save"}


def current_user():
    """web_auth が発行したアクセストークン（JWT）から職員を確かめる。無効なら None"""
    if "user" in g:
        return g.user
    g.user = None
    token = request.cookies.get(config.AUTH_ACCESS_COOKIE)
    if token:
        try:
            claims = jwt.decode(token, config.auth_jwt_secret(), algorithms=["HS256"],
                                issuer=config.AUTH_JWT_ISSUER, options={"require": ["exp", "iat", "sub", "role"]})
            g.user = {"id": claims["sub"], "name": claims.get("name", ""), "role": claims["role"]}
        except jwt.InvalidTokenError:
            pass
    return g.user


def can_edit():
    """設定を変更できるか（一般以外）"""
    user = current_user()
    return bool(user and user["role"] in config.EDIT_ROLES)


@app.before_request
def require_login():
    """設定の画面は、ログインしていなければ web_auth のログイン画面へ（ログイン後にこの画面へ戻る）。
    アクセストークンが切れていても、web_auth がリフレッシュトークンで発行し直してすぐ戻す"""
    if request.endpoint not in PROTECTED_ENDPOINTS:
        return None
    if not current_user():
        back = request.script_root + (request.full_path.rstrip("?") if request.method == "GET" else "/")
        return redirect(config.AUTH_URL + "login?" + urlencode({"next": back}))
    if not can_edit():
        abort(403)
    return None


@app.context_processor
def inject_user():
    user = current_user()
    return {"me": user, "can_edit": can_edit(),
            "role_label": config.ROLE_LABELS.get(user["role"], user["role"]) if user else "",
            "auth_url": config.AUTH_URL}


@app.errorhandler(403)
def forbidden(_e):
    flash("設定は一般の職員は変更できません", "error")
    return redirect(url_for("index"))

# ---------- 選択肢 ----------
REASONS = ["食事形態変更", "退院", "入居"]
MEAL_FORMS = ["普通", "減塩食", "ハーフ食"]
STAPLES = ["米飯", "二炊き", "お粥"]
SIDE_DISHES = ["形", "一口大", "粗刻み", "刻み", "ソフト食"]
DRINKS = ["牛乳", "ヤクルト"]
SNACKS = ["普通", "ソフト"]
SUPPLEMENTS = ["なし", "飲料", "ゼリー"]

# 食事箋が1件もない利用者を登録するときの初期値（主食は未選択）
NEW_DEFAULTS = dict(
    start_meal="昼", reason="入居", meal_form="普通", side_dish="形",
    staple="米飯", drinks="牛乳", snack="普通", supplements="なし", thickness="なし",
)
THICKNESS = ["なし", "レベル１", "レベル２", "レベル３"]

DEFAULT_GRAMS = {
    "米飯": [100, 150, 180, 200],
    "二炊き": [100, 150, 180, 200],
    "お粥": [150, 200, 250, 300],
}
OPTIONAL_GRAM_INDEX = 3  # 主食のグラム数の4番目は空欄（選択肢なし）を許可
FREE = "__free__"  # 主食量で「自由記述」を選んだときの値

# 開始日の食事区分。開始日時の時刻で区別して保存する
START_MEALS = {"朝": time(8, 0), "昼": time(12, 0), "夕": time(17, 0)}


def start_meal_of(dt):
    """開始日時から 朝/昼/夕 を返す（該当なしは None）"""
    if not isinstance(dt, datetime):
        return None
    return next((k for k, t in START_MEALS.items() if t == dt.time()), None)


# ---------- 和暦 ----------
ERAS = [  # (開始日, 元号)
    (date(2019, 5, 1), "令和"),
    (date(1989, 1, 8), "平成"),
    (date(1926, 12, 25), "昭和"),
    (date(1912, 7, 30), "大正"),
    (date(1868, 1, 25), "明治"),
]


def wareki(value, with_time=False):
    """date/datetime を「令和8年11月28日」形式に。with_time で「 14:05」を付ける"""
    if not value:
        return ""
    d = value.date() if isinstance(value, datetime) else value
    for start, name in ERAS:
        if d >= start:
            y = d.year - start.year + 1
            text = f"{name}{'元' if y == 1 else y}年{d.month}月{d.day}日"
            break
    else:
        text = f"{d.year}年{d.month}月{d.day}日"
    if with_time and isinstance(value, datetime):
        text += f" {value:%H:%M}"
    return text


@app.template_filter("wareki")
def wareki_filter(value, with_time=False):
    return wareki(value, with_time)


@app.template_filter("start_label")
def start_label_filter(dt):
    """開始日時を「令和8年12月1日 昼から」形式に"""
    meal = start_meal_of(dt)
    return f"{wareki(dt)} {meal}から" if meal else wareki(dt, with_time=True)


# ---------- DB ----------
def connect(database=None):
    return pymysql.connect(
        host=config.DB_HOST,
        port=config.DB_PORT,
        user=config.DB_USER,
        password=config.DB_PASSWORD,
        database=database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=5,
    )


def get_db():
    if "db" not in g:
        g.db = connect(config.MEAL_DB)
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def query(sql, args=None, one=False):
    with get_db().cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchone() if one else cur.fetchall()


def execute(sql, args=None):
    db = get_db()
    with db.cursor() as cur:
        cur.execute(sql, args)
        new_id = cur.lastrowid
    db.commit()
    return new_id


def init_db():
    db = connect(config.MEAL_DB)
    try:
        with db.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS meal_staple_options (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    staple VARCHAR(20) NOT NULL,
                    sort_order INT NOT NULL,
                    grams INT NULL COMMENT 'NULL は選択肢なし（4番目のみ）',
                    UNIQUE KEY uq_staple_order (staple, sort_order)
                ) DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS meal_orders (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    customer_id INT NOT NULL COMMENT 'claim_db.customers.id',
                    change_date DATETIME NOT NULL COMMENT '変更日時',
                    start_date DATETIME NOT NULL COMMENT '開始日時（朝8:00/昼12:00/夕17:00）',
                    reason VARCHAR(20) NOT NULL COMMENT '変更理由',
                    meal_form VARCHAR(20) NOT NULL COMMENT '食事形態',
                    staple VARCHAR(20) NOT NULL COMMENT '主食',
                    staple_amount VARCHAR(100) NOT NULL COMMENT '主食量（グラムまたは自由記述）',
                    side_dish VARCHAR(20) NOT NULL COMMENT '副菜',
                    drinks VARCHAR(100) NOT NULL DEFAULT '' COMMENT '飲料',
                    snack VARCHAR(20) NOT NULL COMMENT 'おやつ',
                    supplements VARCHAR(100) NOT NULL DEFAULT '' COMMENT '補助食品',
                    thickness VARCHAR(20) NOT NULL COMMENT 'とろみ',
                    contraindication TEXT COMMENT '禁忌',
                    remarks TEXT COMMENT '備考',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                    KEY idx_customer_start (customer_id, start_date)
                ) DEFAULT CHARSET=utf8mb4
                """
            )
            # 旧版（DATE 型）のテーブルを DATETIME 型に移行
            cur.execute(
                "SELECT column_name AS c, data_type AS t FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name='meal_orders' "
                "AND column_name IN ('change_date','start_date')",
                (config.MEAL_DB,),
            )
            if any(r["t"] == "date" for r in cur.fetchall()):
                cur.execute(
                    "ALTER TABLE meal_orders "
                    "MODIFY change_date DATETIME NOT NULL COMMENT '変更日時', "
                    "MODIFY start_date DATETIME NOT NULL COMMENT '開始日時（朝8:00/昼12:00/夕17:00）'"
                )
                # 時刻のない旧データは「朝」扱い
                cur.execute(
                    "UPDATE meal_orders SET start_date = start_date + INTERVAL 8 HOUR "
                    "WHERE TIME(start_date) = '00:00:00'"
                )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS meal_stops (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    customer_id INT NOT NULL COMMENT 'claim_db.customers.id',
                    recorded_at DATETIME NOT NULL COMMENT '記録日時',
                    stop_at DATETIME NOT NULL COMMENT '食止め日時（朝8:00/昼12:00/おやつ15:00/夕17:00）',
                    stop_mode VARCHAR(10) NOT NULL COMMENT 'から/のみ',
                    until_at DATETIME NULL COMMENT 'まで日時（から の時のみ。その食事も食止め。未定は NULL）',
                    reason VARCHAR(20) NOT NULL COMMENT '理由',
                    remarks TEXT COMMENT '備考',
                    cancel_fee TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'キャンセル料発生',
                    prev_recorded_at DATETIME NULL COMMENT '変更前の記録日時',
                    prev_stop_at DATETIME NULL COMMENT '変更前の食止め日時',
                    prev_stop_mode VARCHAR(10) NULL COMMENT '変更前の から/のみ',
                    prev_until_at DATETIME NULL COMMENT '変更前の まで日時',
                    prev_reason VARCHAR(20) NULL COMMENT '変更前の理由',
                    prev_remarks TEXT NULL COMMENT '変更前の備考',
                    prev_cancel_fee TINYINT(1) NULL COMMENT '変更前のキャンセル料発生',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                    KEY idx_customer_stop (customer_id, stop_at)
                ) DEFAULT CHARSET=utf8mb4
                """
            )
            # 旧版（再開日時 resume_at）を「まで日時 until_at」に移行。
            # 「12/3 朝から再開」→「12/2 夕まで食止め」のように、ひとつ前の食事に置き換える
            cur.execute(
                "SELECT column_name AS c FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name='meal_stops' AND column_name='resume_at'",
                (config.MEAL_DB,),
            )
            if cur.fetchone():
                cur.execute(
                    "ALTER TABLE meal_stops ADD COLUMN until_at DATETIME NULL "
                    "COMMENT 'まで日時（から の時のみ。その食事も食止め。未定は NULL）' AFTER stop_mode"
                )
                cur.execute("SELECT id, resume_at FROM meal_stops WHERE resume_at IS NOT NULL")
                for r in cur.fetchall():
                    cur.execute("UPDATE meal_stops SET until_at=%s WHERE id=%s",
                                (prev_slot(r["resume_at"]), r["id"]))
                cur.execute("ALTER TABLE meal_stops DROP COLUMN resume_at")
            # 変更前の値を残す列を追加（旧版のテーブル用）
            cur.execute(
                "SELECT column_name AS c FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name='meal_stops' AND column_name='prev_stop_at'",
                (config.MEAL_DB,),
            )
            if not cur.fetchone():
                cur.execute(
                    "ALTER TABLE meal_stops "
                    "ADD COLUMN prev_recorded_at DATETIME NULL COMMENT '変更前の記録日時' AFTER remarks, "
                    "ADD COLUMN prev_stop_at DATETIME NULL COMMENT '変更前の食止め日時' AFTER prev_recorded_at, "
                    "ADD COLUMN prev_stop_mode VARCHAR(10) NULL COMMENT '変更前の から/のみ' AFTER prev_stop_at, "
                    "ADD COLUMN prev_until_at DATETIME NULL COMMENT '変更前の まで日時' AFTER prev_stop_mode, "
                    "ADD COLUMN prev_reason VARCHAR(20) NULL COMMENT '変更前の理由' AFTER prev_until_at"
                )
            cur.execute(
                "SELECT column_name AS c FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name='meal_stops' AND column_name='prev_remarks'",
                (config.MEAL_DB,),
            )
            if not cur.fetchone():
                cur.execute(
                    "ALTER TABLE meal_stops ADD COLUMN prev_remarks TEXT NULL "
                    "COMMENT '変更前の備考' AFTER prev_reason"
                )
            cur.execute(
                "SELECT column_name AS c FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name='meal_stops' AND column_name='cancel_fee'",
                (config.MEAL_DB,),
            )
            if not cur.fetchone():
                cur.execute(
                    "ALTER TABLE meal_stops "
                    "ADD COLUMN cancel_fee TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'キャンセル料発生' AFTER remarks, "
                    "ADD COLUMN prev_cancel_fee TINYINT(1) NULL COMMENT '変更前のキャンセル料発生' AFTER prev_remarks"
                )
            # 「のみ」で昼・夕を選んだとき、その日のおやつも食止めにする印
            cur.execute(
                "SELECT column_name AS c FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name='meal_stops' AND column_name='with_snack'",
                (config.MEAL_DB,),
            )
            if not cur.fetchone():
                cur.execute(
                    "ALTER TABLE meal_stops "
                    "ADD COLUMN with_snack TINYINT(1) NOT NULL DEFAULT 0 "
                    "COMMENT '「のみ」で昼・夕のとき、その日のおやつも食止め' AFTER until_at, "
                    "ADD COLUMN prev_with_snack TINYINT(1) NULL COMMENT '変更前のおやつも' AFTER prev_until_at"
                )
            # 4番目の選択肢は空欄（NULL）を許可する
            cur.execute(
                "SELECT is_nullable AS n FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name='meal_staple_options' AND column_name='grams'",
                (config.MEAL_DB,),
            )
            if cur.fetchone()["n"] == "NO":
                cur.execute(
                    "ALTER TABLE meal_staple_options MODIFY grams INT NULL "
                    "COMMENT 'NULL は選択肢なし（4番目のみ）'"
                )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS meal_settings (
                    name VARCHAR(50) PRIMARY KEY,
                    value VARCHAR(255) NOT NULL
                ) DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute("SELECT COUNT(*) AS n FROM meal_staple_options")
            if cur.fetchone()["n"] == 0:
                cur.executemany(
                    "INSERT INTO meal_staple_options (staple, sort_order, grams) VALUES (%s,%s,%s)",
                    [(s, i, gr) for s, grams in DEFAULT_GRAMS.items() for i, gr in enumerate(grams)],
                )
        db.commit()
    finally:
        db.close()


# ---------- 利用者 ----------
CUSTOMER_TABLE = f"`{config.CUSTOMER_DB}`.`{config.CUSTOMER_TABLE}`"


def calc_age(birthday, on=None):
    on = on or date.today()
    return on.year - birthday.year - ((on.month, on.day) < (birthday.month, birthday.day))


def decorate(c):
    if c:
        c["gender_label"] = config.GENDER_LABELS.get(c["gender"], "不明")
        c["care_label"] = config.CARE_RANK_LABELS.get(c["care_rank"], "—")
        c["age"] = calc_age(c["birthday"])
        end = c["end_date"]
        if isinstance(end, datetime):  # DATETIME 型の列にも対応
            end = end.date()
        c["left"] = bool(end and end < date.today())
    return c


def get_customers(include_left=False):
    sql = f"SELECT id, number, name, kana, gender, birthday, care_rank, room_number, end_date FROM {CUSTOMER_TABLE}"
    if not include_left:
        sql += " WHERE end_date IS NULL OR end_date >= CURDATE()"
    sql += " ORDER BY room_number IS NULL, room_number, id"
    return [decorate(c) for c in query(sql)]


def get_customer(customer_id):
    c = query(
        f"SELECT id, number, name, kana, gender, birthday, care_rank, room_number, end_date FROM {CUSTOMER_TABLE} WHERE id=%s",
        (customer_id,),
        one=True,
    )
    return decorate(c)


def staple_options():
    rows = query("SELECT staple, grams FROM meal_staple_options ORDER BY staple, sort_order")
    opts = {s: [] for s in STAPLES}
    for r in rows:
        opts.setdefault(r["staple"], []).append(r["grams"])
    return opts


def split_csv(value):
    return [v for v in (value or "").split(",") if v]


# ---------- 画面 ----------
@app.route("/")
def index():
    """トップページ: 1か月間の食止めの一覧"""
    today = date.today()
    year = request.args.get("year", today.year, type=int)
    month = request.args.get("month", today.month, type=int)
    if not 1 <= month <= 12 or not 2000 <= year <= 2100:
        abort(400)
    first = datetime(year, month, 1)
    nxt = datetime(year + (month == 12), month % 12 + 1, 1)  # 翌月1日
    prev = (first - timedelta(days=1)).replace(day=1)

    # その月にかかる食止め:
    #   のみ … 食止め日がその月
    #   から … 食止めが月末より前に始まり、まで が未定か月初以降
    rows = query(
        f"""
        SELECT s.*, c.name, c.room_number
        FROM meal_stops s
        LEFT JOIN {CUSTOMER_TABLE} c ON c.id = s.customer_id
        WHERE s.stop_at < %s
          AND (s.stop_at >= %s
               OR (s.stop_mode = 'から' AND (s.until_at IS NULL OR s.until_at >= %s)))
        ORDER BY s.stop_at, c.room_number, s.id
        """,
        (nxt, first, first),
    )
    now = datetime.now()
    for s in rows:
        s["status"] = stop_status(s, now)
    return render_template(
        "index.html", stops=rows, year=year, month=month,
        month_label=wareki(first.date()).rsplit("月", 1)[0] + "月",  # 令和8年11月
        prev=prev, next=nxt, is_this_month=(year, month) == (today.year, today.month),
    )


@app.route("/customers")
def customer_list():
    include_left = request.args.get("all") == "1"
    customers = get_customers(include_left)
    # 各利用者の、今日時点で有効な最新の食事箋
    rows = query(
        """
        SELECT o.* FROM meal_orders o
        JOIN (
            SELECT customer_id, MAX(start_date) AS sd FROM meal_orders
            WHERE start_date <= NOW() GROUP BY customer_id
        ) t ON t.customer_id = o.customer_id AND t.sd = o.start_date
        ORDER BY o.id
        """
    )
    current = {r["customer_id"]: r for r in rows}  # 同じ開始日が複数なら後の登録を優先

    # 食止め中・予定のもの（終了していないもの）を利用者ごとに
    now = datetime.now()
    stops = {}
    for s in query(
        "SELECT * FROM meal_stops "
        "WHERE (stop_mode='から' AND (until_at IS NULL OR until_at >= CURDATE())) "
        "OR stop_at >= CURDATE() ORDER BY stop_at"
    ):
        s["status"] = stop_status(s, now)
        if s["status"] != "past":
            stops.setdefault(s["customer_id"], []).append(s)
    return render_template(
        "customers.html", customers=customers, current=current, stops=stops,
        include_left=include_left,
    )


@app.route("/customers/<int:customer_id>")
def customer_detail(customer_id):
    customer = get_customer(customer_id) or abort(404)
    orders = query(
        "SELECT * FROM meal_orders WHERE customer_id=%s ORDER BY start_date DESC, id DESC",
        (customer_id,),
    )
    now = datetime.now()
    stops = query(
        "SELECT * FROM meal_stops WHERE customer_id=%s ORDER BY stop_at DESC, id DESC",
        (customer_id,),
    )
    for s in stops:
        s["status"] = stop_status(s, now)
    # 名前のドロップダウン: 利用者一覧と同じ並び（退所した人を開いているときはその人も入れる）
    customers = get_customers()
    if all(c["id"] != customer["id"] for c in customers):
        customers.append(customer)
    return render_template(
        "customer.html", customer=customer, orders=orders, stops=stops, now=now, customers=customers
    )


def form_context(order, customer_id=None):
    return dict(
        order=order,
        customers=get_customers(include_left=True),
        selected_id=customer_id,
        staple_opts={s: [g for g in grams if g] for s, grams in staple_options().items()},
        START_MEALS=list(START_MEALS), start_meal_of=start_meal_of,
        REASONS=REASONS, MEAL_FORMS=MEAL_FORMS, STAPLES=STAPLES, SIDE_DISHES=SIDE_DISHES,
        DRINKS=DRINKS, SNACKS=SNACKS, SUPPLEMENTS=SUPPLEMENTS, THICKNESS=THICKNESS,
        FREE=FREE, split_csv=split_csv,
    )


def read_form():
    """フォーム値を検証して dict を返す。エラーがあれば (None, errors)。"""
    f = request.form
    errors = []

    def choice(name, options, label):
        v = f.get(name, "")
        if v not in options:
            errors.append(f"{label}を選択してください")
        return v

    # 変更日時は入力しない（印刷日時があるため）。保存した日時を残す
    change_at = datetime.now().replace(second=0, microsecond=0)

    start_at = None
    try:
        start_day = date.fromisoformat(f.get("start_date", ""))
    except ValueError:
        start_day = None
        errors.append("開始日を入力してください")
    start_meal = f.get("start_meal", "")
    if start_meal not in START_MEALS:
        errors.append("開始日の朝・昼・夕を選択してください")
    elif start_day:
        start_at = datetime.combine(start_day, START_MEALS[start_meal])

    customer_id = f.get("customer_id", type=int)
    if not customer_id or not get_customer(customer_id):
        errors.append("利用者を選択してください")

    staple = choice("staple", STAPLES, "主食")
    amount_sel = f.get("staple_amount", "")
    if amount_sel == FREE:
        amount = f.get("staple_amount_free", "").strip()
    else:
        amount = f"{amount_sel}g" if amount_sel.isdigit() else ""
    if not amount:
        errors.append("主食の量を選択または入力してください")

    data = dict(
        customer_id=customer_id,
        change_date=change_at,
        start_date=start_at,
        reason=choice("reason", REASONS, "変更理由"),
        meal_form=choice("meal_form", MEAL_FORMS, "食事形態"),
        staple=staple,
        staple_amount=amount[:100],
        side_dish=choice("side_dish", SIDE_DISHES, "副菜"),
        drinks=choice("drinks", DRINKS, "飲料"),
        snack=choice("snack", SNACKS, "おやつ"),
        supplements=choice("supplements", SUPPLEMENTS, "補助食品"),
        thickness=choice("thickness", THICKNESS, "とろみ"),
        contraindication=f.get("contraindication", "").strip(),
        remarks=f.get("remarks", "").strip(),
    )
    return data, errors


def form_echo(data):
    """入力エラー時、送信された値をそのままフォームに戻す"""
    f = request.form
    return dict(
        data,
        start_day_input=f.get("start_date", ""),
        start_meal=f.get("start_meal", ""),
        staple_amount=(f.get("staple_amount_free", "") if f.get("staple_amount") == FREE
                       else data["staple_amount"]),
    )


FIELDS = [
    "customer_id", "change_date", "start_date", "reason", "meal_form", "staple",
    "staple_amount", "side_dish", "drinks", "snack", "supplements", "thickness",
    "contraindication", "remarks",
]


@app.route("/orders/new", methods=["GET", "POST"])
def order_new():
    if request.method == "POST":
        data, errors = read_form()
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("order_form.html", **form_context(form_echo(data), data["customer_id"]))
        cols = ", ".join(FIELDS)
        marks = ", ".join(["%s"] * len(FIELDS))
        execute(f"INSERT INTO meal_orders ({cols}) VALUES ({marks})", [data[k] for k in FIELDS])
        flash("登録しました")
        return redirect(url_for("customer_detail", customer_id=data["customer_id"]))

    customer_id = request.args.get("customer_id", type=int)
    today = date.today()
    # 直近の内容があれば初期値として引き継ぐ
    order = None
    if customer_id:
        order = query(
            "SELECT * FROM meal_orders WHERE customer_id=%s ORDER BY start_date DESC, id DESC LIMIT 1",
            (customer_id,),
            one=True,
        )
    # 前回がなければ決まった初期値を使う
    base = dict(order, reason="", start_meal="") if order else dict(NEW_DEFAULTS)
    order = dict(
        base, id=None,
        start_day_input=today.isoformat(),
    )
    return render_template("order_form.html", **form_context(order, customer_id))


@app.route("/orders/<int:order_id>/edit", methods=["GET", "POST"])
def order_edit(order_id):
    order = query("SELECT * FROM meal_orders WHERE id=%s", (order_id,), one=True) or abort(404)
    if request.method == "POST":
        data, errors = read_form()
        if errors:
            for e in errors:
                flash(e, "error")
            data = dict(form_echo(data), id=order_id)
            return render_template("order_form.html", **form_context(data, data["customer_id"]))
        sets = ", ".join(f"{k}=%s" for k in FIELDS)
        execute(f"UPDATE meal_orders SET {sets} WHERE id=%s", [data[k] for k in FIELDS] + [order_id])
        flash("更新しました")
        return redirect(url_for("customer_detail", customer_id=data["customer_id"]))
    order.update(
        start_day_input=order["start_date"].date().isoformat(),
        start_meal=start_meal_of(order["start_date"]) or "",
    )
    return render_template("order_form.html", **form_context(order, order["customer_id"]))


@app.route("/orders/<int:order_id>/print")
def order_print(order_id):
    order = query("SELECT * FROM meal_orders WHERE id=%s", (order_id,), one=True) or abort(404)
    customer = get_customer(order["customer_id"]) or abort(404)
    # 開始時点の年齢も出す（印刷日と開始日がずれることがあるため）
    age_at_start = calc_age(customer["birthday"], order["start_date"].date())
    return render_template(
        "print.html", o=order, customer=customer, age_at_start=age_at_start,
        printed_at=datetime.now(),
        DRINKS=DRINKS, SNACKS=SNACKS, SUPPLEMENTS=SUPPLEMENTS, THICKNESS=THICKNESS,
        REASONS=REASONS, MEAL_FORMS=MEAL_FORMS, STAPLES=STAPLES, SIDE_DISHES=SIDE_DISHES,
        start_meal=start_meal_of(order["start_date"]),
    )


@app.post("/orders/<int:order_id>/delete")
def order_delete(order_id):
    order = query("SELECT customer_id FROM meal_orders WHERE id=%s", (order_id,), one=True) or abort(404)
    execute("DELETE FROM meal_orders WHERE id=%s", (order_id,))
    flash("削除しました")
    return redirect(url_for("customer_detail", customer_id=order["customer_id"]))


# ---------- 食止め ----------
# 「○日 昼から ○日 朝まで」のように、から〜まで（両端の食事も食べない）で登録する
STOP_MEALS = {"朝": time(8, 0), "昼": time(12, 0), "おやつ": time(15, 0), "夕": time(17, 0)}
STOP_MODES = ["から", "のみ"]
STOP_REASONS = ["外出", "外泊", "受診", "入院", "絶食", "その他"]
UNTIL_OPTIONAL_REASONS = {"入院"}  # 「から」でも「まで」を空白で登録できる理由
STOP_DEFAULT_MEAL = "昼"      # 食止め時間・まで時間の初期値
STOP_DEFAULT_REASON = "外出"  # 理由の初期値
STOP_DEFAULT_MODE = "から"    # から/のみ の初期値
ONLY_REASONS = {"外出", "受診"}  # この理由は「のみ」だけ（「から」は選べない）
# 食止め日が今日からこの日数を切っていたら、警告を出してキャンセル料発生にチェックする（設定画面で変更）
CANCEL_FEE_DAYS_DEFAULT = 4
CANCEL_FEE_DAYS_MAX = 30


def get_setting(name, default=None):
    row = query("SELECT value FROM meal_settings WHERE name=%s", (name,), one=True)
    return row["value"] if row else default


def set_setting(name, value):
    execute(
        "INSERT INTO meal_settings (name, value) VALUES (%s,%s) ON DUPLICATE KEY UPDATE value=VALUES(value)",
        (name, str(value)),
    )


def cancel_fee_days():
    v = get_setting("cancel_fee_days")
    return int(v) if v and v.isdigit() else CANCEL_FEE_DAYS_DEFAULT
SNACK_MEALS = {"昼", "夕"}  # 「のみ」でこの食事を選んだときは、その日のおやつも一緒に食止めにできる
SNACK = "おやつ"


def stop_meals_of(s):
    """「のみ」の食止めで止める食事の名前（おやつも なら おやつ を足して時刻順）"""
    meals = [stop_meal_of(s["stop_at"])]
    if s.get("with_snack") and s["stop_mode"] == "のみ":
        meals.append(SNACK)
    return sorted((m for m in meals if m), key=lambda m: STOP_MEALS[m])


def snack_at(s):
    """おやつも のときの、その日のおやつの日時（なければ None）"""
    if s.get("with_snack") and s["stop_mode"] == "のみ":
        return datetime.combine(s["stop_at"].date(), STOP_MEALS[SNACK])
    return None


def stop_meal_of(dt):
    if not isinstance(dt, datetime):
        return None
    return next((k for k, t in STOP_MEALS.items() if t == dt.time()), None)


def slot_end(dt):
    """その食事の時間帯の終わり（次の区分の時刻。夕なら翌日の朝）"""
    times = sorted(STOP_MEALS.values())
    nxt = next((x for x in times if x > dt.time()), None)
    if nxt:
        return datetime.combine(dt.date(), nxt)
    return datetime.combine(dt.date() + timedelta(days=1), times[0])


def prev_slot(dt):
    """ひとつ前の食事区分の日時（再開→まで の変換用）"""
    times = sorted(STOP_MEALS.values())
    prv = [x for x in times if x < dt.time()]
    if prv:
        return datetime.combine(dt.date(), prv[-1])
    return datetime.combine(dt.date() - timedelta(days=1), times[-1])


def stop_slot_label(dt):
    """「令和8年12月1日 昼」形式"""
    meal = stop_meal_of(dt)
    return f"{wareki(dt)} {meal}" if meal else wareki(dt, with_time=True)


@app.template_filter("stop_label")
def stop_label_filter(s):
    if snack_at(s):  # 「令和8年12月1日 昼・おやつのみ」
        return f"{wareki(s['stop_at'])} {'・'.join(stop_meals_of(s))}{s['stop_mode']}"
    return f"{stop_slot_label(s['stop_at'])}{s['stop_mode']}"


@app.template_filter("stop_slot")
def stop_slot_filter(dt):
    """日時を「令和8年12月1日 昼」形式に"""
    return stop_slot_label(dt)


@app.template_filter("until_label")
def until_label_filter(s):
    if s["stop_mode"] == "のみ":
        return "—"
    return f"{stop_slot_label(s['until_at'])}まで" if s["until_at"] else "未定"


def stop_status(s, now=None):
    """食止めの状態: 'active'（食止め中）/ 'future'（予定）/ 'past'（終了）"""
    now = now or datetime.now()
    snack = snack_at(s)
    if min(s["stop_at"], snack or s["stop_at"]) > now:  # 夕・おやつ なら おやつ（15時）から
        return "future"
    last = max(s["stop_at"], snack or s["stop_at"]) if s["stop_mode"] == "のみ" else s["until_at"]
    if last is None:  # まで が未定
        return "active"
    return "active" if now < slot_end(last) else "past"


def read_stop_form():
    f = request.form
    errors = []

    def slot_dt(day_name, meal_name):
        day_s, meal = f.get(day_name, ""), f.get(meal_name, "")
        try:
            day = date.fromisoformat(day_s) if day_s else None
        except ValueError:
            day = None
        return day, meal

    # 記録日時は入力しない（印刷日時があるため）。保存した日時を残す
    recorded_at = datetime.now().replace(second=0, microsecond=0)

    stop_day, stop_meal = slot_dt("stop_date", "stop_meal")
    stop_at = None
    if not stop_day:
        errors.append("食止めの日付を入力してください")
    if stop_meal not in STOP_MEALS:
        errors.append("食止めの朝・昼・おやつ・夕を選択してください")
    if stop_day and stop_meal in STOP_MEALS:
        stop_at = datetime.combine(stop_day, STOP_MEALS[stop_meal])

    mode = f.get("stop_mode", "")
    if mode not in STOP_MODES:
        errors.append("食止めの「から」「のみ」を選択してください")

    reason = f.get("reason", "")
    if reason not in STOP_REASONS:
        errors.append("理由を選択してください")
    if reason in ONLY_REASONS and mode == "から":
        errors.append(f"理由が「{reason}」のときは「のみ」で登録してください")
    remarks = f.get("remarks", "").strip()
    if reason == "その他" and not remarks:
        errors.append("理由が「その他」のときは備考を入力してください")

    until_at = None
    if mode == "から":
        u_day, u_meal = slot_dt("until_date", "until_meal")
        if u_day and u_meal in STOP_MEALS:
            until_at = datetime.combine(u_day, STOP_MEALS[u_meal])
            if stop_at and until_at < stop_at:
                errors.append("「まで」は食止めの開始と同じか、それより後にしてください")
        elif u_day:
            errors.append("「まで」は日付と朝・昼・おやつ・夕の両方を入力してください（未定なら空白に）")
        # まで時間には初期値（昼）が入るため、日付が空なら「まで」は空白とみなす
        elif reason not in UNTIL_OPTIONAL_REASONS:
            errors.append("「まで」を入力してください（空白で登録できるのは入院のときだけです）")

    # おやつも: 「のみ」で昼・夕を選んだときだけ
    with_snack = f.get("with_snack") == "1" and mode == "のみ" and stop_meal in SNACK_MEALS

    data = dict(
        recorded_at=recorded_at, stop_at=stop_at, stop_mode=mode,
        until_at=until_at, with_snack=with_snack, reason=reason, remarks=remarks,
        cancel_fee=f.get("cancel_fee") == "1",
    )
    return data, errors


STOP_FIELDS = ["recorded_at", "stop_at", "stop_mode", "until_at", "with_snack", "reason", "remarks", "cancel_fee"]
PREV_FIELDS = ["stop_at", "stop_mode", "until_at", "with_snack", "reason"]  # 変更前を残す項目


@app.template_filter("prev")
def prev_filter(s):
    """変更前の値を、食止めの行と同じ形の dict で返す（変更がなければ None）"""
    if not s.get("prev_stop_at"):
        return None
    return dict(
        recorded_at=s["prev_recorded_at"], stop_at=s["prev_stop_at"],
        stop_mode=s["prev_stop_mode"], until_at=s["prev_until_at"], reason=s["prev_reason"],
        with_snack=bool(s.get("prev_with_snack")),
        remarks=s.get("prev_remarks"), cancel_fee=bool(s.get("prev_cancel_fee")),
    )


def stop_form_values(s):
    """DB の行（または空）からフォームの初期値を作る"""
    s = s or {}
    return dict(
        id=s.get("id"),
        stop_date=s["stop_at"].date().isoformat() if s.get("stop_at") else date.today().isoformat(),
        # 新規登録の初期値: 食止め時間は昼、から、理由は外出
        stop_meal=stop_meal_of(s.get("stop_at")) or ("" if s else STOP_DEFAULT_MEAL),
        stop_mode=s.get("stop_mode", "" if s else
                         "のみ" if STOP_DEFAULT_REASON in ONLY_REASONS else STOP_DEFAULT_MODE),
        until_date=s["until_at"].date().isoformat() if s.get("until_at") else "",
        until_meal=stop_meal_of(s.get("until_at")) or "",
        with_snack=bool(s.get("with_snack")),
        reason=s.get("reason", "" if s else STOP_DEFAULT_REASON),
        remarks=s.get("remarks") or "",
        cancel_fee=bool(s.get("cancel_fee")),
    )


def stop_form_echo():
    f = request.form
    return dict(
        id=None,
        stop_date=f.get("stop_date", ""), stop_meal=f.get("stop_meal", ""),
        stop_mode=f.get("stop_mode", ""),
        until_date=f.get("until_date", ""), until_meal=f.get("until_meal", ""),
        with_snack=f.get("with_snack") == "1",
        reason=f.get("reason", ""), remarks=f.get("remarks", ""),
        cancel_fee=f.get("cancel_fee") == "1",
    )


def render_stop_form(customer, values):
    return render_template(
        "stop_form.html", customer=customer, s=values,
        STOP_MEALS=list(STOP_MEALS), STOP_MODES=STOP_MODES, STOP_REASONS=STOP_REASONS,
        UNTIL_OPTIONAL_REASONS=sorted(UNTIL_OPTIONAL_REASONS),
        STOP_DEFAULT_MEAL=STOP_DEFAULT_MEAL, ONLY_REASONS=sorted(ONLY_REASONS),
        SNACK_MEALS=sorted(SNACK_MEALS), CANCEL_FEE_DAYS=cancel_fee_days(),
        today=date.today().isoformat(),
    )


@app.route("/customers/<int:customer_id>/stops/new", methods=["GET", "POST"])
def stop_new(customer_id):
    customer = get_customer(customer_id) or abort(404)
    if request.method == "POST":
        data, errors = read_stop_form()
        if errors:
            for e in errors:
                flash(e, "error")
            return render_stop_form(customer, stop_form_echo())
        cols = ", ".join(["customer_id"] + STOP_FIELDS)
        marks = ", ".join(["%s"] * (len(STOP_FIELDS) + 1))
        execute(f"INSERT INTO meal_stops ({cols}) VALUES ({marks})",
                [customer_id] + [data[k] for k in STOP_FIELDS])
        flash("食止めを登録しました")
        return redirect(url_for("customer_detail", customer_id=customer_id))
    return render_stop_form(customer, stop_form_values(None))


@app.route("/stops/<int:stop_id>/edit", methods=["GET", "POST"])
def stop_edit(stop_id):
    s = query("SELECT * FROM meal_stops WHERE id=%s", (stop_id,), one=True) or abort(404)
    customer = get_customer(s["customer_id"]) or abort(404)
    if request.method == "POST":
        data, errors = read_stop_form()
        if errors:
            for e in errors:
                flash(e, "error")
            return render_stop_form(customer, dict(stop_form_echo(), id=stop_id))
        fields = list(STOP_FIELDS)
        values = [data[k] for k in STOP_FIELDS]
        # 食止めの中身（日時・から/のみ・まで・理由）が変わったら、直前の値を残す
        if any((bool(s[k]) if k == "with_snack" else s[k]) != data[k] for k in PREV_FIELDS):
            fields += ["prev_recorded_at", "prev_remarks", "prev_cancel_fee"] + [f"prev_{k}" for k in PREV_FIELDS]
            values += [s["recorded_at"], s["remarks"], s["cancel_fee"]] + [s[k] for k in PREV_FIELDS]
        sets = ", ".join(f"{k}=%s" for k in fields)
        execute(f"UPDATE meal_stops SET {sets} WHERE id=%s", values + [stop_id])
        flash("食止めを更新しました")
        return redirect(url_for("customer_detail", customer_id=s["customer_id"]))
    return render_stop_form(customer, stop_form_values(s))


@app.route("/stops/<int:stop_id>/print")
def stop_print(stop_id):
    s = query("SELECT * FROM meal_stops WHERE id=%s", (stop_id,), one=True) or abort(404)
    customer = get_customer(s["customer_id"]) or abort(404)
    return render_template(
        "stop_print.html", s=s, customer=customer,
        age_at_stop=calc_age(customer["birthday"], s["stop_at"].date()),
        stop_meals=stop_meals_of(s),
        until_meal=stop_meal_of(s["until_at"]) if s["stop_mode"] == "から" else None,
        MEALS=list(STOP_MEALS), MODES=STOP_MODES,
        prev=prev_filter(s), stop_meal_of=stop_meal_of, stop_meals_of=stop_meals_of,
        printed_at=datetime.now(),
    )


@app.post("/stops/<int:stop_id>/delete")
def stop_delete(stop_id):
    s = query("SELECT customer_id FROM meal_stops WHERE id=%s", (stop_id,), one=True) or abort(404)
    execute("DELETE FROM meal_stops WHERE id=%s", (stop_id,))
    flash("食止めを削除しました")
    return redirect(url_for("customer_detail", customer_id=s["customer_id"]))


# ---------- 設定（主食のグラム数） ----------
@app.route("/settings/grams")
def gram_settings():
    return render_template(
        "settings.html", staple_opts=staple_options(), STAPLES=STAPLES,
        OPTIONAL_GRAM_INDEX=OPTIONAL_GRAM_INDEX,
        cancel_fee_days=cancel_fee_days(), CANCEL_FEE_DAYS_MAX=CANCEL_FEE_DAYS_MAX,
    )


@app.post("/settings/cancel-fee-days")
def cancel_fee_days_save():
    raw = request.form.get("cancel_fee_days", "").strip()
    if not raw.isdigit() or not 0 <= int(raw) <= CANCEL_FEE_DAYS_MAX:
        flash(f"日数は 0〜{CANCEL_FEE_DAYS_MAX} の数字で入力してください", "error")
        return redirect(url_for("gram_settings"))
    set_setting("cancel_fee_days", int(raw))
    flash(f"キャンセル料の日数を {int(raw)} 日にしました" + ("（0 日: 警告とチェックをしません）" if int(raw) == 0 else ""))
    return redirect(url_for("gram_settings"))


@app.post("/settings/grams")
def gram_save():
    values = {}
    for s in STAPLES:
        for i in range(4):
            raw = request.form.get(f"{s}_{i}", "").strip()
            v = int(raw) if raw.isdigit() else None
            if i == OPTIONAL_GRAM_INDEX and (raw == "" or v == 0):
                values[(s, i)] = None  # 4番目は空欄・0 なら選択肢なし
                continue
            if v is None or not 1 <= v <= 2000:
                hint = "（空欄または 0 で選択肢なし）" if i == OPTIONAL_GRAM_INDEX else ""
                flash(f"{s}の{i + 1}番目に 1〜2000 の数値を入力してください{hint}", "error")
                return redirect(url_for("gram_settings"))
            values[(s, i)] = v
    for (s, i), v in values.items():
        execute(
            "INSERT INTO meal_staple_options (staple, sort_order, grams) VALUES (%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE grams=VALUES(grams)",
            (s, i, v),
        )
    flash("主食のグラム数を保存しました（登録済みの記録は変わりません）")
    return redirect(url_for("gram_settings"))


def init_db_when_ready(wait_seconds=90):
    """MySQL の再起動中に起動しても止まらないよう、つながるまで待ってから初期化する"""
    deadline = _time.monotonic() + wait_seconds
    while True:
        try:
            init_db()
            return
        except pymysql.err.OperationalError as e:
            if _time.monotonic() >= deadline:
                raise
            app.logger.warning("MySQL に接続できません。5秒後にもう一度試します: %s", e)
            _time.sleep(5)


init_db_when_ready()

if __name__ == "__main__":
    app.run(debug=True)
