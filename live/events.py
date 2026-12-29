"""A utility's demand-response events: an OpenADR-style stand-in, NOT an OpenADR implementation and not certified as one.

An event is a load limit or a request to shed ordinary lanes over a stretch of the (simulated) clock. The control loop reads the
events in force at each step and applies them as a constraint; repeated event IDs are ignored."""
from __future__ import annotations

import math
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class DemandEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(..., pattern=r"^[A-Za-z0-9._-]{1,64}$")
    start: datetime
    duration_min: int = Field(..., ge=1, le=1440, strict=True)
    load_limit_kw: float | None = Field(None, gt=0)
    shed_lanes: int | None = Field(None, ge=1, le=4, strict=True)

    @field_validator("start")
    @classmethod
    def aware(cls, v):
        if v.tzinfo is None:
            raise ValueError("start needs a time zone")
        return v

    @model_validator(mode="after")
    def one_request(self):
        if (self.load_limit_kw is None) == (self.shed_lanes is None):
            raise ValueError("give exactly one of load_limit_kw and shed_lanes")
        if self.load_limit_kw is not None and not math.isfinite(self.load_limit_kw):
            raise ValueError("load_limit_kw must be finite")
        return self


def store(conn, dt_id: str, event: DemandEvent, received_by: str) -> bool:
    """True if the event is new; False if this event ID was already received (the first one stands)."""
    return conn.execute(
        "insert into dr_events(event_id,dt_id,start_ts,duration_min,load_limit_kw,shed_lanes,received_by) values (%s,%s,%s,%s,%s,%s,%s) "
        "on conflict (event_id) do nothing returning event_id",
        (event.event_id, dt_id, event.start, event.duration_min, event.load_limit_kw, event.shed_lanes, received_by)).fetchone() is not None
