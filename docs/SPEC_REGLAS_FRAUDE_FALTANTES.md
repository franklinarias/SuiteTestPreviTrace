# Especificación Técnica — Reglas de Fraude Faltantes en PreviTrace

**Fecha:** 2026-12-20  
**Basado en:** `SuiteTestPreviTrace` commit `87f5a62` · corrida de referencia `20261220_215342_S21_fraud-bench-rules` (`http://10.128.0.8:8080`, `2,006` req, `0` errores, `33.35 rps`, p50 `24 ms`, p95 `57 ms`, p99 `96 ms`, max `286.97 ms`)  
**Audiencia:** Equipo PreviTrace (motor GoRules JDM / feature engineering / reglas) y Antigravity (QA / integración en `SuiteTestPreviTrace`)

---

## 1. Resumen Ejecutivo

En la última corrida completa contra `demo` (`http://10.128.0.8:8080`), el catálogo de **`39` escenarios** (`38` síncronos + `1` asíncrono CDC) arrojó:

| Métrica | Valor real (`215342`) | SLA | Estado |
|---|---:|---:|---|
| **TP / FP / TN / FN** | `124 / 0 / 81 / 138` | — | `343` eventos síncronos (`262` fraude, `81` controles negativos) |
| **Precision** | **`100.0%`** | — | Sin falsos positivos |
| **FPR (`negative_control`)** | **`0.0%`** (`0/81`) | `<= 2.0%` | ✅ **PASSED** |
| **Recall global (síncrono)** | **`47.33%`** | — | |
| **F1** | **`64.25%`** | — | |
| **`rule_match_rate_pct`** | **`93.23%`** | — | `18` escenarios con `expected_rule_ids` (`16/18` al `100.0%`) |
| **Async CDC (`cdc_delayed_burst`)** | **`39/39` (`100.0%` ack)** | — | Evaluado aparte en `async_events` (`HTTP 202`) |

### Por dificultad

| Dificultad | Recall / FPR real | Detalle | SLA | Estado |
|---|---:|---:|---:|---|
| `negative_control` | **`0.0%` FPR** | `0/81` FP | `<= 2.0%` | ✅ PASSED |
| `obvious` | **`86.08%`** | `68/79` (`rule_match_rate: 93.15%`) | `>= 95.0%` | ❌ FAIL |
| `stealth` | **`33.33%`** | `48/144` (`rule_match_rate: 92.31%`) | `>= 75.0%` | ❌ FAIL |
| `evasive` | **`20.51%`** | `8/39` (`rule_match_rate: 100.0%`) | `>= 50.0%` (informativo) | ⚠️ INFO |

### Por canal

| Canal | Recall real | TP / Total | FP / Negativos | `rule_match_rate_pct` | Reglas activas hoy en `demo` |
|---|---:|---:|---:|---:|---|
| **`mobile_app`** | `69.00%` | `69 / 100` | `0 / 6` | `94.52%` | `DEMO_ATO_CHAIN` (1 regla) |
| **`ecom`** | `66.27%` | `55 / 83` | `0 / 29` | `100.0%` | `ECOM_HIGH_VAL`, `ECOM_HIGH_DEVICE_RISK`, `ECOM_BLOCKED_IP`, `ECOM_HIGH_RISK_MCC` (4 reglas) |
| **`pos`** | **`0.00%`** | `0 / 21` | `0 / 20` | `0.0%` | **Ninguna** |
| **`atm`** | **`0.00%`** | `0 / 30` | `0 / 15` | `None` | **Ninguna** |
| **`onboarding`** | **`0.00%`** | `0 / 18` | `0 / 0` | `None` | **Ninguna** |
| **`web`** | **`0.00%`** | `0 / 10` | `0 / 11` | `None` | **Ninguna** |
| **`cdc` (async)** | N/A | `39/39` ack | N/A | N/A | `POST /v1/decisions/ingest-async` (`202 Accepted`) |

