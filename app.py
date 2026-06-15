import sqlite3
import os
import hashlib
import secrets
import string
import random
import re
import json
from datetime import datetime
from functools import wraps
from flask import Flask, g, has_app_context, request, jsonify, send_from_directory, render_template_string, redirect, url_for, session

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "mouse.db")

app = Flask(__name__, static_folder="static", template_folder="templates")
app.secret_key = "mouse-platform-secret-key-2026"

@app.after_request
def nocache(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def get_db():
    # Use Flask's g object inside app context (request handling),
    # create a plain connection outside (e.g. init_db at module load)
    if has_app_context():
        if 'db' not in g:
            g.db = sqlite3.connect(DB_PATH)
            g.db.row_factory = sqlite3.Row
        return g.db
    else:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        return conn

@app.teardown_appcontext
def close_db(exception):
    db = g.pop('db', None)
    if db is not None:
        db.close()

def hash_pw(password):
    return hashlib.sha256(password.encode()).hexdigest()

def gen_invite_code(length=8):
    return ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(length))

def format_entry_id(row, seq=None):
    d = dict(row)
    is_supply = d.get("entry_type") == "supply"
    prefix = "S" if is_supply else "D"
    if seq is not None:
        d["display_id"] = f"{prefix}-{seq}"
    else:
        d["display_id"] = f"{prefix}-{d['id']}"
    return d

def get_type_seq(conn, company_id, entry_type, entry_id):
    """Get per-type sequence number for display_id"""
    row = conn.execute(
        "SELECT COUNT(*) as seq FROM transactions WHERE company_id=? AND entry_type=? AND id <= ?",
        (company_id, entry_type, entry_id)
    ).fetchone()
    return row["seq"] if row else entry_id

# ==================== auth decorators ====================

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        if session.get("role") not in ("admin", "pi", "company_admin"):
            return "权限不足，需要管理员权限", 403
        return f(*args, **kwargs)
    return decorated

def superadmin_required(f):
    """Only system admin (role=admin) can access"""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        if session.get("role") != "admin":
            return "权限不足，只有系统管理员可以访问", 403
        return f(*args, **kwargs)
    return decorated

@app.route("/company_admin")
@superadmin_required
def company_admin_page():
    return send_from_directory("static", "company_admin.html")

# ==================== context processor ====================

def get_current_user():
    """Returns dict with current user info or None"""
    uid = session.get("user_id")
    if not uid:
        return None
    conn = get_db()
    u = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    conn.close()
    if u:
        return dict(u)
    return None


