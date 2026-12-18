# OTE Implementation Roadmap

## Objective

Create an independent, reusable Python OTE engine that identifies potentially
impacted automation tests and produces safe, deterministic selection decisions.
The initial discovery phase is complete; subsequent phases are implemented
incrementally and preserve a FULL-suite fallback when evidence is insufficient.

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

**Status: Completed (current implementation)**

Actual completion artifacts:

- Production-style Git CLI analyzer with safe argument-list subprocess execution.
- Changed-file, commit, diff-hunk, binary, shallow-clone, rename, and merge metadata.
- Source symbol extraction for Python, TypeScript/JavaScript, Java, React components, imports, Express routes, Spring mappings, and configuration keys.
- `analyze-changes` CLI with JSON output and non-zero OTE validation failures.
- Isolated pytest fixtures using temporary Git repositories.
- Documentation and JSON report schema.

Known Phase 2 limitations:

- TypeScript/JavaScript and Java source extraction is conservative and not a complete AST implementation.
- Unsupported languages remain file-level changes with explicit warnings.
- A shallow clone can produce incomplete commit history.
- Very large diffs are bounded per file and reported as partial.
- A source file read as binary is excluded from symbol extraction.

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

**Status: Completed (current implementation)**

Actual completion artifacts:

- Static Cucumber Gherkin discovery for Feature, Scenario, Scenario Outline, tags, steps, and Examples rows.
- Static pytest discovery using AST, including test functions, fixtures, parameterization, markers, and nested directories.
- Static JUnit discovery for Java `@Test` methods.
- Java Cucumber step-expression matching, page-object reference extraction, API-path extraction, and Maven runner awareness.
- SQLite inventory with refresh/deactivation behavior and traceable mapping evidence.
- `discover-tests` CLI with JSON export and configurable SQLite database.
- Unit coverage for discovery, parameterization, references, unknown mappings, persistence, refresh, invalid repositories, and unsupported frameworks.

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

## Phase 4: Application-to-Automation Impact Mapping

**Status: Completed (current implementation)**

Actual completion artifacts:

- Application feature/component discovery for the React and Express TypeScript monorepo.
- Cucumber Scenario trace analysis for Gherkin steps, Java step methods, page-object calls, UI elements, and APIs.
- Cross-repository DIRECT, INFERRED, and UNKNOWN mapping evidence.
- Dependency edge discovery and cycle detection.
- SQLite migrations for application components, source dependencies, and cross-repository mappings.
- `build-mappings` and `analyze-impact` CLI commands.
- Mapping and impact JSON reports.

Real repository validation:

- Application features: 3
- Application components: 14
- Automation scenarios: 8
- Direct mappings: 0
- Inferred mappings: 8
- Unknown mappings: 0
- Unresolved step definitions: 4 quoted tab-name steps
- Dependency cycles: bounded and recorded

Known limitations:

- TypeScript discovery is conservative and may miss framework-generated or dynamic dependencies.
- Java scenario tracing does not execute Java or Selenium code.
- Identical page-object or feature evidence does not automatically prove direct impact.
- Cucumber placeholder/quoted-argument matching can remain unresolved.

**Preserved candidate-mapping boundary:** this phase provides candidate mappings;
Phase 7.5 independently verifies technical evidence before a mapping can inform
OPTIMAL readiness.

## Phase 5: LLM Semantic Impact Analysis

**Status: Completed (current implementation)**

Actual completion artifacts:

- Azure OpenAI and OpenAI-compatible provider abstraction.
- Environment configuration and bounded retries/timeouts.
- Secret redaction and prompt-injection boundaries.
- Compact semantic context builder.
- Strict JSON schema validation and scenario-ID inventory checks.
- Hybrid deterministic/LLM classification.
- Provider, timeout, invalid-response, and missing-credential fallbacks.
- SQLite semantic analysis persistence.
- `analyze-semantic-impact` CLI with `--dry-run`, `--no-llm`, `--provider`, and `--model`.
- Quoted Cucumber parameter resolution.