**Causa raíz:** En `demo` solo disparan **5 reglas en total** (`4` en `ecom` + `1` en `mobile_app`). Además:
1. **`pos`, `atm`, `onboarding` y `web` están completamente sin reglas** (`0/79` detectados, `100%` `APPROVE` con `score: 0.0`).
2. **No existe ninguna regla de comportamiento** (velocidad, ventana temporal, *structuring*, geo-velocidad, grafo o correlación entre eventos).
3. Varios escenarios que hoy marcan **`100%`** solo disparan una regla genérica de **monto / IP / device_risk** (`DEMO_ATO_CHAIN`, `ECOM_HIGH_VAL`, `ECOM_HIGH_DEVICE_RISK`), enmascarando la ausencia de la regla específica.

---

## 2. Reglas Actuales: `demo` vs. `stress/seeder.py`

### 2.1 Reglas reales disparadas en `demo` (`rules_triggered` en respuesta API)
- `ECOM_HIGH_VAL` (peso `70.0`, `REVIEW`/`BLOCK`)
- `ECOM_HIGH_DEVICE_RISK` (`REVIEW`/`BLOCK`)
- `ECOM_BLOCKED_IP` (peso `90.0`, `BLOCK` — dispara con `198.51.100.42`)
- `ECOM_HIGH_RISK_MCC` (`BLOCK` — ej. `7995`, `6051`)
- `DEMO_ATO_CHAIN` (peso `90.0`, `BLOCK` — dispara en `a2a_transfer` de `mobile_app`; no disparó en montos `$750–$2,200` de `fan_out_layering`, `$900–$2,400` de `stealth_mule_ring` ni en `4/15` de `mule_ring`)

### 2.2 Reglas existentes en `SuiteTestPreviTrace/stress/seeder.py` (solo QA local)
| Canal | Rule ID | Condición actual | Peso / Acción |
|---|---|---|---|
| `pos` | `STRESS_POS_HIGH_AMT` | `amount >= 2500` | `55` / `CHALLENGE` |
| `pos` | `STRESS_POS_VAA` | `vaa >= 80` | `75` / `REVIEW` |
| `pos` | `STRESS_POS_HR_MCC` | `mcc` alto riesgo = `true` | `65` / `REVIEW` |
| `ecom` | `STRESS_ECOM_HIGH_AMT` | `amount >= 1500` | `60` / `REVIEW` |
| `ecom` | `STRESS_ECOM_VAA` | `vaa >= 80` | `80` / `CHALLENGE` |
| `ecom` | `STRESS_ECOM_HR_MCC` | `mcc` alto riesgo = `true` | `75` / `BLOCK` |
| `ecom` | `STRESS_ECOM_BLOCKED_IP` | `ip` en lista negra = `true` | `95` / `BLOCK` |
| `mobile_app`, `web` | `STRESS_A2A_HIGH_AMT` | `amount >= 5000` | `85` / `BLOCK` |
| `mobile_app`, `web` | `STRESS_DEV_RISK` | `device_risk >= 0.80` | `80` / `REVIEW` |
| `mobile_app`, `web` | `STRESS_A2A_COMBO` | `amount >= 1500 && vaa >= 75` | `70` / `REVIEW` |
| `atm` | `STRESS_ATM_HIGH_WD` | `amount >= 1000` | `65` / `REVIEW` |
| `atm` | `STRESS_ATM_VAA` | `vaa >= 78` | `75` / `CHALLENGE` |
| fallback (`onboarding`, `cdc`, otros) | `STRESS_BRANCH_AMT` | `amount >= 10000` | `60` / `REVIEW` |

---

## 3. Estado Real de los 39 Escenarios (`20261220_215342`)

### 3.1 Escenarios en `0%` (17 síncronos + 1 async aparte)

