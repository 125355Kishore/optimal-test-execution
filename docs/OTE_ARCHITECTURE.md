# OTE Architecture Assessment

## 1. Discovery Scope

This document includes read-only discovery, Phase 7.5 validation, and Phase 8
integration validation. It inspected:

- Application repository: `https://github.com/125355Kishore/Continous_Test`
- Automation repository: `https://github.com/125355Kishore/CoverageTesting`
- Application default branch: `main`
- Application inspected commit: `e26be6baeae1ec20480217ff7ae9c8f59dad1da6`
- Automation default branch: `main`
- Automation inspected commit: `b762e9e3278758c7eadc3c2ed7c58d3578c3a08b`

Both local checkouts were verified at the inspected commits. The application and
automation repositories remain read-only; OTE has not run their build or tests.

## 2. Application Architecture Assessment

### Technology Stack

- Monorepo managed with npm workspaces.
- Backend: Node.js, Express, TypeScript.
- Frontend: React 18, Vite, TypeScript.
- UI dependencies include Axios and Recharts.
- Gherkin parsing uses `@cucumber/gherkin` and `@cucumber/messages`.
- Azure OpenAI integration uses the OpenAI TypeScript SDK.
- Tests use Jest in the backend and Vitest in the frontend.

### Repository Layout

```text
packages/backend/src/
  analyser/coverage-analyser.ts
  analyser/test-code-mapper.ts
  parser/gherkin-parser.ts
  routes/analyse.ts
  routes/map.ts
  index.ts
packages/frontend/src/
  App.tsx
  components/
  types.ts
scripts/build-test-selection.js
.github/workflows/app-ui-automation.yml
examples/features/
```

### Application Behavior

The application is a test coverage analyzer:

- Accepts a Gherkin feature directory and analysis context.
- Parses Gherkin features and scenarios.
- Calls Azure OpenAI to identify impacted tests and coverage gaps.
- Exposes a map-building API that connects changed application files to Gherkin scenarios.
- Serves a React GUI for analysis and JSON export.
- Supports mock coverage analysis without an API credential.

### Backend APIs

- `GET /api/health`
- `GET /api/analyse/status`
- `POST /api/analyse/path`
- `POST /api/map/build`

The backend listens on port `5000` by default; the README separately mentions an example backend port of `3001`, so configuration and documentation should be verified during implementation.

### Existing Source-to-Test Mapping

The application repository already contains a preliminary `TestCodeMapper`:

- Normalizes changed file names and source content into meaningful tokens.
- Parses Gherkin features and scenarios.
- Searches Java and JavaScript/TypeScript test code for token overlap.
- Assigns a score and high/medium/low confidence.
- Falls back to the full suite if no high-confidence selection is produced or a source file is unmapped.

This implementation is repository-specific and heuristic. It is useful as a reference but is not an adequate basis for the independent OTE engine because it lacks version baselines, changed-symbol analysis, dependency graphs, SQLite inventory storage, audited safety decisions, and a robust LLM provider abstraction.

## 3. Automation Framework Assessment

### Technology Stack

- Java 17 Maven project.
- Selenium 4.20.
- Cucumber 7.18.
- JUnit 4.
- PicoContainer.
- WebDriverManager.
- Extent Reports and PDF reporting.
- Healenium self-healing.
- Lombok and Apache POI.

### Repository Layout

```text
PIMS/
  pom.xml
  run_tests.bat
  README.md
  src/test/java/
    pageObject/
    stepDefinitions/
    testRunners/
    utlis/
  src/test/resources/
    Config.properties
    extent.properties
    extent-config.xml
    features/
    testData.json
```

### Test Organization

- Cucumber features are under `PIMS/src/test/resources/features`.
- Inspected suite: `test-coverage-analyser.feature`.
- The suite currently has eight named scenarios covering field validation, tabs, and JSON export.
- Step definitions are in `TestCoverageAnalyserSteps.java` and `TestCoverageAnalyserContext.java`.
- Page interactions are encapsulated in `TestCoverageAnalyserPage.java`.
- `TestRunner.java` uses JUnit and Cucumber, includes all features under the resources directory, and produces HTML and JSON Cucumber reports plus Extent reports.

### Execution Command

The primary Maven command is:

```bash
mvn --batch-mode -Dtest=TestRunner test
```

It can be filtered with:

```bash
-Dcucumber.filter.name="<scenario regex>"
```

The inspected CI also runs the project under `xvfb-run`. The app URL is supplied through `COVERAGE_APP_URL`, and Chrome can be headed or headless through `Config.properties`.

## 4. Existing CI/CD Execution Flow

The application repository currently owns `.github/workflows/app-ui-automation.yml`.

Its flow is:

1. Trigger on push or pull request to `main`, or manual workflow dispatch.
2. Check out the application with full history.
3. Check out `125355Kishore/CoverageTesting` at `main`.
4. Install Node.js 20 and Java 17.
5. Install Chrome.
6. Determine a baseline commit from PR base, push `before`, or workflow input/previous commit.
7. Run `git diff --name-only` and filter generated/dependency directories.
8. Install and build the application.
9. Validate Azure OpenAI secrets.
10. Start frontend and backend processes.
11. Send changed files to the existing `/api/map/build` endpoint.
12. Run `scripts/build-test-selection.js`.
13. Execute only high-confidence scenarios or the full suite as fallback.
14. Upload test maps, selections, reports, and application logs.

