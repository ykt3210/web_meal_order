"""接続設定。環境変数があればそちらを優先する。"""
import os

DB_HOST = os.environ.get("MEAL_DB_HOST", "localhost")
DB_PORT = int(os.environ.get("MEAL_DB_PORT", "3306"))
DB_USER = os.environ.get("MEAL_DB_USER", "user1")
DB_PASSWORD = os.environ.get("MEAL_DB_PASSWORD", "3210")

# 利用者（読み取りのみ）
CUSTOMER_DB = "claim_db"
CUSTOMER_TABLE = "customers"

# 食事箋の保存先（このアプリが meal_ で始まるテーブルを作る）
MEAL_DB = "claim_db"

# claim_db.customers.gender の値と表示
GENDER_LABELS = {0: "女性", 1: "男性"}

# claim_db.customers.care_rank の値と表示
CARE_RANK_LABELS = {
    1: "要支援1", 2: "要支援2",
    3: "要介護1", 4: "要介護2", 5: "要介護3", 6: "要介護4", 7: "要介護5",
}

# 職員ログイン（web_auth）。アクセストークン（JWT）を web_auth と同じ鍵で確かめる
AUTH_URL = "/auth/"
AUTH_ACCESS_COOKIE = "access_token"
AUTH_JWT_ISSUER = "web_auth"
_AUTH_JWT_SECRET_FILE = os.environ.get("MEAL_AUTH_JWT_SECRET_FILE", "/var/www/web_auth/jwt_secret")
_auth_jwt_secret = None


def auth_jwt_secret():
    """web_auth の JWT の鍵（web_auth が初回に作るので、ここでは作らずに読むだけ）"""
    global _auth_jwt_secret
    if _auth_jwt_secret is None:
        if os.environ.get("MEAL_AUTH_JWT_SECRET"):
            _auth_jwt_secret = os.environ["MEAL_AUTH_JWT_SECRET"]
        else:
            with open(_AUTH_JWT_SECRET_FILE) as f:
                _auth_jwt_secret = f.read().strip()
    return _auth_jwt_secret


# web_auth のロール（表示名）と、登録・変更・削除・設定ができるロール（一般 staff 以外）
ROLE_LABELS = {
    "sysadmin": "システム管理者", "admin": "管理者", "caremanager": "ケアマネ", "clerk": "事務員",
    "dietitian": "管理栄養士", "leader": "リーダー", "staff": "一般",
}
EDIT_ROLES = ("sysadmin", "admin", "caremanager", "clerk", "dietitian", "leader")

# セッションの署名鍵: 環境変数 → このフォルダの secret_key ファイル（初回に自動生成）
_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "secret_key")


def _secret_key():
    if os.environ.get("MEAL_SECRET_KEY"):
        return os.environ["MEAL_SECRET_KEY"]
    if not os.path.exists(_KEY_FILE):
        # 一時ファイルに書いてからリンクする（同時に起動したワーカーが書きかけを読まないように）
        import secrets
        import tempfile
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(_KEY_FILE))
        try:
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_hex(32))
            os.chmod(tmp, 0o640)
            try:
                os.link(tmp, _KEY_FILE)
            except FileExistsError:  # 別のワーカーが先に作った
                pass
        finally:
            os.remove(tmp)
    with open(_KEY_FILE) as f:
        return f.read().strip()


SECRET_KEY = _secret_key()