def init_db():
    conn = get_db()
    c = conn.cursor()
    # Companies
    c.execute("""
        CREATE TABLE IF NOT EXISTS companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            invite_code TEXT NOT NULL UNIQUE,
            admin_phone TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    # Users
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            password TEXT NOT NULL,
            phone TEXT DEFAULT '',
            real_name TEXT DEFAULT '',
            role TEXT DEFAULT 'member',
            status TEXT DEFAULT 'active',
            wechat_openid TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (company_id) REFERENCES companies(id),
            UNIQUE(company_id, username)
        )
    """)
    # Invite records
    c.execute("""
        CREATE TABLE IF NOT EXISTS invites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL,
            invite_code TEXT NOT NULL UNIQUE,
            created_by INTEGER NOT NULL,
            used_by INTEGER DEFAULT NULL,
            status TEXT DEFAULT 'unused',
            created_at TEXT DEFAULT (datetime('now')),
            used_at TEXT DEFAULT NULL,
            FOREIGN KEY (company_id) REFERENCES companies(id)
        )
    """)
    # Transactions (entries)
    c.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER DEFAULT 0,
            entry_type TEXT DEFAULT 'supply',
            lab_name TEXT NOT NULL,
            lab_address TEXT,
            lab_phone TEXT,
            mouse_species TEXT,
            mouse_quantity INTEGER,
            contact_address TEXT,
            contact_phone TEXT,
            transaction_time TEXT,
            person_in_charge TEXT,
            remarks TEXT,
            created_by INTEGER DEFAULT 0
        )
    """)
    # Add missing columns for upgrades
    for col, ddl in [("company_id", "INTEGER DEFAULT 0"), ("created_by", "INTEGER DEFAULT 0"), ("status", "TEXT DEFAULT 'active'")]:
        try:
            c.execute(f"ALTER TABLE transactions ADD COLUMN {col} {ddl}")
        except sqlite3.OperationalError:
            pass
    # entry_type
    try:
        c.execute("ALTER TABLE transactions ADD COLUMN entry_type TEXT DEFAULT 'supply'")
    except sqlite3.OperationalError:
        pass
    conn.commit()

    # Seed default admin company if none exists
    existing = c.execute("SELECT COUNT(*) as n FROM companies").fetchone()["n"]
    if existing == 0:
        code = gen_invite_code()
        c.execute("INSERT INTO companies (name, invite_code, admin_phone) VALUES (?, ?, ?)",
                  ("默认企业", code, ""))
        company_id = c.lastrowid
        c.execute("INSERT INTO users (company_id, username, password, phone, real_name, role) VALUES (?, ?, ?, ?, ?, ?)",
                  (company_id, "admin", hash_pw("adminpass"), "", "系统管理员", "admin"))
        c.execute("INSERT INTO users (company_id, username, password, phone, real_name, role) VALUES (?, ?, ?, ?, ?, ?)",
                  (company_id, "teacher", hash_pw("teacherpass"), "", "教师", "member"))
        conn.commit()

    return None


@app.route("/")
def root():
    if session.get("user_id"):
        return redirect(url_for("summary_page"))
    return redirect(url_for("login"))

@app.route("/supply")
@login_required
def supply_page():
    return send_from_directory("static", "supply.html")

@app.route("/demand")
@login_required
def demand_page():
    return send_from_directory("static", "demand.html")

@app.route("/summary")
@login_required
def summary_page():
    return send_from_directory("static", "summary.html")

@app.route("/admin")
@admin_required
def admin_page():
    return send_from_directory("static", "admin.html")

# ---- auth routes ----

@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        conn = get_db()
        u = conn.execute(
            "SELECT * FROM users WHERE username = ? AND password = ?",
            (username, hash_pw(password))
        ).fetchone()
        conn.close()
        if u and u["status"] == "active":
            session["user_id"] = u["id"]
            session["username"] = u["username"]
            session["role"] = u["role"]
            session["company_id"] = u["company_id"]
            session["real_name"] = u["real_name"]
            return redirect(url_for("summary_page"))
        error = "用户名或密码错误，或账号已禁用"
    return render_template_string(LOGIN_HTML, error=error)

@app.route("/register", methods=["GET", "POST"])
def register():
    """Employee registration via invite code"""
    error = None
    invite_code = request.args.get("code", "").strip().upper()
    prefill_company = ""
    prefill_code = invite_code

    # Look up invite
    conn = get_db()
    if invite_code:
        inv = conn.execute("SELECT i.*, c.name as company_name FROM invites i JOIN companies c ON i.company_id=c.id WHERE i.invite_code=? AND i.status='unused'", (invite_code,)).fetchone()
        if inv:
            prefill_company = inv["company_name"]
    conn.close()

    if request.method == "POST":
        invite_code = request.form.get("invite_code", "").strip().upper()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        phone = request.form.get("phone", "").strip()
        real_name = request.form.get("real_name", "").strip()
        code_input = request.form.get("code", "").strip()

        if not all([invite_code, username, password, phone, real_name, code_input]):
            error = "请填写所有必填字段"
            return render_template_string(REGISTER_HTML, error=error, invite_code=invite_code, prefill_company=prefill_company, prefill_code=prefill_code)
        if not re.match(r"^1[3-9][0-9]{9}$", phone):
            error = "手机号格式不正确"

        conn = get_db()
        # Validate invite
        inv = conn.execute("SELECT * FROM invites WHERE invite_code=? AND status='unused'", (invite_code,)).fetchone()
        if not inv:
            error = "邀请码无效或已使用"
            conn.close()
            return render_template_string(REGISTER_HTML, error=error, invite_code=invite_code, prefill_company=prefill_company, prefill_code=prefill_code)

        # Check username unique within company
        existing = conn.execute("SELECT id FROM users WHERE company_id=? AND username=?", (inv["company_id"], username)).fetchone()
        if existing:
            error = "用户名已存在"
            conn.close()
            return render_template_string(REGISTER_HTML, error=error, invite_code=invite_code, prefill_company=prefill_company, prefill_code=prefill_code)

        # Create user
        company_name = conn.execute("SELECT name FROM companies WHERE id=?", (inv["company_id"],)).fetchone()["name"]
        conn.execute(
            "INSERT INTO users (company_id, username, password, phone, real_name, role) VALUES (?, ?, ?, ?, ?, ?)",
            (inv["company_id"], username, hash_pw(password), phone, real_name, "member")
        )
        # Mark invite as used
        conn.execute("UPDATE invites SET status='used', used_at=datetime('now') WHERE id=?", (inv["id"],))
        conn.commit()

        # Auto-login
        u = conn.execute("SELECT * FROM users WHERE company_id=? AND username=?", (inv["company_id"], username)).fetchone()
        conn.close()
        if u:
            session["user_id"] = u["id"]
            session["username"] = u["username"]
            session["role"] = u["role"]
            session["company_id"] = u["company_id"]
            session["real_name"] = u["real_name"]
        return redirect(url_for("summary_page"))

    return render_template_string(REGISTER_HTML, error=error, invite_code=invite_code, prefill_company=prefill_company, prefill_code=prefill_code)

@app.route("/company/register", methods=["GET", "POST"])
def company_register():
    """Register a new company (creates admin account)"""
    error = None
    if request.method == "POST":
        company_name = request.form.get("company_name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        phone = request.form.get("phone", "").strip()
        real_name = request.form.get("real_name", "").strip()

        if not all([company_name, username, password, phone, real_name]):
            error = "请填写所有字段"
        elif not re.match(r"^1[3-9][0-9]{9}$", phone):
            error = "手机号格式不正确"
        else:
            conn = get_db()
            existing = conn.execute("SELECT id FROM companies WHERE name=?", (company_name,)).fetchone()
            if existing:
                error = "企业名称已存在"
                conn.close()
            else:
                invite_code = gen_invite_code()
                cur = conn.execute("INSERT INTO companies (name, invite_code, admin_phone) VALUES (?, ?, ?)",
                             (company_name, invite_code, phone))
                company_id = cur.lastrowid
                conn.execute(
                    "INSERT INTO users (company_id, username, password, phone, real_name, role) VALUES (?, ?, ?, ?, ?, ?)",
                    (company_id, username, hash_pw(password), phone, real_name, "company_admin")
                )
                conn.commit()
                u = conn.execute("SELECT * FROM users WHERE company_id=? AND username=?", (company_id, username)).fetchone()
                conn.close()
                if u:
                    session["user_id"] = u["id"]
                    session["username"] = u["username"]
                    session["role"] = "company_admin"
                    session["company_id"] = company_id
                    session["real_name"] = u["real_name"]
                return redirect(url_for("summary_page"))
    return render_template_string(COMPANY_REGISTER_HTML, error=error)

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/api/entries", methods=["GET"])
@login_required
def get_entries():
    cid = session.get("company_id", 0)
    uid = session.get("user_id", 0)
    entry_type = request.args.get("type", "")
    search = request.args.get("search", "").strip()
    species = request.args.get("species", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    status = request.args.get("status", "").strip()
    mine_only = request.args.get("mine_only", "") == "1"
    view_all = request.args.get("view_all", "") == "1"

    conn = get_db()
    conditions = []
    params = []

    # 企业隔离：view_all=1 时查看所有企业（汇总页面），否则只看本企业（供给/需求页面）
    if not view_all:
        conditions.append("company_id = ?")
        params.append(cid)

    if entry_type in ("supply", "demand"):
        conditions.append("entry_type = ?")
        params.append(entry_type)
    if search:
        conditions.append("(lab_name LIKE ? OR person_in_charge LIKE ? OR contact_phone LIKE ?)")
        params.extend([f"%{search}%"] * 3)
    if species:
        conditions.append("mouse_species LIKE ?")
        params.append(f"%{species}%")
    if date_from:
        conditions.append("transaction_time >= ?")
        params.append(date_from)
    if date_to:
        conditions.append("transaction_time <= ?")
        params.append(date_to)
    if status in ("active", "completed"):
        conditions.append("status = ?")
        params.append(status)
    # 权限分离：mine_only 时只看自己创建的记录（供给/需求页面）
    if mine_only and not view_all:
        conditions.append("created_by = ?")
        params.append(uid)

    # Use window function for per-type sequence number
    where = " AND ".join(conditions)
    if where:
        sql = f"SELECT t.*, ROW_NUMBER() OVER (PARTITION BY entry_type ORDER BY id DESC) as seq FROM transactions t WHERE {where} ORDER BY id DESC"
    else:
        sql = "SELECT t.*, ROW_NUMBER() OVER (PARTITION BY entry_type ORDER BY id DESC) as seq FROM transactions t ORDER BY id DESC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return jsonify([format_entry_id(row, seq=row["seq"]) for row in rows])

@app.route("/api/entries", methods=["POST"])
@login_required
def create_entry():
    cid = session.get("company_id", 0)
    uid = session.get("user_id", 0)
    data = request.get_json() or {}
    conn = get_db()
    conn.execute(
        """INSERT INTO transactions
        (company_id, entry_type, lab_name, lab_address, lab_phone, mouse_species, mouse_quantity,
         contact_address, contact_phone, transaction_time, person_in_charge, remarks, status, created_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            cid,
            data.get("entry_type", "supply"),
            data.get("lab_name", ""),
            data.get("lab_address", ""),
            data.get("lab_phone", ""),
            data.get("mouse_species", ""),
            data.get("mouse_quantity", 0),
            data.get("contact_address", ""),
            data.get("contact_phone", ""),
            data.get("transaction_time", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            data.get("person_in_charge", ""),
            data.get("remarks", ""),
            data.get("status", "active"),
            uid,
        ),
    )
    conn.commit()
    new_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    # Calculate per-type seq: count entries of same type with id <= new_id
    et = data.get("entry_type", "supply")
    seq_row = conn.execute("SELECT COUNT(*) as seq FROM transactions WHERE company_id=? AND entry_type=? AND id <= ?", (cid, et, new_id)).fetchone()
    seq = seq_row["seq"] if seq_row else new_id
    conn.close()
    prefix = "S" if et == "supply" else "D"
    return jsonify({"id": new_id, "display_id": f"{prefix}-{seq}"}), 201