This already provides a partial impact-selection prototype. It should be preserved initially, not overwritten. OTE should begin as proposed integration artifacts and a separate engine that can be introduced incrementally.

## 5. Phase 7: Test Execution Orchestration

### Existing Automation Contract

The inspected automation checkout is a Git repository with its Maven project in
`PIMS/`. OTE does not change that checkout. Its runner is
`testRunners.TestRunner`, configured for Cucumber/JUnit with:

- Cucumber Java and Cucumber JUnit 7.18.1.
- JUnit 4.13.2.
- Maven Surefire 3.2.5, configured with the JUnit 4 provider and runner include.
- Java 17. The Maven CLI version is supplied by the execution environment, not
  pinned in the automation `pom.xml`.
- Cucumber JSON and HTML plugins, plus the Extent Cucumber adapter. The
  automation configuration also creates Extent HTML and PDF output.

### Selection and Command Generation

`execute-tests` consumes the Phase 6 execution manifest. Before building a
command, OTE validates the schema and SHA fields, checks that the automation
checkout is clean and at the exact manifest commit, reads the existing
`Config.properties`, and compares every selected/excluded scenario identifier
with the current feature files. When `--application-repo` is supplied, its
checked-out commit must also match the manifest.

For `FULL`, OTE invokes the existing Maven runner without narrowing its feature
set. `OPTIMAL` and `EXTENDED` use Cucumber's supported feature path plus line
references and `cucumber.filter.name`. Before command generation, references
are resolved against the checked-out Gherkin source and stable scenario
identity. A stale line is refreshed only when the feature path and scenario
identity resolve unambiguously; a line naming a different scenario heading,
an ambiguous duplicate name, or a mismatched stable ID is rejected. Scenario Outline example
rows retain separate stable identities and use their row source line for
filtering. `SHADOW` preserves the optimal prediction while planning/executing
the complete suite. If precise filtering cannot be guaranteed, OTE fails
closed.

The existing Phase 6 manifest contains stale line numbers for its eight
scenarios. OTE reconciles stale source lines only after checking the scenario's
feature, name, and containing scenario block; it emits a validation warning.
The current effective mode is `FULL`, so the generated command remains the
unfiltered suite command.

The generated command is an argument array and is passed to Python
`subprocess.run` with `shell=False`. Maven output and failure details are
redacted before inclusion in OTE reports. Running requires `--execute`;
omitting it (or specifying `--dry-run`) only validates and reports the plan.

```powershell
python -m ote execute-tests `
  --manifest execution_manifest.json `
  --automation-repo .reference\CoverageTesting `
  --dry-run `
  --output execution-report.json
```

`--application-repo` is required. The application checkout must match the
manifest's actual HEAD, expected repository identity, available baseline, and
clean worktree. Legacy manifests without identity require
`--application-identity`. Other controls include `--timeout`, `--report-dir`,
`--database`, and `--shadow`. `--report-dir` is the location recorded for OTE
artifacts; Maven continues to write framework reports under the automation
project's existing `target/` paths.

### Results, Persistence, and Limitations

OTE prefers a newly-written Cucumber JSON report and falls back to newly-written
Surefire JUnit XML if JSON is unavailable. It records scenario outcomes as
passed, failed, error, or skipped; selected scenarios absent from a partial
report remain not executed, and excluded scenarios remain not selected. A
successful Maven exit without a fresh structured report is
`COMPLETED_WITHOUT_REPORTS`, not a pass. Execution metadata and report paths
are stored in the OTE SQLite `test_executions` table through additive,
`IF NOT EXISTS`/column-aware migrations.

The Extent HTML/PDF output is generated by the existing framework but is not
used to calculate scenario counts. A JUnit XML fallback may not provide enough
feature/line metadata to associate every testcase with a manifest ID; totals
are still reported from actual XML testcase results and unmapped IDs are not
marked passed. The application revision is now checked against a required checkout and
identity, not merely SHA format.

Phase 7 does not add GitHub Actions integration or initiate any deployment.

## Phase 7.5: Reliability and Verified Mapping

### Stable scenario identity and revision validation

`ote.execution.scenario_resolver.CucumberScenarioResolver` resolves manifest
references against the exact, clean automation commit. It records a
commit-independent stable scenario ID together with feature path, scenario
kind/name, duplicate occurrence, scenario source line, and (for outlines)
example-row index and line. Structured references may include the stable ID,
source location, and automation commit. Legacy line IDs are refreshed only
when resolution remains unambiguous and the referenced source line does not
belong to a different scenario. Duplicate/overlapping references fail closed.

`ote.repositories.revision.GitRevisionValidator` checks the actual Git root,
HEAD, expected repository identity, baseline object availability, and clean
worktree. `execute-tests` requires `--application-repo`; generated Phase 6
manifests record application and automation repository identities. Legacy
manifests without an application identity require `--application-identity`;
otherwise revision validation fails closed.

