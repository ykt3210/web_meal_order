"""接続設定。環境変数があればそちらを優先する。"""
import os

DB_HOST = os.environ.get("MEAL_DB_HOST", "10.10.10.5")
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

# 設定画面のパスワード
SETTINGS_UNLOCK_MINUTES = 30  # パスワード入力後、変更できる時間（分）
SETTINGS_MAX_FAILS = 5        # 続けて間違えられる回数
SETTINGS_LOCKOUT_MINUTES = 5  # 上限を超えたら入力できない時間（分）

SECRET_KEY = os.environ.get("MEAL_SECRET_KEY", "change-me-in-production")
