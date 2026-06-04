"""
日语动词练习系统 - 数据库模块

使用 SQLite（Python 内置，mac/ubuntu 零依赖）
"""

import os
import sqlite3
from datetime import datetime
from typing import Optional, List, Dict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "data", "app.db")

# 艾宾浩斯记忆曲线阶段：(阶段号, 名称, 间隔天数)
MEMORY_STAGES = [
    (0, "新增", 0),
    (1, "1天后", 1),
    (2, "3天后", 3),
    (3, "7天后", 7),
    (4, "15天后", 15),
    (5, "30天后", 30),
    (6, "已掌握", None),
]


def get_conn():
    """获取数据库连接（自动创建目录）"""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    """初始化数据库表"""
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            username    VARCHAR(50) UNIQUE NOT NULL,
            password_hash VARCHAR(255) NOT NULL,
            api_key     VARCHAR(255) DEFAULT '',
            created_at  TIMESTAMP DEFAULT (datetime('now')),
            last_login  TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS practice_records (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL REFERENCES users(id),
            practice_type VARCHAR(20) NOT NULL,
            score         VARCHAR(20),
            total         INTEGER,
            correct       INTEGER,
            details       TEXT,
            created_at    TIMESTAMP DEFAULT (datetime('now'))
        );

        CREATE INDEX IF NOT EXISTS idx_records_user
            ON practice_records(user_id, created_at DESC);

        -- 错题本
        CREATE TABLE IF NOT EXISTS error_book (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         INTEGER NOT NULL REFERENCES users(id),
            practice_type   TEXT NOT NULL,
            verb            TEXT NOT NULL,
            reading         TEXT,
            meaning         TEXT,
            verb_type       TEXT,
            form_name       TEXT,
            correct_answer  TEXT NOT NULL,
            user_answer     TEXT,
            correction      TEXT,
            review_stage    INTEGER DEFAULT 0,
            last_reviewed   TIMESTAMP,
            next_review     TIMESTAMP,
            deleted         INTEGER DEFAULT 0,
            created_at      TIMESTAMP DEFAULT (datetime('now'))
        );

        CREATE INDEX IF NOT EXISTS idx_error_user
            ON error_book(user_id, deleted, next_review);

        -- 每日打卡（v2: practice_type 维度）
        CREATE TABLE IF NOT EXISTS daily_checkin (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         INTEGER NOT NULL REFERENCES users(id),
            checkin_date    DATE NOT NULL,
            practice_type   TEXT NOT NULL DEFAULT '',
            practice_count  INTEGER DEFAULT 1,
            UNIQUE(user_id, checkin_date, practice_type)
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bulletin (
            user_id   INTEGER PRIMARY KEY REFERENCES users(id),
            content   TEXT DEFAULT '',
            updated_at TIMESTAMP DEFAULT (datetime('now'))
        );
    """)
    # 兼容旧表：添加 error_count 列
    try:
        conn.execute("ALTER TABLE error_book ADD COLUMN error_count INTEGER DEFAULT 1")
    except sqlite3.OperationalError:
        pass

    # 兼容旧表：添加 avatar 列
    try:
        conn.execute("ALTER TABLE users ADD COLUMN avatar TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass

    # 迁移 daily_checkin：增加 practice_type 维度
    cur = conn.execute("PRAGMA table_info(daily_checkin)")
    has_practice_type = any(row[1] == 'practice_type' for row in cur.fetchall())
    if not has_practice_type:
        conn.execute("BEGIN TRANSACTION")
        conn.execute("""
            CREATE TABLE daily_checkin_new (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id         INTEGER NOT NULL REFERENCES users(id),
                checkin_date    DATE NOT NULL,
                practice_type   TEXT NOT NULL DEFAULT '',
                practice_count  INTEGER DEFAULT 1,
                UNIQUE(user_id, checkin_date, practice_type)
            )
        """)
        conn.execute("""
            INSERT INTO daily_checkin_new (id, user_id, checkin_date, practice_count)
            SELECT id, user_id, checkin_date, practice_count FROM daily_checkin
        """)
        conn.execute("DROP TABLE daily_checkin")
        conn.execute("ALTER TABLE daily_checkin_new RENAME TO daily_checkin")
        conn.execute("COMMIT")

    conn.commit()
    conn.close()


# ════════════════════════════════════════════════════════════
#  用户操作（不变）
# ════════════════════════════════════════════════════════════

def create_user(username: str, password_hash: str) -> Optional[int]:
    try:
        conn = get_conn()
        cur = conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (username, password_hash),
        )
        conn.commit()
        user_id = cur.lastrowid
        conn.close()
        return user_id
    except sqlite3.IntegrityError:
        return None


def get_user_by_username(username: str) -> Optional[Dict]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_user_by_id(user_id: int) -> Optional[Dict]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def update_last_login(user_id: int):
    conn = get_conn()
    conn.execute("UPDATE users SET last_login = datetime('now') WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()


def update_api_key(user_id: int, api_key: str):
    conn = get_conn()
    conn.execute("UPDATE users SET api_key = ? WHERE id = ?", (api_key, user_id))
    conn.commit()
    conn.close()


def update_password(user_id: int, password_hash: str):
    conn = get_conn()
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))
    conn.commit()
    conn.close()


def update_avatar(user_id: int, avatar: str):
    conn = get_conn()
    conn.execute("UPDATE users SET avatar = ? WHERE id = ?", (avatar, user_id))
    conn.commit()
    conn.close()


# ════════════════════════════════════════════════════════════
#  练习记录（不变）
# ════════════════════════════════════════════════════════════

def save_practice_record(user_id: int, practice_type: str, score: str,
                         total: int, correct: int, details: str = ""):
    conn = get_conn()
    conn.execute(
        "INSERT INTO practice_records (user_id, practice_type, score, total, correct, details) VALUES (?,?,?,?,?,?)",
        (user_id, practice_type, score, total, correct, details),
    )
    conn.commit()
    conn.close()


def get_user_records(user_id: int, limit: int = 20) -> List[Dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM practice_records WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ════════════════════════════════════════════════════════════
#  错题本
# ════════════════════════════════════════════════════════════

def save_error_item(user_id: int, practice_type: str, verb: str,
                    reading: str, meaning: str, verb_type: str,
                    form_name: str, correct_answer: str,
                    user_answer: str, correction: str):
    """保存错题。已存在则更新；不存在则新增。返回 error_id"""
    conn = get_conn()

    # 查找是否已存在相同错题（未删除的）
    existing = conn.execute(
        """SELECT id FROM error_book
           WHERE user_id=? AND practice_type=? AND verb=? AND form_name=?
           AND deleted=0""",
        (user_id, practice_type, verb, form_name or ""),
    ).fetchone()

    if existing:
        # 已存在：更新答案、纠错，重置记忆阶段，递增错误次数
        conn.execute(
            """UPDATE error_book
               SET user_answer=?, correction=?, review_stage=0,
                   last_reviewed=datetime('now'), next_review=NULL,
                   error_count = COALESCE(error_count,1) + 1
               WHERE id=?""",
            (user_answer, correction, existing["id"]),
        )
        conn.commit()
        conn.close()
        return existing["id"]
    else:
        # 新增
        cur = conn.execute(
            """INSERT INTO error_book
               (user_id, practice_type, verb, reading, meaning, verb_type,
                form_name, correct_answer, user_answer, correction)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (user_id, practice_type, verb, reading, meaning, verb_type,
             form_name or "", correct_answer, user_answer, correction),
        )
        conn.commit()
        eid = cur.lastrowid
        conn.close()
        return eid


