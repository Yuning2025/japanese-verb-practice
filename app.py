"""
日语动词变化练习系统 - Flask 后端 (v2)
=====================================
用户认证 + 个人 API Key + 练习记录
"""

import json
import os
import re
import sys
import secrets
from functools import wraps
from flask import Flask, request, jsonify, render_template, session, redirect, url_for
from werkzeug.security import generate_password_hash, check_password_hash
import requests

# ── 项目根目录 ─────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import database
import prompts

# ── Flask 初始化 ───────────────────────────────────────────
app = Flask(__name__)
app.secret_key = os.environ.get(
    "SECRET_KEY",
    secrets.token_hex(32)  # 每次重启更换（生产环境请用环境变量固定）
)

# 启动时初始化数据库
database.init_db()

# ── DeepSeek API 配置 ──────────────────────────────────────
DEEPSEEK_API_URL = "https://api.deepseek.com/v1/chat/completions"
DEEPSEEK_MODEL = "deepseek-chat"
API_TIMEOUT = 120


def call_deepseek(api_key: str, system_prompt: str, user_message: str,
                  temperature: float = 0.7, max_tokens: int = 4096) -> dict:
    """调用 DeepSeek API，返回解析后的 JSON 对象"""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ],
        "temperature": temperature,
        "response_format": {"type": "json_object"},
        "max_tokens": max_tokens,
    }
    try:
        resp = requests.post(DEEPSEEK_API_URL, headers=headers,
                             json=payload, timeout=API_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"].strip()
        # 去掉可能的 markdown 代码块包裹
        if content.startswith("```"):
            lines = content.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            content = "\n".join(lines)
        return json.loads(content)
    except requests.exceptions.Timeout:
        raise Exception("DeepSeek API 请求超时（120秒），请重试")
    except requests.exceptions.RequestException as e:
        raise Exception(f"DeepSeek API 请求失败: {str(e)}")
    except json.JSONDecodeError as e:
        raise Exception(f"DeepSeek API 返回数据解析失败: {str(e)}")


# ── 认证装饰器 ─────────────────────────────────────────────

def login_required(f):
    """要求登录的装饰器（页面路由用）"""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login_page"))
        return f(*args, **kwargs)
    return decorated


def api_login_required(f):
    """要求登录的装饰器（API 路由用）"""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("user_id"):
            return jsonify({"error": "请先登录"}), 401
        return f(*args, **kwargs)
    return decorated


def get_user_api_key():
    """获取当前登录用户的 API Key"""
    user_id = session.get("user_id")
    if not user_id:
        return None
    user = database.get_user_by_id(user_id)
    return user.get("api_key", "") if user else ""


def require_api_key(f):
    """要求已设置 API Key 的装饰器"""
    @wraps(f)
    def decorated(*args, **kwargs):
        api_key = get_user_api_key()
        if not api_key:
            return jsonify({
                "error": "请先在设置中配置您的 DeepSeek API Key",
                "code": "NO_API_KEY"
            }), 400
        return f(*args, **kwargs)
    return decorated


def save_record(practice_type: str, result_data: dict):
    """保存练习记录（不影响主流程）"""
    try:
        user_id = session.get("user_id")
        if not user_id:
            return
        summary = result_data.get("summary", {})
        database.save_practice_record(
            user_id=user_id,
            practice_type=practice_type,
            score=summary.get("score", ""),
            total=summary.get("total", summary.get("total_questions", 0)),
            correct=summary.get("correct_count", 0),
            details=json.dumps(summary, ensure_ascii=False),
        )
    except Exception:
        pass  # 记录失败不影响练习


def save_errors_from_classification(result: dict):
    """从分类批改结果中提取错题并保存到错题本"""
    try:
        user_id = session.get("user_id")
        if not user_id:
            return
        for r in result.get("results", []):
            if not r.get("is_correct"):
                database.save_error_item(
                    user_id=user_id,
                    practice_type="classification",
                    verb=r.get("verb", ""),
                    reading=r.get("reading", ""),
                    meaning=r.get("meaning", ""),
                    verb_type=r.get("correct_answer", ""),
                    form_name="",
                    correct_answer=r.get("correct_answer", ""),
                    user_answer=r.get("student_answer", ""),
                    correction=r.get("correction", ""),
                )
    except Exception:
        pass


def save_errors_from_conjugation(result: dict):
    """从变化批改结果中提取错题并保存到错题本"""
    try:
        user_id = session.get("user_id")
        if not user_id:
            return
        for r in result.get("results", []):
            verb = r.get("verb", "")
            reading = r.get("reading", "")
            verb_type = r.get("type", "")
            for form_key, check in r.get("checks", {}).items():
                if not check.get("is_correct"):
                    database.save_error_item(
                        user_id=user_id,
                        practice_type="conjugation",
                        verb=verb,
                        reading=reading,
                        meaning="",
                        verb_type=verb_type,
                        form_name=form_key,
                        correct_answer=check.get("correct_answer", ""),
                        user_answer=check.get("student_answer", ""),
                        correction=check.get("correction", ""),
                    )
    except Exception:
        pass


def save_errors_from_table(result: dict, blanks: list, user_answers: dict):
    """从填表批改结果中提取错题并保存到错题本"""
    try:
        user_id = session.get("user_id")
        if not user_id:
            return
        rl = ["ない形","ます形","原形判断","原形+名词","命令形","ば形","う/よう形","て形/た形"]
        cl = ["五段动词","上下段动词","カ变动词","サ变动词"]
        for r_item in result.get("results", []):
            if not r_item.get("is_correct"):
                row = r_item.get("row", 0)
                col = r_item.get("col", 0)
                row_label = rl[row] if row < len(rl) else f"行{row}"
                col_label = cl[col] if col < len(cl) else f"列{col}"
                database.save_error_item(
                    user_id=user_id,
                    practice_type="table",
                    verb=f"{row_label}×{col_label}",
                    reading="",
                    meaning="",
                    verb_type="",
                    form_name=f"{row_label}·{col_label}",
                    correct_answer=r_item.get("correct_answer", ""),
                    user_answer=r_item.get("student_answer", ""),
                    correction=r_item.get("correction", ""),
                )
    except Exception:
        pass


# ════════════════════════════════════════════════════════════
#  页面路由
# ════════════════════════════════════════════════════════════

@app.route("/")
def index():
    """首页：已登录→练习页，未登录→登录页"""
    if session.get("user_id"):
        return render_template("index.html")
    return redirect(url_for("login_page"))


@app.route("/login")
def login_page():
    """登录/注册页面"""
    if session.get("user_id"):
        return redirect(url_for("index"))
    return render_template("login.html")


# ════════════════════════════════════════════════════════════
#  认证 API
# ════════════════════════════════════════════════════════════

@app.route("/api/auth/register", methods=["POST"])
def api_register():
    """用户注册"""
    body = request.get_json(silent=True)
    if body is None:
        return jsonify({"error": "请求格式错误，需要 JSON"}), 400
    username = (body.get("username") or "").strip()
    password = (body.get("password") or "").strip()

    if not username or not password:
        return jsonify({"error": "用户名和密码不能为空"}), 400
    if len(username) < 2 or len(username) > 50:
        return jsonify({"error": "用户名长度应为 2-50 个字符"}), 400
    if len(password) < 6:
        return jsonify({"error": "密码长度至少 6 位"}), 400

    password_hash = generate_password_hash(password, method="pbkdf2:sha256")
    user_id = database.create_user(username, password_hash)

    if user_id is None:
        return jsonify({"error": "用户名已存在"}), 409

    # 自动登录
    session["user_id"] = user_id
    session["username"] = username
    session["api_key"] = ""
    database.update_last_login(user_id)

    return jsonify({"ok": True, "username": username})


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    """用户登录"""
    body = request.get_json(silent=True)
    if body is None:
        return jsonify({"error": "请求格式错误，需要 JSON"}), 400
    username = (body.get("username") or "").strip()
    password = (body.get("password") or "").strip()

    user = database.get_user_by_username(username)
    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "用户名或密码错误"}), 401

    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["api_key"] = user.get("api_key", "")
    database.update_last_login(user["id"])

    return jsonify({
        "ok": True,
        "username": user["username"],
        "has_api_key": bool(user.get("api_key", "")),
    })


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    """登出"""
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/auth/me", methods=["GET"])
def api_me():
    """获取当前用户信息"""
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"logged_in": False})
    user = database.get_user_by_id(user_id)
    if not user:
        session.clear()
        return jsonify({"logged_in": False})
    return jsonify({
        "logged_in": True,
        "username": user["username"],
        "has_api_key": bool(user.get("api_key", "")),
        "avatar": user.get("avatar", ""),
    })


