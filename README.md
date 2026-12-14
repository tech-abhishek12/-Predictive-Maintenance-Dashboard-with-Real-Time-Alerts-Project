# Predictive Maintenance Dashboard with Real-Time Alerts

Streams sensor data from a fleet of industrial machines, predicts which ones will
fail within the next 24 hours, shows it on a live dashboard and sends alerts by
email and webhook.

![Dashboard](docs/dashboard.jpg)

## Quick start

**With Docker** (full system with Kafka):

```
docker compose up --build
```

Open the dashboard at http://localhost:8000 and the alert inbox at http://localhost:8025.

> **Testing status:** the version without Docker was run and tested on Windows 11. The Docker and
> Kafka version is complete but has not been run yet, because Docker Desktop could not be installed
> on the development machine. Only the syntax of `docker-compose.yml` and the availability of the
> Docker images were checked.

**Without Docker** (Python 3.12, one process, in-memory queue instead of Kafka), on Windows:

```
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pdm.local
```

On Linux or macOS use `python3.12` and `.venv/bin/python`. A trained model is included in
`models/`. See the [runbook](docs/RUNBOOK.md) for configuration, operation and troubleshooting.

## Architecture

```
producer ──► [sensor-readings] ──► scorer ──► [predictions]    ──► web ──► browser
(simulator)      Kafka topic         │    └──► [machine-events] ──┘   REST + WebSocket
                                     └──► email / webhook
trainer ──► models/ ──► scorer, web
```

| Service | Module | Role |
|---|---|---|
| producer | `pdm/producer.py` | Streams 6 metrics per machine: temperature, vibration, pressure, rpm, current, acoustic level |
| trainer | `pdm/train.py` | Simulates labelled history, trains, evaluates and saves the model |
| scorer | `pdm/scorer.py` | Cleans readings, computes features, predicts, raises alerts |
| web | `pdm/web.py` | Dashboard, REST API and on-demand predictions (`POST /api/predict`) |

Shared modules: `simulator.py` (machine behaviour), `features.py` (used by both training and
scoring), `model.py`, `alerts.py`, `bus.py` (Kafka or in-memory), `store.py`, `config.py`.

## Requirements covered

| Requirement | Implementation |
|---|---|
| Streaming with at least 5 metrics | Kafka, 6 metrics, keyed by machine so order is preserved |
| Classifier for a 24 h window | XGBoost, compared with random forest and logistic regression |
| Real-time dashboard | Web app with live sensor values, failure probability, alerts and risk drivers |
| Alerts above a threshold | Email and webhook at 0.7 (configurable), with retries |
| Docker and runbook | `Dockerfile`, `docker-compose.yml`, `docs/RUNBOOK.md` |
| Missing data | Invalid values become NaN; features ignore NaN and XGBoost accepts it |
| Sensor drift | Most features compare a machine with its own recent past; drifting or stuck sensors are flagged |
| High-velocity streams | Batched scoring: about 3,900 readings/s in one process on a 16-thread laptop, without Kafka overhead |

## Model results

**The data is simulated**, so these numbers show that the method works, not how it would perform
on real equipment. The model was tested on 24 machines that were not used in training.

| Model (threshold 0.7) | Precision | Recall | PR AUC | ROC AUC |
|---|---|---|---|---|
| XGBoost | 0.89 | 0.67 | 0.88 | 0.97 |
| Random forest | 0.90 | 0.66 | 0.88 | 0.98 |
| Logistic regression | 0.88 | 0.70 | 0.86 | 0.97 |

The three models perform almost equally. XGBoost was chosen for practical reasons: it handles
missing values without imputation, explains each prediction (SHAP) and stays small (under 1 MB).

Recall here counts single readings. What matters in operation is whether a failure is announced
at all, so the test data was also replayed through the live alert rules:

- 106 of 110 failures were announced in advance, a median of 17 hours ahead.
- Of 111 alerts, 76 came within 24 h of the failure, 31 came 24 to 48 h before it, and 4 were false.

The missed failures are expected: about 8% of simulated faults develop within 2 to 8 hours.

## Design decisions

- **Split by machine, not by row.** Readings of one machine are correlated. A random split would
  leak information and inflate the scores.
- **One feature function for training and scoring**, so the two cannot diverge.
- **Alerts need 3 consecutive readings** above the threshold, then fire once per level. This
  prevents false alarms from noise and repeated messages for the same problem.
- **At-least-once processing.** Kafka offsets are committed only after results are stored.
- **Accelerated time.** One reading represents 10 minutes but is sent every second, so a day
  passes in under 2.5 minutes.

## Limitations

- For real equipment, replace the producer with a gateway to the actual sensors and retrain on
  maintenance records.
- The scorer keeps its sensor history in memory. After a restart it needs 6 hours of machine time
  (36 readings) before it predicts again, and may repeat an alert.
- The dashboard has no login. Compose therefore publishes it on localhost only.

## Tests

```
.venv\Scripts\python -m pytest
```

The tests cover features, data cleaning, alert rules and delivery, the scoring pipeline and the
web API. They train a small model, so they take around 15 seconds. They do not need Kafka.
