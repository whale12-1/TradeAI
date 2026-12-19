"""SQLAlchemy 2.0 SQLite operational and paper-trading storage."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Engine,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)
from sqlalchemy.types import TypeDecorator


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(UTC)


class ExactDecimal(TypeDecorator[Decimal]):
    """Store Decimal values as plain decimal strings to avoid SQLite float drift."""

    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if isinstance(value, bool | float):
            raise TypeError(
                f"ExactDecimal requires Decimal, int, or str; got {type(value).__name__}"
            )
        if isinstance(value, Decimal):
            dec = value
        elif isinstance(value, int | str):
            try:
                dec = Decimal(str(value))
            except InvalidOperation as exc:
                raise ValueError(f"Invalid decimal value: {value!r}") from exc
        else:
            raise TypeError(
                f"ExactDecimal requires Decimal, int, or str; got {type(value).__name__}"
            )
        if not dec.is_finite():
            raise ValueError(f"ExactDecimal requires a finite Decimal; got {dec!r}")
        return format(dec, "f")

    def process_result_value(self, value: Any, dialect: Dialect) -> Decimal | None:
        if value is None:
            return None
        return Decimal(str(value))


class Base(DeclarativeBase):
    """Declarative base for operational SQLite tables."""


class PaperAccount(Base):
    """Virtual paper-trading account state."""

    __tablename__ = "paper_accounts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="RUB")
    cash_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    initial_cash_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    commission_rate_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("0.05"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    positions: Mapped[list[PaperPosition]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
    trades: Mapped[list[PaperTrade]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )


class PaperPosition(Base):
    """Open position inside a paper account."""

    __tablename__ = "paper_positions"
    __table_args__ = (
        UniqueConstraint("account_id", "ticker", name="uq_paper_positions_account_ticker"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("paper_accounts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    lot_size: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    avg_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    account: Mapped[PaperAccount] = relationship(back_populates="positions")


class PaperTrade(Base):
    """Executed paper trade record."""

    __tablename__ = "paper_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("paper_accounts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    commission_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    account: Mapped[PaperAccount] = relationship(back_populates="trades")


class RiskSetting(Base):
    """Global risk limits and kill-switch state."""

    __tablename__ = "risk_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trading_halted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    max_position_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("25.00"),
    )
    max_daily_loss_rub: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("50000.00"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class BrokerProfile(Base):
    """Broker mode metadata. Stores DPAPI vault key references only, never raw tokens."""

    __tablename__ = "broker_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    token_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


def create_sqlite_engine(db_path: Path) -> Engine:
    """Create a SQLAlchemy engine configured for SQLite with WAL and foreign keys."""
    is_memory = str(db_path) == ":memory:"
    if is_memory:
        url = "sqlite:///:memory:"
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{db_path.resolve().as_posix()}"

    engine = create_engine(
        url,
        future=True,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
        finally:
            cursor.close()

    return engine


def init_sqlite_db(engine: Engine) -> None:
    """Create all operational SQLite tables if they do not exist."""
    Base.metadata.create_all(engine)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a configured SQLAlchemy session factory."""
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