@app.route("/api/entries/<int:entry_id>", methods=["PUT"])
@login_required
def update_entry(entry_id):
    cid = session.get("company_id", 0)
    data = request.get_json() or {}
    fields = ["lab_name","lab_address","lab_phone","mouse_species","mouse_quantity",
              "contact_address","contact_phone","transaction_time","person_in_charge","remarks","status"]
    updates, values = [], []
    for f in fields:
        if f in data:
            updates.append(f"{f} = ?")
            values.append(data[f])
    if not updates:
        return jsonify({"error": "No fields to update"}), 400
    values.extend([entry_id, cid])
    conn = get_db()
    conn.execute(f"UPDATE transactions SET {', '.join(updates)} WHERE id = ? AND company_id = ?", values)
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/entries/<int:entry_id>", methods=["DELETE"])
@login_required
def delete_entry(entry_id):
    cid = session.get("company_id", 0)
    conn = get_db()
    conn.execute("DELETE FROM transactions WHERE id = ? AND company_id = ?", (entry_id, cid))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/user/info")
@login_required
def user_info():
    cid = session.get("company_id", 0)
    company_name = ""
    if cid:
        row = get_db().execute("SELECT name FROM companies WHERE id=?", (cid,)).fetchone()
        if row:
            company_name = row["name"]
    return jsonify({
        "username": session.get("username", ""),
        "real_name": session.get("real_name", ""),
        "role": session.get("role", ""),
        "company_id": cid,
        "company_name": company_name
    })

