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

1. A GitHub push webhook calls `POST /payload` on the CI service.
2. The service parses the pushed branch from the webhook JSON.
3. It clones the configured external repository branch into a local testing directory.
4. It discovers Dockerfile/compose files, builds the app image, and starts a test stack.
5. It runs tests via `python3 test/tests.py`.
6. Test output is posted to the mail/log service (`/log`).
7. On success, the stack is promoted to stage or production, depending on branch logic.

## Check promotion decisions offline

Run from the repository root with Python 3.10+ and its standard library.

```bash
python3 -I -B -S -m unittest discover -s tests -p 'test_promotion.py' -bv
```

[The tests](tests/test_promotion.py) call `git_webhook()` with simulated
requests and a fake checkout. They inspect the test runner calls, Compose
commands, file copies and notifications that the controller would issue.
Ignored or malformed events stop before checkout. A passing
test result selects staging for `weight` and `billing`, or production per
service on `master`. A failed test, empty output or runner exception must
prevent that service's promotion. No Docker daemon or network is needed.

The tests cover failures in checkout, image build, test stack reset and
startup, deployment startup and the subsequent file copy. A setup failure
stops the test runner and promotion. A failed staging or production startup
stops the file copy. A successful Compose exit does not establish application
readiness. HTTP routing, real commands and deployments remain untested.

## Guide: how to use this repository

### 1) Prerequisites

- Docker
- Docker Compose
- Python 3.10+
- Network access to clone the configured repository URL in `app.py`

### 2) Configure repository behavior

When you run `app.py` directly, set these variables in the process environment.
The defaults are in `app.py`.

- `REPOSITORY_URL` (source repository to clone)
- `TESTING_DIR`, `STAGE_DIR`, `PRODUCTION_DIR` (workspace folders)
- `TEST_PORT` (temporary test environment port)
- Branch rules are currently `weight`, `billing`, and `master`

### 3) Install dependencies (if running directly without Docker)

```bash
pip install -r requirements.txt
pip install -r monitoring/requirements.txt
pip install -r mail_notifications/requirements.txt
```

### 4) Check the Compose setup before starting the stack

Check the root Dockerfile before building. If it still copies a
machine-specific SSH public key, the build will fail on a clean checkout.
Keep private keys out of the build context. The default repository URL
uses HTTPS. Private repositories may need separate runtime authentication.

The `ci` service in `docker-compose.yml` has no `environment` or `env_file`
entry. Exporting the variables in step 2 on the host alone will not pass
them to the container. Check the resolved service configuration before use.

Also check where production copies go. With the default working directory
and settings, `production/` resolves to `/ci/production/`. The Compose bind
mount targets `/ci/prod`, a different path.

```bash
docker-compose up --build
```

Once the build and startup succeed, the stack includes the following services.

- CI service (webhook endpoint)
- Monitoring service
- Mail notification service

### 5) Send a webhook payload

Trigger CI by sending a JSON payload to the CI server `POST /payload` endpoint with a `ref` field similar to:

- `refs/heads/weight`
- `refs/heads/billing`
- `refs/heads/master`

The full ref determines whether CI starts. For example, compare these pushes.

| JSON payload | Controller decision |
| --- | --- |
| `{"ref":"refs/heads/master","deleted":false}` | Start the master pipeline. Each service must pass its tests before promotion. |
| `{"ref":"refs/tags/master","deleted":false}` | Return HTTP 202 before checkout. A tag named `master` is still a tag. |

### 6) Check status

- `GET /health` on CI service for basic health.
- `GET /containers` on CI service to inspect running containers.
- `GET /config` on CI service to inspect current runtime configuration and allowed branches.
- `GET /monitor` on monitoring service for service availability checks.

## Important notes / caveats

- This appears to be an educational/demo manual-CI implementation, not a hardened production system.
- There are hard-coded values and credentials-related concerns that should be externalized to environment variables/secrets.
- Some code paths may need cleanup/refactoring and stronger error handling before production use.

## Webhook behavior details

Send a JSON object with a full Git branch ref. For example, a push to the
billing branch has `{"ref": "refs/heads/billing", "deleted": false}`.

| HTTP status | When the controller returns it |
| --- | --- |
| 400 | The payload is not a JSON object, `ref` is missing, blank or not a string, or an explicit `deleted` value is not a boolean. |
| 202 | The push deletes a ref, or the ref is outside the exact allowlist. The controller skips checkout and all build steps. |
| 500 | Checkout, image build, test stack reset, test stack startup, deployment startup or the post-start file copy failed. The controller stops processing the push. It does not roll back services that have already started. |
| 200 | The controller finishes processing a push to `refs/heads/weight`, `refs/heads/billing` or `refs/heads/master`. This status alone does not indicate that tests passed or promotion succeeded. |

If the copy step fails, check the running service and destination before
retrying. The old copy may already have been removed. The controller has
already attempted to report the test result and, in production, send mail.

Omitting `deleted` is equivalent to `false`. A tag or a nested branch with
the same final name as an allowed branch does not select that branch.
