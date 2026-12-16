"""One-time setup for a local MySQL instance. Never prints a password."""

import os
import re
import secrets
import sys
from pathlib import Path

import mysql.connector as mysql
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")
from app.api import accounts  # noqa: E402

SCHEMA = [
    """CREATE TABLE users(
 id BIGINT AUTO_INCREMENT PRIMARY KEY, username VARCHAR(32) UNIQUE NOT NULL,
 password_hash VARCHAR(180) NOT NULL, role ENUM('admin','assistant') NOT NULL,
 scope CHAR(24) NOT NULL UNIQUE, active BOOLEAN NOT NULL DEFAULT TRUE,
 failures INT NOT NULL DEFAULT 0, locked DATETIME NULL)""",
    """CREATE TABLE sessions(
 digest CHAR(64) PRIMARY KEY,user_id BIGINT NOT NULL,expires DATETIME NOT NULL,
 INDEX(expires),FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE)""",
    """CREATE TABLE history(
 scope CHAR(24) NOT NULL,thread VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
 entry JSON NOT NULL, modified DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
 PRIMARY KEY(scope,thread),INDEX(scope,modified))""",
]


def main():
    secret = Path.home() / ".deepsearch" / "initial-admin.txt"
    secret.parent.mkdir(mode=0o700, exist_ok=True)
    if secret.exists() or os.getenv("AUTH_DB_USER"):
        raise SystemExit("已存在账号配置或初始密码文件，未覆盖。")
    business = os.environ["MYSQL_DATABASE"]
    if not re.fullmatch("[a-zA-Z0-9_]+", business) or business == "deepsearch_accounts":
        raise SystemExit("请检查业务数据库名称")
    auth, reader, password = [secrets.token_urlsafe(24) for _ in range(3)]
    with mysql.connect(
        host=os.environ["MYSQL_HOST"],
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=os.environ["MYSQL_USER"],
        password=os.environ["MYSQL_PASSWORD"],
        database=business,
        connection_timeout=5,
    ) as db:
        with db.cursor() as c:
            c.execute("CREATE DATABASE deepsearch_accounts CHARACTER SET utf8mb4")
            c.execute("USE deepsearch_accounts")
            for sql in SCHEMA:
                c.execute(sql)
            c.execute("CREATE USER 'ds_accounts'@'%' IDENTIFIED BY %s", (auth,))
            c.execute(
                "GRANT SELECT,INSERT,UPDATE,DELETE ON "
                "deepsearch_accounts.* TO 'ds_accounts'@'%'"
            )
            c.execute("CREATE USER 'ds_reader'@'%' IDENTIFIED BY %s", (reader,))
            c.execute(f"GRANT SELECT ON `{business}`.* TO 'ds_reader'@'%'")
            accounts.create_user(
                c, accounts.NewUser(username="admin", password=password, role="admin")
            )
            with open(
                os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
            ) as f:
                f.write(password)
            db.commit()
    with (ROOT / ".env").open("a", encoding="utf8") as f:
        f.write(
            f"\nACCOUNT_AUTH=1\nAUTH_DB_USER=ds_accounts\nAUTH_DB_PASSWORD={auth}\nMYSQL_READER_USER=ds_reader\nMYSQL_READER_PASSWORD={reader}\n"
        )
    print("管理员 admin 已创建。初始密码文件", secret)


if __name__ == "__main__":
    main()