@app.route("/api/auth/change-password", methods=["POST"])
@api_login_required
def api_change_password():
    """修改密码"""
    body = request.get_json(silent=True)
    if body is None:
        return jsonify({"error": "请求格式错误"}), 400
    old_pw = (body.get("old_password") or "").strip()
    new_pw = (body.get("new_password") or "").strip()

    if not old_pw or not new_pw:
        return jsonify({"error": "新旧密码不能为空"}), 400
    if len(new_pw) < 6:
        return jsonify({"error": "新密码至少6位"}), 400

    user = database.get_user_by_id(session["user_id"])
    if not user or not check_password_hash(user["password_hash"], old_pw):
        return jsonify({"error": "旧密码错误"}), 401

    new_hash = generate_password_hash(new_pw, method="pbkdf2:sha256")
    database.update_password(session["user_id"], new_hash)
    return jsonify({"ok": True})


@app.route("/api/auth/avatar", methods=["POST"])
@api_login_required
def api_avatar():
    """上传头像（base64 data URL）"""
    body = request.get_json(silent=True)
    if body is None:
        return jsonify({"error": "请求格式错误"}), 400
    avatar = (body.get("avatar") or "").strip()
    if not avatar:
        return jsonify({"error": "头像数据不能为空"}), 400
    # 限制大小：约200KB base64
    if len(avatar) > 300000:
        return jsonify({"error": "头像图片过大，请使用200KB以内图片"}), 400
    database.update_avatar(session["user_id"], avatar)
    return jsonify({"ok": True})