| Escenario | Dificultad | Canal | Tipología | Resultado | Regla faltante / causa |
|---|---|---|---|---:|---|
| `pos_high_risk_mcc` | `obvious` | `pos` | `score` | `0/5` (`0%`) | Falta activar reglas `POS` en `demo` |
| `onboarding_velocity_burst` | `obvious` | `onboarding` | `identity` | `0/6` (`0%`) | Falta activar reglas `ONBOARDING` en `demo` |
| `atm_pin_bruteforce` | `stealth` | `atm` | `velocity` | `0/15` (`0%`) | Falta correlación `3× atm_pin_fail -> card_auth` |
| `ecom_test_then_atm_cashout` | `stealth` | `atm` | `velocity` | `0/15` (`0%`) | Falta correlación cross-channel `ECOM micro -> ATM` |
| `synthetic_id_farm` | `stealth` | `onboarding` | `identity` | `0/12` (`0%`) | Falta conteo de altas por `device_id` / `ip_address` |
| `impossible_travel_card` | `stealth` | `pos` | `geo_velocity` | `0/8` (`0%`) | Falta geo-velocidad `PA -> US` en `10s` |
| `pos_card_cloning` | `stealth` | `pos` | `geo_velocity` | `0/6` (`0%`) | Falta geo-velocidad `PA -> CO` en `5s` |
| `multi_mcc_burst` | `stealth` | `pos` | `velocity` | `0/2` (`0%`) | Falta conteo de MCC distintos en ventana corta (`-20s`) |
| `impossible_travel_login` | `stealth` | `web` | `geo_velocity` | `0/7` (`0%`) | Falta geo-velocidad `login` `PA (mobile_app) -> US (web)` en `45s` |
| `credential_stuffing_login` | `stealth` | `web` | `ato` | `0/3` (`0%`) | Falta conteo de `customer_id` distintos por IP/device en `login` |
| `card_testing_stealth` | `stealth` | `ecom` | `velocity` | `0/4` (`0%`) | Falta velocidad micro-cargos `$1–$5` (`profile: normal`) |
| `velocity_burst_stealth` | `stealth` | `ecom` | `velocity` | `0/6` (`0%`) | Falta velocidad de ráfaga `ecom` (`profile: normal`) |
| `bin_enumeration_attack` | `stealth` | `ecom` | `velocity` | `0/7` (`0%`) | Falta velocidad por `pan_bin` + PANs distintos |
| `fan_out_layering` | `stealth` | `mobile_app` | `graph` | `0/7` (`0%`) | Falta dispersión `1 cuenta -> 5–8 beneficiarios` (`$750–$2,200`) |
| `slow_drip_card_testing` | `evasive` | `ecom` | `velocity` | `0/4` (`0%`) | Falta ventana larga (`1h–2h`) de micro-cargos `$1–$3` |
| `structuring_ecom_below_1500` | `evasive` | `ecom` | `structuring` | `0/7` (`0%`) | Falta suma acumulada `ecom` en ventana (`15m`) |
| `stealth_mule_ring` | `evasive` | `mobile_app` | `graph` | `0/20` (`0%`) | Falta grafo `N clientes -> mismo beneficiario/device` (`$900–$2,400`) |
| `cdc_delayed_burst` | `evasive` | `cdc` | `velocity` | `39/39` ack | Asíncrono (`HTTP 202`): validar persistencia/alerta post-ingesta en BD |

*(Nota: `mule_ring` dio **`11/15 (73.3%)`** — los `4` fallos son los montos `< $5,000` donde no dispara `DEMO_ATO_CHAIN`).*

### 3.2 Escenarios en `100%` que disparan una regla genérica (no prueban comportamiento)

| Escenario | Resultado | Regla(s) real(es) disparada(s) | Brecha real |
|---|---:|---|---|
| `card_testing` | `6/6` | `ECOM_HIGH_DEVICE_RISK` | Solo dispara por `profile: high` (`device_risk: 0.88`). Su par `card_testing_stealth` da **`0%`**. |
| `velocity_burst` | `7/7` | `ECOM_HIGH_VAL`, `ECOM_HIGH_DEVICE_RISK` | Solo dispara por monto/device. Su par `velocity_burst_stealth` da **`0%`**. |
| `nocturnal_high_amount` | `7/7` | `ECOM_HIGH_VAL` | Falta regla específica de horario nocturno (`02:00–04:00 AM UTC-5`, `occurred_at_local_hour` + `extra_metadata.time_anomaly`). |
| `bec_app_scam` | `9/9` | `DEMO_ATO_CHAIN` | Falta regla de *name mismatch* (`verify-beneficiary`) + beneficiario nuevo. |
| `beneficiary_enumeration` | `3/3` | `DEMO_ATO_CHAIN` | Falta regla de ráfaga contra `/v1/transfers/verify-beneficiary`. |
| `structuring_a2a_below_5k` | `7/7` | `DEMO_ATO_CHAIN` | Solo disparó por umbral de `DEMO_ATO_CHAIN`; falta suma acumulada `30m`. |
| `fan_in_consolidation` | `2/2` | `DEMO_ATO_CHAIN` | Solo dispara por el retiro final `$6,500–$11,000`; falta conteo `N remitentes -> 1 cuenta`. |
| `device_ip_rotation_ato` | `1/1` | `DEMO_ATO_CHAIN` | Falta detección explícita de rotación IP/device en la secuencia ATO. |
| `sim_swap_full_ato` | `1/1` | `DEMO_ATO_CHAIN` | Falta correlación explícita `device_change -> sensitive_data_change -> micro test -> drenaje`. |
| `new_account_instant_drain` | `11/11` | `DEMO_ATO_CHAIN` | Falta señal `account_age <= 10m` + `a2a_transfer` (no depender solo de monto). |

