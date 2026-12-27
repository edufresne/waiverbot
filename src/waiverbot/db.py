import os
from functools import cache

from sqlalchemy import create_engine, func, inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class Player(Base):
    __tablename__ = "players"
    player_id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str | None]
    team: Mapped[str | None]
    position: Mapped[str | None]
    depth_chart_position: Mapped[str | None]
    depth_chart_order: Mapped[int | None]


class Change(Base):
    __tablename__ = "changes"
    id: Mapped[int] = mapped_column(primary_key=True)
    detected_at: Mapped[str] = mapped_column(server_default=func.current_timestamp())
    player_id: Mapped[str]
    name: Mapped[str | None]
    position: Mapped[str | None]
    old: Mapped[str | None]
    new: Mapped[str | None]
    details: Mapped[str | None]  # next game, projection, leagues where available
    notified: Mapped[bool] = mapped_column(default=False)


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    ran_at: Mapped[str] = mapped_column(server_default=func.current_timestamp())
    ok: Mapped[bool]
    baseline: Mapped[bool] = mapped_column(default=False)
    changes: Mapped[int | None]
    notified: Mapped[int | None]
    error: Mapped[str | None]


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str | None]


@cache
def _engine(path: str):
    return create_engine(f"sqlite:///{path}")


def engine():
    return _engine(os.getenv("DB_PATH", "waiverbot.db"))


def connect():
    """Session that commits on success, rolls back on error, and always closes."""
    # expire_on_commit=False so rows stay readable after their session closes.
    return sessionmaker(engine(), expire_on_commit=False).begin()


def init_db():
    Base.metadata.create_all(engine())
    # create_all never alters existing tables, so add columns newer than the first release.
    if "details" not in {c["name"] for c in inspect(engine()).get_columns("changes")}:
        with engine().begin() as conn:
            conn.exec_driver_sql("ALTER TABLE changes ADD COLUMN details TEXT")
