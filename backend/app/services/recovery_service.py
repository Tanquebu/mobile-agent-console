from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ..models import RecoverableSession


class RecoveryService:
    """Metadata only. Callers serialize observations and lifecycle mutations."""

    def __init__(self, engine):
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    def observe(self, live_keys: set[tuple[str, str]], observations: list[dict]) -> None:
        with self._sessions.begin() as session:
            rows = list(session.scalars(select(RecoverableSession)))
            by_key = {(row.session_id, row.incarnation): row for row in rows}
            for row in rows:
                row.alive = (row.session_id, row.incarnation) in live_keys
            for values in observations:
                key = (values["session_id"], values["incarnation"])
                row = by_key.get(key)
                directory = values.get("directory")
                has_directory = isinstance(directory, str) and Path(directory).is_absolute()
                if row is None:
                    # tmux may lose the pane cwd while its process is exiting.
                    # Wait for a usable observation rather than promise a recovery
                    # with an empty or relative path (resolved in the backend cwd).
                    if not has_directory:
                        continue
                    row = RecoverableSession(id=str(uuid4()), **values,
                                             last_seen_at=datetime.now(UTC), alive=True)
                    session.add(row)
                else:
                    if row.profile != values["profile"]:
                        row.provider_session_id = None
                    for name, value in values.items():
                        if name == "directory" and not has_directory:
                            continue
                        # A transient collector failure must not erase a known resume id.
                        if value is not None:
                            setattr(row, name, value)
                    row.last_seen_at = datetime.now(UTC)
                    row.alive = True

    def list(self) -> list[RecoverableSession]:
        with self._sessions() as session:
            return list(session.scalars(select(RecoverableSession).order_by(
                RecoverableSession.last_seen_at.desc())))

    def get(self, entry_id: str) -> RecoverableSession | None:
        with self._sessions() as session:
            return session.get(RecoverableSession, entry_id)

    def delete(self, entry_id: str) -> None:
        with self._sessions.begin() as session:
            row = session.get(RecoverableSession, entry_id)
            if row:
                session.delete(row)

    def close(self, session_id: str) -> None:
        with self._sessions.begin() as session:
            for row in session.scalars(select(RecoverableSession).where(
                RecoverableSession.session_id == session_id,
                RecoverableSession.alive.is_(True),
            )):
                session.delete(row)
