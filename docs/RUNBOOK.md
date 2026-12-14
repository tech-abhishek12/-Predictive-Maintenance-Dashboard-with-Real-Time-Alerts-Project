# Runbook

## 1. Deploy

The Docker deployment has not been run yet (see the testing status in the README). To run the
project without Docker, follow the quick start in the README.

Prerequisites: Docker Desktop (or Docker Engine with Compose v2), 4 GB of free memory, free ports
8000 and 8025.

1. Optional: copy `.env.example` to `.env` and adjust it.
2. Start everything: `docker compose up --build -d`
3. Check: `docker compose ps`. `kafka` and `dashboard` should be healthy, `producer` and `scorer`
   running. `create-topics` and `trainer` run once and then exit with code 0.
4. Open http://localhost:8000. Machines appear within seconds, as the producer first sends
   three days of history.
5. Alert emails arrive in the test inbox at http://localhost:8025.

Stop with `docker compose down`. Add `-v` to also delete the trained model volume.

## 2. Configure

Set these in `.env` for Docker, or as environment variables for `python -m pdm.local`.
Apply changes with `docker compose up -d`.

| Variable | Default | Meaning |
|---|---|---|
| `ALERT_THRESHOLD` | 0.7 | Failure probability that triggers an alert |
| `ALERT_WEBHOOK_URL` | empty | Receives alerts as JSON POST; Slack and Discord URLs work directly |
| `SMTP_HOST`, `SMTP_PORT` | Mailpit in Docker | Mail server |
| `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_STARTTLS` | empty | Mail server login and encryption |
| `ALERT_EMAIL_FROM`, `ALERT_EMAIL_TO` | example addresses in Docker | Sender and recipient |
| `MACHINE_COUNT` | 12 | Simulated machines |
| `TICK_SECONDS` | 1.0 | Seconds between readings; 0.2 makes a faster demo |

A critical alert follows when the probability reaches 0.9.

To test the webhook, open https://webhook.site, copy the URL shown there into
`ALERT_WEBHOOK_URL` and wait for the next alert. In PowerShell without Docker:

```
$env:ALERT_WEBHOOK_URL = "https://webhook.site/your-id"
$env:TICK_SECONDS = "0.2"
.venv\Scripts\python -m pdm.local
```

Never commit `.env`: it can contain passwords and secret webhook URLs.

## 3. Respond to an alert

1. Select the machine on the dashboard and read "What drives the current risk".
2. Use the table to choose what to inspect first.
3. Plan maintenance within 24 hours; for a critical alert, as soon as possible.

| Main drivers | Likely cause |
|---|---|
| Vibration, acoustic level, temperature | Bearing wear |
| Temperature, with slightly higher current | Cooling fault |
| Falling pressure and speed | Seal leak |
| Current up, speed down | Motor winding fault |

A yellow data quality note means a sensor is missing, stuck or drifting. Check the sensor first.

## 4. Retrain the model

```
docker compose run --rm trainer python -m pdm.train
docker compose restart scorer dashboard
```

Without Docker: `.venv\Scripts\python -m pdm.train` (about 3 minutes), then restart the
application. Compare the logged scores with those in the README before relying on a new model.

## 5. Monitor and troubleshoot

Logs: `docker compose logs -f scorer`. Health check: http://localhost:8000/api/health.
API documentation: http://localhost:8000/docs.

| Symptom | Check |
|---|---|
| "No new readings" on the dashboard | `docker compose ps`, then the logs of `producer` and `scorer` |
| A machine shows "Collecting data" | Normal after a repair or restart; needs 36 readings |
| No emails or webhook calls | Scorer log: failed deliveries are tried 3 times and then reported |
| "Saved model uses different features" | Features changed since training: retrain (section 4) |
| Port already in use | Change the left port number in `docker-compose.yml`, or set `WEB_PORT` without Docker |
| Code changes have no effect | Rebuild: `docker compose up --build -d` |
| `pip` or `venv` fails on Windows with path errors | Move the project to a short path such as `C:\projects\pdm` |

Consumer lag, which shows whether the scorer keeps up:

```
docker compose exec kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group scorer
```

## 6. Scale

Topics have 3 partitions, so up to 3 scorers can share the load:
`docker compose up -d --scale scorer=3`. Readings are keyed by machine, so one scorer handles all
readings of a machine. For production use several Kafka brokers with replication, TLS and
authentication, and put the dashboard behind a login.
