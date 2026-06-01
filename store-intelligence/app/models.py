"""
Pydantic v2 schemas for request/response validation.
"""
from __future__ import annotations
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator, model_validator


VALID_EVENT_TYPES = {
    "ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT",
    "ZONE_DWELL", "BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON", "REENTRY",
}


class EventMetadata(BaseModel):
    queue_depth: Optional[int] = None
    sku_zone:    Optional[str] = None
    session_seq: Optional[int] = None
    model_config = {"extra": "allow"}


class EventIn(BaseModel):
    event_id:   str
    store_id:   str
    camera_id:  str
    visitor_id: str
    event_type: str
    timestamp:  str
    zone_id:    Optional[str] = None
    dwell_ms:   int = Field(default=0, ge=0)
    is_staff:   bool = False
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    metadata:   EventMetadata = Field(default_factory=EventMetadata)

    @field_validator("event_type")
    @classmethod
    def check_event_type(cls, v: str) -> str:
        if v not in VALID_EVENT_TYPES:
            raise ValueError(f"Unknown event_type: {v}")
        return v

    @field_validator("timestamp")
    @classmethod
    def check_timestamp(cls, v: str) -> str:
        # Accept ISO-8601 with or without trailing Z
        try:
            datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"Invalid timestamp: {v}")
        return v


class IngestRequest(BaseModel):
    events: List[EventIn] = Field(..., max_length=500)


class IngestResponse(BaseModel):
    accepted:  int
    rejected:  int
    duplicate: int
    errors:    List[Dict[str, Any]] = []


# ---- Metrics -------------------------------------------------------

class ZoneDwell(BaseModel):
    zone_id:    str
    avg_dwell_ms: float
    visit_count:  int


class StoreMetrics(BaseModel):
    store_id:          str
    window_start:      str
    window_end:        str
    unique_visitors:   int
    conversion_rate:   float
    avg_dwell_per_zone: List[ZoneDwell]
    queue_depth:       int
    abandonment_rate:  float


# ---- Funnel --------------------------------------------------------

class FunnelStage(BaseModel):
    stage:       str
    count:       int
    drop_off_pct: float


class StoreFunnel(BaseModel):
    store_id: str
    stages:   List[FunnelStage]


# ---- Heatmap -------------------------------------------------------

class HeatmapZone(BaseModel):
    zone_id:          str
    visit_count:      int
    avg_dwell_ms:     float
    normalised_score: float


class StoreHeatmap(BaseModel):
    store_id:         str
    zones:            List[HeatmapZone]
    data_confidence:  bool   # False if < 20 sessions


# ---- Anomalies -----------------------------------------------------

class Anomaly(BaseModel):
    anomaly_id:       str
    anomaly_type:     str
    severity:         str   # INFO | WARN | CRITICAL
    description:      str
    suggested_action: str
    detected_at:      str
    metadata:         Dict[str, Any] = {}


class StoreAnomalies(BaseModel):
    store_id:  str
    anomalies: List[Anomaly]


# ---- Health --------------------------------------------------------

class StoreFeedStatus(BaseModel):
    store_id:          str
    last_event_at:     Optional[str]
    lag_seconds:       Optional[float]
    status:            str   # OK | STALE_FEED | NO_DATA


class HealthResponse(BaseModel):
    status:     str
    db_healthy: bool
    stores:     List[StoreFeedStatus]
    checked_at: str