@app.route("/api/summary", methods=["GET"])
@login_required
def summary_stats():
    conn = get_db()

    type_counts = {r["entry_type"]: r["cnt"] for r in conn.execute("SELECT entry_type, COUNT(*) as cnt FROM transactions GROUP BY entry_type").fetchall()}
    type_qty = {r["entry_type"]: r["total_qty"] for r in conn.execute("SELECT entry_type, COALESCE(SUM(mouse_quantity),0) as total_qty FROM transactions GROUP BY entry_type").fetchall()}
    species_dist = [dict(r) for r in conn.execute("SELECT mouse_species, entry_type, COUNT(*) as cnt, SUM(mouse_quantity) as total_qty FROM transactions GROUP BY mouse_species, entry_type ORDER BY cnt DESC LIMIT 20").fetchall()]
    lab_dist = [dict(r) for r in conn.execute("SELECT lab_name, entry_type, COUNT(*) as cnt, SUM(mouse_quantity) as total_qty FROM transactions GROUP BY lab_name, entry_type ORDER BY cnt DESC LIMIT 20").fetchall()]
    monthly = [dict(r) for r in conn.execute("SELECT strftime('%Y-%m', transaction_time) as month, entry_type, COUNT(*) as cnt FROM transactions WHERE transaction_time IS NOT NULL AND transaction_time != '' GROUP BY month, entry_type ORDER BY month").fetchall()]
    recent = [format_entry_id(r, seq=r["seq"]) for r in conn.execute("SELECT *, ROW_NUMBER() OVER (PARTITION BY entry_type ORDER BY id DESC) as seq FROM transactions ORDER BY id DESC LIMIT 10").fetchall()]
    conn.close()

    return jsonify({
        "type_counts": type_counts, "type_qty": type_qty,
        "species_dist": species_dist, "lab_dist": lab_dist,
        "monthly": monthly, "recent": recent,
        "total_entries": sum(type_counts.values()),
        "total_qty": sum(type_qty.values()),
    })

# ---- admin API ----

@app.route("/api/admin/members", methods=["GET"])
@admin_required
def admin_list_members():
    cid = session.get("company_id", 0)
    conn = get_db()
    members = [dict(r) for r in conn.execute(
        "SELECT id, username, phone, real_name, role, status, created_at FROM users WHERE company_id=? ORDER BY id", (cid,)
    ).fetchall()]
    conn.close()
    # Don't send password hashes
    for m in members:
        m.pop("password", None)
    return jsonify(members)

@app.route("/api/admin/members", methods=["POST"])
@admin_required
def admin_add_member():
    """Admin directly adds a member (no invite needed)"""
    cid = session.get("company_id", 0)
    data = request.get_json() or {}
    username = data.get("username", "").strip()
    phone = data.get("phone", "").strip()
    real_name = data.get("real_name", "").strip()
    role = data.get("role", "member").strip()
    if not real_name:
        return jsonify({"error": "请填写姓名"}), 400
    if role not in ("member", "admin", "pi"):
        return jsonify({"error": "无效角色"}), 400
    conn = get_db()
    if username:
        existing = conn.execute("SELECT id FROM users WHERE company_id=? AND username=?", (cid, username)).fetchone()
        if existing:
            conn.close()
            return jsonify({"error": "用户名已存在"}), 400
    conn.execute("INSERT INTO users (company_id, username, password, phone, real_name, role) VALUES (?, ?, ?, ?, ?, ?)",
                 (cid, username or None, hash_pw("123456"), phone, real_name, role))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/admin/members/<int:uid>", methods=["PUT"])
@admin_required
def admin_update_member(uid):
    cid = session.get("company_id", 0)
    data = request.get_json() or {}
    conn = get_db()
    # Don't allow modifying self role
    if uid == session.get("user_id") and data.get("role") and data["role"] != "admin":
        conn.close()
        return jsonify({"error": "不能取消自己的管理员权限"}), 400
    fields = []
    values = []
    for f in ["real_name", "phone", "role", "status"]:
        if f in data:
            fields.append(f"{f} = ?")
            values.append(data[f])
    if "password" in data and data["password"]:
        fields.append("password = ?")
        values.append(hash_pw(data["password"]))
    if not fields:
        conn.close()
        return jsonify({"error": "No fields"}), 400
    values.extend([uid, cid])
    conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ? AND company_id = ?", values)
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/admin/members/<int:uid>", methods=["DELETE"])
@admin_required
def admin_delete_member(uid):
    cid = session.get("company_id", 0)
    if uid == session.get("user_id"):
        return jsonify({"error": "不能删除自己"}), 400
    conn = get_db()
    conn.execute("DELETE FROM users WHERE id = ? AND company_id = ? AND role NOT IN ('admin', 'pi')", (uid, cid))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/admin/invite", methods=["POST"])
@admin_required
def admin_create_invite():
    """Generate a new invite code"""
    cid = session.get("company_id", 0)
    uid = session.get("user_id", 0)
    code = gen_invite_code()
    conn = get_db()
    conn.execute("INSERT INTO invites (company_id, invite_code, created_by) VALUES (?, ?, ?)", (cid, code, uid))
    conn.commit()
    conn.close()
    return jsonify({"invite_code": code})

@app.route("/api/admin/invites", methods=["GET"])
@admin_required
def admin_list_invites():
    cid = session.get("company_id", 0)
    conn = get_db()
    invites = [dict(r) for r in conn.execute(
        """SELECT i.*, u.username as used_by_name
           FROM invites i LEFT JOIN users u ON i.used_by=u.id
           WHERE i.company_id=? ORDER BY i.created_at DESC""", (cid,)
    ).fetchall()]
    conn.close()
    return jsonify(invites)

@app.route("/api/admin/company", methods=["GET"])
@admin_required
def admin_get_company():
    cid = session.get("company_id", 0)
    conn = get_db()
    company = dict(conn.execute("SELECT id, name, invite_code, admin_phone, created_at FROM companies WHERE id=?", (cid,)).fetchone() or {})
    conn.close()
    return jsonify(company)