Real repository validation:

- 8 automation scenarios
- 0 unresolved Cucumber steps after quoted-string resolution
- No live LLM call performed
- Dry-run context generated successfully
- Provider integration ready but requires environment credentials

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

## Phase 6: Deterministic Test Selection
**Status: Completed (current implementation)**

Actual completion artifacts:

- Deterministic selection engine for OPTIMAL, EXTENDED, and FULL modes.
- Mandatory scenario and Cucumber-tag critical regression support.
- Dependency-aware impact candidate preservation and cycle visibility.
- Safe fallback policy for missing baselines, stale inventories, unknown impact, missing evidence, new functionality, configuration changes, and LLM failures.
- Execution manifest JSON with requested/effective mode, scenario decisions, reasons, and fallback reasons.
- SQLite `test_selections` persistence.
- `select-tests` CLI with dry-run, no-LLM, critical-ID, and critical-tag options.

Real repository validation:

- Requested mode: OPTIMAL
- Effective mode: FULL
- Total scenarios: 8
- Selected: 8
- Excluded: 0
- DIRECT mappings: 0
- INFERRED mappings: 8
- UNKNOWN mappings: 0
- No tests or external services were executed.

## Phase 7: Execution Orchestrator

**Status: Completed (current implementation)**

### Work

- Validate Phase 6 manifests, repository SHA revisions, feature identifiers, suite freshness, and required app URL configuration.
- Preserve the existing Maven/Cucumber/JUnit runner and generate list-based, shell-free commands.
- Support OPTIMAL, EXTENDED, FULL, and SHADOW execution semantics; CLI defaults to dry-run and requires `--execute` to launch Maven.
- Parse fresh Cucumber JSON or Surefire JUnit XML; never classify missing/partial results as passed.
- Persist execution metadata with additive SQLite migrations.
- Keep application and automation sources read-only; no workflow or deployment changes.

### Actual Completion Artifacts

- `ote.execution.CucumberJUnitAdapter` resolves the repository's `PIMS` Maven project, validates its clean Git revision and scenario IDs, and generates line/name filters for subsets.
- `ote.execution.ExecutionOrchestrator` produces dry-run plans, applies timeout/process handling, redacts output, and reports partial/missing-report outcomes.
- Cucumber JSON and JUnit XML parsers, structured execution reports, and `test_executions` SQLite persistence.
- `execute-tests` CLI with `--dry-run` default, explicit `--execute`, `--timeout`, `--output`, `--report-dir`, required `--application-repo`, and `--shadow`.
- Focused mocked-process tests for mode behavior, safety validation, timeouts, failures, partial/missing reports, parsing, persistence, and CLI dry-run.
- Real manifest validation is read-only and dry-run only. The automation framework is Cucumber 7.18.1/JUnit 4.13.2 on Maven Surefire 3.2.5.
- The checked-in Phase 6 manifest resolves to requested `OPTIMAL`, effective `FULL`, 8 total/selected scenarios, and 0 excluded. Its feature paths and unique names match the exact automation commit, but its stored line numbers are stale; OTE reports this reconciliation and generates only the unfiltered full-suite command.
- Real dry-run status: `NOT_EXECUTED`; executed/passed/failed/errors/skipped = 0. Automation commit and working tree validated. Application commit format validated, but checkout identity was not checked because no application repository path was supplied.

### Tests

- Valid/invalid and stale manifests; invalid revisions and unknown scenario IDs.
- OPTIMAL/EXTENDED subset filters, FULL suite command, and SHADOW full-suite command.
- Dry-run does not invoke subprocess; timeout, non-zero exit, missing reports, and partial execution.
- Cucumber JSON/JUnit XML parsing and SQLite persistence.

### Completion Criteria

