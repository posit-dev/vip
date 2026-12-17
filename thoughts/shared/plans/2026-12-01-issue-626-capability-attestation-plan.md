# #626 Capability attestation: plan

Status: draft for Ian's review, 2026-12-01. Ian agreed to decisions A through D in chat.

## Problem

A green run says "everything that ran passed." It does not say "VIP checked everything the deployment declares." #602 shows the gap: the Posit Workbench login scenario skipped under single sign-on (SSO), no other lane checked a Workbench login, and nothing reported the gap.

## What we build

1. Capability IDs from config. A new `src/vip/capabilities.py` provides `declared(cfg) -> list[Capability]`. Each capability has an ID, a label for the report, and the product it belongs to.
2. Scenarios name what they prove. A Gherkin tag `@proves:<id>` sits on the scenario. VIP handles the tag in the `pytest_bdd_apply_tag` hook, so the tag never becomes a pytest marker, whose name cannot hold `:` or `.`. Extensions use the same tag.
3. VIP evaluates at the end of the run. On the controller, after it collects results, VIP gives each capability one of three states:
   - Verified: at least one scenario with its tag passed.
   - Not checked in this run: the run selected none of its tagged scenarios, for example because of `--categories`, `-k`, or the auth mode.
   - Unproven: the run selected a tagged scenario, but none passed.
4. Report only, for now. `results.json` gets a `capabilities` block. The HyperText Markup Language (HTML) report and the Portable Document Format (PDF) edition get a "Declared capabilities: N of M verified" section. This slice does not change the exit code (decision C).

## First slice

Decision B sets the first slice:

| Capability ID | Declared when | Proved by |
|---|---|---|
| `connect.reachable` | Posit Connect configured | `prerequisites/test_components`, Connect row |
| `workbench.reachable` | Workbench configured | `prerequisites/test_components`, Workbench row |
| `package_manager.reachable` | Posit Package Manager configured | `prerequisites/test_components`, Package Manager row |
| `connect.login` | Connect configured | `connect/test_auth`, "User can log in via the web UI" |
| `connect.api_key` | Connect configured | `connect/test_auth`, "API key authentication works" |
| `workbench.login` | Workbench configured | `workbench/test_auth`, "User can log in to Workbench via the web UI" |
| `connect.email` | `[email] enabled` | `connect/test_email` |
| `connect.chronicle` | `[chronicle] enabled` and Connect | `connect/test_chronicle` |
| `workbench.chronicle` | `[chronicle] enabled` and Workbench | `workbench/test_chronicle` |

The reachability check in `test_components` is one Scenario Outline that runs once per product, so it needs one tag per example row. pytest-bdd applies Examples-level tags to each row, so the outline splits its examples into three tagged `Examples:` blocks.

A later slice adds data sources, runtimes, extensions, Package Manager repositories, and session profiles. Posit Chronicle stays in this slice because the config already declares it.

## Guards

Selftests check that:

- Every ID that `declared()` returns has at least one `@proves` scenario in `src/vip_tests`. The test parses the feature files, as `test_requires_tags.py` does.
- Every `@proves` tag names an ID that `declared()` can produce, which catches typos.
- Evaluation gives verified, not checked, and unproven from fake results, including an unproven skip and a run with xdist workers, where the controller sees every worker's results.
- The report section renders in HTML and Typst, with colors from `report_content`.

## Docs

`AGENTS.md` gets a key-files row and a short note on how to tag a new scenario. `docs/test-architecture.md` describes the three states. `examples/_shared/AGENTS.md` tells extension authors they can tag their own scenarios.

## Out of scope

This slice does not fail the run on an unproven capability. That change follows once we see what the section reports on Agave and in the smoke lanes.

## Verify

Run `uv run pytest selftests/ -q` and ruff, then do a live run on Agave and confirm the report shows the capabilities section.