The Cucumber adapter uses `feature:line` and `cucumber.filter.name`, mechanisms
supported by the checked-in Cucumber 7.18.1/JUnit 4.13.2 runner. For Scenario
Outline rows, the adapter filters on the Examples row line and the outline's
base name rather than treating row values as a scenario name. If report output
cannot identify a row precisely, that result is not attributed to a different
scenario.

### Evidence verification and readiness

`ote.mapping.verification.VerifiedMappingEngine` supplements Phase 4 candidate
mappings; candidate evidence is never auto-promoted. It traces a Cucumber step
definition to an imported page object and called method, then verifies an exact
Selenium DOM-ID/CSS-ID locator against an application JSX `id`, or an exact
XPath text predicate against rendered application JSX text. Each verified
record includes application component ID, application source file/line,
automation locator, page-object method, step-definition file/line, both commit
SHAs, evidence reference, status, and explanation. Similar names and
descriptions alone remain INFERRED or UNKNOWN.
It also links literal frontend `fetch`/Axios paths to matching Express route
mounts and method/path declarations. For scenarios that call the page object's
analysis-submit method, evidence includes the exact button locator, frontend
callback/fetch, backend mount, and route declaration.

The dependency report captures normalized static edges, shared dependencies,
reverse impact relationships, unresolved local imports, dynamic imports,
dependency cycles, and unresolved Cucumber steps. OPTIMAL readiness is false
if any scenario lacks verified mapping evidence, the dependency graph has
unresolved/dynamic relationships, Cucumber steps remain unresolved, cycles
need review, or no application components were discovered. Selection consumes
this readiness result and preserves FULL fallback; no-op selection does not
bypass a blocked readiness report.

Authorized manual review is available through `review-mappings` and
`approve-mapping`. Approval requires an exact reviewer in the
`OTE_MAPPING_REVIEWERS` environment variable, a current clean checkout at both
report SHAs, a report evidence reference, and a complete dependency assessment
without unresolved Cucumber steps or cycles. The approval record stores
reviewer, timestamp, both revisions, scenario/component IDs, and evidence
references in additive SQLite tables. Human review is explicit; inferred
evidence is never promoted automatically.

### Known limitations

- The static Gherkin/Java/JSX analysis is conservative and is not a compiler or
  runtime browser trace.
- Dynamic dependency expressions and unresolved imports intentionally block
  OPTIMAL readiness.
- UI-text evidence is exact source-to-source locator matching; it does not
  prove runtime visibility or backend behavior.
- Cucumber/JUnit reports without a precise feature/row location may be reported
  as unexpected or not executed rather than assigned by a guessed name.
- Manual approval cannot bypass dependency completeness or stale revisions.

### Real repository validation

Read-only review was run against application commit
`e26be6baeae1ec20480217ff7ae9c8f59dad1da6` and automation commit
`b762e9e3278758c7eadc3c2ed7c58d3578c3a08b`. All 8 scenario references resolved
at the pinned automation revision; stale manifest line numbers were refreshed
unambiguously. The review found 8 `DIRECT_VERIFIED`, 0 `INFERRED`, and 0
`UNKNOWN` scenario mappings. Dependency analysis reported 171 edges, 13 shared
dependencies, 2 cross-module relationships, and no unresolved imports, dynamic
dependencies, cycles, or unresolved Cucumber steps. The application checkout
identity, expected HEAD, baseline availability, and clean worktree checks
passed. The resulting review reports `optimal_ready: true` with no blocking
reasons; this does not rewrite or override an existing Phase 6 selection.

The execution dry-run independently validated both repository checkouts and
the manifest. It retained requested `OPTIMAL` / effective `FULL`, selected all
8 scenarios, and generated:

```text
mvn.CMD --batch-mode -f pom.xml -Dtest=TestRunner test
```

Execution status was `NOT_EXECUTED` (0 executed, 8 not executed); all reported
safety checks passed. No automation tests were launched.

## Phase 8: Cross-Repository GitHub Actions Integration

The `ote.integration` package validates GitHub repository URLs, exact commit
SHAs, baseline availability, worktree state, current inventory, and mapping
evidence before creating a fresh selection. The canonical repository
identities returned by revision validation are persisted in the manifest;
local checkout paths cannot stand in for validated remote identities.

The reviewable workflow template is
`.github/workflow-templates/ote-integration.yml`, outside the active
`.github/workflows/` directory. It supports manual dispatch and a
dry-run-only repository-dispatch path, uses exact-SHA checkouts with
`persist-credentials: false`, and requests only `contents: read`. It is not
installed or triggered by OTE. The application's existing workflow was
inspected but not modified.

Workflow preflight validates allowlisted HTTPS GitHub URLs, full commit SHAs,
mode/environment values, and required credentials. Dry-run is the default.
Automation execution requires explicit execution and authorization flags;
production additionally requires protected-environment approval. LLM analysis
is separately opt-in. The pipeline emits unique JSON artifacts for change
analysis, impact analysis, mapping review, execution manifest, execution
report, integration summary, and selection comparison.

