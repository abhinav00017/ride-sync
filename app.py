import os
from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    abort,
    current_app,
)
from flask_socketio import SocketIO, join_room, leave_room, emit
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.exc import IntegrityError
import secrets


db = SQLAlchemy()
socketio = SocketIO(async_mode="eventlet", logger=True, engineio_logger=True)


def _generate_room_code() -> str:
    """Generate a short, URL-safe room code."""
    return secrets.token_urlsafe(6)[:10]


def _get_room_participant(room):
    """Return the session-bound participant for this room, if any."""
    mapping = session.get("participants", {}) or {}
    participant_id = mapping.get(room.code)
    if not participant_id:
        return None

    participant = Participant.query.filter_by(id=participant_id, room_id=room.id).first()
    if participant is None:
        # Clean stale mapping.
        mapping.pop(room.code, None)
        session["participants"] = mapping
    return participant


def _set_room_participant(room_code: str, participant_id: int) -> None:
    mapping = session.get("participants", {}) or {}
    mapping[room_code] = participant_id
    session["participants"] = mapping


def _clear_room_participant(room_code: str) -> None:
    mapping = session.get("participants", {}) or {}
    if room_code in mapping:
        mapping.pop(room_code, None)
        session["participants"] = mapping


def _is_host(participant, room) -> bool:
    if participant is None:
        return False
    return participant.role == "host" or participant.id == room.owner_participant_id