@app.route("/api/auth/api-key", methods=["PUT"])
@api_login_required
def api_update_key():
    """更新用户的 API Key"""
    body = request.get_json()
    api_key = (body.get("api_key") or "").strip()

    if not api_key:
        return jsonify({"error": "API Key 不能为空"}), 400
    if not api_key.startswith("sk-"):
        return jsonify({"error": "API Key 格式不正确（应以 sk- 开头）"}), 400

    database.update_api_key(session["user_id"], api_key)
    session["api_key"] = api_key
    return jsonify({"ok": True})


@app.route("/api/auth/records", methods=["GET"])
@api_login_required
def api_records():
    """获取练习历史"""
    records = database.get_user_records(session["user_id"], limit=20)
    return jsonify({"records": records})


# ════════════════════════════════════════════════════════════
#  错题本 API
# ════════════════════════════════════════════════════════════

@app.route("/api/error-book", methods=["GET"])
@api_login_required
def api_error_book():
    """获取错题本列表（支持 ?type=classification|conjugation）"""
    practice_type = request.args.get("type", "")
    items = database.get_error_book(session["user_id"], practice_type)
    return jsonify({"items": items, "total": len(items)})


@app.route("/api/error-book/due", methods=["GET"])
@api_login_required
def api_error_book_due():
    """获取今日需复习的错题"""
    items = database.get_due_errors(session["user_id"])
    due_count = database.count_due_errors(session["user_id"])
    return jsonify({"items": items, "due_count": due_count})


