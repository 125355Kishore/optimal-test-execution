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

## Not locally verified

- GitHub CLI authentication.
- OTE repository creation or push.
- GitHub-hosted runner execution.
- Cross-repository private/public access.
- GitHub App or PAT permissions.
- Real repository dispatch.
- Live Cucumber/Maven execution.
- SMTP delivery.
- Durable baseline variable updates on a real GitHub runner.
- Application deployment workflow integration.

## Durable baseline requirement

The SQLite baseline is process-local by itself. Production uses the GitHub
Environment variable `OTE_LAST_SUCCESSFUL_APPLICATION_SHA` as the durable
baseline source. The workflow writes the variable only after the OTE report
reports `COMPLETED`, exit code `0`, and baseline status `advanced`.

Concurrent deployment protection uses a deployment-specific concurrency key.
Failed, partial, skipped, dry-run, stale, or unreported execution must not
advance the baseline.

## Publishing gate

Publishing is blocked until the OTE repository URL is confirmed, GitHub CLI
authentication succeeds, secret scanning passes, the full pytest suite passes,
packaging succeeds, and workflow YAML parses.
