# Suite de Pruebas de Estrés — PreviTrace

Suite parametrizable basada en **Locust + Python (`uv`)** que simula un ecosistema bancario real (Autorizador de tarjetas POS/ECOM, Red de ATM, Banca Digital con verificación SBP, Core bancario vía CDC Debezium, Onboarding y Back-office de analistas) para medir la capacidad real de **PreviTrace** contra los presupuestos de latencia del TDD.

Calibrada inicialmente alrededor de la meta bancaria pico de **30 TPS (`L3`)**, con escalones hasta **500+ TPS (`L7`)** y orquestación parametrizable del SUT (workers Uvicorn, pool de PostgreSQL, Valkey vs PostgreSQL, timeout ML y caos ligero).

---

## Inicio Rápido

### 1. Instalar dependencias
```bash
uv sync --python 3.12
```

### 2. Sembrar tenants de estrés (idempotente)
Con `previtrace-postgres` levantado en el puerto `5439`:
```bash
uv run stressctl seed --env local --tenants 3 --history-events 2000
```
Esto crea los tenants QA, usuarios Maker-Checker, API keys M2M (guardadas en `.stress_keys.json`), reglas JDM publicadas para los 6 canales, listas de referencia (`mcc_high_risk`, `blocked_ips`, `known_beneficiaries`) y carga historial para TimescaleDB CAGGs.

### 3. Listar niveles y escenarios
```bash
uv run stressctl list-levels
uv run stressctl list-scenarios
```

### 4. Ejecutar pruebas

**Smoke rápido (con PreviTrace ya levantado en `http://127.0.0.1:8000`):**
```bash
uv run stressctl run --scenario S01 --env local
```

**Con PreviTrace gestionado y tuneado automáticamente (`--manage-sut`):**
```bash
# Probar la meta pico de 30 TPS (S04) con 2 workers y pool de 16 conexiones
uv run stressctl run --scenario S04 --env local --manage-sut --sut-workers 2 --sut-pool 16 --duration 120 --tag "w2-p16"

# Escalera de estrés progresiva (L1 -> L5)
uv run stressctl run --scenario S05 --env local --level-from L1 --level-to L5 --step-duration 60 --manage-sut --sut-workers 4 --sut-pool 32

# Encontrar el TPS máximo sostenible con parada automática (Breakpoint)
uv run stressctl run --scenario S06 --env local --manage-sut --sut-workers 4 --sut-pool 32

# Matriz de tuning automática (w1-p8 vs w2-p16 vs w4-p32)
uv run stressctl run --scenario S17 --env local --manage-sut

# Comparar PostgreSQL vs Valkey en POS
uv run stressctl run --scenario S14 --env local --manage-sut
```

### 5. Comparar dos ejecuciones (regresión / tuning)
```bash
uv run stressctl compare results/<run_baseline> results/<run_candidato>
```

### 6. Limpiar datos de un tenant de estrés
```bash
uv run stressctl cleanup --tenant 00000000-0000-0000-0000-000000000011
```

---

## Cómo escalar niveles y personalizar parámetros

1. **Por CLI (al vuelo):** `--level L4`, `--tps 80`, `--users 120`, `--duration 300`, `--fraud-ratio 0.05`, `--tenants 3`, `--workers 4`, `--slo-profile strict|pilot|dev`.
2. **Por YAML:**
   - `config/levels.yaml`: editar o agregar niveles `L0..L7`.
   - `config/mixes/*.yaml`: pesos por actor, proporción POS/ECOM, tasa de tokenización en borde, duplicados CDC, distribución multi-tenant.
   - `config/fraud_patterns.yaml`: patrones de fraude inyectados.
   - `config/slos.yaml`: presupuestos p95/p99 y tasa de error por canal.
   - `config/scenarios/catalog.yaml`: catálogo S01–S17 (o pasa tu propio archivo `--scenario mi_escenario.yaml`).

---

## Artefactos generados por cada ejecución (`results/<run_id>/`)

- `report.html`: reporte ejecutivo con semáforo PASS/FAIL por canal, p50/p95/p99 cliente vs servidor, validadores, colas pgmq y sonda E2E.
- `summary.json`: resumen estructurado para CI y `stressctl compare`.
- `locust_stats.csv`, `locust_stats_history.csv`: métricas crudas de Locust.
- `server_metrics.csv`: latencia reportada por PreviTrace (`latency_ms`), `action`, `degraded_mode`.
- `pgmq_metrics.csv`, `pg_activity.csv`, `docker_stats.csv`, `e2e_probe.csv`: telemetría de infraestructura en CSV.
- `fraud_manifest.jsonl`: ground truth de fraude inyectado para medir recall bajo carga.
