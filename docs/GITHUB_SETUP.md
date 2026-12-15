# GitHub Repository and Actions Setup

## Repository topology

- Application:
  `https://github.com/125355Kishore/Continous_Test`
- Automation:
  `https://github.com/125355Kishore/CoverageTesting`
- OTE:
  Create `https://github.com/125355Kishore/optimal-test-execution` only after
  secret validation and GitHub authentication succeed.

Keep these repositories independent. Do not merge application or automation
source into OTE.

## Initial OTE repository setup

1. Authenticate GitHub CLI:
   `gh auth login`
2. Create the repository without overwriting an existing name:
   `gh repo create 125355Kishore/optimal-test-execution --public --source . --remote origin --disable-issues --disable-wiki`
3. Push the initial branch:
   `git push -u origin main`

Do not force-push. If the repository already exists, configure the remote
with `git remote add origin <EXISTING_OTE_URL>` instead of recreating it.

The OTE workflow is staged in `.github/workflows/ote.yml`. It supports manual
dry-run and explicit dispatch; it must not be switched to automatic production
execution until protected-environment validation is complete.

## Protected environments

Create GitHub Environments named `development`, `staging`, and `production`.
Require approval for production. Store the baseline variables and mode values
as environment variables, not repository secrets.
