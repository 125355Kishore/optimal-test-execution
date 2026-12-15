# GitHub Workflow Guide

## Manual staged validation

The `OTE GitHub-native validation` workflow is manually dispatchable with:

- exact application and automation commits;
- exact baseline commit;
- environment;
- requested mode;
- dry-run default;
- explicit test execution authorization;
- explicit baseline update authorization.

Start with `dry_run=true`. Only authorize Maven execution after the manual
runner and repository checkouts have been validated.

## Automatic deployment dispatch

Copy the template from
`.github/workflow-templates/application-deployment-ote.yml` into the application
repository after the existing deployment workflow has reached a successful
deployment status.

The template dispatches only for `deployment_status.state == success` and
passes `github.event.deployment.sha`, not `github.sha`, as the deployed commit.
It also sends a stable deployment ID and deployment URL.

This template is not installed in the application repository. The currently
inspected application workflow has no deployment stage or deployment-status
event, so do not trigger OTE from its build completion.

## OTE responsibility

OTE checks out exact SHAs, validates repository identity and worktrees, creates
a fresh manifest, applies existing safety policies, executes Maven only when
authorized, parses Cucumber/JUnit reports, and updates a baseline only after
complete successful execution.

## Rollout

1. Publish OTE.
2. Activate manual dry-run.
3. Validate GitHub-hosted runner checkouts.
4. Validate cross-repository access.
5. Run one authorized full-suite test environment.
6. Validate a shadow run.
7. Validate OPTIMAL subset filtering.
8. Validate reporting and baseline update.
9. Enable deployment-status dispatch.

Do not activate stages out of order.
