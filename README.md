# OTE Engine

OTE is an independent Python engine for repository change analysis and future optimal test selection.

## Installation

Requirements:

- Python 3.11 or newer
- Git 2.30 or newer
- A local read-only application repository

Create an environment and install the project:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m pip install pytest
```

## CLI

Analyze changes between two commits:

```powershell
python -m ote analyze-changes ^
  --repo C:\path\to\application ^
  --base <BASELINE_SHA> ^
  --head <TARGET_SHA> ^
  --output changes.json
```

With the project installed, `ote` is also available:

```powershell
ote analyze-changes --repo C:\path\to\application --base <BASELINE_SHA> --head <TARGET_SHA>
```

Exit codes:

- `0`: analysis completed and report validated
- `2`: repository, commit, baseline, or OTE validation failure
- `3`: unexpected I/O or validation failure
- `4`: unhandled analysis failure

Logs are written to stderr. JSON is written to stdout unless `--output` is used.

## Supported Phase 2 Analysis

Language-aware extraction is supported for:

- Python using the standard-library AST
- TypeScript and TypeScript React
- JavaScript and JavaScript React
- Java
- JSON, YAML, XML, properties, and TOML configuration keys

TypeScript/JavaScript/Java parsing is conservative syntax extraction; it is not a complete language AST. Unsupported source files remain file-level changes with an explicit warning.

Detected information includes:

- Added, modified, deleted, renamed, and copied files
- Binary files
- Diff hunks and line counts
- Commit metadata
- Classes and functions/methods
- React/JavaScript components
- Imports
- Express-style routes
- Spring-style Java mappings
- Configuration keys

Symbol comparison reports `added`, `modified`, or `deleted` symbols. Modified detection compares extracted signatures or configuration keys, not only changed line numbers.

## JSON Schema

The top-level report contains:

- `schema_version`
- `baseline_commit`
- `target_commit`
- `baseline_reference`
- `target_reference`
- `repository`
- `is_shallow`
- `commit_count`
- `commits`
- `changed_files`
- `analysis_status`
- `warnings`

Each changed file contains:

- `path`
- `change_type`
- `old_path`
- `is_binary`
- `is_source`
- `is_configuration`
- `added_lines`
- `deleted_lines`
- `diff_hunks`
- `changed_symbols`
- `imports`
- `api_routes`
- `analysis_status`
- `warnings`

The report is a machine-readable approximation. Unsupported semantics do not become invented results.

## Error and Safety Behavior

- Git arguments are passed as a subprocess argument list with `shell=False`.
- The analyzer validates repository and commit arguments.
- Missing baseline and invalid target references return non-zero CLI failures.
- Binary files are classified without source parsing.
- Diff hunks are truncated at 2 MiB per file and recorded as partial.
- Merge commits are included as metadata and warnings.
- Shallow repositories are identified, and incomplete history is warned.
- No repository checkouts or source writes are performed.
- The analyzer never modifies application or automation repositories.

## Tests

Run the isolated temporary-repository tests:

```powershell
python -m pytest
```

Tests cover modification, multiple files, additions, deletions, renames, functions/classes, no changes, invalid commits, missing baseline, binary files, merge commits, unsupported languages, and CLI JSON output.

## Test Discovery

Discover automation tests and refresh the SQLite knowledge base:

```powershell
python -m ote discover-tests ^
  --repo C:\path\to\automation ^
  --output test_inventory.json ^
  --database ote-test-inventory.sqlite3