class Song(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    artist = db.Column(db.String(255), nullable=True)
    album = db.Column(db.String(255), nullable=True)
    duration_seconds = db.Column(db.Integer, nullable=True)


class Room(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    code = db.Column(db.String(32), unique=True, nullable=False)
    created_at = db.Column(db.DateTime, server_default=db.func.now(), nullable=False)
    owner_participant_id = db.Column(db.Integer, nullable=True)
    participants = db.relationship("Participant", cascade="all, delete-orphan", backref="room")


class Participant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    room_id = db.Column(db.Integer, db.ForeignKey("room.id"), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(32), nullable=False, default="member")  # host or member
    created_at = db.Column(db.DateTime, server_default=db.func.now(), nullable=False)


def create_app() -> Flask:
    """Application factory for the Ride Sync Flask app."""
    app = Flask(__name__)
    app.logger.setLevel("INFO")

    # Basic secret key for sessions; override with env SECRET_KEY in production.
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-key-change-me")

    # Configure SQLite database; override SQLALCHEMY_DATABASE_URI env var for custom location.
    app.config.setdefault("SQLALCHEMY_DATABASE_URI", "sqlite:///ride_sync.db")
    app.config.setdefault("SQLALCHEMY_TRACK_MODIFICATIONS", False)

    db.init_app(app)
    socketio.init_app(app, cors_allowed_origins="*")

    @app.route("/")
    def home():
        return render_template("index.html")

    @app.route("/room/create", methods=["GET", "POST"])
    def create_room():
        if request.method == "POST":
            room_name = request.form.get("name", "").strip()
            host_name = request.form.get("host_name", "").strip()
            errors = []
            if not room_name:
                errors.append("Room name is required")
            if not host_name:
                errors.append("Host name is required")
            if errors:
                return (
                    render_template("room_create.html", error="; ".join(errors)),
                    400,
                )

            code = _generate_room_code()
            room = Room(name=room_name, code=code)
            db.session.add(room)
            db.session.flush()

            host_participant = Participant(room=room, name=host_name, role="host")
            db.session.add(host_participant)
            db.session.flush()
            room.owner_participant_id = host_participant.id

            try:
                db.session.commit()
            except IntegrityError:
                # Rare collision; retry once with new code.
                db.session.rollback()
                new_code = _generate_room_code()
                room.code = new_code
                db.session.add(room)
                db.session.flush()
                host_participant = Participant(room=room, name=host_name, role="host")
                db.session.add(host_participant)
                db.session.flush()
                room.owner_participant_id = host_participant.id
                db.session.commit()

            _set_room_participant(room.code, host_participant.id)
            return redirect(url_for("view_room", code=room.code))

        return render_template("room_create.html", error=None)

    @app.route("/room/<code>", methods=["GET", "POST"])
    def view_room(code: str):
        room = Room.query.filter_by(code=code).first_or_404()
        participant = _get_room_participant(room)

        if request.method == "POST" and participant is None:
            join_name = request.form.get("name", "").strip()
            if not join_name:
                return (
                    render_template(
                        "room.html",
                        room=room,
                        share_url=url_for("view_room", code=room.code, _external=True),
                        participant=None,
                        participants=room.participants,
                        join_error="Name is required",
                    ),
                    400,
                )

            participant = Participant(room=room, name=join_name, role="member")
            db.session.add(participant)
            db.session.commit()
            _set_room_participant(room.code, participant.id)
            return redirect(url_for("view_room", code=room.code))

        share_url = url_for("view_room", code=room.code, _external=True)
        participants = Participant.query.filter_by(room_id=room.id).order_by(Participant.created_at.asc()).all()
        participant_payload = [
            {"id": p.id, "name": p.name, "role": p.role} for p in participants
        ]
        return render_template(
            "room.html",
            room=room,
            share_url=share_url,
            participant=participant,
            participants=participants,
            participants_payload=participant_payload,
            join_error=None,
        )

    @app.route("/room/<code>/close", methods=["POST"])
    def close_room(code: str):
        room = Room.query.filter_by(code=code).first_or_404()
        participant = _get_room_participant(room)
        if not _is_host(participant, room):
            abort(403)

        db.session.delete(room)
        db.session.commit()
        _clear_room_participant(room.code)
        return redirect(url_for("home"))

    @app.route("/room/<code>/kick/<int:participant_id>", methods=["POST"])
    def kick_participant(code: str, participant_id: int):
        room = Room.query.filter_by(code=code).first_or_404()
        actor = _get_room_participant(room)
        if not _is_host(actor, room):
            abort(403)

        target = Participant.query.filter_by(id=participant_id, room_id=room.id).first_or_404()
        db.session.delete(target)
        db.session.commit()
        return redirect(url_for("view_room", code=room.code))

    @socketio.on("join-room")
    def handle_join_room(data):
        room_code = data.get("room")
        participant_id = data.get("participant_id")
        if not room_code or not participant_id:
            return
        room = Room.query.filter_by(code=room_code).first()
        participant = Participant.query.filter_by(id=participant_id, room_id=room.id if room else None).first()
        if room is None or participant is None:
            current_app.logger.warning("join-room rejected room=%s participant=%s", room_code, participant_id)
            return
        current_app.logger.info("join-room room=%s participant=%s", room_code, participant_id)
        join_room(room_code)
        emit("participant-joined", {"participant_id": participant.id, "name": participant.name, "role": participant.role}, room=room_code, include_self=False)

    @socketio.on("signal")
    def handle_signal(data):
        """Relay WebRTC signaling messages to peers in the same room."""
        room_code = data.get("room")
        payload = data.get("payload")
        participant_id = data.get("participant_id")
        target = data.get("target")
        if not room_code or payload is None or not participant_id:
            return
        current_app.logger.debug("signal room=%s from=%s to=%s type=%s", room_code, participant_id, target, payload.get("sdp", {}).get("type") if isinstance(payload, dict) and payload.get("sdp") else "candidate")
        emit(
            "signal",
            {"from": participant_id, "payload": payload, "target": target},
            room=room_code,
            include_self=False,
        )

    @socketio.on("leave-room")
    def handle_leave_room(data):
        room_code = data.get("room")
        participant_id = data.get("participant_id")
        if room_code:
            leave_room(room_code)
            emit("participant-left", {"participant_id": participant_id}, room=room_code, include_self=False)

    # Create tables on startup for simple setups; switch to migrations for production.
    with app.app_context():
        db.create_all()

    return app


if __name__ == "__main__":
    application = create_app()
    socketio.run(application, host="0.0.0.0", port=5001, debug=True)
