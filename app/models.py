from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Venue(Base):
    __tablename__ = "venues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    venue_ref: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    franchise: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(255), index=True)
    normalized_name: Mapped[str] = mapped_column(String(255), index=True)
    town: Mapped[str | None] = mapped_column(String(255), nullable=True)
    county: Mapped[str | None] = mapped_column(String(255), nullable=True)
    postcode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False)
    last_refresh_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_refresh_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    normalized_name: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AppCache(Base):
    __tablename__ = "app_cache"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_venues: Mapped[int] = mapped_column(Integer, default=0)
    processed_venues: Mapped[int] = mapped_column(Integer, default=0)
    succeeded_venues: Mapped[int] = mapped_column(Integer, default=0)
    skipped_venues: Mapped[int] = mapped_column(Integer, default=0)
    rankings_count: Mapped[int] = mapped_column(Integer, default=0)
    current_venue_ref: Mapped[int | None] = mapped_column(Integer, nullable=True)
    current_venue_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    venue_prices: Mapped[list["VenueProductPrice"]] = relationship(
        back_populates="ingestion_run", cascade="all, delete-orphan"
    )
    rankings: Mapped[list["VenueRanking"]] = relationship(
        back_populates="ingestion_run", cascade="all, delete-orphan"
    )


class VenueProductPrice(Base):
    __tablename__ = "venue_product_prices"
    __table_args__ = (
        UniqueConstraint(
            "ingestion_run_id", "venue_id", "product_id", name="uq_run_venue_product"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ingestion_run_id: Mapped[int] = mapped_column(ForeignKey("ingestion_runs.id"))
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    source_product_id: Mapped[int] = mapped_column(BigInteger)
    source_product_name: Mapped[str] = mapped_column(String(255))
    price_gbp: Mapped[float] = mapped_column(Float)
    units: Mapped[float | None] = mapped_column(Float, nullable=True)
    portion: Mapped[str] = mapped_column(String(50))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    ingestion_run: Mapped[IngestionRun] = relationship(back_populates="venue_prices")
    venue: Mapped[Venue] = relationship()
    product: Mapped[Product] = relationship()


class VenueRanking(Base):
    __tablename__ = "venue_rankings"
    __table_args__ = (
        UniqueConstraint("ingestion_run_id", "venue_id", name="uq_run_venue_ranking"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ingestion_run_id: Mapped[int] = mapped_column(ForeignKey("ingestion_runs.id"))
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"), index=True)
    comparable_pints_count: Mapped[int] = mapped_column(Integer)
    average_price_gbp: Mapped[float] = mapped_column(Float)
    rank_position: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    ingestion_run: Mapped[IngestionRun] = relationship(back_populates="rankings")
    venue: Mapped[Venue] = relationship()
