# App Platform infrastructure configuration contracts

Version 1.9 | Status: Shared Edge deployment context implemented locally

This directory contains closed, non-secret repository configuration contracts. It is subordinate
to the platform requirements, accepted ADRs, system design, implementation plan, and evaluation
strategy. A schema or synthetic example does not authorize backend initialization, credential
lookup, a provider call, repository-setting change, DNS change, or deployment.

## Active infrastructure inventory

| Schema | Stable identifier | Interface |
| --- | --- | --- |
| `schemas/backend-configuration.v1.schema.json` | `urn:comfforts:app-platform:infrastructure-config:backend:v1` | four exclusive backend state owners and bounded recovery input |
| `schemas/platform-configuration.v2.schema.json` | `urn:comfforts:app-platform:infrastructure-config:platform:v2` | foundation and Shared Edge inputs on one Platform State lineage |
| `schemas/fixture-configuration.v1.schema.json` | `urn:comfforts:app-platform:infrastructure-config:fixture:v1` | one independent synthetic Application input |
| `schemas/cross-state-reference.v1.schema.json` | `urn:comfforts:app-platform:infrastructure-config:cross-state-reference:v1` | typed non-secret references without state reads |
| `schemas/workflow-configuration.v1.schema.json` | `urn:comfforts:app-platform:infrastructure-config:workflow:v1` | source-bound inert workflow-design input |

`examples/` contains only `configuration_class: synthetic` test material. The loader rejects those
documents unless a caller explicitly selects `allow_synthetic=True`. They are neither defaults nor
deployable operator values.

## Removed AP-M8 interface

AP-M9-W2 removed the retired operator-manifest schema, synthetic example, command, loader,
validator, digest logic, exports, and dedicated tests. The active package exposes only the AP-M7
configuration contracts listed above. Do not recreate or route an operator through the retired
interface. The factual delivery record is in
[`docs/history/ap_m8_manifest_delivery.md`](../../docs/history/ap_m8_manifest_delivery.md).

## Loader interface

`load_configuration_document(path, expected_kind)` loads at most 256 KiB of UTF-8 JSON, rejects
duplicate keys, floating-point values, invalid Unicode scalars, unknown fields, unsupported schema
keywords, and unresolved schema references, then applies deterministic semantic policy. It reads
only the explicit file and local schemas.

`validate_configuration(value, expected_kind)` applies the same schema and policy to an in-memory
value. Violations are stable `contracts.validation.Violation` values ordered by JSON Pointer, code,
and message. No accepted value is returned with a violation.

Semantic policy enforces state-owner separation, exact environment bindings, immutable image and
secret-version references, restricted cross-state exchange, source-bound workflow inputs, and
rejection of credential, secret, state, saved-plan, provider-response, private-key, token,
`.tfstate`, `.tfplan`, and `terraform_remote_state` material.

Shared Edge generation references accept the retained Version 1 and current Version 2 compiled
contracts only. Content-addressed references must bind the exact generation digest; environment-
scoped references must bind the exact environment and generation number. Unsupported compiled
versions and mismatched paths fail before Terraform planning.

New operator Shared Edge deployments require `shared_edge.source_authority` to carry the reviewed
`candidate` or `accepted` value. A destruction transition preserves the deployed authority if
present. Predecessor deployments and legacy synthetic test inputs may omit it.

The fixture contract admits the existing three single-target profiles plus
`fixture-multi-attachment`. That fourth profile binds its root service to
`fixture-multi-attachment-web`; its typed cross-state references may name only that service or
`fixture-multi-attachment-api`. Fixture target labels accept the closed `qualification` and
`staging` stages. The new two-service Terraform root derives the candidate or release label from
the source-authority-bound handoff, while the three existing fixture roots retain their current
qualification deployment configuration.

## Terraform boundary

The bootstrap, phased platform, and synthetic-application roots duplicate security-critical schema
constraints at their Terraform interfaces. Platform Version 2 removes later generated values from
the foundation phase and requires a complete Shared Edge binding only in that later phase. Both
phases retain one Platform State lineage. The deterministic gate rejects disagreement. No root may
read another root through `terraform_remote_state`; reviewed non-secret references are the only
exchange shape.

## AP-M9 environment profiles

`profiles/` contains the closed, small staging and disabled-production Environment Profiles. Their
schema, bounded loader, deterministic canonicalization, digest, and policy live in
[`contracts/lifecycle/`](../../contracts/lifecycle/README.md). They are stable owner decisions, not
AP-M7 configuration documents or generated deployment inventories. Do not add discovered values,
credentials, secrets, state, plans, provider payloads, or execution results to a profile.
