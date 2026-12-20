"""Configuration loader merging YAML files, .env / environment variables, and CLI overrides."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
RESULTS_DIR = PROJECT_ROOT / "results"
KEYS_FILE = PROJECT_ROOT / ".stress_keys.json"


def _load_dotenv_into_env(dotenv_path: Path | None = None) -> None:
    """Lightweight .env loader (does not overwrite existing environment variables)."""
    path = dotenv_path or (PROJECT_ROOT / ".env")
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


class LevelConfig(BaseModel):
    name: str
    description: str = ""
    target_tps: float = Field(gt=0)
    users: int = Field(ge=1)
    spawn_rate: float = Field(gt=0)
    duration_s: int = Field(ge=5)


class ChannelSLO(BaseModel):
    p95_ms: float = Field(gt=0)
    p99_ms: float = Field(gt=0)
    max_error_rate: float = Field(ge=0.0, le=1.0)


class SLOProfile(BaseModel):
    max_degraded_ratio: float = 0.01
    max_5xx_count: int = 0
    max_pgmq_age_recovery_s: float = 30.0
    max_recall_drop_pct: float = 2.0
    channels: dict[str, ChannelSLO] = Field(default_factory=dict)


class EnvironmentConfig(BaseModel):
    name: str = "local"
    target_url: str = "http://127.0.0.1:8000"
    slo_profile: str = "strict"
    allow_sut_tuning: bool = True
    allow_chaos: bool = False
    monitor_docker: bool = True
    monitor_postgres: bool = True
    validate_db: bool = True
    docker_containers: list[str] = Field(default_factory=list)
    pg_dsn: str = "postgresql://previtrace_admin:previtrace_admin_dev_only@localhost:5439/previtrace"
    pg_app_dsn: str = "postgresql://previtrace_app:previtrace_app_dev_only@localhost:5439/previtrace"
    previtrace_repo: str = "/home/franklin/PycharmProjects/PreviTrace"


class TenantCredential(BaseModel):
    tenant_id: str
    api_key: str
    analyst_email: str | None = None
    analyst_password: str | None = None


class SUTConfig(BaseModel):
    tag: str = "default"
    uvicorn_workers: int = 1
    db_pool_max_size: int = 8
    velocity_backend: str = "postgres"
    redis_url: str = "redis://localhost:6389/0"
    ml_timeout_ms: float = 50.0
    port: int = 8000


class MixConfig(BaseModel):
    name: str
    description: str = ""
    actors: dict[str, dict[str, Any]] = Field(default_factory=dict)
    fraud: dict[str, Any] = Field(default_factory=dict)
    population: dict[str, Any] = Field(default_factory=lambda: {"customers": 50000, "seed": 42})
    tenants: dict[str, Any] = Field(default_factory=lambda: {"count": 1, "distribution": "uniform"})


class ScenarioConfig(BaseModel):
    key: str = ""
    id: str
    name: str
    description: str = ""
    mix: str = "retail_normal"
    shape: str = "load"
    level: str = "L3"
    level_from: str | None = None
    level_to: str | None = None
    ramp_up_s: int = 20
    duration_s: int | None = None
    step_duration_s: int = 120
    start_tps: float = 10.0
    step_tps: float = 10.0
    max_tps: float = 500.0
    base_tps: float = 25.0
    spike_multiplier: float = 5.0
    base_duration_s: int = 90
    spike_duration_s: int = 90
    recovery_duration_s: int = 120
    stop_error_rate: float = 0.05
    stop_p99_ms: float = 1500.0
    slo_profile: str = "strict"
    override_actors: dict[str, dict[str, Any]] = Field(default_factory=dict)
    sut_config: dict[str, Any] | None = None
    sut_matrix: list[dict[str, Any]] | None = None
    chaos: dict[str, Any] | None = None
    validate_checks: list[str] = Field(default_factory=list, alias="validate")

    model_config = {"populate_by_name": True}


class RuntimePlan(BaseModel):
    """Fully resolved, serializable execution plan passed to Locust & monitors."""

    run_id: str
    scenario: ScenarioConfig
    env: EnvironmentConfig
    mix: MixConfig
    level: LevelConfig
    levels: dict[str, LevelConfig]
    slo: SLOProfile
    fraud_patterns: dict[str, Any]
    tenants: list[TenantCredential]
    results_dir: str
    tag: str = ""
    fraud_ratio_override: float | None = None
    target_tps_override: float | None = None
    users_override: int | None = None
    duration_override_s: int | None = None
    workers: int = 1


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def load_levels(config_dir: Path = CONFIG_DIR) -> dict[str, LevelConfig]:
    raw = _read_yaml(config_dir / "levels.yaml").get("levels", {})
    return {k: LevelConfig.model_validate(v) for k, v in raw.items()}


def load_slos(config_dir: Path = CONFIG_DIR) -> dict[str, SLOProfile]:
    raw = _read_yaml(config_dir / "slos.yaml").get("profiles", {})
    return {k: SLOProfile.model_validate(v) for k, v in raw.items()}


VALID_STEP_ACTIONS = (
    "card_auth",
    "atm_event",
    "digital_event",
    "verify_beneficiary",
    "telemetry_session",
    "onboarding",
    "cdc_ingest",
)


class FraudStepSpec(BaseModel):
    action: Literal[
        "card_auth",
        "atm_event",
        "digital_event",
        "verify_beneficiary",
        "telemetry_session",
        "onboarding",
        "cdc_ingest",
    ]
    channel: str | None = None
    event_type: str | None = None
    repeat: int | dict[str, int] = 1
    delay_s: float = Field(default=0.0, ge=0.0)
    occurred_at_offset_s: int | float | None = None
    occurred_at_step_s: int | float = 0
    occurred_at_local_hour: int | list[int] | dict[str, int] | None = None
    amount: float | int | list[float] | dict[str, float] | None = None
    country_code: str | None = None
    mcc: str | list[str] | None = None
    distinct_mccs: list[str] | None = None
    merchant_id: str | None = None
    ip_address: str | list[str] | None = None
    device_id: str | None = None
    session_id: str | None = None
    customer_id: str | None = None
    account_id: str | None = None
    customer_pool_max: int | None = None
    customer_segment: str | None = None
    pan_bin: str | None = None
    pan_last4_seq: bool = False
    beneficiary_bank_code: str | None = None
    beneficiary_account: str | None = None
    beneficiary_name: str | None = None
    force_beneficiary_mismatch: bool = False
    is_emulator: bool = False
    is_rooted: bool = False
    vpn_detected: bool | None = None
    external_scores: dict[str, Any] | None = None
    track: bool | Literal["last", "all", "none"] = True
    is_negative_control: bool = False
    expected_actions: list[str] | None = None
    expected_rule_ids: list[str] | None = None
    duplicate_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    extra_metadata: dict[str, Any] = Field(default_factory=dict)
    new_customer_per_iteration: bool = False
    new_beneficiary_per_iteration: bool = False
    rotate_device_ip: bool = False
    distinct_merchants: bool = False

    model_config = {"extra": "allow"}


class FraudPatternSpec(BaseModel):
    description: str = ""
    typology: str = "generic"
    channels: list[str] = Field(default_factory=list)
    difficulty: Literal["obvious", "stealth", "evasive", "negative_control"] = "obvious"
    rule_family: str = "generic"
    weight: float = Field(default=10.0, gt=0)
    is_negative_control: bool = False
    actor_scope: Literal[
        "single_customer",
        "multi_customer_same_device",
        "multi_customer_same_beneficiary",
        "fan_out_beneficiaries",
        "fan_in_account",
    ] = "single_customer"
    expected_actions: list[str] = Field(default_factory=lambda: ["REVIEW", "BLOCK", "CHALLENGE"])
    expected_rule_ids: list[str] = Field(default_factory=list)
    shared_vars: dict[str, Any] = Field(default_factory=dict)
    steps: list[FraudStepSpec] = Field(default_factory=list)

    model_config = {"extra": "allow"}


def validate_fraud_patterns_dict(raw_patterns: dict[str, Any]) -> dict[str, Any]:
    """Validate a raw patterns mapping against FraudPatternSpec and return normalized dicts."""
    if not isinstance(raw_patterns, dict):
        raise ValueError("'patterns' must be a YAML mapping.")
    validated: dict[str, Any] = {}
    for name, cfg in raw_patterns.items():
        if not isinstance(cfg, dict):
            raise ValueError(f"Fraud pattern '{name}' must be a mapping.")
        spec = FraudPatternSpec.model_validate(cfg)
        validated[str(name)] = spec.model_dump()
    return validated


def load_fraud_patterns(config_dir: Path = CONFIG_DIR) -> dict[str, Any]:
    raw: dict[str, Any] = {}
    main_file = config_dir / "fraud_patterns.yaml"
    if main_file.is_file():
        raw.update(_read_yaml(main_file).get("patterns", {}) or {})
    extra_dir = config_dir / "fraud_patterns"
    if extra_dir.is_dir():
        for yaml_file in sorted(extra_dir.glob("*.yaml")):
            raw.update(_read_yaml(yaml_file).get("patterns", {}) or {})
    return validate_fraud_patterns_dict(raw)


def load_environment(env_name: str, config_dir: Path = CONFIG_DIR) -> EnvironmentConfig:
    _load_dotenv_into_env()
    path = config_dir / "environments" / f"{env_name}.yaml"
    data = _read_yaml(path)
    cfg = EnvironmentConfig.model_validate(data)
    # Environment variable overrides
    if os.getenv("TARGET_URL"):
        cfg.target_url = os.environ["TARGET_URL"]
    if os.getenv("PREVITRACE_REPO"):
        cfg.previtrace_repo = os.environ["PREVITRACE_REPO"]
    if os.getenv("POSTGRES_HOST") or os.getenv("POSTGRES_PORT"):
        host = os.getenv("POSTGRES_HOST", "localhost")
        port = os.getenv("POSTGRES_PORT", "5439")
        db = os.getenv("POSTGRES_DB", "previtrace")
        user = os.getenv("POSTGRES_USER", "previtrace_admin")
        pw = os.getenv("POSTGRES_PASSWORD", "previtrace_admin_dev_only")
        app_user = os.getenv("POSTGRES_APP_USER", "previtrace_app")
        app_pw = os.getenv("POSTGRES_APP_PASSWORD", "previtrace_app_dev_only")
        cfg.pg_dsn = f"postgresql://{user}:{pw}@{host}:{port}/{db}"
        cfg.pg_app_dsn = f"postgresql://{app_user}:{app_pw}@{host}:{port}/{db}"
    return cfg


def load_mix(mix_name: str, config_dir: Path = CONFIG_DIR) -> MixConfig:
    path = config_dir / "mixes" / f"{mix_name}.yaml"
    return MixConfig.model_validate(_read_yaml(path))


def load_scenarios(config_dir: Path = CONFIG_DIR) -> dict[str, ScenarioConfig]:
    raw = _read_yaml(config_dir / "scenarios" / "catalog.yaml").get("scenarios", {})
    out: dict[str, ScenarioConfig] = {}
    for key, val in raw.items():
        sc = ScenarioConfig.model_validate({**val, "key": key})
        out[key] = sc
    return out


def resolve_scenario(identifier: str, config_dir: Path = CONFIG_DIR) -> ScenarioConfig:
    """Resolve scenario by key (S05_stress_step), short ID (S05), or path to custom YAML."""
    candidate_path = Path(identifier)
    if candidate_path.is_file():
        raw = _read_yaml(candidate_path)
        return ScenarioConfig.model_validate({**raw, "key": candidate_path.stem})

    catalog = load_scenarios(config_dir)
    if identifier in catalog:
        return catalog[identifier]
    upper = identifier.upper()
    for sc in catalog.values():
        if sc.id.upper() == upper or sc.key.upper().startswith(upper + "_"):
            return sc
    available = ", ".join(f"{sc.id} ({k})" for k, sc in catalog.items())
    raise KeyError(f"Unknown scenario '{identifier}'. Available: {available}")


def load_tenant_credentials(
    *,
    count: int = 1,
    env_name: str = "local",
    keys_file: Path = KEYS_FILE,
) -> list[TenantCredential]:
    """Load tenant credentials: env-specific variables (e.g. DEMO_API_KEY) for remote envs, or .stress_keys.json for local."""
    _load_dotenv_into_env()
    creds: list[TenantCredential] = []

    prefix = env_name.upper()
    env_key = os.getenv(f"{prefix}_API_KEY", "").strip()
    env_tid = os.getenv(f"{prefix}_TENANT_ID", "").strip()
    if env_key and env_tid:
        raw_tids = [t.strip() for t in env_tid.split(",") if t.strip()]
        raw_keys = [k.strip() for k in env_key.split(",") if k.strip()]
        for idx, tid in enumerate(raw_tids):
            key = raw_keys[idx] if idx < len(raw_keys) else raw_keys[0]
            creds.append(
                TenantCredential(
                    tenant_id=tid,
                    api_key=key,
                    analyst_email=os.getenv(f"{prefix}_ANALYST_EMAIL") or None,
                    analyst_password=os.getenv(f"{prefix}_ANALYST_PASSWORD") or None,
                )
            )
        return creds[: max(1, count)]

    if env_name == "local" and keys_file.is_file():
        data = json.loads(keys_file.read_text(encoding="utf-8"))
        for entry in data.get("tenants", []):
            creds.append(TenantCredential.model_validate(entry))

    if not creds:
        raw_tids = [t.strip() for t in os.getenv("STRESS_TENANT_IDS", "").split(",") if t.strip()]
        raw_keys = [k.strip() for k in os.getenv("STRESS_API_KEYS", "").split(",") if k.strip()]
        email = os.getenv("STRESS_ANALYST_EMAIL", "analyst@stress.previtrace.local")
        password = os.getenv("STRESS_ANALYST_PASSWORD", "StressQA#2026!Secure")
        if not raw_tids:
            raw_tids = ["00000000-0000-0000-0000-000000000011"]
        for idx, tid in enumerate(raw_tids):
            key = raw_keys[idx] if idx < len(raw_keys) else os.getenv("DECISION_API_KEY", "dev-api-key")
            creds.append(
                TenantCredential(
                    tenant_id=tid,
                    api_key=key,
                    analyst_email=email if idx == 0 else f"analyst-{idx + 1}@stress.previtrace.local",
                    analyst_password=password,
                )
            )

    return creds[: max(1, count)]