### 3.3 Controles negativos (todos en `0.0%` FP — preservar al crear reglas)
- `neg_family_shared_device` (`mobile_app`, `6/6` TN)
- `neg_legit_traveler` (`pos`, `5/5` TN)
- `neg_quincena_payroll` (`pos`/`atm`, `30/30` TN)
- `neg_recurring_high_ticket` (`web`, `11/11` TN)
- Paso control de `ecom_high_value` (`ecom`, `14/14` TN)
- Paso control de `cross_border_zscore` (`ecom`, `15/15` TN)

---

## 4. Especificación de Reglas Faltantes (3 Olas)

> **Importante:** Los nombres `rule_id` abajo son **propuestos**; el equipo PreviTrace puede ajustarlos a su convención interna y notificarlos a Antigravity para actualizar `expected_rule_ids` en `config/fraud_patterns/*.yaml`.  
> Todas las reglas nuevas deben mantener **`FPR <= 2.0%`** contra los `4` escenarios `negative_control` + pasos control de `ecom_high_value` y `cross_border_zscore`.

### Ola 1 — Cerrar canales ciegos (`pos`, `onboarding`, `atm`, `web`) y subir `obvious >= 95%`

| # | `rule_id` propuesto | Canal | Escenario(s) que cubre | Lógica / Umbral alineado al tráfico real | Acción / Peso sugerido | Features / Agregados requeridos |
|---|---|---|---|---|---|---|
| 1 | `POS_HIGH_RISK_MCC` | `pos` | `pos_high_risk_mcc` | `mcc in ['7995', '6051', '5944', '4829']` (sincronizar con `STRESS_POS_HR_MCC`) | `REVIEW` / `65` | Campo directo `mcc` + lista de referencia |
| 2 | `POS_HIGH_VAL` | `pos` | `pos_high_risk_mcc` | `amount >= 2500` (y no cliente `premium` recurrente en `PA/US` hotel/aerolínea) | `CHALLENGE` / `55` | Campo directo `amount` + segmento cliente |
| 3 | `POS_HIGH_VAA` | `pos` | `pos_high_risk_mcc` | `external_scores.vaa >= 80` | `REVIEW` / `75` | Campo directo `external_scores.vaa` |
| 4 | `ONB_VELOCITY_BURST` | `onboarding` | `onboarding_velocity_burst` | `count(onboarding by ip_address or device_id, window=60s) >= 4` **OR** (`ip` en lista negra / `vaa >= 80`) | `BLOCK` / `90` | Agregado temporal por `ip_address` / `device_id` en canal `onboarding` (`6` en `-15s`, IP `198.51.100.42`) |
| 5 | `ONB_SYNTHETIC_DEVICE_REUSE` | `onboarding` | `synthetic_id_farm` | `distinct_count(customer_id by device_id or ip_address, window=5m) >= 3` | `REVIEW` / `80` | Agregado `distinct_count` en `onboarding` (`5` altas en `-120s`) |
| 6 | `ATM_PIN_FAIL_THEN_WD` | `atm` | `atm_pin_bruteforce` | `count(atm_pin_fail by card/pan_token or customer_id, window=5m) >= 3` **AND** evento actual = `card_auth` (`$300–$1,500`) | `BLOCK` / `85` | Correlación entre eventos `atm_pin_fail` y `card_auth` en `atm` |
| 7 | `WEB_CREDENTIAL_STUFFING` | `web` | `credential_stuffing_login` | `distinct_count(customer_id by ip_address or device_id, window=60s) >= 5` en `event_type = login` | `REVIEW` / `80` | Agregado `distinct_count(customer_id)` por IP/device en `login` (`7` en `-21s`) |