- OTE can launch the existing automation without modifying its source.
- Executed, failed, passed, error, skipped, not-executed, and not-selected results are distinguished.
- Reports never mark unexecuted tests as passed.

Phase 7 stops here. GitHub Actions integration is tracked separately in
Phase 8; Phase 7 itself does not install or trigger a workflow.

## Phase 7.5: OTE Reliability and Verified Mapping Improvement

**Status: Implemented; real-repository read-only validation recorded in the
generated mapping verification report.**

- React/TypeScript change analysis now records state variables, JSX elements,
  event handlers, and accessibility attributes in addition to declarations.
- Cucumber inventory discovery treats each `.feature` file as a separate
  artifact while retaining a separate unique Feature-name count. Scenario
  identities include repository commit, feature path, heading, source line,
  and Scenario Outline example identity where applicable.
- Candidate mapping uses verified API/UI relationships and does not promote
  shared page objects, hooks, runners, or keyword overlap as positive evidence.
- Selection consumes exact changed-component or changed-behavior evidence,
  while unknown, incomplete, shared, or ambiguous impact remains on FULL fallback.

### Implemented

- Fixed multiline Gherkin heading patterns so blank lines are not consumed as
  part of the preceding scenario source location.
- Added stable scenario IDs derived from repository identity, feature path,
  scenario identity/duplicate occurrence, and outline example-row identity.
- Resolve current scenario locations at the pinned automation commit; reject
  stale references that point into a different scenario, unresolved references,
  duplicate/ambiguous names, or overlapping stable identities.
- Use the Examples row's line number and base scenario name for precise
  Scenario Outline filters.
- Require the application checkout for execution and verify its Git root,
  actual HEAD, expected origin/local identity, baseline object availability,
  and clean worktree.
- Add `VerifiedMappingEngine` to trace feature step -> Java step definition ->
  imported page-object method -> exact locator -> application source element.
  New mapping classifications are `DIRECT_VERIFIED`, `INFERRED`, and `UNKNOWN`;
  heuristic Phase 4 output remains candidate evidence.
- Record per-mapping source locations, evidence references, verification
  explanation/status, and both repository revisions.
- Analyze shared/static dependencies, unresolved imports, dynamic dependency
  expressions, dependency cycles, and unresolved Cucumber steps.
- Attribute relative-import edges to the top-level component that actually uses
  the import; nested handlers and local values are not component consumers.
- Carry negative-impact evidence with complete dependency traversal and exact
  application/automation revisions. The selector rejects missing or stale
  exclusion evidence and retains FULL fallback.
- Add an OPTIMAL readiness gate. Selection falls back to FULL when readiness is
  blocked, including for no-change decisions.
- Add review report and authorized manual approval CLI commands. Reviewer
  identities are allowlisted through `OTE_MAPPING_REVIEWERS`; approvals bind
  evidence references, reviewer, timestamp, and exact repository revisions.
- Add additive SQLite tables for review reports and approval audit records.
- Preserve the application and automation checkouts read-only and do not add
  GitHub Actions integration.

### CLI

```powershell
python -m ote review-mappings `
  --app-repo <APPLICATION_REPO> `
  --automation-repo <AUTOMATION_REPO> `
  --output mapping-review.json

python -m ote approve-mapping `
  --app-repo <APPLICATION_REPO> `
  --automation-repo <AUTOMATION_REPO> `
  --review-report mapping-review.json `
  --stable-scenario-id <STABLE_ID> `
  --component-id <COMPONENT_ID> `
  --reviewer <AUTHORIZED_REVIEWER> `
  --evidence-reference <EVIDENCE_REFERENCE>
```

### Readiness policy and limitations

OPTIMAL readiness requires verified mappings for all discovered scenarios,
complete static dependency relationships, no unresolved or dynamic dependency
references, no unresolved Cucumber steps, no dependency cycles requiring
review, and discovered application components. UI locator evidence is exact
source-level evidence but does not assert runtime visibility. If any criterion
is missing, FULL fallback remains in effect; manual approval cannot bypass
stale revisions or unresolved dependency risks.

