"""Pydantic request and response schemas for the PreviTrace Stress Suite Web API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class RunRequest(BaseModel):
    scenario: str = "S01"
    env: str = "local"
    level: str | None = None
    level_from: str | None = None
    level_to: str | None = None
    tps: float | None = Field(default=None, gt=0)
    users: int | None = Field(default=None, ge=1)
    duration: int | None = Field(default=None, ge=1)
    step_duration: int | None = Field(default=None, ge=5)
    fraud_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    tenants: int | None = Field(default=None, ge=1, le=50)
    workers: int = Field(default=1, ge=1, le=64)
    slo_profile: str | None = None
    manage_sut: bool = False
    sut_workers: int | None = Field(default=None, ge=1, le=16)
    sut_pool: int | None = Field(default=None, ge=1, le=128)
    velocity_backend: str | None = None
    ml_timeout_ms: float | None = Field(default=None, gt=0)
    tag: str = ""
    allow_prod: bool = False
    confirm_tenant: str | None = None
    target_url_override: str | None = None


class SeedRequest(BaseModel):
    env: str = "local"
    tenants: int = Field(default=3, ge=1, le=10)
    history_events: int = Field(default=2000, ge=0, le=50000)


class ConfigUpdateRequest(BaseModel):
    content: str


class ConfigValidateRequest(BaseModel):
    path: str = ""
    content: str


class CredentialsUpdateRequest(BaseModel):
    demo_tenant_id: str | None = None
    demo_api_key: str | None = None
    target_url: str | None = None


class AuthLoginRequest(BaseModel):
    token: str = Field(min_length=1)