**Meta Ola 1:**
- `obvious` pasa de **`86.08%`** a **`100%`** (`79/79` → supera SLA `>= 95%`).
- Ningún canal síncrono queda en `0%` salvo `cdc` (asíncrono).

---

### Ola 2 — Velocidad, *Structuring*, Geo-velocidad y Cross-Channel (`stealth` / `evasive`)

| # | `rule_id` propuesto | Canal | Escenario(s) que cubre | Lógica / Umbral alineado al tráfico real | Acción / Peso sugerido | Features / Agregados requeridos |
|---|---|---|---|---|---|---|
| 8 | `ECOM_CARD_TEST_VEL` | `ecom` | `card_testing`, `card_testing_stealth` | `count(card_auth where amount <= 5.0 by pan_token or customer_id, window=5m) >= 5` | `REVIEW` / `80` | Ventana corta `5m` por tarjeta/cliente (`6–15` tx de `$1–$5` en `-30s`) |
| 9 | `ECOM_CARD_TEST_SLOW_DRIP` | `ecom` | `slow_drip_card_testing` | `count(card_auth where amount <= 3.0 by pan_token or customer_id, window=2h) >= 5` | `REVIEW` / `70` | Ventana larga `2h` (`6–9` tx de `$1–$3` distribuidas en `-3600s`) |
| 10 | `ECOM_VELOCITY_BURST` | `ecom` | `velocity_burst`, `velocity_burst_stealth` | `count(card_auth by pan_token or customer_id, window=60s) >= 5` | `REVIEW` / `75` | Conteo corto `60s` (`8` tx `$800–$1,400` en `-24s`) |
| 11 | `ECOM_BIN_ENUMERATION` | `ecom` | `bin_enumeration_attack` | `distinct_count(pan_token by pan_bin + ip_address, window=60s) >= 5` (y `amount <= 5.0`) | `BLOCK` / `85` | Agregado por `(pan_bin, ip_address)` (`8` tx `$1–$3` en `-24s`) |
| 12 | `ECOM_STRUCTURING_SUM` | `ecom` | `structuring_ecom_below_1500` | `sum(amount by customer_id, window=15m) >= 4500` **AND** `count(tx in [1200, 1499.99], window=15m) >= 3` | `REVIEW` / `80` | `sum(amount)` y `count` en rango bajo umbral `1500` (`4–6` tx en `-300s`) |
| 13 | `A2A_STRUCTURING_SUM` | `mobile_app` | `structuring_a2a_below_5k` | `sum(amount by customer_id, window=30m) >= 10000` **AND** `count(a2a_transfer in [4000, 4999.99], window=30m) >= 3` | `BLOCK` / `85` | `sum(amount)` y `count` en rango bajo umbral `5000` (`3–5` tx en `-900s`) |
| 14 | `CARD_IMPOSSIBLE_TRAVEL` | `pos` | `impossible_travel_card`, `pos_card_cloning` | `prev.country_code != curr.country_code` para mismo `pan_token`/`customer_id` con `delta_t <= 300s` | `BLOCK` / `85` | Último país + timestamp por tarjeta (`PA -> US` en `10s`, `PA -> CO` en `5s`) |
| 15 | `LOGIN_IMPOSSIBLE_TRAVEL` | `web`, `mobile_app` | `impossible_travel_login` | `prev.country_code != curr.country_code` en `event_type = login` por `customer_id` con `delta_t <= 300s` | `CHALLENGE` / `75` | Último país/IP + timestamp de `login` (`PA -> US` en `45s`) |
| 16 | `POS_MULTI_MCC_BURST` | `pos` | `multi_mcc_burst` | `distinct_count(mcc by pan_token or customer_id, window=60s) >= 4` | `REVIEW` / `70` | `distinct_count(mcc)` en ventana `60s` (`-20s`) |
| 17 | `ECOM_TEST_THEN_ATM_CASHOUT` | `atm` | `ecom_test_then_atm_cashout` | Existe `card_auth` en `ecom` con `amount <= 5.0` en `últimos 5m` **AND** evento actual en `atm` con `amount >= 800` | `BLOCK` / `85` | Correlación cross-channel `ecom -> atm` por `customer_id` / `pan_token` |

