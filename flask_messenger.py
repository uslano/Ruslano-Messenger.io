import os
import threading
import webbrowser
from datetime import datetime
from pathlib import Path

from flask import (Flask, flash, jsonify, redirect, render_template_string, request,
                   send_from_directory, url_for)
from flask_login import (LoginManager, UserMixin, current_user, login_required,
                         login_user, logout_user)
from flask_sqlalchemy import SQLAlchemy
from flask_socketio import SocketIO, emit, join_room, leave_room
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

# Configuration
BASE_DIR = os.path.dirname(__file__)
UPLOAD_FOLDER = os.path.join(BASE_DIR, 'static', 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
SECRET_KEY = os.environ.get('FLASK_SECRET', 'dev-secret-key-change-this')
SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL', 'sqlite:///' + os.path.join(BASE_DIR, 'app.db'))

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}

# Flask and extensions
app = Flask(__name__)
app.config['SECRET_KEY'] = SECRET_KEY
app.config['SQLALCHEMY_DATABASE_URI'] = SQLALCHEMY_DATABASE_URI
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
socketio = SocketIO(app, cors_allowed_origins='*', async_mode='eventlet')


# Models
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    display_name = db.Column(db.String(120))
    last_seen = db.Column(db.DateTime, default=datetime.utcnow)


class Conversation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150))
    is_group = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class ConversationParticipant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('conversation.id'))
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))


class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('conversation.id'))
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    text = db.Column(db.Text)
    media_filename = db.Column(db.String(300))
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    read_by = db.Column(db.Text)


# Create DB tables
with app.app_context():
    db.create_all()


@login_manager.user_loader
def load_user(user_id):
    try:
        return User.query.get(int(user_id))
    except Exception:
        return None


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


# Templates (inline for single-file distribution)
BASE_HTML = r"""
<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Flask Messenger</title>
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css" rel="stylesheet">
  <style>
    .contact { cursor: pointer; }
    .message { margin-bottom: 10px; }
    .message.me { text-align: right; }
    .message .bubble { display: inline-block; padding: 8px 12px; border-radius: 12px; background: #f1f1f1; }
    .message.me .bubble { background: #0d6efd; color: white; }
  </style>
</head>
<body>
  <nav class="navbar navbar-expand-lg navbar-light bg-light">
    <div class="container-fluid">
      <a class="navbar-brand" href="/">FlaskMessenger</a>
      <div class="d-flex">
        {% if current_user.is_authenticated %}
        <span class="me-2">{{ current_user.display_name or current_user.username }}</span>
        <a class="btn btn-outline-danger btn-sm" href="{{ url_for('logout') }}">Выйти</a>
        {% else %}
        <a class="btn btn-outline-primary btn-sm me-2" href="{{ url_for('login') }}">Войти</a>
        <a class="btn btn-primary btn-sm" href="{{ url_for('register') }}">Регистрация</a>
        {% endif %}
      </div>
    </div>
  </nav>
  <div class="container mt-3">
    {% with messages = get_flashed_messages(with_categories=true) %}
      {% if messages %}
        {% for category, message in messages %}
          <div class="alert alert-{{category}}">{{ message }}</div>
        {% endfor %}
      {% endif %}
    {% endwith %}
    {% block content %}{% endblock %}
  </div>
  <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js"></script>
</body>
</html>
"""

LOGIN_HTML = r"""{% extends 'base' %}{% block content %}
<div class="row justify-content-center">
  <div class="col-md-6">
    <h3>Вход</h3>
    <form method="post">
      <div class="mb-3">
        <label class="form-label">Логин</label>
        <input class="form-control" name="username">
      </div>
      <div class="mb-3">
        <label class="form-label">Пароль</label>
        <input class="form-control" type="password" name="password">
      </div>
      <button class="btn btn-primary">Войти</button>
    </form>
  </div>
</div>
{% endblock %}"""

REGISTER_HTML = r"""{% extends 'base' %}{% block content %}
<div class="row justify-content-center">
  <div class="col-md-6">
    <h3>Регистрация</h3>
    <form method="post">
      <div class="mb-3">
        <label class="form-label">Логин</label>
        <input class="form-control" name="username">
      </div>
      <div class="mb-3">
        <label class="form-label">Имя (отобразится)</label>
        <input class="form-control" name="display_name">
      </div>
      <div class="mb-3">
        <label class="form-label">Пароль</label>
        <input class="form-control" type="password" name="password">
      </div>
      <button class="btn btn-success">Зарегистрироваться</button>
    </form>
  </div>
</div>
{% endblock %}"""