@app.route("/api/admin/companies", methods=["GET"])
@superadmin_required
def admin_list_companies():
    """List all companies (admin sees all, pi sees all in read-only mode)"""
    conn = get_db()
    rows = conn.execute("""
        SELECT c.id, c.name, c.invite_code, c.admin_phone, c.created_at,
               u.username as admin_username, u.real_name as admin_real_name
        FROM companies c
        LEFT JOIN users u ON u.company_id = c.id AND u.role IN ('admin','company_admin','pi')
        ORDER BY c.id
    """).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route("/api/admin/companies", methods=["POST"])
@superadmin_required
def admin_create_company():
    """Create a new company with admin account"""
    if session.get("role") != "admin":
        return jsonify({"success": False, "error": "只有总管理员可以创建企业"}), 403
    data = request.get_json() or {}
    name = data.get("name", "").strip()
    admin_username = data.get("admin_username", "").strip()
    admin_password = data.get("admin_password", "")
    admin_phone = data.get("admin_phone", "").strip()
    admin_real_name = data.get("admin_real_name", "").strip()
    if not name:
        return jsonify({"success": False, "error": "请填写企业名称"}), 400
    if not admin_username or not admin_password:
        return jsonify({"success": False, "error": "请填写管理员账号和密码"}), 400
    if len(admin_password) < 6:
        return jsonify({"success": False, "error": "密码至少6位"}), 400
    # Check duplicate
    conn = get_db()
    if conn.execute("SELECT id FROM companies WHERE name=?", (name,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "企业名称已存在"}), 400
    if conn.execute("SELECT id FROM users WHERE username=?", (admin_username,)).fetchone():
        conn.close()
        return jsonify({"success": False, "error": "管理员账号已存在"}), 400
    # Generate invite code
    import secrets, string
    code = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
    cur = conn.execute("INSERT INTO companies (name, invite_code, admin_phone) VALUES (?, ?, ?)",
                       (name, code, admin_phone))
    company_id = cur.lastrowid
    conn.execute("INSERT INTO users (company_id, username, password, phone, real_name, role, status) VALUES (?, ?, ?, ?, ?, 'pi', 'active')",
                 (company_id, admin_username, hash_pw(admin_password), admin_phone, admin_real_name))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "company_id": company_id, "invite_code": code})