Environment baselines use additive SQLite storage. Advancement requires
complete successful execution and a transactional expected-old-SHA check.
Dry runs or failed, partial, skipped, and unreported execution cannot advance
the baseline. The workflow updates the protected environment variable only
after the report confirms both successful completion and the SQLite update.
Cross-repository checkout uses `OTE_CROSS_REPO_READ_TOKEN`; baseline updates
require separate `OTE_BASELINE_WRITE_TOKEN`. Production execution also
requires `OTE_PRODUCTION_EXECUTION_APPROVED=1`.

No email delivery mechanism was present in the inspected repositories. The
integration report records email as prepared-only and never sends it. Dry-run
does not execute tests, deploy, trigger a live workflow, send email, advance a
baseline, or call an LLM.

### Real-repository dry-run validation

The pipeline was run read-only against application commit
`e26be6baeae1ec20480217ff7ae9c8f59dad1da6`, baseline
`8a024de0976c9f208f5784b6c2dfbce7781698a0`, and automation commit
`b762e9e3278758c7eadc3c2ed7c58d3578c3a08b`. Revision identity, expected
HEADs, baseline availability, clean application worktree, manifest freshness,
scenario identifiers, generated command, and environment configuration
checks passed. Current mapping readiness was 8 verified, 0 inferred, and 0
unknown (`optimal_ready: true`).

Requested mode was `OPTIMAL`, but effective mode remained `FULL`: the fresh
change analysis contained shared configuration/package changes, new
functionality, and unsupported/unknown impact. All 8 scenarios were selected
and none excluded. The plan was:

```text
mvn.CMD --batch-mode -f pom.xml -Dtest=TestRunner test
```

Execution remained `NOT_EXECUTED` (0 executed, 8 not executed), with no
fabricated pass/fail results. The baseline was not advanced. The generated
report is in `phase8-validation/`.

## 5. Proposed OTE Architecture

OTE should remain independent of both source repositories and communicate through commands, APIs, artifacts, and GitHub Actions.

```text
CLI / workflow entry
        |
Configuration
        |
Repository Connector
        |
Git Change Analyzer -> Source/Dependency Analysis
        |
Test Discovery -> Test Knowledge Base (SQLite)
        |
Static / Verified / LLM Impact Evidence
        |
Deterministic Test Selection Engine
        |
Execution Orchestrator
        |
Reporting -> JSON / Markdown / artifacts / optional approved notification
```

### Module Responsibilities

1. **Repository Connector**: authorized read-only checkouts or remote Git operations; no writes to reference repositories.
2. **Git Change Analyzer**: baseline resolution, Git diff classification, merge/force-push handling, and structured change metadata.
3. **Source Code Analyzer**: language-aware symbol, route, and configuration extraction.
4. **Dependency Analyzer**: package and source dependency graphs, shared utility classification, and transitive impact expansion.
5. **Automation Test Discovery**: framework-specific parsers for Cucumber, Java step definitions, page objects, tags, and Maven commands.
6. **Test Knowledge Base**: SQLite storage behind a replaceable repository interface.
7. **LLM Impact Analyzer**: provider abstraction for Azure OpenAI/OpenAI-compatible APIs, strict JSON schema, secret redaction, and prompt-injection defenses.
8. **Test Selection Engine**: deterministic OPTIMAL, EXTENDED, FULL, DRY-RUN, and SHADOW decisions using validated evidence.
9. **Execution Orchestrator**: manifest generation and framework-specific command execution.
10. **GitHub Actions Integration**: reviewable, non-active workflow templates that invoke OTE without replacing existing CI.
11. **Reporting Engine**: selection evidence, execution results, reduction metrics, and fallback reasons.

### Safety Boundary

The LLM is advisory. Static evidence, inventory validation, explicit verified mappings, baseline quality, unmapped changes, and deterministic safety rules decide whether reduced execution is permitted. Any missing, ambiguous, or critical unknown must trigger a broader or full suite.

## 6. Recommended Technology Stack

- Python 3.11+.
- `pydantic` for configuration and LLM response validation.
- `pytest` and `pytest-cov`.
- `PyGithub` or GitHub REST API only for an integration phase, not as a core Git dependency.
- `GitPython` or subprocess Git operations for repository analysis.
- SQLite for the knowledge base.
- Tree-sitter as the preferred incremental language parser, with conservative fallback parsers.
- `httpx` for bounded, retriable HTTP calls.
- `jsonschema` or Pydantic for schema validation.
- Provider-neutral OpenAI-compatible client abstraction, with Azure-specific configuration in adapters.
- GitHub Actions YAML and shell wrappers for integration.

Avoid early dependencies on databases, dashboards, or services not required for the first usable engine.

## 7. Test Impact Mapping Strategy

### Evidence Layers

