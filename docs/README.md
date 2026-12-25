# App Platform documentation

Version 1.62

This is the authority index for Comfforts App Platform. Use the
[implementation dashboard](plans/README.md) for current status, completed work, the next planned
milestone, and links to the owning plans.

## Reading order

Before modifying the platform, read the core documents in order. Then follow the routes for the
work in scope and read their governing documents completely.

1. [Project overview](../README.md) and [domain glossary](../GLOSSARY.md) for the product boundary
   and terminology.
2. [Product requirements](01_product_requirements.md) and the [architecture decision index](adr/README.md)
   for requirements and accepted decisions.
3. [System design](03_system_design.md), [threat model](06_threat_model.md), and
   [contract index](../contracts/README.md) for behavior, controls, and machine interfaces.
4. [Implementation plan index](plans/README.md), the owning plan, and the
   [evaluation strategy](05_evaluation_strategy.md) for scope, sequencing, and acceptance evidence.
5. [Repository layout](repository_layout.md) for capability placement and transition rules.

### Task routes

- **Operate an environment.** The [runbook index](runbooks/README.md) routes procedures. Use the
  [environment lifecycle runbook](runbooks/environment_lifecycle.md) for preparation, deployment,
  qualification, recovery, and destruction.
- **Adopt an application.** Use the [real-application adoption runbook](runbooks/application_adoption.md)
  for the cross-owner handoff, target posture, and identity consumption.
- **Review repository history.** See the [repository extraction runbook](runbooks/repository_extraction.md)
  and [handoff](history/repository_extraction_handoff.md) for the completed repository transition.
  The [history index](history/README.md) lists completed and superseded delivery evidence.

## Backlog

The [App Platform backlog](07_back_log.md) records deferred proposals. Promote an item through the
requirements, decisions, design, threat, evaluation, and delivery authorities before starting
implementation or any external operation.

## Authority and claim discipline

Conflicts are resolved in this order: requirements, accepted ADRs, system design, public contracts,
implementation plan, evaluation strategy and threat evidence, then runbooks and delivery evidence.
A later document cannot silently broaden an earlier authority.

- **Planned:** applicable authority or behavior is documented and awaits implementation.
- **Implemented:** repository behavior exists and passes deterministic checks.
- **Qualified:** the named evaluation gate has revision-scoped evidence.
- **Historical evidence:** an immutable record that provides no current action authority.

Keep implementation, merge, deployment, qualification, and adoption claims separate. Use the
[threat model's evidence classes](06_threat_model.md#evidence-classes) and the applicable evaluation
gate for the claim. Use the [project ownership boundary](../README.md#what-the-platform-owns) to
distinguish platform operations from application-owned deployment, state, and data.

## Evidence and secret boundary

Keep credentials, OAuth client secrets, Terraform state, saved plans, authenticated browser state,
provider payloads, and unredacted Live evidence outside Git. Handoff bundles carry only non-secret
values. Each external operation requires the authority and approvals in its owning plan and runbook.

Run `make check` from the repository root for the credential-free, deterministic, non-mutating
repository gate. Use documented operator targets for authenticated plans, applies, DNS or identity
changes, qualification, and destruction.
