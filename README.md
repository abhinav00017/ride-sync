# Ride Sync Flask Starter

Quick start boilerplate for a Flask app with a basic home page.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py  # runs with Flask-SocketIO/eventlet
```

Visit http://127.0.0.1:5001/ to see the home page.

## Database (SQLite)

- Default database: `ride_sync.db` in the project root (SQLite).
- Change location by setting env var `SQLALCHEMY_DATABASE_URI`, e.g. `sqlite:///instance/ride_sync.db`.
- On startup the app will auto-create tables defined in `app.py` (simple dev convenience). For production, consider Flask-Migrate/Alembic.

## Voice (WebRTC)

- Voice uses a peer-to-peer WebRTC mesh with Socket.IO signaling and a public STUN server.
- Join a room, click "Join voice" to connect; microphone permission is required.
- For better NAT traversal, configure your own TURN server and add it to `rtcConfig` in `templates/room.html`.