1. **Static evidence**: changed file and symbol; imports and references; routes/APIs; package exports; shared utility usage.
2. **Application route evidence**: frontend calls, backend endpoints, HTTP paths, handlers, and related UI components.
3. **Automation metadata**: feature name, scenario name, steps, tags, page objects, step-definition methods, and Maven filters.
4. **Relationship evidence**: application feature -> route/service/component -> page object/step -> scenario.
5. **Verified mapping evidence**: mappings accepted from prior successful review or shadow validation.
6. **LLM evidence**: semantic change and test relationships, never used alone to exclude tests.
7. **Runtime evidence**: coverage or execution telemetry once available.

### Selection Rules

- LLM-recommended IDs must exist in the test inventory.
- Direct and transitive impacts remain separate evidence types.
- Shared utilities and configuration changes are treated conservatively.
- Deleted or renamed symbols/features require fallback or explicit verified handling.
- Missing baseline, invalid baseline, force-push ambiguity, merge uncertainty, or failed analysis triggers full or extended regression.
- Zero selected tests requires a verified no-impact mapping; otherwise it falls back.
- Critical, unmapped, or unknown impacts trigger broad coverage.
- Unexecuted tests are always recorded as not selected or skipped, never passed.

## 8. LLM Integration Strategy

Build a provider interface with Azure OpenAI and OpenAI-compatible implementations behind the same contract.

LLM requests will include only redacted, bounded diffs and metadata:

- Commit and baseline metadata.
- Changed-file summaries and allowed source excerpts.
- Extracted symbols/routes/dependencies.
- Application feature metadata.
- Existing test inventory.
- Verified mappings.

Repository content must be treated as untrusted prompt data. Raw environment files and secrets must be excluded before prompt construction. The response must validate against a Pydantic schema and be checked against inventory IDs.

Retries should use bounded exponential backoff and no more than a small configured maximum. Timeouts and provider failures must fail into deterministic fallback, not omission.

Cache only stable keyed inputs and validated results. Do not cache safety decisions across changed baselines or environment identities.

## 9. GitHub Actions Integration Design and Status

Recommended pattern:

1. The application workflow continues build/deployment.
2. After deployment, it dispatches a dedicated OTE workflow or invokes an OTE reusable action.
3. Inputs include application repository, deployed SHA, baseline SHA, environment, automation repository revision, and mode.
4. OTE checks out both repositories in read-only/reference mode.
5. OTE analyzes exact deployed SHAs.
6. OTE produces a manifest and selection report.
7. OTE dispatches or executes the existing Maven framework.
8. OTE captures Cucumber, Extent, logs, and Maven results.
9. Reporting integration can reuse the existing artifacts/email mechanism only after approval.

Use:

- Least-privilege `contents: read`.
- Repository dispatch or a dedicated OTE repository workflow.
- GitHub Environments for separate baselines.
- GitHub Secrets for provider credentials.
- Short-lived PAT or GitHub App token with only required repository access.
- `workflow_dispatch` and `repository_dispatch` inputs with allowlists.
- Cross-repository artifact handoff only after schema validation.

The Phase 8 template is under `.github/workflow-templates/` and is not an
active workflow. Existing application workflows are not modified or triggered.

## 10. Phase 10 GitHub-Native Deployment Integration

The application repository dispatches OTE only from a successful
`deployment_status` event. The dispatch payload pins the deployed application
SHA, automation SHA, environment, baseline (when available), mode, deployment
URL, and stable deployment ID. Repository dispatch and workflow dispatch are
fail-closed; no developer-local path or checkout is part of the contract.

The OTE workflow template remains inactive under
`.github/workflow-templates/`. It requires pinned Python/Java setup,
cross-repository read credentials, protected environments, explicit execution
authorization, and explicit production approval. Maven is resolved only from
the runner `PATH`; no local `C:\...` executable path is used.

Environment baselines remain environment-specific and atomically advance only
after complete passing execution. A missing baseline for a first deployment
uses the deployed SHA as an initialization baseline and never weakens selection
safety. Concurrent deployments use deployment-specific concurrency keys.

Email delivery is optional and prepared-only by default. SMTP delivery requires
separate explicit authorization plus complete SMTP secrets and is never used
for automatic live activation. GitHub workflow files are templates and must
not be moved into `.github/workflows` or activated without approval.

## 11. Recommended Project Folder Structure

```text
ote-engine/
  config/
  src/
    ote/
      repository/
      change_analysis/
      source_analysis/
      dependency/
      test_discovery/
      knowledge_base/
      llm/
      selection/
      execution/
      reporting/
      integrations/
      cli.py
  tests/
    unit/
    integration/
    fixtures/
  workflows/
  docs/
  pyproject.toml
  README.md
  .env.example
```

Avoid placeholder modules. Create only modules needed by the active implementation phase.

## 11. Technical Risks and Limitations

