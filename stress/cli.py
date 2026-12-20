"""Main CLI (`stressctl`) for seeding, running scenarios, SUT tuning, reporting, and comparison."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.markup import escape as rich_escape
from rich.table import Table

from stress.monitor import TelemetryMonitorSuite
from stress.report import compare_runs, evaluate_run, render_html_report
from stress.safety import assert_target_is_safe, check_target_health
from stress.seeder import DEFAULT_STRESS_TENANTS, cleanup_stress_tenant, seed_stress_environment
from stress.settings import (
    PROJECT_ROOT,
    RESULTS_DIR,
    RuntimePlan,
    SUTConfig,
    load_environment,
    load_fraud_patterns,
    load_levels,
    load_mix,
    load_scenarios,
    load_slos,
    load_tenant_credentials,
    resolve_scenario,
)
from stress.sut_tuner import ManagedPreviTraceSUT, run_chaos_schedule
from stress.validate import run_all_validators

app = typer.Typer(
    name="stressctl",
    help="Suite parametrizable de pruebas de estrés bancario para PreviTrace.",
    no_args_is_help=True,
)
console = Console()


@app.command("list-scenarios")
def list_scenarios() -> None:
    """Lista los escenarios de estrés configurados en config/scenarios/catalog.yaml."""
    scenarios = load_scenarios()
    table = Table(title="Escenarios de Estrés PreviTrace")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Key", style="bold")
    table.add_column("Mix")
    table.add_column("Shape")
    table.add_column("Nivel")
    table.add_column("Descripción")
    for key, sc in scenarios.items():
        lvl = f"{sc.level_from}->{sc.level_to}" if sc.level_from else sc.level
        table.add_row(sc.id, key, sc.mix, sc.shape, lvl, sc.description)
    console.print(table)


@app.command("list-levels")
def list_levels() -> None:
    """Lista los niveles de carga (L0..L7) configurados en config/levels.yaml."""
    levels = load_levels()
    table = Table(title="Niveles de Carga (Meta Pico = 30 TPS)")
    table.add_column("Nivel", style="cyan")
    table.add_column("Nombre", style="bold")
    table.add_column("Target TPS", justify="right")
    table.add_column("Usuarios", justify="right")
    table.add_column("Duración (s)", justify="right")
    table.add_column("Descripción")
    for k, lv in levels.items():
        table.add_row(k, lv.name, str(lv.target_tps), str(lv.users), str(lv.duration_s), lv.description)
    console.print(table)


@app.command("seed")
def seed(
    env: str = typer.Option("local", "--env", help="Entorno (local, pilot)"),
    tenants: int = typer.Option(3, "--tenants", min=1, max=10, help="Número de tenants QA a sembrar"),
    history_events: int = typer.Option(2000, "--history-events", min=0, help="Eventos históricos de warmup por tenant"),
    allow_prod: bool = typer.Option(False, "--allow-prod", help="Permitir sembrar contra host no local"),
    confirm_tenant: str | None = typer.Option(None, "--confirm-tenant", help="UUID requerido si --allow-prod"),
) -> None:
    """Siembra tenants QA, usuarios Maker-Checker, API keys M2M, reglas multicanal, listas y warmup histórico."""
    env_cfg = load_environment(env)
    tids = [f"00000000-0000-0000-0000-0000000000{11 + i:02d}" for i in range(tenants)]
    if tenants <= len(DEFAULT_STRESS_TENANTS):
        tids = list(DEFAULT_STRESS_TENANTS[:tenants])
    assert_target_is_safe(
        env_cfg.target_url,
        allow_prod=allow_prod,
        confirm_tenant=confirm_tenant,
        tenant_ids=tids,
    )
    console.print(f"[bold cyan]Sembrando {len(tids)} tenant(s) de estrés (history_events={history_events})...[/]")
    creds = asyncio.run(
        seed_stress_environment(
            env_cfg=env_cfg,
            tenant_ids=tids,
            history_events=history_events,
        )
    )
    table = Table(title="Tenants Sembrados (credenciales guardadas en .stress_keys.json)")
    table.add_column("Tenant ID", style="cyan")
    table.add_column("Analyst Email")
    table.add_column("API Key Prefix")
    for c in creds:
        table.add_row(c.tenant_id, c.analyst_email or "—", c.api_key[:18] + "…")
    console.print(table)


def _run_locust_process(
    *,
    plan: RuntimePlan,
    plan_file: Path,
    results_dir: Path,
    workers: int,
) -> int:
    locustfile = PROJECT_ROOT / "locustfiles" / "main.py"
    env = os.environ.copy()
    env["STRESS_PLAN_PATH"] = str(plan_file)
    csv_prefix = str(results_dir / "locust")

    base_cmd = [
        sys.executable,
        "-m",
        "locust",
        "-f",
        str(locustfile),
        "--headless",
        "--host",
        plan.env.target_url,
        "--csv",
        csv_prefix,
        "--csv-full-history",
        "--only-summary",
    ]

    if workers <= 1:
        proc = subprocess.run(base_cmd, env=env, cwd=str(PROJECT_ROOT), check=False)
        return proc.returncode

    # Distributed local master + N workers
    master_cmd = [*base_cmd, "--master", "--expect-workers", str(workers)]
    worker_procs: list[subprocess.Popen[bytes]] = []
    master_proc = subprocess.Popen(master_cmd, env=env, cwd=str(PROJECT_ROOT))
    try:
        for _ in range(workers):
            w_cmd = [
                sys.executable,
                "-m",
                "locust",
                "-f",
                str(locustfile),
                "--worker",
                "--master-host",
                "127.0.0.1",
            ]
            worker_procs.append(subprocess.Popen(w_cmd, env=env, cwd=str(PROJECT_ROOT)))
        return master_proc.wait()
    finally:
        for wp in worker_procs:
            if wp.poll() is None:
                wp.terminate()
        for wp in worker_procs:
            try:
                wp.wait(timeout=5)
            except Exception:
                wp.kill()


async def _execute_single_run(
    *,
    plan: RuntimePlan,
    results_dir: Path,
    sut_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    results_dir.mkdir(parents=True, exist_ok=True)
    plan_file = results_dir / "plan.json"
    plan_file.write_text(plan.model_dump_json(indent=2), encoding="utf-8")

    monitor = TelemetryMonitorSuite(
        env_cfg=plan.env,
        results_dir=results_dir,
        primary_tenant=plan.tenants[0] if plan.tenants else None,
    )
    run_started_iso = datetime.now(UTC).isoformat()
    await monitor.start()

    chaos_task: asyncio.Task[list[dict[str, Any]]] | None = None
    if plan.scenario.chaos and plan.scenario.chaos.get("enabled") and plan.env.allow_chaos:
        chaos_task = asyncio.create_task(run_chaos_schedule(plan.scenario.chaos))

    try:
        await asyncio.to_thread(
            _run_locust_process,
            plan=plan,
            plan_file=plan_file,
            results_dir=results_dir,
            workers=plan.workers,
        )
    finally:
        chaos_events: list[dict[str, Any]] = []
        if chaos_task is not None:
            if not chaos_task.done():
                chaos_task.cancel()
            try:
                chaos_events = await chaos_task
            except asyncio.CancelledError:
                pass
        await monitor.stop()

    validators = await run_all_validators(
        checks=plan.scenario.validate_checks,
        env_cfg=plan.env,
        tenants=plan.tenants,
        results_dir=results_dir,
        run_started_iso=run_started_iso,
    )
    summary = evaluate_run(
        plan=plan,
        results_dir=results_dir,
        validators=validators,
        sut_info=sut_info,
        chaos_events=chaos_events,
    )
    render_html_report(summary, results_dir / "report.html")
    return summary


def _print_summary(summary: dict[str, Any], results_dir: Path) -> None:
    status_style = "bold green" if summary["overall_passed"] else "bold red"
    console.print(
        f"\n[{status_style}]RESULTADO: {summary['overall_status']}[/] — "
        f"{summary['scenario']['id']} ({summary['scenario']['name']}) | "
        f"TPS={summary['aggregate'].get('rps', 0)} | "
        f"p99={summary['aggregate'].get('p99_ms', 0)}ms | "
        f"Reqs={summary['aggregate'].get('requests', 0)}"
    )
    table = Table(title="Resumen por Canal")
    table.add_column("Canal", style="cyan")
    table.add_column("Reqs", justify="right")
    table.add_column("RPS", justify="right")
    table.add_column("p95 ms", justify="right")
    table.add_column("p99 ms", justify="right")
    table.add_column("SLO p99", justify="right")
    table.add_column("Err %", justify="right")
    table.add_column("Estado")
    for ch in summary["channels"]:
        st = "[green]PASS[/]" if ch["passed"] else "[red]FAIL[/]"
        table.add_row(
            rich_escape(ch["channel"]),
            str(ch["requests"]),
            str(ch["rps"]),
            str(ch["p95_ms"]),
            str(ch["p99_ms"]),
            str(ch["slo_p99_ms"] or "—"),
            f"{ch['error_rate'] * 100:.2f}%",
            st,
        )
    console.print(table)
    console.print(f"Reporte HTML: [bold]{results_dir / 'report.html'}[/]")
    console.print(f"Resumen JSON: [bold]{results_dir / 'summary.json'}[/]")


@app.command("run")
def run_scenario(
    scenario: str = typer.Option("S01", "--scenario", "-s", help="ID (S01..S17), key o ruta a YAML"),
    env: str = typer.Option("local", "--env", help="Entorno (local, pilot)"),
    level: str | None = typer.Option(None, "--level", help="Sobrescribe nivel (L0..L7)"),
    level_from: str | None = typer.Option(None, "--level-from", help="Nivel inicial para stress_step"),
    level_to: str | None = typer.Option(None, "--level-to", help="Nivel final para stress_step"),
    tps: float | None = typer.Option(None, "--tps", help="Sobrescribe target TPS exacto"),
    users: int | None = typer.Option(None, "--users", help="Sobrescribe número de usuarios"),
    duration: int | None = typer.Option(None, "--duration", help="Sobrescribe duración total en segundos"),
    step_duration: int | None = typer.Option(None, "--step-duration", help="Duración por escalón en segundos"),
    fraud_ratio: float | None = typer.Option(None, "--fraud-ratio", help="Sobrescribe tasa de fraude (0.0-1.0)"),
    tenants: int | None = typer.Option(None, "--tenants", help="Número de tenants activos"),
    workers: int = typer.Option(1, "--workers", min=1, help="Workers Locust locales (1=standalone, >1=distribuido)"),
    slo_profile: str | None = typer.Option(None, "--slo-profile", help="Perfil SLO (strict, pilot, dev)"),
    manage_sut: bool = typer.Option(False, "--manage-sut", help="Lanza y configura PreviTrace localmente con parámetros SUT"),
    sut_workers: int | None = typer.Option(None, "--sut-workers", help="Uvicorn workers para PreviTrace (con --manage-sut)"),
    sut_pool: int | None = typer.Option(None, "--sut-pool", help="asyncpg pool max_size (con --manage-sut)"),
    velocity_backend: str | None = typer.Option(None, "--velocity-backend", help="postgres o redis (con --manage-sut)"),
    ml_timeout_ms: float | None = typer.Option(None, "--ml-timeout-ms", help="ML_TIMEOUT_MS (con --manage-sut)"),
    tag: str = typer.Option("", "--tag", help="Etiqueta para identificar el run"),
    allow_prod: bool = typer.Option(False, "--allow-prod", help="Permitir ejecutar contra host no local"),
    confirm_tenant: str | None = typer.Option(None, "--confirm-tenant", help="UUID requerido si --allow-prod"),
) -> None:
    """Ejecuta un escenario de estrés completo con monitoreo CSV, validadores y reporte HTML/JSON."""
    sc = resolve_scenario(scenario)
    if level_from:
        sc.level_from = level_from
    if level_to:
        sc.level_to = level_to
    if step_duration:
        sc.step_duration_s = step_duration

    env_cfg = load_environment(env)
    levels = load_levels()
    chosen_level_key = level or sc.level
    if chosen_level_key not in levels:
        raise typer.BadParameter(f"Unknown level '{chosen_level_key}'. Available: {list(levels)}")
    lvl = levels[chosen_level_key]

    mix = load_mix(sc.mix)
    slos = load_slos()
    chosen_slo = slo_profile or sc.slo_profile or env_cfg.slo_profile
    slo = slos[chosen_slo]
    fraud_patterns = load_fraud_patterns()

    tenant_count = tenants or int(mix.tenants.get("count", 1))
    creds = load_tenant_credentials(count=tenant_count, env_name=env)
    assert_target_is_safe(
        env_cfg.target_url,
        allow_prod=allow_prod,
        confirm_tenant=confirm_tenant,
        tenant_ids=[c.tenant_id for c in creds],
    )

    # Determine whether we run a SUT tuning matrix (S14/S17) or a single run
    matrix_items: list[dict[str, Any] | None]
    if sc.sut_matrix and (manage_sut or env_cfg.allow_sut_tuning):
        matrix_items = list(sc.sut_matrix)
    elif manage_sut or sc.sut_config:
        base_sut = dict(sc.sut_config or {})
        if sut_workers is not None:
            base_sut["uvicorn_workers"] = sut_workers
        if sut_pool is not None:
            base_sut["db_pool_max_size"] = sut_pool
        if velocity_backend is not None:
            base_sut["velocity_backend"] = velocity_backend
        if ml_timeout_ms is not None:
            base_sut["ml_timeout_ms"] = ml_timeout_ms
        matrix_items = [base_sut] if (manage_sut or base_sut) else [None]
    else:
        matrix_items = [None]

    all_passed = True
    for item in matrix_items:
        ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        item_tag = item.get("tag", "") if isinstance(item, dict) else ""
        full_tag = "-".join(p for p in (tag, item_tag) if p)
        run_id = f"{ts}_{sc.id}_{full_tag}" if full_tag else f"{ts}_{sc.id}"
        run_dir = RESULTS_DIR / run_id

        managed_sut: ManagedPreviTraceSUT | None = None
        sut_info: dict[str, Any] = {"target_url": env_cfg.target_url}
        effective_env = env_cfg.model_copy(deep=True)

        if item is not None and manage_sut:
            sut_cfg = SUTConfig.model_validate(item)
            console.print(
                f"[bold yellow]Iniciando PreviTrace gestionado[/]: workers={sut_cfg.uvicorn_workers}, "
                f"pool={sut_cfg.db_pool_max_size}, velocity={sut_cfg.velocity_backend}, "
                f"ml_timeout={sut_cfg.ml_timeout_ms}ms"
            )
            managed_sut = ManagedPreviTraceSUT(env_cfg=effective_env, sut_cfg=sut_cfg, start_workers=True)
            effective_env.target_url = managed_sut.start(run_dir)
            sut_info = sut_cfg.model_dump()
            sut_info["target_url"] = effective_env.target_url
        else:
            check_target_health(effective_env.target_url)

        plan = RuntimePlan(
            run_id=run_id,
            scenario=sc,
            env=effective_env,
            mix=mix,
            level=lvl,
            levels=levels,
            slo=slo,
            fraud_patterns=fraud_patterns,
            tenants=creds,
            results_dir=str(run_dir),
            tag=full_tag,
            fraud_ratio_override=fraud_ratio,
            target_tps_override=tps,
            users_override=users,
            duration_override_s=duration,
            workers=workers,
        )

        console.print(
            f"[bold cyan]Ejecutando {sc.id} ({sc.name})[/] -> {effective_env.target_url} "
            f"| mix={mix.name} shape={sc.shape} level={chosen_level_key} "
            f"(target_tps={tps or lvl.target_tps}, workers={workers})"
        )
        try:
            summary = asyncio.run(_execute_single_run(plan=plan, results_dir=run_dir, sut_info=sut_info))
            _print_summary(summary, run_dir)
            if not summary["overall_passed"]:
                all_passed = False
        finally:
            if managed_sut is not None:
                managed_sut.stop()

    if not all_passed:
        raise typer.Exit(code=1)


@app.command("compare")
def compare(
    baseline: Path = typer.Argument(..., help="Directorio o summary.json de línea base"),
    candidate: Path = typer.Argument(..., help="Directorio o summary.json candidato"),
) -> None:
    """Compara dos ejecuciones de estrés y muestra deltas de TPS y latencia p99."""
    diff = compare_runs(baseline, candidate)
    agg = diff["aggregate_diff"]
    console.print(
        f"[bold]Comparativa:[/] {diff['baseline_run']} ({diff['baseline_status']}) -> "
        f"{diff['candidate_run']} ({diff['candidate_status']})"
    )
    console.print(
        f"Global TPS: {agg['base_rps']} -> {agg['cand_rps']} (Δ {agg['delta_rps']:+.2f}) | "
        f"Global p99: {agg['base_p99_ms']}ms -> {agg['cand_p99_ms']}ms (Δ {agg['delta_p99_ms']:+.2f}ms)"
    )
    table = Table(title="Delta por Canal")
    table.add_column("Canal", style="cyan")
    table.add_column("Base p99", justify="right")
    table.add_column("Cand p99", justify="right")
    table.add_column("Δ p99 (ms)", justify="right")
    table.add_column("Δ %", justify="right")
    for ch in diff["channels"]:
        color = "red" if ch["delta_p99_ms"] > 10 else "green"
        table.add_row(
            ch["channel"],
            f"{ch['base_p99_ms']:.1f}",
            f"{ch['cand_p99_ms']:.1f}",
            f"[{color}]{ch['delta_p99_ms']:+.1f}[/]",
            f"[{color}]{ch['delta_p99_pct']:+.1f}%[/]",
        )
    console.print(table)


@app.command("cleanup")
def cleanup(
    tenant: str = typer.Option(..., "--tenant", help="UUID del tenant de estrés a limpiar"),
    env: str = typer.Option("local", "--env", help="Entorno"),
) -> None:
    """Limpia eventos, decisiones y alertas de un tenant dedicado de estrés (nunca toca audit.logs)."""
    env_cfg = load_environment(env)
    assert_target_is_safe(env_cfg.target_url)
    deleted = asyncio.run(cleanup_stress_tenant(env_cfg.pg_dsn, tenant))
    console.print(f"[green]Limpieza completada para tenant {tenant}:[/] {json.dumps(deleted)}")


@app.command("report")
def regenerate_report(
    run_id_or_path: str = typer.Argument(..., help="Run ID dentro de results/ o ruta a directorio de corrida"),
) -> None:
    """Regenera el reporte ejecutivo HTML/PDF (report.html) desde summary.json y CSVs existentes."""
    candidate = Path(run_id_or_path)
    run_dir = candidate if candidate.is_dir() else (RESULTS_DIR / run_id_or_path)
    summary_file = run_dir / "summary.json"
    if not summary_file.is_file():
        console.print(f"[red]No se encontró summary.json en {run_dir}[/]")
        raise typer.Exit(code=1)
    summary = json.loads(summary_file.read_text(encoding="utf-8"))
    out = render_html_report(summary, run_dir / "report.html")
    console.print(f"[green]Reporte ejecutivo regenerado:[/] {out}")


@app.command("ui")
def start_ui(
    host: str = typer.Option("127.0.0.1", "--host", help="Host de escucha para la consola Web"),
    port: int = typer.Option(8500, "--port", help="Puerto HTTP para la consola Web"),
) -> None:
    """Levanta la interfaz Web interactiva para configurar, ejecutar y comparar pruebas de estrés."""
    import uvicorn

    from stress.web import create_web_app

    console.print(f"[bold cyan]PreviTrace Stress Suite Web UI[/] disponible en [bold]http://{host}:{port}[/]")
    uvicorn.run(create_web_app(), host=host, port=port, log_level="info")


if __name__ == "__main__":
    app()
