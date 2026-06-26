import os
import sqlite3
from datetime import datetime
from flask import Flask, render_template, request, jsonify, session, redirect, url_for, g
from functools import wraps

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')

DATABASE_URL = os.environ.get('DATABASE_URL', '')
APP_PASSWORD = os.environ.get('APP_PASSWORD', '')

if DATABASE_URL:
    import psycopg2
    import psycopg2.extras
    BACKEND = 'pg'
else:
    SQLITE_PATH = os.environ.get('DATABASE_PATH', './planner.db')
    BACKEND = 'sqlite'


# ── DB layer ──────────────────────────────────────────────────────────────────

def _open_conn():
    if BACKEND == 'pg':
        return psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)
    os.makedirs(os.path.dirname(os.path.abspath(SQLITE_PATH)), exist_ok=True)
    conn = sqlite3.connect(SQLITE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def get_db():
    if 'db' not in g:
        g.db = _open_conn()
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop('db', None)
    if db is not None:
        if exception and BACKEND == 'pg':
            db.rollback()
        db.close()


def _adapt(sql):
    return sql.replace('%s', '?') if BACKEND == 'sqlite' else sql


def db_fetchall(sql, params=()):
    db = get_db()
    if BACKEND == 'sqlite':
        return [dict(r) for r in db.execute(_adapt(sql), params).fetchall()]
    cur = db.cursor()
    cur.execute(sql, params)
    return [dict(r) for r in cur.fetchall()]


def db_fetchone(sql, params=()):
    db = get_db()
    if BACKEND == 'sqlite':
        r = db.execute(_adapt(sql), params).fetchone()
    else:
        cur = db.cursor()
        cur.execute(sql, params)
        r = cur.fetchone()
    return dict(r) if r else None


def db_insert(sql, params=()):
    db = get_db()
    if BACKEND == 'pg':
        cur = db.cursor()
        cur.execute(sql + ' RETURNING id', params)
        new_id = cur.fetchone()['id']
        db.commit()
        return new_id
    cur = db.execute(_adapt(sql), params)
    db.commit()
    return cur.lastrowid


def db_run(sql, params=()):
    db = get_db()
    if BACKEND == 'sqlite':
        db.execute(_adapt(sql), params)
    else:
        cur = db.cursor()
        cur.execute(sql, params)
    db.commit()


# ── Schema ────────────────────────────────────────────────────────────────────

def init_db():
    conn = _open_conn()
    if BACKEND == 'pg':
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS members (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT DEFAULT '',
                color TEXT DEFAULT '#4A90D9',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id SERIAL PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'todo'
                    CHECK(status IN ('todo', 'in_progress', 'done')),
                priority TEXT NOT NULL DEFAULT 'medium'
                    CHECK(priority IN ('low', 'medium', 'high')),
                assignee_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
                deadline TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS comments (
                id SERIAL PRIMARY KEY,
                task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE,
                text TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS description TEXT DEFAULT ''")
        conn.commit()
        cur.close()
    else:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                role TEXT DEFAULT '',
                color TEXT DEFAULT '#4A90D9',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'todo'
                    CHECK(status IN ('todo', 'in_progress', 'done')),
                priority TEXT NOT NULL DEFAULT 'medium'
                    CHECK(priority IN ('low', 'medium', 'high')),
                assignee_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
                deadline TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE,
                text TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        for migration in [
            "ALTER TABLE tasks ADD COLUMN description TEXT DEFAULT ''",
        ]:
            try:
                conn.execute(migration)
                conn.commit()
            except Exception:
                pass
    conn.close()


# ── Auth ──────────────────────────────────────────────────────────────────────

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if APP_PASSWORD and not session.get('logged_in'):
            if request.path.startswith('/api/'):
                return jsonify({'error': 'unauthorized'}), 401
            return redirect(url_for('login_page'))
        return f(*args, **kwargs)
    return decorated


@app.route('/login', methods=['GET', 'POST'])
def login_page():
    if not APP_PASSWORD:
        return redirect(url_for('index'))
    if session.get('logged_in'):
        return redirect(url_for('index'))
    error = None
    if request.method == 'POST':
        if request.form.get('password') == APP_PASSWORD:
            session['logged_in'] = True
            return redirect(url_for('index'))
        error = 'Неверный пароль'
    return render_template('login.html', error=error)


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login_page') if APP_PASSWORD else url_for('index'))


# ── Serialisers ───────────────────────────────────────────────────────────────

def get_initials(name):
    parts = name.strip().split()
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return name[0].upper() if name else '?'


def member_to_dict(r):
    return {
        'id': r['id'],
        'name': r['name'],
        'role': r.get('role') or '',
        'color': r['color'],
        'initials': get_initials(r['name']),
    }


def task_to_dict(r):
    return {
        'id': r['id'],
        'title': r['title'],
        'description': r.get('description') or '',
        'status': r['status'],
        'priority': r['priority'],
        'assignee_id': r['assignee_id'],
        'assignee_name': r.get('assignee_name'),
        'assignee_color': r.get('assignee_color'),
        'deadline': r['deadline'],
    }


def comment_to_dict(r):
    created = r.get('created_at')
    if created and not isinstance(created, str):
        created = created.isoformat()
    return {
        'id': r['id'],
        'task_id': r['task_id'],
        'text': r['text'],
        'created_at': created,
    }


# ── Pages ─────────────────────────────────────────────────────────────────────

@app.route('/')
@login_required
def index():
    return render_template('index.html', auth_enabled=bool(APP_PASSWORD))


# ── Members API ───────────────────────────────────────────────────────────────

@app.route('/api/members', methods=['GET'])
@login_required
def list_members():
    return jsonify([member_to_dict(r) for r in db_fetchall("SELECT * FROM members ORDER BY id")])


@app.route('/api/members', methods=['POST'])
@login_required
def create_member():
    data = request.get_json()
    if not data or not data.get('name'):
        return jsonify({'error': 'name required'}), 400
    new_id = db_insert(
        "INSERT INTO members (name, role, color) VALUES (%s, %s, %s)",
        (data['name'], data.get('role', ''), data.get('color', '#4A90D9'))
    )
    r = db_fetchone("SELECT * FROM members WHERE id = %s", (new_id,))
    return jsonify(member_to_dict(r)), 201


@app.route('/api/members/<int:mid>', methods=['DELETE'])
@login_required
def delete_member(mid):
    db_run("DELETE FROM members WHERE id = %s", (mid,))
    return '', 204


# ── Tasks API ─────────────────────────────────────────────────────────────────

@app.route('/api/tasks', methods=['GET'])
@login_required
def list_tasks():
    sql = """
        SELECT t.*, m.name as assignee_name, m.color as assignee_color
        FROM tasks t
        LEFT JOIN members m ON t.assignee_id = m.id
        WHERE 1=1
    """
    params = []

    search = request.args.get('search', '').strip()
    if search:
        op = 'ILIKE' if BACKEND == 'pg' else 'LIKE'
        sql += f" AND t.title {op} %s"
        params.append(f'%{search}%')

    for col, allowed in [('status', ('todo', 'in_progress', 'done')),
                          ('priority', ('low', 'medium', 'high'))]:
        val = request.args.get(col, '').strip()
        if val in allowed:
            sql += f" AND t.{col} = %s"
            params.append(val)

    assignee = request.args.get('assignee_id', '').strip()
    if assignee.isdigit():
        sql += " AND t.assignee_id = %s"
        params.append(int(assignee))

    sort = request.args.get('sort', 'created_at')
    order = request.args.get('order', 'desc').lower()
    if sort not in ('created_at', 'updated_at', 'deadline', 'priority', 'title', 'status'):
        sort = 'created_at'
    if order not in ('asc', 'desc'):
        order = 'desc'

    if sort == 'priority':
        sql += f" ORDER BY CASE t.priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 END {order}"
    elif sort == 'status':
        sql += f" ORDER BY CASE t.status WHEN 'todo' THEN 1 WHEN 'in_progress' THEN 2 WHEN 'done' THEN 3 END {order}"
    elif sort == 'deadline':
        if BACKEND == 'pg':
            sql += f" ORDER BY t.deadline {order} NULLS LAST"
        else:
            null_pos = "CASE WHEN t.deadline IS NULL THEN 1 ELSE 0 END"
            sql += f" ORDER BY {null_pos}, t.deadline {order}"
    else:
        sql += f" ORDER BY t.{sort} {order}"

    return jsonify([task_to_dict(r) for r in db_fetchall(sql, params)])


@app.route('/api/tasks', methods=['POST'])
@login_required
def create_task():
    data = request.get_json()
    if not data or not data.get('title'):
        return jsonify({'error': 'title required'}), 400
    new_id = db_insert(
        "INSERT INTO tasks (title, description, status, priority, assignee_id, deadline) VALUES (%s, %s, %s, %s, %s, %s)",
        (
            data['title'],
            data.get('description', ''),
            data.get('status', 'todo'),
            data.get('priority', 'medium'),
            data.get('assignee_id'),
            data.get('deadline'),
        )
    )
    r = db_fetchone("""
        SELECT t.*, m.name as assignee_name, m.color as assignee_color
        FROM tasks t LEFT JOIN members m ON t.assignee_id = m.id
        WHERE t.id = %s
    """, (new_id,))
    return jsonify(task_to_dict(r)), 201


@app.route('/api/tasks/<int:task_id>', methods=['PUT'])
@login_required
def update_task(task_id):
    data = request.get_json()
    if not data:
        return jsonify({'error': 'no data'}), 400
    fields, params = [], []
    for f in ('title', 'description', 'status', 'priority', 'assignee_id', 'deadline'):
        if f in data:
            fields.append(f"{f} = %s")
            params.append(data[f])
    if not fields:
        return jsonify({'error': 'no fields'}), 400
    fields.append("updated_at = %s")
    params.append(datetime.utcnow().isoformat())
    params.append(task_id)
    db_run(f"UPDATE tasks SET {', '.join(fields)} WHERE id = %s", params)
    r = db_fetchone("""
        SELECT t.*, m.name as assignee_name, m.color as assignee_color
        FROM tasks t LEFT JOIN members m ON t.assignee_id = m.id
        WHERE t.id = %s
    """, (task_id,))
    return jsonify(task_to_dict(r)) if r else (jsonify({'error': 'not found'}), 404)


@app.route('/api/tasks/<int:task_id>', methods=['DELETE'])
@login_required
def delete_task(task_id):
    db_run("DELETE FROM tasks WHERE id = %s", (task_id,))
    return '', 204


@app.route('/api/stats', methods=['GET'])
@login_required
def get_stats():
    r = db_fetchone("""
        SELECT
            COUNT(*) as total,
            SUM(CASE WHEN status = 'in_progress' THEN 1 ELSE 0 END) as in_progress,
            SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) as done
        FROM tasks
    """)
    return jsonify({
        'total': r['total'] or 0,
        'in_progress': r['in_progress'] or 0,
        'done': r['done'] or 0,
    })


# ── Comments API ──────────────────────────────────────────────────────────────

@app.route('/api/tasks/<int:task_id>/comments', methods=['GET'])
@login_required
def list_comments(task_id):
    return jsonify([comment_to_dict(r) for r in db_fetchall(
        "SELECT * FROM comments WHERE task_id = %s ORDER BY created_at", (task_id,)
    )])


@app.route('/api/tasks/<int:task_id>/comments', methods=['POST'])
@login_required
def add_comment(task_id):
    data = request.get_json()
    text = (data or {}).get('text', '').strip()
    if not text:
        return jsonify({'error': 'text required'}), 400
    new_id = db_insert(
        "INSERT INTO comments (task_id, text) VALUES (%s, %s)", (task_id, text)
    )
    r = db_fetchone("SELECT * FROM comments WHERE id = %s", (new_id,))
    return jsonify(comment_to_dict(r)), 201


@app.route('/api/comments/<int:comment_id>', methods=['DELETE'])
@login_required
def delete_comment(comment_id):
    db_run("DELETE FROM comments WHERE id = %s", (comment_id,))
    return '', 204


# ── Boot ──────────────────────────────────────────────────────────────────────

init_db()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=True)