1. **Heuristic mapping weakness**: filename and token overlap cannot prove impact or safety.
2. **Unknown application architecture**: this repository is a test coverage app, not the insurance settlement system described by `Req.txt`; OTE must not assume `Req.txt` represents deployed application behavior.
3. **Incomplete automation inventory**: only one Cucumber feature was discovered in the inspected automation repository.
4. **Current CI coupling**: changed-file detection and test selection are implemented inside the application repository.
5. **Baseline ambiguity**: push events can have zero or missing `before` SHAs; merge and force-push scenarios require explicit policies.
6. **LLM nondeterminism**: recommendations vary unless constrained and validated.
7. **Prompt injection**: source code, feature descriptions, and test names are untrusted inputs.
8. **Secret exposure**: diffs and feature files may contain credentials or personal data.
9. **Execution equivalence**: Cucumber name filtering must be proven against scenario names and runner behavior.
10. **Coverage claims**: reduced test count is not equivalent to reduced execution time or complete regression safety.
11. **Shadow validation**: prediction misses can remain hidden until sufficient historical runs exist.
12. **Read-only repository access**: local Git analysis requires credentials and a suitable local clone; neither is assumed available.

## 12. Files to Create or Modify

### Create

- `docs/OTE_ARCHITECTURE.md`
- `docs/OTE_IMPLEMENTATION_PLAN.md`

No other files are modified or created as part of the first task.

### Application and Automation Repositories

- No source files.
- No automation scripts.
- No existing workflows.
- No deployments or test execution.

*** Add File: docs/OTE_IMPLEMENTATION_PLAN.md
# OTE Implementation Roadmap

## Objective

Create an independent, reusable Python OTE engine that identifies potentially impacted automation tests and produces safe, deterministic selection decisions. The first task is discovery and design only; implementation begins only after explicit approval.

## Phase 1: Repository Discovery and Architecture

### Work

- Inspect application and automation repositories read-only.
- Document architecture, frameworks, source layout, test layout, and CI.
- Identify existing mapping behavior and integration constraints.
- Define module boundaries and safety rules.

### Deliverables

- `docs/OTE_ARCHITECTURE.md`
- `docs/OTE_IMPLEMENTATION_PLAN.md`

### Completion Criteria

- Both repositories are assessed from inspected commits.
- No source repository files or workflows are modified.
- Existing and proposed architecture are clearly separated.
- Unknowns and risks are explicit.

## Phase 2: Git Change Detection and Source Analysis

### Work

- Add repository connector with read-only checkout support.
- Implement baseline resolution and environment-specific baseline storage.
- Detect added, modified, deleted, and renamed files.
- Classify source, test, generated, dependency, and configuration changes.
- Extract changed symbols, routes, imports, exports, and configuration keys.
- Support first deployment, merge commits, missing baselines, force pushes, and deleted files.

### Outputs

- Structured change metadata as JSON.
- Auditable baseline decision and baseline source.
- Full diff excerpts only where analysis needs them.

### Tests

- Single-file, multiple-file, deleted-file, rename, merge, missing-baseline, force-push, and first-deployment cases.

### Completion Criteria

- Exact deployed SHA is paired with a resolved baseline or a safe unknown state.
- Generated and ignored paths do not affect source metadata unexpectedly.
- Changes are represented consistently in JSON.

## Phase 3: Automation Test Inventory and Mapping

### Work

- Implement framework discovery for Cucumber Gherkin, Java step definitions, and page objects.
- Extract test IDs/names, scenarios, steps, tags, files, page objects, APIs, and Maven/Cucumber execution commands.
- Store test and evidence relationships in SQLite.
- Define replaceable knowledge-base interfaces.
- Build framework and file-type adapters rather than assumptions.

### Outputs

- Searchable test inventory.
- Feature/scenario/step-definition/page-object relationship map.
- Provenance and mapping evidence.

### Tests

- Discovery of scenario outlines, backgrounds, tags, duplicates, missing glue, and page-object references.
- Unknown framework behavior remains visible and does not invent tests.

### Completion Criteria

- Every selected test ID exists in the real inventory.
- The inventory includes source path and execution command.
- Ambiguous mappings retain evidence and unknown status.

## Phase 4: Deterministic Test Selection

### Work

- Implement OPTIMAL, EXTENDED, FULL, DRY-RUN, and SHADOW modes.
- Combine direct, indirect, shared dependency, criticality, verified mapping, and unknown evidence.
- Implement safe-fallback precedence.
- Define no-impact verification and mandatory critical regression rules.
- Generate a test execution manifest.

### Outputs

- Selected test IDs.
- Not-selected test IDs.
- Selection reasons and evidence.
- Fallback reason and unknown impacts.
- Reduction percentage calculated from available tests.

### Tests

- Single and multiple changes, shared dependencies, APIs, UI changes, deleted functionality, unknown mappings, LLM failures, missing baseline, empty selection, and critical impacts.

### Completion Criteria

- Selection is deterministic without the LLM.
- LLM failure cannot exclude tests.
- Missing or critical unknowns cannot silently become no-impact.
- Zero-selection decisions require verified evidence.

## Phase 5: LLM Semantic Impact Analysis

### Work

- Implement Azure and OpenAI-compatible provider adapters.
- Implement prompt construction with bounded code and structured repository metadata.
- Add secret redaction and prompt-injection delimiters or equivalent controls.
- Validate response JSON against Pydantic and JSON constraints.
- Validate impacted IDs against the test inventory.
- Implement retries, timeout, circuit-state handling, and cache boundaries.