CHAT_HTML = r"""{% extends 'base' %}{% block content %}
<div class="row">
  <div class="col-md-4">
    <h5>Контакты</h5>
    <ul class="list-group" id="users-list">
      {% for u in users %}
      <li class="list-group-item d-flex justify-content-between align-items-center contact" data-user-id="{{u.id}}">{{ u.display_name or u.username }}
        <button class="btn btn-sm btn-primary open-chat">Чат</button>
      </li>
      {% endfor %}
    </ul>
    <hr>
    <h6>Мои диалоги</h6>
    <ul class="list-group" id="conversations-list">
      {% for c in conversations %}
      <li class="list-group-item conversation-item" data-conv-id="{{c.id}}">{{ c.name or (c.is_group and 'Группа') or 'Чат' }}</li>
      {% endfor %}
    </ul>
  </div>
  <div class="col-md-8">
    <div id="chat-area">
      <div id="messages" style="height:60vh; overflow:auto; border:1px solid #ddd; padding:10px;"></div>
      <div class="mt-2">
        <input id="message-input" class="form-control" placeholder="Напишите сообщение...">
        <div class="mt-2 d-flex">
          <input type="file" id="media-input" class="form-control me-2">
          <button id="send-btn" class="btn btn-primary">Отправить</button>
        </div>
      </div>
    </div>
  </div>
</div>
<script src="https://cdn.socket.io/4.6.1/socket.io.min.js"></script>
<script>
const currentUserId = {{ current_user.id }};
</script>
<script>
// Minimal chat client script (embedded)
let socket = io();
let activeConversation = null;
socket.on('connect', () => { console.log('socket connected'); });

socket.on('new_message', (data) => {
    if (!activeConversation) return;
    if (data.conversation_id === activeConversation || 'conv_' + data.conversation_id === 'conv_' + activeConversation) {
        appendMessage(data);
    }
});

function appendMessage(m) {
    const div = document.createElement('div');
    div.className = 'message ' + (m.sender_id === currentUserId ? 'me':'') ;
    let html = `<div class="bubble">`;
    if (m.media) {
        html += `<div><img src="/uploads/${m.media}" style="max-width:200px"></div>`;
    }
    html += `<div>${m.text || ''}</div>`;
    html += `<div class="small text-muted">${new Date(m.timestamp).toLocaleString()}</div>`;
    html += `</div>`;
    div.innerHTML = html;
    document.getElementById('messages').appendChild(div);
    document.getElementById('messages').scrollTop = document.getElementById('messages').scrollHeight;
}

document.addEventListener('click', async (e) => {
    if (e.target && e.target.classList.contains('open-chat')) {
        const li = e.target.closest('.contact');
        const userId = li.dataset.userId;
        const res = await fetch(`/create_private/${userId}`, {method: 'POST'});
        const js = await res.json();
        openConversation(js.conversation_id);
    }
});

async function openConversation(convId) {
    activeConversation = convId;
    document.getElementById('messages').innerHTML = '';
    socket.emit('join', {conversation_id: convId});
    const res = await fetch(`/history/${convId}`);
    const data = await res.json();
    data.messages.forEach(m => appendMessage(m));
}

document.getElementById('send-btn').addEventListener('click', async () => {
    if (!activeConversation) { alert('Выберите чат'); return; }
    const text = document.getElementById('message-input').value;
    const fileInput = document.getElementById('media-input');
    let mediaFilename = null;
    if (fileInput.files.length > 0) {
        const fd = new FormData();
        fd.append('file', fileInput.files[0]);
        const r = await fetch('/upload_media', {method:'POST', body: fd});
        const j = await r.json();
        mediaFilename = j.filename;
    }
    socket.emit('send_message', {conversation_id: activeConversation, text: text, media: mediaFilename});
    document.getElementById('message-input').value = '';
    document.getElementById('media-input').value = null;
});
</script>
{% endblock %}"""

# Register template loader for inline templates
from flask import template_rendered
from jinja2 import DictLoader
app.jinja_loader = DictLoader({
    'base': BASE_HTML,
    'login.html': LOGIN_HTML,
    'register.html': REGISTER_HTML,
    'chat.html': CHAT_HTML,
})