**Cuidado con `neg_legit_traveler` y `neg_quincena_payroll`:**
- `CARD_IMPOSSIBLE_TRAVEL` no debe disparar si no hay cambio rápido de país (`delta_t <= 300s`).
- `ECOM_VELOCITY_BURST` / `POS_MULTI_MCC_BURST` no deben disparar por compras normales de quincena (mantener umbral `>= 5` en `60s` por el **mismo** cliente/tarjeta).

---

### Ola 3 — Grafo, Estafas APP, Ciclo de Vida de Cuenta y Horario Nocturno

| # | `rule_id` propuesto | Canal | Escenario(s) que cubre | Lógica / Umbral alineado al tráfico real | Acción / Peso sugerido | Features / Agregados requeridos |
|---|---|---|---|---|---|---|
| 18 | `MULE_SHARED_BENEFICIARY_GRAPH` | `mobile_app` | `mule_ring`, `stealth_mule_ring` | `distinct_count(customer_id by beneficiary_account or device_id, window=15m) >= 3` **AND** `sum(amount) >= 2500` (excluye familia con `2` clientes) | `REVIEW` / `80` | Grafo / `distinct_count(customer_id)` por `beneficiary_account` o `device_id` (`5` clientes, `$900–$2,400`) |
| 19 | `A2A_FAN_OUT_LAYERING` | `mobile_app` | `fan_out_layering` | `distinct_count(beneficiary_account by customer_id, window=10m) >= 5` | `REVIEW` / `80` | `distinct_count(beneficiary_account)` (`5–8` benefs en `-180s`, `$750–$2,200`) |
| 20 | `A2A_FAN_IN_CONSOLIDATION` | `mobile_app` | `fan_in_consolidation` | `distinct_count(customer_id by beneficiary_account, window=15m) >= 4` seguido de salida `>= 5000` | `BLOCK` / `85` | Conteo entrante `4` remitentes en `-240s` + salida `$6,500–$11,000` |
| 21 | `A2A_BENEFICIARY_ENUM` | `mobile_app` | `beneficiary_enumeration` | `count(verify_beneficiary by customer_id, window=5m) >= 5` (en `verify-beneficiary` o al ejecutar `a2a_transfer`) | `REVIEW` / `75` | Conteo de consultas a `/v1/transfers/verify-beneficiary` (`6` previas) |
| 22 | `APP_NEW_BENE_MISMATCH` | `mobile_app` | `bec_app_scam` | `verify_beneficiary` con `MISMATCH` reciente + `a2a_transfer >= 3000` a beneficiario nuevo | `REVIEW` / `80` | Resultado previo de `verify-beneficiary` (`MATCH`/`MISMATCH`) |
| 23 | `NEW_ACCOUNT_INSTANT_DRAIN` | `mobile_app` | `new_account_instant_drain` | `time_since(last_onboarding) <= 10m` **AND** `a2a_transfer >= 2000` | `BLOCK` / `90` | Edad de cuenta / último evento `onboarding` (`-30s` antes de `$4,800–$9,500`) |
| 24 | `ATO_SESSION_ROTATION_CHAIN` | `mobile_app` | `device_ip_rotation_ato`, `sim_swap_full_ato`, `ato_transfer` | `device_change` + `sensitive_data_change` en `últimos 5m` + `a2a_transfer` (con o sin rotación de IP/device) | `BLOCK` / `90` | Secuencia de eventos digitales en ventana `5m` (no solo monto) |
| 25 | `TX_NOCTURNAL_HIGH_AMT` | `ecom`, `pos`, `atm` | `nocturnal_high_amount` | Hora local en `[02:00, 04:59]` (`UTC-5`) **AND** `amount >= 1500` (o `>= 3×` promedio del cliente) | `REVIEW` / `65` | Extracción de hora local desde `occurred_at` (`occurred_at_local_hour: 2–4`) |