### Outputs

- Structured impact analysis.
- Change summary, features, modules, IDs, reasons, risk, confidence, unknowns, and full-regression recommendation.

### Tests

- Valid and malformed JSON.
- Invented test IDs.
- Prompt injection text.
- Secret-like content.
- Provider outage, timeout, and rate limit.
- Unsupported provider and missing credentials.

### Completion Criteria

- Credentials are environment-only.
- No repository secrets are sent to the provider.
- Invalid LLM output is rejected or downgraded conservatively.
- LLM evidence is never proof of exclusion.

## Phase 6: Execution Orchestration

### Work

- Generate framework-neutral and Maven/Cucumber-specific execution manifests.
- Preserve the existing Maven test framework.
- Support dry-run, shadow, optimal, extended, and full execution.
- Capture Maven exit status, Cucumber JSON, Extent HTML/PDF reports, logs, and duration.
- Preserve SKIPPED/NOT SELECTED distinctions.

### Tests

- Selected scenario filter.
- Full fallback.
- Zero-change skip.
- Framework failure.
- Partial result parsing.
- Cross-repository integration failure.

### Completion Criteria

- OTE can launch existing automation without modifying automation source.
- Executed, failed, passed, error, skipped, and not-selected counts are accurate.
- Reports never mark unexecuted tests as passed.

## Phase 8: GitHub Actions Integration

### Implemented

- Added a review-only workflow template under `.github/workflow-templates/`.
- Validate inputs and credentials before exact-SHA checkouts.
- Use least-privilege read access; keep baseline writes separately authorized.
- Preserve the application repository workflow.

### Proposed Workflow Sequence

```text
Manual dispatch or dry-run-only OTE repository dispatch
  -> exact-SHA repository checkout
  -> change/source/dependency analysis
  -> test inventory and impact analysis
  -> manifest generation
  -> existing Maven/Cucumber execution
  -> artifact/report collection
  -> report artifacts and conditional baseline advancement
```

### Completion Criteria

- Proposed workflow is reviewable and does not activate or overwrite existing workflows.
- Exact application SHA and automation revision are auditable.
- Secrets use GitHub environment/secret access.
- Dispatch and artifact failures have deterministic messages.
- No email transport exists in the inspected repositories; none is invoked.

## Phase 9: Controlled Optimal Selection Validation

### Controlled validation

`python -m ote validate-selection --mode controlled --dry-run --output
validation-report.json` creates isolated temporary application and automation
Git repositories. The synthetic application layout mirrors actual project
areas (backend analyser/routes/services and frontend components), while names
such as `TestCodeMapper`, `AccountService`, and `StatusBanner` are fixture
symbols—not claims about current repository test outcomes. Each case uses the
real Git change analyzer, application component discovery, dependency
propagation, Cucumber inventory discovery, and selection engine. Temporary
repositories are deleted after report generation.

The eight controlled cases cover a single function, UI component, API
behavior, shared utility, configuration, new functionality, independent
module changes, and unsupported source change. Synthetic mapping records are
explicitly labeled and are never merged into the persistent production
knowledge base or presented as real repository evidence.

### Selection metrics and comparison

`ote.validation.accuracy` reports inventory/selection/exclusion counts,
selection reduction, expected impacted scenarios, missed impacted scenarios,
false-negative exclusions, and false-positive selections. Reduction is
`(total - selected) / total * 100`; an impacted scenario excluded is a false
negative, and an unaffected scenario selected is a false positive. Rates and
counts are derived from supplied, revision-scoped impact evidence. Fallback
selections may therefore have false-positive counts by design; these describe
the cost of conservative safety, not a reason to weaken fallback.

The Phase 8 pipeline emits a separate
`selection-comparison-<id>.json` with mode, changed types/components/features,
selection decisions and reasons, fallback reasons, mapping evidence references,
and metrics. Its evidence scope is explicitly `real_repository_read_only`;
it is not production accuracy evidence and contains no automation outcomes.

### Shadow mode

The existing `execute-tests --shadow --execute` path runs the complete
discovered suite while retaining the proposed subset and exclusions in the
execution report. Execution is still opt-in via `--execute`. Shadow reports
record actual failed/error scenarios that would have been excluded and mark a
comparison `COMPARED` only when full-suite outcomes are fully observed;
timeouts, partial reports, unknown scenario IDs, and missing results remain
`INCOMPLETE`. Passing tests are not proof that excluded scenarios are safe.

`python -m ote validate-selection --mode shadow --manifest ... --app-repo ...
--automation-repo ... --dry-run --output ...` validates and plans the full
shadow command without invoking Maven. An optional prior shadow execution
report can be compared using `--execution-report`. This validation command
does not execute tests; actual execution remains exclusively in the separately
authorized execution CLI.

### Safety and production readiness

The selector requires complete scenario mapping coverage for Phase 8 pipeline
manifests. Missing/duplicate mappings, stale revisions, unsupported scenario
IDs, incomplete impact analysis, changed shared dependencies, unsupported
source changes, shared configuration, and new functionality preserve FULL
fallback. If an LLM adds an impact absent from deterministic evidence, or
recommends full regression, the selector also falls back to FULL. LLM output
cannot justify exclusion, and mocked provider validation does not make live
provider claims.