@app.route("/api/error-book/stats", methods=["GET"])
@api_login_required
def api_error_book_stats():
    """错题统计"""
    total = database.get_total_errors(session["user_id"])
    due = database.count_due_errors(session["user_id"])
    curve = database.get_memory_curve(session["user_id"])
    return jsonify({"total": total, "due": due, "curve": curve})


@app.route("/api/error-book/review", methods=["POST"])
@api_login_required
def api_error_book_review():
    """提交错题复习结果"""
    body = request.get_json()
    error_id = body.get("error_id")
    is_correct = body.get("is_correct", False)
    if not error_id:
        return jsonify({"error": "缺少 error_id"}), 400
    database.update_error_review(error_id, is_correct)
    database.checkin_today(session["user_id"], "review")
    return jsonify({"ok": True})


@app.route("/api/error-book/<int:error_id>", methods=["DELETE"])
@api_login_required
def api_error_book_delete(error_id):
    """删除单个错题"""
    database.delete_error_item(error_id)
    return jsonify({"ok": True})


@app.route("/api/error-book/clear", methods=["DELETE"])
@api_login_required
def api_error_book_clear():
    """清空错题本"""
    practice_type = request.args.get("type", "")
    database.clear_error_book(session["user_id"], practice_type)
    return jsonify({"ok": True})


# ════════════════════════════════════════════════════════════
#  记忆曲线 & 打卡 API
# ════════════════════════════════════════════════════════════

@app.route("/api/memory-curve", methods=["GET"])
@api_login_required
def api_memory_curve():
    """获取记忆曲线数据"""
    curve = database.get_memory_curve(session["user_id"])
    stages = [{"stage": s, "name": n, "days": d, "count": curve.get(s, 0)}
              for s, n, d in database.MEMORY_STAGES]
    return jsonify({"stages": stages})


@app.route("/api/daily-stats", methods=["GET"])
@api_login_required
def api_daily_stats():
    """获取每日打卡统计（汇总所有练习类型）"""
    days = request.args.get("days", 380, type=int)
    stats = database.get_daily_stats(session["user_id"], days)
    return jsonify({"stats": stats})


# ════════════════════════════════════════════════════════════
#  练习 API（需要登录 + API Key）
# ════════════════════════════════════════════════════════════