**Cuidado con `neg_family_shared_device`:**
- Ese control negativo simula **`2` clientes** compartiendo dispositivo/Wi-Fi. Por eso **`MULE_SHARED_BENEFICIARY_GRAPH`** exige **`>= 3` clientes distintos** (y/o monto acumulado `>= 2500`), evitando falsos positivos familiares.

---

## 5. Nota Operativa sobre `occurred_at` y `cdc_delayed_burst`

1. **`occurred_at` histórico/offset:** varios escenarios (`slow_drip_card_testing`, `impossible_travel_*`, `structuring_*`, `bin_enumeration_attack`, `fan_out_layering`, `fan_in_consolidation`, `synthetic_id_farm`, `onboarding_velocity_burst`) inyectan `occurred_at` con `occurred_at_offset_s` negativo (`-15s` hasta `-3600s`), y `nocturnal_high_amount` usa `occurred_at_local_hour: {min: 2, max: 4}` (`UTC-5`). **Verificar que los agregados temporales de PreviTrace usen `occurred_at` (event time) y no solo `ingested_at` (processing time)**; de lo contrario las pruebas sintéticas de ventana larga (`1h`), horario nocturno o viajes imposibles (`5s`–`45s`) no se comportarán igual que en producción.
2. **`cdc_delayed_burst` (`POST /v1/decisions/ingest-async`):** devuelve `HTTP 202 Accepted` con `{"status":"accepted","decision_id":"...","action":"APPROVE"}` sin `risk_score` ni `rules_triggered`. Para validarlo de extremo a extremo, el equipo PreviTrace debe confirmar:
   - Que el worker asíncrono procesa y deduplica los eventos atrasados (`occurred_at_offset_s: -120`).
   - Que `SuiteTestPreviTrace` pueda consultar opcionalmente la tabla de decisiones cuando `validate_db: true` para verificar alertas post-ingesta.

---

## 6. Criterios de Aceptación y Checklist para Cerrar el Ciclo

### Del lado PreviTrace
- [ ] Confirmar qué features agregadas / ventanas soporta hoy el motor GoRules JDM (`count`, `distinct_count`, `sum`, `prev_event`, `event_time` vs `processing_time`).
- [ ] Implementar y desplegar **Ola 1** en `demo` (`pos`, `onboarding`, `atm`, `web`) + verificar `FPR <= 2.0%`.
- [ ] Implementar **Ola 2** (velocidad, *structuring*, geo-velocidad, cross-channel).
- [ ] Implementar **Ola 3** (grafo, APP scams, `new_account_instant_drain`, `nocturnal_high_amount`, cadena ATO explícita).
- [ ] Entregar la tabla final de `rule_id` reales desplegados por canal.

### Del lado `SuiteTestPreviTrace` / Antigravity
- [ ] Actualizar `expected_rule_ids` en `config/fraud_patterns.yaml` y `config/fraud_patterns/*.yaml` con los IDs definitivos de PreviTrace (incluyendo reemplazar los `expected_rule_ids` genéricos en `card_testing`, `velocity_burst`, `nocturnal_high_amount`, `bec_app_scam`, `beneficiary_enumeration`, `structuring_a2a_below_5k`, `fan_in_consolidation`, `device_ip_rotation_ato`, `sim_swap_full_ato` y `new_account_instant_drain`).
- [ ] Añadir en `stress/seeder.py` las reglas equivalentes que sean expresables en el JDM local para mantener paridad QA.
- [ ] Ejecutar benchmark `S21_fraud_benchmark_short` (60s o 180s para asegurar muestreo completo de los 39 escenarios) y validar:
  - `obvious >= 95%` (objetivo `100%`)
  - `stealth >= 75%`
  - `evasive >= 50%`
  - `negative_control FPR <= 2.0%` (objetivo `0.0%`)
  - `rule_match_rate_pct >= 90%` con reglas **específicas** (no genéricas).
