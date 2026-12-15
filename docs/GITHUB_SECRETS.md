# GitHub Secrets and Permissions

## Required secrets

- `OTE_CROSS_REPO_READ_TOKEN`: read-only contents access to the application
  and automation repositories.
- `OTE_BASELINE_WRITE_TOKEN`: contents or actions variable permission for
  updating the environment baseline variable.
- `OTE_DISPATCH_TOKEN`: contents read plus actions write or repository dispatch
  permission for application-to-OTE dispatch.

Never store PAT values in source files or workflow logs.

## Optional secrets

- `OTE_LLM_API_KEY`
- `OTE_LLM_ENDPOINT`
- `OTE_LLM_API_VERSION`
- `OTE_SMTP_HOST`
- `OTE_SMTP_PORT`
- `OTE_SMTP_USERNAME`
- `OTE_SMTP_PASSWORD`

The SMTP password is used only when `OTE_AUTHORIZE_EMAIL=1` and all SMTP
configuration values are present.

## Environment variables

For each protected environment configure:

- `OTE_LAST_SUCCESSFUL_APPLICATION_SHA`
- `COVERAGE_APP_URL` (reachable HTTPS application URL for hosted-runner tests)
- `OTE_APPLICATION_REPOSITORY_URL`
- `OTE_AUTOMATION_REPOSITORY_URL`
- `OTE_AUTOMATION_COMMIT`
- `OTE_REQUESTED_MODE`
- `OTE_PRODUCTION_EXECUTION_APPROVED=1` for approved production runs only

The workflow treats missing baseline variables as first-deployment state. It
does not infer a deployed SHA from branch HEAD.

Execution fails closed when `COVERAGE_APP_URL` is unset, malformed, or points
to localhost from a GitHub-hosted runner. Dry-run does not require an
application URL. SMTP settings and explicit email authorization are optional;
email remains off unless separately authorized.

## Recommended GitHub App permissions

If cross-repository authentication is moved from PATs to a GitHub App:

- Contents: read for application and automation repositories.
- Actions: write only for repository dispatch, if dispatch is app-owned.
- Actions variables: write only where the baseline environment variable is
  changed.
- Metadata: read.

Install the app only on the three specified repositories and on no additional
repositories.