Synthetic validation demonstrates mechanics only. Production readiness still
requires complete revision-pinned mappings and dependency evidence, a clean
read-only real-repository validation, authorized full-suite shadow runs with
fresh structured reports, review of every failed/error scenario, and enough
independent change/outcome samples to justify an accuracy estimate. No
production accuracy percentage is inferred from this fixture matrix.

### Phase 9 controlled results

The synthetic matrix produced safe OPTIMAL subsets for four cases: single
function, UI component, API behavior, and multiple independent module changes.
Each single-change case selected 1 of 8 scenarios (87.5% selection reduction);
the two-module case selected 2 of 8 (75%). These subset cases had zero
false-positive selections and zero false-negative exclusions against the
synthetic component evidence. Shared utility, configuration, new
functionality, and unsupported-source changes all fell back to FULL with zero
false-negative exclusions; false positives are expected from those broader
fallbacks. No automation tests or live LLM calls were made.

The real pinned-repository comparison is generated separately by the Phase 8
pipeline and is recorded as read-only analysis only. It must not be combined
with the synthetic matrix as an accuracy sample.

The fresh pinned run used application
`e26be6baeae1ec20480217ff7ae9c8f59dad1da6`, baseline
`8a024de0976c9f208f5784b6c2dfbce7781698a0`, and automation
`b762e9e3278758c7eadc3c2ed7c58d3578c3a08b`. Identity, HEAD, baseline,
worktree, manifest, scenario, command, and environment checks passed. It
reported 8 verified mappings, 0 inferred, 0 unknown, and readiness `true`.
Eight application files and 36 changed components affected the discovered
`test-coverage-analysis` feature; all 8 scenarios were selected and none were
excluded (requested `OPTIMAL`, effective `FULL`, reduction 0%). Fallback
reasons included changed shared dependency, new functionality, shared
configuration/package changes, and unsupported impact. The comparison's
0 false-positive/0 false-negative counts are relative only to the same static
impact evidence used to plan selection; without regression outcomes, they are
not production accuracy measurements. Execution was `NOT_EXECUTED` (0
executed, 8 not executed), and the baseline remained unchanged.

## Phase 10: Reporting and Shadow-Mode Validation

### Work

- Add JSON, Markdown, and artifact reporting.
- Include repository SHAs, baseline, changed files/functions, evidence, totals, execution outcomes, duration, fallback, and reduction.
- Calculate execution reduction separately from runtime savings.
- Implement shadow mode that executes full regression but records what optimal selection would choose.
- Compare predicted selections against failures and calculate false negatives and other accuracy metrics.

### Shadow Metrics

- Test count and execution reduction.
- Predicted impacted count.
- Full-suite failures.
- Failures OTE would have missed.
- False-negative rate.
- Fallback frequency.
- Unknown-change frequency.
- LLM and provider failure frequency.

### Completion Criteria

- Report schemas are validated.
- Shadow evidence is reproducible.
- No unexecuted test is reported as passed.
- Accuracy claims include evidence and limitations.

## Recommended Initial Implementation Order

1. Configuration and project scaffolding.
2. Git change analysis and JSON schema.
3. Cucumber and Java automation test discovery.
4. SQLite knowledge base.
5. Deterministic selection and fallback.
6. Azure/OpenAI provider adapter.
7. Execution manifest and Maven/Cucumber adapter.
8. Proposed GitHub Actions integration.
9. Reporting and shadow validation.

No implementation dependency should force the application or automation repositories to be modified.

## Cross-Cutting Test Strategy

### Unit Tests

- Git diff parsing.
- Added/deleted/renamed file handling.
- Cucumber/Java discovery.
- Dependency graph traversal.
- Mapping evidence.
- Schema validation.
- Secret redaction.
- Selection rules.

### Integration Tests

- Real fixture repositories.
- Baseline-to-deployed commit analysis.
- Cucumber inventory to Maven filter mapping.
- Provider adapter contract.
- Shadow selection against fixture failures.
- GitHub workflow input validation.

### Validation Cases

- Single-function changes.
- Multiple-module changes.
- Shared dependency changes.
- API changes.
- UI changes.
- New features.
- Deleted functionality.
- Unknown mappings.
- LLM failures.
- Missing baselines.
- Empty selections.
- Cross-repository integration failures.

## Architecture Decision Record

### SQLite

Selected for initial inventory and evidence storage because it is local, simple, auditable, and available in Python.

### Python

Selected for modular engine design, Git and parser tooling, test automation, and provider abstraction.

### Tree-sitter

Recommended for language-aware source parsing, with native parsers or conservative text/AST fallbacks only where needed.

### Cucumber Filter

The existing Maven/Cucumber stack is retained. OTE will translate its manifest into a Cucumber name filter without rewriting or replacing automation code.

### Independent Project

OTE remains in this workspace and is not integrated into application or automation source repositories until approval.
