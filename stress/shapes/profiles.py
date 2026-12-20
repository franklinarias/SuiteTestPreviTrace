"""Pure-function shape calculators and Locust LoadTestShape implementation."""

from __future__ import annotations

import math
from typing import Any

from locust import LoadTestShape

from stress.actors.base import SharedStressContext
from stress.settings import RuntimePlan

LEVEL_ORDER = ("L0", "L1", "L2", "L3", "L4", "L5", "L6", "L7")


def _level_slice(plan: RuntimePlan) -> list[float]:
    start = plan.scenario.level_from or "L1"
    end = plan.scenario.level_to or "L5"
    if start in LEVEL_ORDER and end in LEVEL_ORDER:
        i0 = LEVEL_ORDER.index(start)
        i1 = LEVEL_ORDER.index(end)
        keys = LEVEL_ORDER[i0 : i1 + 1] if i1 >= i0 else [start]
    else:
        keys = [start]
    return [plan.levels[k].target_tps for k in keys if k in plan.levels]


def compute_shape_target(
    plan: RuntimePlan,
    elapsed_s: float,
    *,
    per_user_rps: float,
    current_error_rate: float = 0.0,
    current_p99_ms: float = 0.0,
    total_requests: int = 0,
) -> tuple[int, float] | None:
    """Pure function returning (user_count, spawn_rate) at elapsed_s, or None to stop."""
    sc = plan.scenario
    shape = sc.shape.lower()
    base_tps = plan.target_tps_override or plan.level.target_tps
    duration_s = float(plan.duration_override_s or sc.duration_s or plan.level.duration_s)
    rate = max(0.05, per_user_rps)

    def _to_users(tps: float) -> tuple[int, float]:
        users = max(1, round(tps / rate))
        spawn = max(1.0, min(100.0, users / max(1.0, float(sc.ramp_up_s or 10)) * 2.0))
        return users, spawn

    if shape in ("smoke", "load", "soak"):
        if elapsed_s >= duration_s:
            return None
        ramp = max(1.0, float(sc.ramp_up_s))
        if shape != "smoke" and elapsed_s < ramp:
            frac = max(0.1, elapsed_s / ramp)
            return _to_users(base_tps * frac)
        return _to_users(base_tps)

    if shape == "stress_step":
        steps = _level_slice(plan)
        if not steps:
            steps = [base_tps]
        step_dur = max(10.0, float(sc.step_duration_s))
        idx = int(elapsed_s // step_dur)
        if idx >= len(steps):
            return None
        return _to_users(steps[idx])

    if shape == "spike":
        t_base = float(sc.base_duration_s)
        t_spike = float(sc.spike_duration_s)
        t_rec = float(sc.recovery_duration_s)
        total = t_base + t_spike + t_rec
        if elapsed_s >= total:
            return None
        spike_base = plan.target_tps_override or float(sc.base_tps)
        if elapsed_s < t_base:
            return _to_users(spike_base)
        if elapsed_s < t_base + t_spike:
            users, _ = _to_users(spike_base * float(sc.spike_multiplier))
            return users, max(10.0, users / 5.0)
        return _to_users(spike_base)

    if shape == "breakpoint":
        # Auto-stop once SLA collapses after warmup
        if elapsed_s >= 20.0 and total_requests >= 50:
            if current_error_rate > float(sc.stop_error_rate) or current_p99_ms > float(sc.stop_p99_ms):
                return None
        step_dur = max(10.0, float(sc.step_duration_s))
        step_idx = int(elapsed_s // step_dur)
        tps = float(sc.start_tps) + step_idx * float(sc.step_tps)
        if tps > float(sc.max_tps):
            return None
        return _to_users(tps)

    if shape == "diurnal":
        if elapsed_s >= duration_s:
            return None
        # Compressed 24h banking curve: valley at 03:00 (0.2x), lunch peak 12:00 (0.9x), evening peak 18:00 (1.0x)
        hour = (elapsed_s / max(1.0, duration_s)) * 24.0
        lunch = math.exp(-0.5 * ((hour - 12.0) / 3.0) ** 2)
        evening = math.exp(-0.5 * ((hour - 18.0) / 2.5) ** 2)
        factor = 0.20 + 0.65 * lunch + 0.80 * evening
        factor = min(1.0, max(0.20, factor))
        return _to_users(base_tps * factor)

    if shape == "wave":
        if elapsed_s >= duration_s:
            return None
        cycles = 3.0
        angle = 2.0 * math.pi * cycles * (elapsed_s / max(1.0, duration_s))
        factor = 0.6 + 0.4 * math.sin(angle)
        return _to_users(base_tps * factor)

    # Fallback: constant load
    if elapsed_s >= duration_s:
        return None
    return _to_users(base_tps)


class DynamicPreviTraceShape(LoadTestShape):
    """Locust LoadTestShape driven dynamically by RuntimePlan."""

    def tick(self) -> tuple[int, float] | None:
        ctx = SharedStressContext.get()
        elapsed = self.get_run_time()
        err_rate = 0.0
        p99_ms = 0.0
        total_reqs = 0
        runner: Any = getattr(self, "runner", None)
        if runner is not None and getattr(runner, "stats", None) is not None:
            total = runner.stats.total
            total_reqs = int(total.num_requests)
            err_rate = float(total.fail_ratio)
            if total_reqs > 0:
                p99_ms = float(total.get_response_time_percentile(0.99) or 0.0)
        return compute_shape_target(
            ctx.plan,
            elapsed,
            per_user_rps=ctx.per_user_rps,
            current_error_rate=err_rate,
            current_p99_ms=p99_ms,
            total_requests=total_reqs,
        )