The development workflow's bootstrap baseline is application commit
`291249fdf060d4680c2583abde12338b099d2af0`, which Run #21 validated with a
successful FULL execution and 8/8 scenarios passing against automation
`b0cda6cbdbfde9a8fbdf64cf065d508c0b1fa187`. This is development-only evidence;
it does not authorize or modify a production baseline. A workflow-only push
still does not demonstrate optimal selection for an application behavior
change.

### Real repository validation

Read-only review validated the application checkout at
`e26be6baeae1ec20480217ff7ae9c8f59dad1da6` and the automation checkout at
`b762e9e3278758c7eadc3c2ed7c58d3578c3a08b`. All 8 scenario references
resolved against the pinned automation revision; stale manifest line numbers
were refreshed only after unique feature/name resolution. Results:

- Mappings: 8 `DIRECT_VERIFIED`, 0 `INFERRED`, 0 `UNKNOWN`.
- Dependencies: 171 edges, 13 shared, 2 cross-module; 0 unresolved, dynamic,
  cyclic, or unresolved-step relationships.
- Application repository identity, HEAD, baseline availability, and clean
  worktree checks passed.
- OPTIMAL readiness: `true`, with no blocking reasons.
- Existing execution manifest: requested `OPTIMAL`, effective `FULL`, 8
  selected. Dry-run command:
  `mvn.CMD --batch-mode -f pom.xml -Dtest=TestRunner test`.
- Dry-run result: `NOT_EXECUTED`; 0 executed and 8 not executed. All execution
  safety checks passed. No automation tests were launched.

The readiness result is advisory to selection policy and does not rewrite the
existing manifest or force an OPTIMAL run. The two reference repositories
remain read-only.

## Phase 8: GitHub Actions Integration

**Status: Implemented; template and end-to-end pipeline validated in dry-run
mode.**

### Work

- Added `ote.integration` input validation and an end-to-end pipeline for
  pinned application and automation revisions.
- Added fresh change, impact, mapping, selection, execution-plan, and
  integration reports with unique artifact names.
- Impact selection follows reverse dependency relationships and excludes
  scenarios only when verified mappings and complete impact evidence justify
  exclusion. Unknown/shared changes retain FULL fallback.
- Added `.github/workflow-templates/ote-integration.yml` as a review-only
  template outside the active workflows directory. It supports manual and
  repository dispatch, read-only exact-SHA checkouts, least-privilege
  permissions, and a dry-run default.
- Requires separate explicit authorization for automation execution and
  protected production execution. LLM use is separately opt-in.
- Added additive SQLite environment-baseline storage with transactional
  compare-and-swap updates. Only complete successful execution can advance a
  baseline; the workflow mirrors an approved update to the protected
  environment variable.
- Preserved the application repository workflow and left both source
  repositories read-only.

### Workflow Sequence

```text
Manual dispatch or dry-run-only repository dispatch
  -> validate inputs, authorization, and credentials
  -> check out exact application and automation SHAs
  -> change, inventory, dependency, mapping, and impact analysis
  -> fresh manifest and execution plan
  -> execute only with explicit authorization
  -> persist complete successful baseline, if authorized
  -> upload JSON reports and audit database
```

No email transport was found in the inspected repositories. Reports currently
record a prepared-only notification; no email is sent.

### Completion Criteria

- The workflow is a reviewable template and does not replace or activate the
  application's existing workflow.
- Exact application, baseline, and automation SHAs are reported and validated
  against actual repository checkouts.
- Cross-repository checkout and baseline-write credentials are separated.
- Dry-run does not execute Maven, send email, advance the baseline, or call an
  LLM.
