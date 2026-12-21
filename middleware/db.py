"""Relational storage (SQLAlchemy). Same code on SQLite and RDS for PostgreSQL."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, LargeBinary, String, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from middleware.settings import settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Reading(Base):
    """One 30-min frame of a district: all station pressures + inlet flow."""
    __tablename__ = "readings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    district: Mapped[str] = mapped_column(String(32), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime, index=True)
    pressures: Mapped[dict] = mapped_column(JSON)      # {node: metres}
    flow_m3h: Mapped[float] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    aux: Mapped[dict | None] = mapped_column(JSON, nullable=True)    # L-Town: {pump_m3h, tank_m}


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    district: Mapped[str] = mapped_column(String(32), index=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cls: Mapped[str] = mapped_column(String(32))
    priority: Mapped[str] = mapped_column(String(16))
    confidence: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open|confirmed|false_alarm|resolved|closed
    details: Mapped[dict] = mapped_column(JSON, default=dict)        # proba, candidates, changes ...


class WorkOrder(Base):
    __tablename__ = "work_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    team: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="assigned")  # assigned|on_site|done
    instructions: Mapped[str] = mapped_column(String(2000), default="")


class MonitorState(Base):
    """Memory of the AI monitor (reference, open event, running leaks), so a restart loses nothing."""
    __tablename__ = "monitor_state"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)   # network:district
    t0: Mapped[datetime] = mapped_column(DateTime)                   # time of step 0
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    open_alert: Mapped[int | None] = mapped_column(Integer, nullable=True)
    state: Mapped[bytes] = mapped_column(LargeBinary)


engine = create_engine(settings.database_url, pool_pre_ping=True,
                       connect_args={"check_same_thread": False} if settings.database_url.startswith("sqlite") else {})
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)
    if "aux" not in {c["name"] for c in inspect(engine).get_columns("readings")}:   # database made by an older version
        with engine.begin() as c:
            c.execute(text("ALTER TABLE readings ADD COLUMN aux JSON"))


def session() -> Session:
    return SessionLocal()


def as_dict(row) -> dict:
    out = {c.name: getattr(row, c.name) for c in row.__table__.columns}
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in out.items()}