@app.route("/api/generate-classification", methods=["POST"])
@api_login_required
@require_api_key
def generate_classification():
    """生成30个动词供分类练习"""
    try:
        result = call_deepseek(
            get_user_api_key(),
            prompts.CLASSIFICATION_GENERATE_SYSTEM,
            prompts.CLASSIFICATION_GENERATE_USER,
        )
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/check-classification", methods=["POST"])
@api_login_required
@require_api_key
def check_classification():
    """验证分类练习答案"""
    try:
        body = request.get_json()
        verbs_data = body.get("verbs", [])
        user_answers = body.get("answers", {})

        if not verbs_data:
            return jsonify({"error": "缺少动词数据"}), 400

        user_message = prompts.build_classification_check_user_message(
            verbs_data, user_answers
        )
        result = call_deepseek(
            get_user_api_key(),
            prompts.CLASSIFICATION_CHECK_SYSTEM,
            user_message,
            temperature=0.3,
            max_tokens=8192,
        )
        save_record("classification", result)
        save_errors_from_classification(result)
        database.checkin_today(session["user_id"], "classification")
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/generate-conjugation", methods=["POST"])
@api_login_required
@require_api_key
def generate_conjugation():
    """生成10个动词供变化练习"""
    try:
        result = call_deepseek(
            get_user_api_key(),
            prompts.CONJUGATION_GENERATE_SYSTEM,
            prompts.CONJUGATION_GENERATE_USER,
        )
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/check-conjugation", methods=["POST"])
@api_login_required
@require_api_key
def check_conjugation():
    """验证变化练习答案"""
    try:
        body = request.get_json()
        verbs_data = body.get("verbs", [])
        user_answers = body.get("answers", {})

        if not verbs_data:
            return jsonify({"error": "缺少动词数据"}), 400

        user_message = prompts.build_conjugation_check_user_message(
            verbs_data, user_answers
        )
        result = call_deepseek(
            get_user_api_key(),
            prompts.CONJUGATION_CHECK_SYSTEM,
            user_message,
            temperature=0.3,
            max_tokens=8192,
        )
        save_record("conjugation", result)
        save_errors_from_conjugation(result)
        database.checkin_today(session["user_id"], "conjugation")
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/check-table", methods=["POST"])
@api_login_required
@require_api_key
def check_table():
    """验证填表背诵答案"""
    try:
        body = request.get_json()
        blanks = body.get("blanks", [])
        user_answers = body.get("answers", {})

        if not blanks:
            return jsonify({"error": "缺少挖空数据"}), 400

        user_message = prompts.build_table_check_user_message(blanks, user_answers)
        result = call_deepseek(
            get_user_api_key(),
            prompts.TABLE_CHECK_SYSTEM,
            user_message,
            temperature=0.2,
            max_tokens=4096,
        )
        save_record("table", result)
        save_errors_from_table(result, blanks, user_answers)
        database.checkin_today(session["user_id"], "table")
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ════════════════════════════════════════════════════════════
#  十四字尾练习 API
# ════════════════════════════════════════════════════════════

@app.route("/api/submit-ending", methods=["POST"])
@api_login_required
def submit_ending():
    """提交十四字尾练习结果，保存错题"""
    try:
        body = request.get_json()
        results = body.get("results", [])
        if not results:
            return jsonify({"error": "缺少练习结果"}), 400

        total = len(results)
        correct = sum(1 for r in results if r.get("is_correct"))
        wrong = total - correct
        score = f"{round(correct / total * 100)}分" if total > 0 else "0分"

        summary = {
            "total": total,
            "correct_count": correct,
            "wrong_count": wrong,
            "score": score,
            "comment": ""
        }
        save_record("ending", {"summary": summary})

        user_id = session.get("user_id")
        for r in results:
            if not r.get("is_correct") and user_id:
                database.save_error_item(
                    user_id=user_id,
                    practice_type="ending",
                    verb=r.get("kana", ""),
                    reading="",
                    meaning="",
                    verb_type="",
                    form_name=r.get("meaning", ""),
                    correct_answer=r.get("kana", ""),
                    user_answer=r.get("user_answer", ""),
                    correction="",
                )

        database.checkin_today(session["user_id"], "ending")
        return jsonify({"ok": True, "summary": summary})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ════════════════════════════════════════════════════════════
#  黑板报 API
# ════════════════════════════════════════════════════════════

@app.route("/api/bulletin", methods=["GET"])
@api_login_required
def api_get_bulletin():
    """获取黑板报内容"""
    content = database.get_bulletin(session["user_id"])
    return jsonify({"content": content})


@app.route("/api/bulletin", methods=["PUT"])
@api_login_required
def api_save_bulletin():
    """保存黑板报内容"""
    body = request.get_json(silent=True)
    if body is None:
        return jsonify({"error": "请求格式错误"}), 400
    content = (body.get("content") or "").strip()
    database.save_bulletin(session["user_id"], content)
    return jsonify({"ok": True})

# ════════════════════════════════════════════════════════════
#  启动
# ════════════════════════════════════════════════════════════
if __name__ == "__main__":
    print("=" * 60)
    print("  日语动词变化练习系统 v2")
    print(f"  Database: {database.DB_PATH}")
    print(f"  DeepSeek Model: {DEEPSEEK_MODEL}")
    print("=" * 60)
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=True)