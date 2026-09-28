"""Version one value DTOs for registered signal-owner HTTP observation reads."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import (AwareDatetime, BaseModel, ConfigDict, Field, StrictBool,
                      StrictInt, StrictStr, field_validator, model_validator)

OBSERVE = "signals.observe.v1"
DELIVER = "outcomes.deliver.v1"
SIGNAL_NAMES = ("commerce.order.refunded_cents", "commerce.order.cancel_count",
                "commerce.pricing.change_count")
Name = Annotated[StrictStr, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]
EventId = Annotated[StrictStr, Field(min_length=1, max_length=36)]


def utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


class SignalScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: Name
    env: Literal["sim", "prod"]
    application_id: Name


class VersionedScope(SignalScope):
    schema_version: Literal[1]

    @field_validator("schema_version", mode="before")
    @classmethod
    def exact_version(cls, value):
        if type(value) is not int or value != 1:
            raise ValueError("unsupported signal schema")
        return value


class ObservationRequest(VersionedScope):
    source_id: Name
    after_published_at: AwareDatetime | None = None
    after_id: Annotated[StrictStr, Field(max_length=36)] = ""
    limit: Annotated[StrictInt, Field(ge=1, le=500)] = 500

    @model_validator(mode="after")
    def complete_cursor(self):
        if bool(self.after_published_at) != bool(self.after_id):
            raise ValueError("cursor timestamp and event ID must be supplied together")
        return self


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RefundPayload(_Payload):
    order_id: Annotated[StrictStr, Field(min_length=1, max_length=64)]
    refunded_cents: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]


class CancelPayload(_Payload):
    order_id: Annotated[StrictStr, Field(min_length=1, max_length=64)]


class PricePayload(_Payload):
    product_id: Annotated[StrictStr, Field(min_length=1, max_length=64)]


class ObservationEvent(VersionedScope):
    id: EventId
    event_type: Literal["order.refunded", "order.cancelled", "price.changed"]
    occurred_at: AwareDatetime
    published_at: AwareDatetime
    payload: dict

    @model_validator(mode="after")
    def valid_payload(self):
        model = {"order.refunded": RefundPayload, "order.cancelled": CancelPayload,
                 "price.changed": PricePayload}[self.event_type]
        model.model_validate(self.payload)
        if self.occurred_at > self.published_at:
            raise ValueError("event occurred after publication")
        return self


class ObservationBatch(VersionedScope):
    source_id: Name
    events: Annotated[list[ObservationEvent], Field(max_length=500)]
    has_more: StrictBool
    next_published_at: AwareDatetime | None
    next_id: Annotated[StrictStr, Field(max_length=36)]
    observed_at: AwareDatetime

    def validate_request(self, request: ObservationRequest) -> None:
        for key in ("tenant_id", "env", "application_id", "source_id", "schema_version"):
            if getattr(self, key) != getattr(request, key):
                raise ValueError("observation batch scope mismatch")
        if len(self.events) > request.limit or (self.has_more and not self.events):
            raise ValueError("invalid observation page size")
        cursor = (utc_naive(request.after_published_at) if request.after_published_at else datetime.min,
                  request.after_id)
        for item in self.events:
            for key in ("tenant_id", "env", "application_id", "schema_version"):
                if getattr(item, key) != getattr(request, key):
                    raise ValueError("observation event scope mismatch")
            position = (utc_naive(item.published_at), item.id)
            if position <= cursor or item.published_at > self.observed_at:
                raise ValueError("nonmonotonic or future observation")
            cursor = position
        expected = ((self.events[-1].published_at, self.events[-1].id) if self.events else
                    (request.after_published_at, request.after_id))
        if (self.next_published_at, self.next_id) != expected:
            raise ValueError("observation cursor does not match page")