def get_error_book(user_id: int, practice_type: str = "",
                   limit: int = 200) -> List[Dict]:
    """获取错题本列表"""
    conn = get_conn()
    if practice_type:
        rows = conn.execute(
            """SELECT * FROM error_book WHERE user_id=? AND practice_type=? AND deleted=0
               ORDER BY created_at DESC LIMIT ?""",
            (user_id, practice_type, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT * FROM error_book WHERE user_id=? AND deleted=0
               ORDER BY created_at DESC LIMIT ?""",
            (user_id, limit),
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_due_errors(user_id: int, limit: int = 50) -> List[Dict]:
    """获取今日需复习的错题（next_review 为空或已到期）"""
    conn = get_conn()
    rows = conn.execute(
        """SELECT * FROM error_book
           WHERE user_id=? AND deleted=0
           AND (next_review IS NULL OR next_review <= datetime('now'))
           ORDER BY review_stage ASC, created_at ASC
           LIMIT ?""",
        (user_id, limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def count_due_errors(user_id: int) -> int:
    """今日待复习错题数"""
    conn = get_conn()
    row = conn.execute(
        """SELECT COUNT(*) as cnt FROM error_book
           WHERE user_id=? AND deleted=0
           AND (next_review IS NULL OR next_review <= datetime('now'))""",
        (user_id,),
    ).fetchone()
    conn.close()
    return row["cnt"] if row else 0


def update_error_review(error_id: int, is_correct: bool):
    """更新错题复习结果，推进或重置记忆阶段"""
    conn = get_conn()
    row = conn.execute("SELECT * FROM error_book WHERE id=?", (error_id,)).fetchone()
    if not row:
        conn.close()
        return

    current_stage = row["review_stage"]

    if is_correct:
        new_stage = min(current_stage + 1, 6)
        next_days = None
        for stage, _, days in MEMORY_STAGES:
            if stage == new_stage:
                next_days = days
                break
        if next_days is not None and next_days > 0:
            conn.execute(
                """UPDATE error_book
                   SET review_stage=?, last_reviewed=datetime('now'),
                       next_review=datetime('now', ?)
                   WHERE id=?""",
                (new_stage, f"+{next_days} days", error_id),
            )
        elif new_stage == 6:
            # 已掌握：软删除
            conn.execute(
                """UPDATE error_book
                   SET review_stage=6, last_reviewed=datetime('now'),
                       next_review=NULL, deleted=1
                   WHERE id=?""",
                (error_id,),
            )
        else:
            conn.execute(
                """UPDATE error_book
                   SET review_stage=?, last_reviewed=datetime('now'), next_review=NULL
                   WHERE id=?""",
                (new_stage, error_id),
            )
    else:
        # 错误：重置到阶段0
        conn.execute(
            """UPDATE error_book
               SET review_stage=0, last_reviewed=datetime('now'), next_review=NULL
               WHERE id=?""",
            (error_id,),
        )

    conn.commit()
    conn.close()


def delete_error_item(error_id: int):
    """软删除错题"""
    conn = get_conn()
    conn.execute("UPDATE error_book SET deleted=1 WHERE id=?", (error_id,))
    conn.commit()
    conn.close()


def clear_error_book(user_id: int, practice_type: str = ""):
    """清空错题本（软删除）"""
    conn = get_conn()
    if practice_type:
        conn.execute(
            "UPDATE error_book SET deleted=1 WHERE user_id=? AND practice_type=?",
            (user_id, practice_type),
        )
    else:
        conn.execute("UPDATE error_book SET deleted=1 WHERE user_id=?", (user_id,))
    conn.commit()
    conn.close()


# ════════════════════════════════════════════════════════════
#  记忆曲线 & 打卡
# ════════════════════════════════════════════════════════════

def get_memory_curve(user_id: int) -> Dict:
    """获取记忆曲线数据：各阶段错题数量"""
    conn = get_conn()
    rows = conn.execute(
        """SELECT review_stage, COUNT(*) as cnt
           FROM error_book
           WHERE user_id=? AND deleted=0
           GROUP BY review_stage""",
        (user_id,),
    ).fetchall()
    conn.close()

    curve = {stage: 0 for stage, _, _ in MEMORY_STAGES}
    for r in rows:
        curve[r["review_stage"]] = r["cnt"]
    return curve


def checkin_today(user_id: int, practice_type: str = ""):
    """今日打卡（幂等，按练习类型独立计数）"""
    conn = get_conn()
    conn.execute(
        """INSERT INTO daily_checkin (user_id, checkin_date, practice_type, practice_count)
           VALUES (?, date('now'), ?, 1)
           ON CONFLICT(user_id, checkin_date, practice_type)
           DO UPDATE SET practice_count = practice_count + 1""",
        (user_id, practice_type),
    )
    conn.commit()
    conn.close()


def get_daily_stats(user_id: int, days: int = 30) -> List[Dict]:
    """获取最近 N 天的打卡记录（汇总所有练习类型）"""
    conn = get_conn()
    rows = conn.execute(
        """SELECT checkin_date, SUM(practice_count) as practice_count
           FROM daily_checkin
           WHERE user_id=? AND checkin_date >= date('now', ?)
           GROUP BY checkin_date
           ORDER BY checkin_date ASC""",
        (user_id, f"-{days} days"),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_total_errors(user_id: int) -> int:
    """错题本总数"""
    conn = get_conn()
    row = conn.execute(
        "SELECT COUNT(*) as cnt FROM error_book WHERE user_id=? AND deleted=0",
        (user_id,),
    ).fetchone()
    conn.close()
    return row["cnt"] if row else 0


# 黑板报

def get_bulletin(user_id: int) -> str:
    """获取用户黑板报内容"""
    conn = get_conn()
    row = conn.execute(
        "SELECT content FROM bulletin WHERE user_id = ?", (user_id,)
    ).fetchone()
    conn.close()
    return row["content"] if row else ""


def save_bulletin(user_id: int, content: str):
    """保存用户黑板报内容（upsert）"""
    conn = get_conn()
    conn.execute(
        """INSERT INTO bulletin (user_id, content, updated_at)
           VALUES (?, ?, datetime('now'))
           ON CONFLICT(user_id) DO UPDATE SET
               content = excluded.content, updated_at = datetime('now')""",
        (user_id, content),
    )
    conn.commit()
    conn.close()