# Routes
@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('chat'))
    return redirect(url_for('login'))


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        password = request.form.get('password') or ''
        display = request.form.get('display_name') or username
        if not username or not password:
            flash('Введите логин и пароль', 'danger')
            return redirect(url_for('register'))
        if User.query.filter_by(username=username).first():
            flash('Пользователь уже существует', 'danger')
            return redirect(url_for('register'))
        u = User(username=username, password_hash=generate_password_hash(password), display_name=display)
        db.session.add(u)
        db.session.commit()
        flash('Регистрация успешна. Войдите.', 'success')
        return redirect(url_for('login'))
    return render_template_string(REGISTER_HTML)


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username') or ''
        password = request.form.get('password') or ''
        u = User.query.filter_by(username=username).first()
        if u and check_password_hash(u.password_hash, password):
            login_user(u)
            u.last_seen = datetime.utcnow()
            db.session.commit()
            return redirect(url_for('chat'))
        flash('Неправильный логин/пароль', 'danger')
        return redirect(url_for('login'))
    return render_template_string(LOGIN_HTML)


@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))


@app.route('/chat')
@login_required
def chat():
    users = User.query.filter(User.id != current_user.id).all()
    conversations = Conversation.query.join(ConversationParticipant).filter(ConversationParticipant.user_id == current_user.id).all()
    return render_template_string(CHAT_HTML, users=users, conversations=conversations)


@app.route('/uploads/<path:filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename, as_attachment=False)


@app.route('/create_private/<int:user_id>', methods=['POST'])
@login_required
def create_private(user_id):
    other = User.query.get(user_id)
    if not other:
        return ('', 404)
    # check existing private conversations between the two users
    convs = Conversation.query.filter_by(is_group=False).all()
    for c in convs:
        participants = ConversationParticipant.query.filter_by(conversation_id=c.id).all()
        ids = sorted([p.user_id for p in participants])
        if ids == sorted([current_user.id, other.id]):
            return jsonify({'conversation_id': c.id})
    c = Conversation(is_group=False)
    db.session.add(c)
    db.session.commit()
    p1 = ConversationParticipant(conversation_id=c.id, user_id=current_user.id)
    p2 = ConversationParticipant(conversation_id=c.id, user_id=other.id)
    db.session.add_all([p1, p2])
    db.session.commit()
    return jsonify({'conversation_id': c.id})


@app.route('/history/<int:conversation_id>')
@login_required
def history(conversation_id):
    msgs = Message.query.filter_by(conversation_id=conversation_id).order_by(Message.timestamp).all()
    out = []
    for m in msgs:
        out.append({
            'id': m.id,
            'sender_id': m.sender_id,
            'text': m.text,
            'media': m.media_filename,
            'timestamp': m.timestamp.isoformat(),
            'read_by': m.read_by or ''
        })
    return jsonify({'messages': out})


@app.route('/upload_media', methods=['POST'])
@login_required
def upload_media():
    if 'file' not in request.files:
        return jsonify({'error': 'no file'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'empty filename'}), 400
    if file and allowed_file(file.filename):
        filename = secure_filename(f"{datetime.utcnow().timestamp()}_{file.filename}")
        path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(path)
        return jsonify({'filename': filename})
    return jsonify({'error': 'invalid file'}), 400


# Socket.IO events
@socketio.on('connect')
def on_connect():
    if current_user and current_user.is_authenticated:
        emit('user_online', {'user_id': current_user.id}, broadcast=True)


@socketio.on('join')
def on_join(data):
    room = f"conv_{int(data.get('conversation_id'))}"
    join_room(room)


@socketio.on('leave')
def on_leave(data):
    room = f"conv_{int(data.get('conversation_id'))}"
    leave_room(room)


@socketio.on('send_message')
def handle_send_message(data):
    try:
        conv_id = int(data.get('conversation_id'))
    except Exception:
        return
    text = (data.get('text') or '').strip()
    media = data.get('media')
    m = Message(conversation_id=conv_id, sender_id=current_user.id, text=text, media_filename=media)
    db.session.add(m)
    db.session.commit()
    payload = {
        'id': m.id,
        'conversation_id': conv_id,
        'sender_id': current_user.id,
        'text': text,
        'media': media,
        'timestamp': m.timestamp.isoformat()
    }
    room = f"conv_{conv_id}"
    emit('new_message', payload, room=room)


def open_browser():
    url = 'http://127.0.0.1:5000/'
    try:
        # try common names for chrome; if not found, open default browser
        chrome_names = ['google-chrome', 'chrome', 'chrome.exe', '/usr/bin/google-chrome', 'windows-default']
        for name in chrome_names:
            try:
                webbrowser.get(name).open_new(url)
                return
            except Exception:
                pass
        webbrowser.open_new(url)
    except Exception:
        pass


if __name__ == '__main__':
    # Try to open a browser in a separate thread (best-effort)
    try:
        t = threading.Thread(target=open_browser, daemon=True)
        t.start()
    except Exception:
        pass
    # Run Socket.IO server (eventlet is preferred; ensure it's installed)
    socketio.run(app, host='0.0.0.0', port=5000)
