# manual_ci_server

A lightweight, Docker-based manual CI orchestration service built with Flask.

## Repository overview

This project acts as a small CI controller that receives Git webhook payloads, clones a target branch, builds and runs Docker-based test environments, executes tests, and promotes successful builds to stage/production folders.

## Project structure

- `app.py` – Main CI webhook service.
- `docker-compose.yml` – Multi-service local stack (CI + monitoring + mail notifications).
- `Dockerfile` – Image build for the CI service.
- `requirements.txt` – Python dependencies for the CI service.
- `monitoring/monitoring.py` – Health-check dashboard service.
- `monitoring/Dockerfile` / `monitoring/requirements.txt` – Monitoring service container config.
- `mail_notifications/mailing.py` – Email notification/log receiver service.
- `mail_notifications/Dockerfile` / `mail_notifications/requirements.txt` – Mail service container config.

## How it works (high-level flow)

1. A webhook calls `POST /payload` on the CI service.
2. The service parses the pushed branch from the webhook JSON.
3. It clones the configured external repository branch into a local testing directory.
4. It discovers Dockerfile/compose files, builds the app image, and starts a test stack.
5. It runs tests via `python3 test/tests.py`.
6. Test output is posted to the mail/log service (`/log`).
7. On success, the stack is promoted to stage or production, depending on branch logic.

## Guide: how to use this repository

### 1) Prerequisites

- Docker
- Docker Compose
- Python 3.10+
- Network access to clone the configured repository URL in `app.py`

### 2) Configure repository behavior

Before running, review and adjust hard-coded settings in `app.py` as needed:

- `REPOSITORY_URL` (source repository to clone)
- Branch rules (`weight`, `billing`, `master`)
- Directory paths (`test/`, `stage/`, `production/`)
- Test port (`TEST_PORT`)

### 3) Install dependencies (if running directly without Docker)

```bash
pip install -r requirements.txt
pip install -r monitoring/requirements.txt
pip install -r mail_notifications/requirements.txt
```

### 4) Run the stack with Docker Compose

```bash
docker-compose up --build
```

This starts:

- CI service (webhook endpoint)
- Monitoring service
- Mail notification service

### 5) Send a webhook payload

Trigger CI by sending a JSON payload to the CI server `POST /payload` endpoint with a `ref` field similar to:

- `refs/heads/weight`
- `refs/heads/billing`
- `refs/heads/master`

The service will run branch-specific test/deploy logic.

### 6) Check status

- `GET /health` on CI service for basic health.
- `GET /containers` on CI service to inspect running containers.
- `GET /monitor` on monitoring service for service availability checks.

## Important notes / caveats

- This appears to be an educational/demo manual-CI implementation, not a hardened production system.
- There are hard-coded values and credentials-related concerns that should be externalized to environment variables/secrets.
- Some code paths may need cleanup/refactoring and stronger error handling before production use.
