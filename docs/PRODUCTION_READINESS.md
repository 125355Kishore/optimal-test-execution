# OTE GitHub Production Readiness

## Implemented locally

- GitHub repository payload and deduplication validation.
- Exact deployed-SHA dispatch payload template.
- Manual and repository-dispatch OTE workflow template.
- Exact application and automation checkout pins.
- Protected environment and explicit execution authorization.
- Runner `PATH` Maven resolution.
- Cucumber/JUnit scenario filtering validation.
- Optional SMTP reporting with explicit authorization.
- Environment and commit-scoped baseline policy.
- Atomic SQLite baseline update for a local runner/database.
- Rollback and failure handling in existing integration code.
- Java 17/Maven runner smoke check and stable workflow report bundle.
- HTTPS `COVERAGE_APP_URL` validation for authorized hosted-runner execution.

## Not locally verified

- GitHub CLI availability (Git Credential Manager was used to publish).
- Cross-repository private-repository access.
- GitHub App or PAT permissions.
- Real repository dispatch.
- Live Cucumber/Maven execution.
- SMTP delivery.
- Durable baseline variable updates on a real GitHub runner.
- Application deployment workflow integration.
- Confirmed reachable non-production application URL.
- SMTP duplicate-delivery suppression across workflow reruns.

## Durable baseline requirement

The SQLite baseline is process-local by itself. Production uses the GitHub
Environment variable `OTE_LAST_SUCCESSFUL_APPLICATION_SHA` as the durable
baseline source. The workflow writes the variable only after the OTE report
reports `COMPLETED`, exit code `0`, and baseline status `advanced`.

Workflow concurrency is serialized by deployment environment. Failed,
partial, skipped, dry-run, stale, rollback/divergent, or unreported execution
must not advance the baseline.

## Phase 12 execution gate

The known application workflow builds and starts the application for its own
UI automation but has no deployment-success stage. OTE does not attach to a
build-complete event or infer an environment URL. A real automation run is
blocked until an HTTPS non-production `COVERAGE_APP_URL` is confirmed and the
appropriate GitHub Environment is configured. Dry-run validates Java/Maven
availability and reports but does not execute Maven tests, send email, update
the durable baseline, or call an LLM.

GitHub-hosted dry-run
[49599611899](https://github.com/125355Kishore/optimal-test-execution/actions/runs/49599611899)
succeeded with Temurin Java 17.0.21 and Maven 3.9.15. Both pinned repository
checkouts passed validation and the stable report bundle was complete. The
selection remained FULL (8 selected, 0 excluded); execution stayed
`NOT_EXECUTED`. This confirms runner readiness only, not application
availability or automation correctness.

## Publication status

OTE is published at
https://github.com/125355Kishore/optimal-test-execution. The published commit
is `df054af6a77d3745f1df3642dc44e07bda726762`. The full local pytest suite
passed (175 tests), and the active workflow YAML parsed and completed a
GitHub-hosted dry-run. Secret scanning with Gitleaks was not verified; prior
installation attempts were blocked by network resets. Do not claim that scan
passed.