- Pinned-repository dry-run passed all safety checks. It selected all 8
  scenarios and preserved effective `FULL` because change impact contained
  shared configuration/package changes, new functionality, and unknown
  impact. Execution was `NOT_EXECUTED` (0 executed, 8 not executed).
- The generated Maven command was
  `mvn.CMD --batch-mode -f pom.xml -Dtest=TestRunner test`.
- No application/automation workflow or repository content was modified.

## Phase 9: Controlled Optimal Test Selection Validation

**Status: Implemented. Synthetic controlled results and separate real
repository read-only comparison are generated without executing automation.**

### Work

- Added `python -m ote validate-selection --mode controlled --dry-run` to
  construct and remove isolated temporary application and automation Git
  repositories. It runs actual OTE Git analysis, source/component discovery,
  Cucumber inventory discovery, dependency propagation, and deterministic
  selection against explicitly synthetic component evidence.
- Added eight controlled changes: one function, UI component, API behavior,
  shared utility, configuration, new functionality, independent modules, and
  unsupported source. These fixtures mirror application repository structure;
  they do not represent real repository test results.
- Added evidence-scope-aware comparison reports and selection metrics:
  reduction, expected impacted count, missed impacts/false negatives, and
  false-positive selections. Metric inputs are validated against the
  discovered scenario universe.
- Phase 8 `run-pipeline` now writes a separate real-repository read-only
  selection comparison artifact with change types, components, features,
  modes, selected/excluded decisions, reasons, fallback, evidence references,
  and metrics.
- Extended `execute-tests --shadow --execute` reports to compare the proposed
  subset with full-suite results and identify failed/error scenarios that
  would have been excluded. Incomplete execution/report data is marked
  `INCOMPLETE`; dry-run planning remains the default.
- Added `validate-selection --mode shadow --dry-run` to validate and plan the
  full-suite shadow command. It can compare a prior explicit shadow execution
  report; it never runs automation itself.
- Tightened subset safety: Phase 8 manifests require complete, unique mapping
  coverage. Changed shared dependencies, incomplete impact data, and
  deterministic/LLM impact disagreements preserve FULL fallback.
- Added mocked-provider tests for agreeing and additional indirect impacts,
  missing recommendations, unsupported IDs, malformed responses, provider
  failures, and deterministic disagreement. No live LLM requests are used.

### Shadow Metrics

- Scenario count, proposed selection reduction, and full-suite observed
  failures/errors.
- Failed or errored scenarios that the predicted exclusion would have missed.
- Full-observation status; partial, unexpected, stale, or missing result data
  cannot be treated as a completed comparison.
- Controlled validation also reports synthetic false positives and false
  negatives against the fixture's explicit impact evidence.

### Controlled validation CLI

```powershell
python -m ote validate-selection `
  --mode controlled `
  --dry-run `
  --output validation-report.json

python -m ote validate-selection `
  --mode shadow `
  --manifest execution-manifest.json `
  --app-repo <APPLICATION_REPO> `
  --automation-repo <AUTOMATION_REPO> `
  --dry-run `
  --output shadow-plan.json
