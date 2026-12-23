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
    status: Mapped[str] = mapped_column(String(16), default="assigned")  # assigned|en_route|on_site|done
    instructions: Mapped[str] = mapped_column(String(2000), default="")


class Team(Base):
    """A field team that can be sent to a leak."""
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    leader: Mapped[str] = mapped_column(String(64), default="")
    phone: Mapped[str] = mapped_column(String(32), default="")
    vehicle: Mapped[str] = mapped_column(String(64), default="")
    base_lat: Mapped[float] = mapped_column(Float)
    base_lon: Mapped[float] = mapped_column(Float)
    base_label: Mapped[str] = mapped_column(String(64), default="")


class MissionEvent(Base):
    """Timeline of a work order in the field: assigned, en route, on site, done, SMS sent."""
    __tablename__ = "mission_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_order_id: Mapped[int] = mapped_column(ForeignKey("work_orders.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    kind: Mapped[str] = mapped_column(String(24))
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str] = mapped_column(String(500), default="")


class Resident(Base):
    """A water subscriber who can be warned by SMS (imported from the utility's customer file)."""
    __tablename__ = "residents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    node: Mapped[str] = mapped_column(String(32), index=True)     # network node the address is fed from
    phone: Mapped[str] = mapped_column(String(32))
    lang: Mapped[str] = mapped_column(String(8), default="ar")    # ar | en | both
    name: Mapped[str] = mapped_column(String(64), default="")
    demo: Mapped[int] = mapped_column(Integer, default=0)         # 1 = fictional subscriber: never sent for real


class ResidentNotice(Base):
    """One SMS campaign to the residents of a leak zone."""
    __tablename__ = "resident_notices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id"), index=True)
    work_order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    channel: Mapped[str] = mapped_column(String(16))
    recipients: Mapped[int] = mapped_column(Integer)
    sent: Mapped[int] = mapped_column(Integer)
    text_ar: Mapped[str] = mapped_column(String(1000), default="")
    text_en: Mapped[str] = mapped_column(String(1000), default="")
    nodes: Mapped[list] = mapped_column(JSON, default=list)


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
