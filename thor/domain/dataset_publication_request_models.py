"""0152 durable Dataset publication request replay record."""
from datetime import datetime
from sqlalchemy import CheckConstraint, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, validates
from thor.domain.models import Base, now

_SENSITIVE = ("secret", "token", "password", "credential", "api_key",
              "access_key", "authorization")
_HEX = frozenset("0123456789abcdef")


def _identity(value: object, *, limit: int = 128) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ValueError("dataset publication request identity is invalid")
    lowered = value.lower()
    if ("://" in value or "@" in value or "\\" in value or
            any(ord(char) < 32 or ord(char) == 127 for char in value) or
            any(marker in lowered for marker in _SENSITIVE)):
        raise ValueError("dataset publication request identity is invalid")
    return value


def _sha256(value: object) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(char not in _HEX for char in value):
        raise ValueError("dataset publication request hash is invalid")
    return value

class DatasetPublicationRequestRecord(Base):
    __tablename__ = "dataset_publication_requests"
    __table_args__ = (
        CheckConstraint("env IN ('sim','prod')", name="ck_dataset_pub_request_env"),
        CheckConstraint("version >= 1", name="ck_dataset_pub_request_version_positive"),
        CheckConstraint("length(fingerprint) = 64", name="ck_dataset_pub_request_fingerprint_length"),
        CheckConstraint("status IN ('partial','completed')", name="ck_dataset_pub_request_status"),
        CheckConstraint(
            "(status = 'partial' AND receipt_json IS NULL AND completed_at IS NULL) OR "
            "(status = 'completed' AND receipt_json IS NOT NULL AND completed_at IS NOT NULL)",
            name="ck_dataset_pub_request_completion_shape"),
    )
    request_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    env: Mapped[str] = mapped_column(String(8), nullable=False)
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="partial")
    receipt_json: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now, onupdate=now)

    @validates("request_id", "tenant_id", "dataset_id", "actor_id")
    def _validate_identity(self, _key: str, value: object) -> str:
        return _identity(value)

    @validates("fingerprint")
    def _validate_fingerprint(self, _key: str, value: object) -> str:
        return _sha256(value)

    @validates("version")
    def _validate_version(self, _key: str, value: object) -> int:
        if type(value) is not int or value < 1:
            raise ValueError("dataset publication request version is invalid")
        return value