```

Supported discovery inputs:

- Cucumber `.feature` scenarios and Scenario Outlines
- pytest test functions, fixtures, parameterization, and markers
- JUnit `@Test` Java methods
- Maven/Cucumber runner metadata
- Gherkin steps matched to Java Cucumber step expressions

`test_id` is null unless the source contains an explicit test ID. OTE does not synthesize IDs.

Feature mappings use explicit Gherkin Feature headings or conservative pytest/JUnit name evidence. No feature relationship is reported unless supporting source evidence exists.

The SQLite database contains `inventory_runs`, `test_inventory`, and `test_mapping_evidence`. Refreshes deactivate stale test records rather than deleting their audit trail.

Discovery limitations:

- Gherkin Scenario Outlines are expanded only when concrete Examples rows are visible.
- pytest parameter values are not executed or imported.
- Java discovery is static and may miss annotations across unusual formatting.
- No framework-specific test result or runtime coverage is assumed.

## Application-to-Automation Mapping

Build static mappings:

```powershell
python -m ote build-mappings ^
  --app-repo C:\path\to\application ^
  --automation-repo C:\path\to\automation ^
  --output mapping_report.json ^
  --database ote-test-inventory.sqlite3
```

Analyze a baseline-to-head application change:

```powershell
python -m ote analyze-impact ^
  --app-repo C:\path\to\application ^
  --automation-repo C:\path\to\automation ^
  --base <BASELINE_SHA> ^
  --head <TARGET_SHA> ^
  --output impact_report.json ^
  --database ote-test-inventory.sqlite3
```

Mapping types:

- `DIRECT`: explicit API/route or other strong technical evidence.
- `INFERRED`: static UI, feature, page-object, or shared terminology evidence.
- `UNKNOWN`: insufficient evidence.

INFERRED mappings are candidates only and never prove that an application change is isolated or safe to exclude. This phase does not select or execute tests.

## Semantic Impact Analysis

Prepare context without calling an LLM:

```powershell
python -m ote analyze-semantic-impact ^
  --app-repo C:\path\to\application ^
  --automation-repo C:\path\to\automation ^
  --base <BASELINE_SHA> ^
  --head <TARGET_SHA> ^
  --dry-run ^
  --output semantic_context_dry_run.json
```

Run semantic analysis with environment-provided credentials:

```powershell
python -m ote analyze-semantic-impact ^
  --app-repo C:\path\to\application ^
  --automation-repo C:\path\to\automation ^
  --base <BASELINE_SHA> ^
  --head <TARGET_SHA> ^
  --provider azure-openai ^
  --model <deployment-or-model-name> ^
  --output semantic_impact.json
```

Use `--no-llm` to preserve deterministic impact results without provider calls. Provider calls use environment variables:

- `OTE_LLM_PROVIDER`
- `OTE_LLM_MODEL`
- `OTE_LLM_API_KEY`
- `OTE_LLM_ENDPOINT`
- `OTE_LLM_API_VERSION`
- `OTE_LLM_TIMEOUT_SECONDS`
- `OTE_LLM_MAX_RETRIES`
- `OTE_LLM_TEMPERATURE`

Supported providers are `azure-openai` and `openai-compatible`. Provider failures, invalid JSON, unknown scenario IDs, missing credentials, unresolved context, or truncated context conservatively preserve deterministic mappings and recommend broader regression coverage.

Repository content is treated as untrusted input. Secrets and credential-like values are redacted from context and dry-run output. LLM results never modify source or execute commands.

## Safe Test Selection

Generate an execution manifest without running tests:

```powershell
python -m ote select-tests ^
  --app-repo C:\path\to\application ^
  --automation-repo C:\path\to\automation ^
  --base <BASELINE_SHA> ^
  --head <TARGET_SHA> ^
  --mode OPTIMAL ^
  --no-llm ^
  --dry-run ^
  --output execution_manifest.json
```

Modes:

- `OPTIMAL`: narrow selection is allowed only for evidence-supported DIRECT impacts.
- `EXTENDED`: direct impacts plus explicitly or tag-configured mandatory scenarios.
- `FULL`: every discovered scenario.

Current repository mappings contain no DIRECT evidence, so OPTIMAL and EXTENDED fail closed to FULL. The manifest separately records requested and effective modes, selected/excluded IDs, reasons, unresolved impacts, and fallback reasons.
