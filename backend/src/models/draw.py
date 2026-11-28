from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class DestructiveDraw(Base):
    """One destructive-testing draw per approved run (run_id is unique).

    The plan is fixed at creation: concurrent opens only ever see the first
    plan, and retries never resample.  ``status`` moves from ``drawn`` to
    ``confirmed`` after the workshop confirms the two pieces were taken.
    """

    __tablename__ = 'destructive_draws'

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), unique=True, index=True)
    requested_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey('accounts.id'), nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    plan: Mapped[dict] = mapped_column(JSON)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))
    confirmed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