```

For comparison against a previously authorized full shadow execution, pass
`--execution-report <SHADOW_EXECUTION_REPORT>` to the second command. Actual
execution remains in `execute-tests --execute --shadow` and is not launched
by the validation command.

### Results and evidence boundaries

- The synthetic controlled matrix produced verified-subset behavior for
  single-function, UI, API, and multiple-independent-module changes. Selection
  reductions were 87.5% for one impacted scenario out of eight, and 75% for
  two impacted scenarios out of eight. Each had zero synthetic false positives
  and zero false-negative exclusions.
- Shared-utility, configuration, new-functionality, and unsupported-source
  changes all retained FULL selection. They had zero false-negative
  exclusions; the extra selected scenarios are conservative false positives.
- LLM validation used only mocked responses and made zero provider calls.
- Real pinned repository analysis is kept in its own report, marked
  `real_repository_read_only`. It does not execute automation and is not
  combined with the synthetic set to claim production accuracy.
- The fresh pinned run validated application
  `e26be6baeae1ec20480217ff7ae9c8f59dad1da6`, baseline
  `8a024de0976c9f208f5784b6c2dfbce7781698a0`, and automation
  `b762e9e3278758c7eadc3c2ed7c58d3578c3a08b`. All revision/safety checks
  passed; mapping readiness was 8 verified, 0 inferred, 0 unknown. Eight
  changed files and 36 changed components affected
  `test-coverage-analysis`; requested `OPTIMAL` remained effective `FULL`,
  selecting all 8 scenarios. Fallbacks included shared dependency, new
  functionality, shared configuration/package, and unsupported impact.
  Selection reduction was 0%; static-evidence-relative false positives and
  false negatives were both 0, not production accuracy. Execution remained
  `NOT_EXECUTED`, with no baseline advancement.
- Production readiness still requires clean revision-pinned real repositories,
  complete verified mappings/dependencies, authorized full-suite shadow
  samples with fresh structured reports, review of failures/errors, and
  independent representative change samples. No production accuracy claim is
  made from synthetic data.

### Completion Criteria

- Controlled and shadow report schemas/identifier relationships are checked.
- Shadow reports preserve the distinction between planned subset and full
  regression execution.
- No unexecuted test is reported as passed.
- All accuracy outputs disclose their evidence scope and limitations.
- Live workflows, application/automation sources, deployments, email, and
  live LLM calls remain untouched.

Further production-scale statistical accuracy evaluation is outside Phase 9.
Stop here; do not activate GitHub Actions or begin the next phase.

## Phase 10: GitHub-Native Deployment Integration

**Status: Dispatch templates and mocked validation implemented. The OTE
workflow is active for dry-run validation; application-side deployment
dispatch remains inactive.**

### Implemented

- Added a deployment-status application template that dispatches OTE only
  after `deployment_status.state == success`, using the exact deployed SHA.
- Added stable deployment IDs, repository-dispatch payload validation,
  SHA/repository allowlist checks, execution metadata, and deduplication keys.
- Extended the OTE workflow design with exact repository checkouts,
  pinned Python/Java setup, concurrency, timeout, protected environment
  approval, Maven runner setup, report artifacts, and baseline gating.
- Added first-deployment baseline initialization using the deployed SHA.
- Added optional explicit SMTP reporting with mocked delivery tests. Email
  remains prepared-only unless separate runtime and request authorization are
  both present.
- Removed developer-specific Maven executable fallbacks; Maven is resolved
  only from the runner `PATH`.

### Required GitHub configuration

- `OTE_DISPATCH_TOKEN`: least-privilege cross-repository dispatch credential.
- `OTE_CROSS_REPO_READ_TOKEN`: read-only access for private repositories.
- `OTE_BASELINE_WRITE_TOKEN`: only for environment-variable baseline updates.
- Protected environment approval for production.
- Repository variables for OTE repository, automation repository/commit,
  baseline, deployment environment, and execution mode.
- Optional SMTP secrets and explicit workflow email authorization for approved
  reporting.

### Rollout and safety

Rollout remains dry-run, authorized full-suite, shadow, OPTIMAL, reporting,
and baseline stages. The active OTE workflow's repository-dispatch path stays
dry-run-only. The application deployment trigger remains a template and is
not installed. No deployment, test execution, email, baseline update, or live
LLM call is activated by unit testing or documentation.

## Recommended Initial Implementation Order

1. Configuration and project scaffolding.
2. Git change analysis and JSON schema.
3. Cucumber and Java automation test discovery.
4. SQLite knowledge base.
5. Deterministic selection and fallback.
6. Azure/OpenAI provider adapter.
7. Execution manifest and Maven/Cucumber adapter.
8. Review-only GitHub Actions integration template and authorized pipeline.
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

## Phase 12: Runner Validation and Controlled Execution

### Implemented

- OTE is integrated into the existing application UI automation job after the
  app and localhost services start. Application, automation, and OTE
  revisions are pinned; OTE controls the single Cucumber/Maven execution.
- Authorized execution requires an explicit authorization flag. Standalone
  OTE jobs on hosted runners require HTTPS, while the integrated job may use
  localhost because its application services share the same runner.
- Stable GitHub report artifacts are emitted as
  `execution_manifest.json`, `execution_report.json`, and
  `test_results_summary.json`; they include pinned revisions and the workflow
  run URL. Missing or invalid source reports are reported as incomplete.
- Email is disabled by default. SMTP errors are explicitly recorded and fail
  an authorized email run instead of being reported as success.
- Baseline ancestry is validated. Rollback/divergent history forces FULL
  selection and blocks baseline advancement. Workflow concurrency is scoped
  to the deployment environment.
- Integration mode `SHADOW` preserves the OPTIMAL prediction while the
  execution orchestrator plans or runs the full suite; the report distinguishes
  predicted selected scenarios from the full observed execution.

### Validation and limitations

- The complete OTE pytest suite passed: 177 tests. The two directly affected
  integration test modules also passed: 31 tests. Both workflow YAML files
  parsed successfully.
- GitHub Actions run
  [49599611899](https://github.com/125355Kishore/optimal-test-execution/actions/runs/49599611899)
  is historical read-only runner evidence only; it did not run Maven tests.
- Integrated application workflow run
  [49730853896](https://github.com/125355Kishore/Continous_Test/actions/runs/49730853896)
  succeeded on application commit `71bbe203d8d6c836644baf6b8f97f4979021a56f`.
  OTE was pinned at `08cbd9eb8b31bcb662268da1bf176469e63e05b7` and automation
  at `b762e9e3278758c7eadc3c2ed7c58d3578c3a08b`. Actual application HEAD
  validation matched the expected commit; baseline
  `e26be6baeae1ec20480217ff7ae9c8f59dad1da6` was available and an ancestor.
  Both application and automation worktrees were clean.
- The live mapping review found 8 `DIRECT_VERIFIED`, 0 inferred, and 0 unknown
  mappings; OPTIMAL readiness was true. The dependency graph was complete
  (171 edges, 0 unresolved relationships, 0 dynamic dependencies, 13 shared
  dependencies, 2 cross-module dependencies).
- The only changed application file was the workflow configuration. OTE found
  no affected features or impacted scenarios; first-run policy and the shared
  configuration fallback selected FULL. All 8 Cucumber scenarios ran and
  passed; 0 were excluded, failed, errored, skipped, or not executed. The
  report's 0% selection reduction, 0 missed impacts, and 8 false positives
  compare against an empty impacted-scenario list, not independent ground
  truth, and do not establish production accuracy.
- The run used localhost services in the same job successfully. The
  application workflow has no deployment-success event, so no
  post-deployment trigger was added. The inspected application workflow/source
  has no email transport; email remained prepared-only and was not sent.
- Persistent baseline advancement was not requested or performed. Durable
  baseline writes remain disabled; no deployment or production test was
  triggered. The application source and automation repository remain
  unchanged.

### Remaining requirements before enabling exclusions or broader rollout

1. Keep execution in FULL until multiple SHADOW runs compare OTE predictions
   with complete regression outcomes and independently established impact
   ground truth.
2. Do not enable durable baseline advancement until its explicit opt-in and
   write token are reviewed and configured; advance only after complete,
   successful execution.
3. Keep email disabled unless an authorized transport and its secret
   handling are explicitly configured. The existing app workflow did not
   contain an email sender.
4. Add a post-deployment trigger only if the application owner identifies and
   authorizes a real deployment-success event; the current integration is
   same-job build and test execution, not deployment validation.
