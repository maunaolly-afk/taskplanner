import os
import sqlite3
from datetime import datetime
from flask import Flask, render_template, request, jsonify, g

app = Flask(__name__)

DB_PATH = os.environ.get('DATABASE_PATH', './planner.db')


def get_db():
    if 'db' not in g:
        os.makedirs(os.path.dirname(DB_PATH) or '.', exist_ok=True)
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
        g.db.execute("PRAGMA busy_timeout = 5000")
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or '.', exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.executescript("""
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
            status TEXT NOT NULL DEFAULT 'todo'
                CHECK(status IN ('todo', 'in_progress', 'done')),
            priority TEXT NOT NULL DEFAULT 'medium'
                CHECK(priority IN ('low', 'medium', 'high')),
            assignee_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
            deadline TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    db.close()


def get_initials(name):
    parts = name.strip().split()
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return name[0].upper() if name else '?'


def member_to_dict(row):
    return {
        'id': row['id'],
        'name': row['name'],
        'role': row['role'],
        'color': row['color'],
        'initials': get_initials(row['name']),
    }


def task_to_dict(row):
    return {
        'id': row['id'],
        'title': row['title'],
        'status': row['status'],
        'priority': row['priority'],
        'assignee_id': row['assignee_id'],
        'assignee_name': row['assignee_name'] if 'assignee_name' in row.keys() else None,
        'assignee_color': row['assignee_color'] if 'assignee_color' in row.keys() else None,
        'deadline': row['deadline'],
    }


# --- Pages ---

@app.route('/')
def index():
    return render_template('index.html')


# --- Members API ---

@app.route('/api/members', methods=['GET'])
def list_members():
    db = get_db()
    rows = db.execute("SELECT * FROM members ORDER BY id").fetchall()
    return jsonify([member_to_dict(r) for r in rows])


@app.route('/api/members', methods=['POST'])
def create_member():
    data = request.get_json()
    if not data or not data.get('name'):
        return jsonify({'error': 'name is required'}), 400
    db = get_db()
    cur = db.execute(
        "INSERT INTO members (name, role, color) VALUES (?, ?, ?)",
        (data['name'], data.get('role', ''), data.get('color', '#4A90D9'))
    )
    db.commit()
    row = db.execute("SELECT * FROM members WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(member_to_dict(row)), 201


@app.route('/api/members/<int:member_id>', methods=['DELETE'])
def delete_member(member_id):
    db = get_db()
    db.execute("DELETE FROM members WHERE id = ?", (member_id,))
    db.commit()
    return '', 204


# --- Tasks API ---

@app.route('/api/tasks', methods=['GET'])
def list_tasks():
    db = get_db()
    query = """
        SELECT t.*, m.name as assignee_name, m.color as assignee_color
        FROM tasks t
        LEFT JOIN members m ON t.assignee_id = m.id
        WHERE 1=1
    """
    params = []

    search = request.args.get('search', '').strip()
    if search:
        query += " AND t.title LIKE ?"
        params.append(f'%{search}%')

    status = request.args.get('status', '').strip()
    if status:
        query += " AND t.status = ?"
        params.append(status)

    priority = request.args.get('priority', '').strip()
    if priority:
        query += " AND t.priority = ?"
        params.append(priority)

    assignee = request.args.get('assignee_id', '').strip()
    if assignee:
        query += " AND t.assignee_id = ?"
        params.append(int(assignee))

    query += " ORDER BY t.created_at DESC"
    rows = db.execute(query, params).fetchall()
    return jsonify([task_to_dict(r) for r in rows])


@app.route('/api/tasks', methods=['POST'])
def create_task():
    data = request.get_json()
    if not data or not data.get('title'):
        return jsonify({'error': 'title is required'}), 400
    db = get_db()
    cur = db.execute(
        """INSERT INTO tasks (title, status, priority, assignee_id, deadline)
           VALUES (?, ?, ?, ?, ?)""",
        (
            data['title'],
            data.get('status', 'todo'),
            data.get('priority', 'medium'),
            data.get('assignee_id'),
            data.get('deadline'),
        )
    )
    db.commit()
    row = db.execute("""
        SELECT t.*, m.name as assignee_name, m.color as assignee_color
        FROM tasks t LEFT JOIN members m ON t.assignee_id = m.id
        WHERE t.id = ?
    """, (cur.lastrowid,)).fetchone()
    return jsonify(task_to_dict(row)), 201


@app.route('/api/tasks/<int:task_id>', methods=['PUT'])
def update_task(task_id):
    data = request.get_json()
    if not data:
        return jsonify({'error': 'no data'}), 400
    db = get_db()
    fields = []
    params = []
    for field in ('title', 'status', 'priority', 'assignee_id', 'deadline'):
        if field in data:
            fields.append(f"{field} = ?")
            params.append(data[field])
    if not fields:
        return jsonify({'error': 'no fields to update'}), 400
    fields.append("updated_at = ?")
    params.append(datetime.utcnow().isoformat())
    params.append(task_id)
    db.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id = ?", params)
    db.commit()
    row = db.execute("""
        SELECT t.*, m.name as assignee_name, m.color as assignee_color
        FROM tasks t LEFT JOIN members m ON t.assignee_id = m.id
        WHERE t.id = ?
    """, (task_id,)).fetchone()
    if not row:
        return jsonify({'error': 'not found'}), 404
    return jsonify(task_to_dict(row))


@app.route('/api/tasks/<int:task_id>', methods=['DELETE'])
def delete_task(task_id):
    db = get_db()
    db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    db.commit()
    return '', 204


@app.route('/api/stats', methods=['GET'])
def get_stats():
    db = get_db()
    total = db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    in_progress = db.execute("SELECT COUNT(*) FROM tasks WHERE status = 'in_progress'").fetchone()[0]
    done = db.execute("SELECT COUNT(*) FROM tasks WHERE status = 'done'").fetchone()[0]
    return jsonify({'total': total, 'in_progress': in_progress, 'done': done})


if __name__ == '__main__':
    init_db()
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=True)
else:
    init_db()