@app.route("/api/admin/companies/<int:company_id>", methods=["PUT"])
@admin_required
def admin_update_company(company_id):
    """Update company info"""
    if session.get("role") != "admin":
        return jsonify({"success": False, "error": "只有总管理员可以编辑企业"}), 403
    data = request.get_json() or {}
    name = data.get("name", "").strip()
    admin_phone = data.get("admin_phone", "").strip()
    reset_password = data.get("reset_password", False)
    new_password = data.get("new_password", "")
    if not name:
        return jsonify({"success": False, "error": "请填写企业名称"}), 400
    conn = get_db()
    # Check name duplicate (exclude self)
    dup = conn.execute("SELECT id FROM companies WHERE name=? AND id!=?", (name, company_id)).fetchone()
    if dup:
        conn.close()
        return jsonify({"success": False, "error": "企业名称已存在"}), 400
    conn.execute("UPDATE companies SET name=?, admin_phone=? WHERE id=?", (name, admin_phone, company_id))
    # 重置管理员密码
    if reset_password and new_password:
        if len(new_password) < 6:
            conn.close()
            return jsonify({"success": False, "error": "密码至少6位"}), 400
        conn.execute("UPDATE users SET password=? WHERE company_id=? AND role='admin'", (hash_pw(new_password), company_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/admin/companies/<int:company_id>", methods=["DELETE"])
@admin_required
def admin_delete_company(company_id):
    """Delete company and all its users"""
    if session.get("role") != "admin":
        return jsonify({"success": False, "error": "只有总管理员可以删除企业"}), 403
    # Cannot delete own company
    if company_id == session.get("company_id"):
        return jsonify({"success": False, "error": "不能删除自己所在的企业"}), 400
    conn = get_db()
    company = conn.execute("SELECT id FROM companies WHERE id=?", (company_id,)).fetchone()
    if not company:
        conn.close()
        return jsonify({"success": False, "error": "企业不存在"}), 404
    conn.execute("DELETE FROM users WHERE company_id=?", (company_id,))
    conn.execute("DELETE FROM companies WHERE id=?", (company_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


LOGIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>登录 - 实验室小鼠交易管理平台</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0;}
  body{font-family:Arial,Helvetica,sans-serif;background:linear-gradient(135deg,#667eea,#764ba2);min-height:100vh;display:flex;justify-content:center;align-items:center;padding:20px;}
  .box{background:#fff;padding:30px;border-radius:12px;box-shadow:0 10px 40px rgba(0,0,0,0.2);width:100%;max-width:360px;}
  h2{text-align:center;margin-bottom:20px;color:#333;font-size:22px;}
  .logo{text-align:center;font-size:40px;margin-bottom:10px;}
  .form-group{margin-bottom:15px;}
  label{font-size:13px;color:#555;display:block;margin-bottom:5px;font-weight:600;}
  input{width:100%;padding:10px 12px;border:1px solid #ddd;border-radius:6px;font-size:14px;transition:border .2s;}
  input:focus{outline:none;border-color:#667eea;}
  button{width:100%;padding:12px;background:linear-gradient(135deg,#667eea,#764ba2);color:#fff;border:none;border-radius:6px;cursor:pointer;font-size:15px;font-weight:600;transition:opacity .2s;}
  button:hover{opacity:.9;}
  .error{color:#e74c3c;font-size:13px;text-align:center;margin-top:10px;background:#fdeaea;padding:8px;border-radius:4px;}
  .links{margin-top:15px;text-align:center;display:flex;flex-direction:column;gap:8px;}
  .links a{color:#667eea;text-decoration:none;font-size:13px;}
  .links a:hover{text-decoration:underline;}
</style>
</head>
<body>
<div class="box">
  <div class="logo">🐭</div>
  <h2>实验室小鼠交易管理平台</h2>
  <form method="post">
    <div class="form-group"><label>用户名</label><input type="text" name="username" required placeholder="请输入用户名"/></div>
    <div class="form-group"><label>密码</label><input type="password" name="password" required placeholder="请输入密码"/></div>
    <button type="submit">登 录</button>
    {% if error %}<div class="error">{{ error }}</div>{% endif %}
  </form>
  <div class="links">
    <a href="/forgot-password">🔑 忘记密码？</a>
    <a href="/company/register">🏢 注册新企业</a>
    <a href="/register">📝 员工注册（需邀请码）</a>
  </div>
</div>
</body>
</html>"""

COMPANY_REGISTER_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>企业注册 - 实验室小鼠交易管理平台</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0;}
  body{font-family:Arial,Helvetica,sans-serif;background:linear-gradient(135deg,#667eea,#764ba2);min-height:100vh;display:flex;justify-content:center;align-items:center;padding:20px;}
  .box{background:#fff;padding:30px;border-radius:12px;box-shadow:0 10px 40px rgba(0,0,0,0.2);width:100%;max-width:400px;}
  h2{text-align:center;margin-bottom:5px;color:#333;font-size:20px;}
  .subtitle{text-align:center;color:#888;font-size:13px;margin-bottom:20px;}
  .form-group{margin-bottom:14px;}
  label{font-size:13px;color:#555;display:block;margin-bottom:5px;font-weight:600;}
  input{width:100%;padding:10px 12px;border:1px solid #ddd;border-radius:6px;font-size:14px;}
  input:focus{outline:none;border-color:#667eea;}
  button{width:100%;padding:12px;background:linear-gradient(135deg,#667eea,#764ba2);color:#fff;border:none;border-radius:6px;cursor:pointer;font-size:15px;font-weight:600;}
  button:hover{opacity:.9;}
  .error{color:#e74c3c;font-size:13px;text-align:center;margin-top:10px;background:#fdeaea;padding:8px;border-radius:4px;}
  .links{margin-top:15px;text-align:center;}
  .links a{color:#667eea;text-decoration:none;font-size:13px;}
</style>
</head>
<body>
<div class="box">
  <h2>🏢 注册企业</h2>
  <div class="subtitle">注册后您将成为该企业管理员</div>
  <form method="post">
    <div class="form-group"><label>企业名称 *</label><input type="text" name="company_name" required placeholder="如：清华大学生命科学学院"/></div>
    <div class="form-group"><label>管理员姓名 *</label><input type="text" name="real_name" required placeholder="您的真实姓名"/></div>
    <div class="form-group"><label>管理员账号 *</label><input type="text" name="username" required placeholder="登录用户名"/></div>
    <div class="form-group"><label>密码 *</label><input type="password" name="password" required placeholder="至少6位"/></div>
    <div class="form-group"><label>手机号 *</label><input type="tel" name="phone" required placeholder="请输入手机号" pattern="1[3-9][0-9]{9}"/></div>
    <button type="submit">注册企业</button>
    {% if error %}<div class="error">{{ error }}</div>{% endif %}
  </form>
  <div class="links"><a href="/login">← 返回登录</a></div>
</div>
<script>
let countdown=0,interval=null;
function sendCode(){
  const phone=document.querySelector('input[name="phone"]').value.trim();
  if(!phone||!/^1[3-9][0-9]{9}$/.test(phone)){alert('请输入正确的手机号');return;}
  if(countdown>0)return;
  const btn=document.getElementById('btnSend');
  countdown=60;btn.disabled=true;
  interval=setInterval(()=>{
    countdown--;
    btn.textContent=countdown+'s后重发';
    if(countdown<=0){clearInterval(interval);btn.disabled=false;btn.textContent='获取验证码';}
  },1000);
}
</script>
</body>
</html>"""

REGISTER_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>员工注册 - 实验室小鼠交易管理平台</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0;}
  body{font-family:Arial,Helvetica,sans-serif;background:linear-gradient(135deg,#667eea,#764ba2);min-height:100vh;display:flex;justify-content:center;align-items:center;padding:20px;}
  .box{background:#fff;padding:30px;border-radius:12px;box-shadow:0 10px 40px rgba(0,0,0,0.2);width:100%;max-width:400px;}
  h2{text-align:center;margin-bottom:5px;color:#333;font-size:20px;}
  .subtitle{text-align:center;color:#888;font-size:13px;margin-bottom:20px;}
  .company-tag{display:inline-block;background:#e8f5e9;color:#2e7d32;padding:3px 10px;border-radius:12px;font-size:12px;margin-bottom:10px;}
  .form-group{margin-bottom:14px;}
  label{font-size:13px;color:#555;display:block;margin-bottom:5px;font-weight:600;}
  input{width:100%;padding:10px 12px;border:1px solid #ddd;border-radius:6px;font-size:14px;}
  input:focus{outline:none;border-color:#667eea;}
  input:read-only{background:#f5f5f5;color:#888;}
  button{width:100%;padding:12px;background:linear-gradient(135deg,#667eea,#764ba2);color:#fff;border:none;border-radius:6px;cursor:pointer;font-size:15px;font-weight:600;}
  button:hover{opacity:.9;}
  .error{color:#e74c3c;font-size:13px;text-align:center;margin-top:10px;background:#fdeaea;padding:8px;border-radius:4px;}
  .links{margin-top:15px;text-align:center;}
  .links a{color:#667eea;text-decoration:none;font-size:13px;}
</style>
</head>
<body>
<div class="box">
  <h2>📝 员工注册</h2>
  <div class="subtitle">通过邀请码加入企业</div>
  <form method="post">
    <div class="form-group">
      <label>邀请码 *</label>
      <input type="text" name="invite_code" value="{{ prefill_code }}" required placeholder="请输入企业邀请码" style="text-transform:uppercase;"/>
    </div>
    {% if prefill_company %}
    <div class="form-group">
      <label>企业</label>
      <div class="company-tag">🏢 {{ prefill_company }}</div>
    </div>
    {% endif %}
    <div class="form-group"><label>姓名 *</label><input type="text" name="real_name" required placeholder="您的真实姓名"/></div>
    <div class="form-group"><label>用户名 *</label><input type="text" name="username" required placeholder="登录用户名"/></div>
    <div class="form-group"><label>密码 *</label><input type="password" name="password" required placeholder="至少6位"/></div>
    <div class="form-group"><label>手机号 *</label><input type="tel" name="phone" required placeholder="请输入手机号" pattern="1[3-9][0-9]{9}"/></div>
    <div class="form-group">
      <label>验证码 *</label>
      <div style="display:flex;gap:8px;">
        <input type="text" name="code" required placeholder="输入验证码" maxlength="6" style="flex:1;"/>
        <button type="button" id="btnSend" onclick="sendCode()" style="width:auto;padding:10px 15px;font-size:13px;">获取验证码</button>
      </div>
      <div style="font-size:11px;color:#999;margin-top:4px;">演示模式：点击获取验证码后，输入任意6位数字即可</div>
    </div>
    <button type="submit">注 册</button>
    {% if error %}<div class="error">{{ error }}</div>{% endif %}
  </form>
  <div class="links"><a href="/login">← 返回登录</a></div>
</div>
<script>
let countdown=0,interval=null;
function sendCode(){
  const phone=document.querySelector('input[name="phone"]').value.trim();
  if(!phone||!/^1[3-9][0-9]{9}$/.test(phone)){alert('请输入正确的手机号');return;}
  if(countdown>0)return;
  const btn=document.getElementById('btnSend');
  countdown=60;btn.disabled=true;
  interval=setInterval(()=>{
    countdown--;
    btn.textContent=countdown+'s后重发';
    if(countdown<=0){clearInterval(interval);btn.disabled=false;btn.textContent='获取验证码';}
  },1000);
}
</script>
</body>
</html>"""

FORGOT_PASSWORD_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>重置密码 - 实验室小鼠交易管理平台</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0;}
  body{font-family:Arial,Helvetica,sans-serif;background:linear-gradient(135deg,#667eea,#764ba2);min-height:100vh;display:flex;justify-content:center;align-items:center;padding:20px;}
  .box{background:#fff;padding:30px;border-radius:12px;box-shadow:0 10px 40px rgba(0,0,0,0.2);width:100%;max-width:400px;}
  h2{text-align:center;margin-bottom:5px;color:#333;font-size:20px;}
  .subtitle{text-align:center;color:#888;font-size:13px;margin-bottom:20px;}
  .form-group{margin-bottom:14px;}
  label{font-size:13px;color:#555;display:block;margin-bottom:5px;font-weight:600;}
  input{width:100%;padding:10px 12px;border:1px solid #ddd;border-radius:6px;font-size:14px;}
  input:focus{outline:none;border-color:#667eea;}
  .input-row{display:flex;gap:8px;}
  .input-row input{flex:1;}
  .btn-code{padding:10px 14px;background:#667eea;color:#fff;border:none;border-radius:6px;cursor:pointer;font-size:13px;white-space:nowrap;}
  .btn-code:disabled{background:#ccc;cursor:not-allowed;}
  button[type=submit]{width:100%;padding:12px;background:linear-gradient(135deg,#667eea,#764ba2);color:#fff;border:none;border-radius:6px;cursor:pointer;font-size:15px;font-weight:600;}
  button[type=submit]:hover{opacity:.9;}
  .error{color:#e74c3c;font-size:13px;text-align:center;margin-top:10px;background:#fdeaea;padding:8px;border-radius:4px;}
  .success{color:#27ae60;font-size:13px;text-align:center;margin-top:10px;background:#e8f8f0;padding:8px;border-radius:4px;}
  .links{margin-top:15px;text-align:center;}
  .links a{color:#667eea;text-decoration:none;font-size:13px;}
  .step{display:none;}
  .step.active{display:block;}
</style>
</head>
<body>
<div class="box">
  <h2>🔑 重置密码</h2>
  <div class="subtitle">通过手机号验证重置密码</div>

  <!-- Step 1: 输入手机号 -->
  <div class="step active" id="step1">
    <div class="form-group"><label>手机号</label>
      <input type="tel" id="phone" placeholder="请输入注册手机号" pattern="1[3-9][0-9]{9}"/>
    </div>
    <button type="button" onclick="sendVerifyCode()">获取验证码</button>
  </div>

  <!-- Step 2: 验证码 + 新密码 -->
  <div class="step" id="step2">
    <div class="form-group"><label>验证码</label>
      <input type="text" id="verifyCode" placeholder="请输入验证码" maxlength="6"/>
    </div>
    <div class="form-group"><label>新密码</label>
      <input type="password" id="newPassword" placeholder="至少6位" minlength="6"/>
    </div>
    <div class="form-group"><label>确认新密码</label>
      <input type="password" id="confirmPassword" placeholder="再次输入新密码"/>
    </div>
    <button type="button" onclick="resetPassword()">重置密码</button>
  </div>

  <!-- Step 3: 成功 -->
  <div class="step" id="step3">
    <div class="success">✅ 密码重置成功！</div>
    <div class="links" style="margin-top:20px;"><a href="/login">← 返回登录</a></div>
  </div>

  <div id="msg"></div>
  <div class="links" style="margin-top:15px;"><a href="/login">← 返回登录</a></div>
</div>
<script>
let countdown=0,interval=null;
function showStep(n){
  document.querySelectorAll('.step').forEach(s=>s.classList.remove('active'));
  document.getElementById('step'+n).classList.add('active');
  document.getElementById('msg').innerHTML='';
}
function sendVerifyCode(){
  const phone=document.getElementById('phone').value.trim();
  if(!phone||!/^1[3-9][0-9]{9}$/.test(phone)){alert('请输入正确的手机号');return;}
  fetch('/api/send-reset-code',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({phone:phone})})
  .then(r=>r.json()).then(d=>{
    if(d.success){
      showStep(2);
      // 开发模式：显示验证码
      if(d.code) alert('【开发模式】验证码：'+d.code);
      startCountdown();
    }else{
      document.getElementById('msg').innerHTML='<div class="error">'+(d.error||'发送失败')+'</div>';
    }
  }).catch(e=>{document.getElementById('msg').innerHTML='<div class="error">网络错误</div>';});
}
function startCountdown(){
  countdown=60;
  const btn=document.querySelector('#step1 button');
  btn.disabled=true;
  interval=setInterval(()=>{
    countdown--;
    btn.textContent=countdown+'s后重发';
    if(countdown<=0){clearInterval(interval);btn.disabled=false;btn.textContent='获取验证码';}
  },1000);
}
function resetPassword(){
  const phone=document.getElementById('phone').value.trim();
  const code=document.getElementById('verifyCode').value.trim();
  const pw=document.getElementById('newPassword').value;
  const pw2=document.getElementById('confirmPassword').value;
  if(!code){alert('请输入验证码');return;}
  if(pw.length<6){alert('密码至少6位');return;}
  if(pw!==pw2){alert('两次密码不一致');return;}
  fetch('/api/reset-password',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({phone:phone,code:code,new_password:pw})})
  .then(r=>r.json()).then(d=>{
    if(d.success){showStep(3);}
    else{document.getElementById('msg').innerHTML='<div class="error">'+(d.error||'重置失败')+'</div>';}
  }).catch(e=>{document.getElementById('msg').innerHTML='<div class="error">网络错误</div>';});
}
</script>
</body>
</html>"""

@app.route("/forgot-password")
def forgot_password_page():
    return render_template_string(FORGOT_PASSWORD_HTML)

@app.route("/api/send-reset-code", methods=["POST"])
def send_reset_code():
    """Send password reset verification code (dev: return code directly)"""
    data = request.get_json() or {}
    phone = data.get("phone", "").strip()
    if not phone or not re.match(r"^1[3-9]\d{9}$", phone):
        return jsonify({"success": False, "error": "请输入正确的手机号"})
    conn = get_db()
    user = conn.execute("SELECT id FROM users WHERE phone = ?", (phone,)).fetchone()
    if not user:
        conn.close()
        return jsonify({"success": False, "error": "该手机号未注册"})
    # Generate 6-digit code
    code = "".join([str(random.randint(0, 9)) for _ in range(6)])
    # Store in session-like table (use simple dict in memory for now)
    from time import time
    _reset_codes[phone] = {"code": code, "expires": time() + 300}
    conn.close()
    # In production, send SMS here. For dev, return code in response.
    return jsonify({"success": True, "code": code})

@app.route("/api/reset-password", methods=["POST"])
def api_reset_password():
    """Reset password with phone + verification code"""
    from time import time
    data = request.get_json() or {}
    phone = data.get("phone", "").strip()
    code = data.get("code", "").strip()
    new_password = data.get("new_password", "")
    if not phone or not code or not new_password:
        return jsonify({"success": False, "error": "请填写完整信息"})
    if len(new_password) < 6:
        return jsonify({"success": False, "error": "密码至少6位"})
    # Verify code
    record = _reset_codes.get(phone)
    if not record:
        return jsonify({"success": False, "error": "请先获取验证码"})
    if record["code"] != code:
        return jsonify({"success": False, "error": "验证码错误"})
    if time() > record["expires"]:
        del _reset_codes[phone]
        return jsonify({"success": False, "error": "验证码已过期，请重新获取"})
    # Update password
    conn = get_db()
    conn.execute("UPDATE users SET password = ? WHERE phone = ?", (hash_pw(new_password), phone))
    conn.commit()
    conn.close()
    # Clear used code
    del _reset_codes[phone]
    return jsonify({"success": True})

# In-memory store for reset codes (keyed by phone)

_reset_codes = {}

if __name__ == "__main__":
    init_db()
    print("Server starting on http://0.0.0.0:5001/login")
    app.run(host="0.0.0.0", port=5001, debug=False)
