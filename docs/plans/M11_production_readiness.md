# AP-M11 · Production readiness

Version 0.1 | Status: Planned. Begins after the staging recovery and requalification in
[AP-M10](M10_platform_destruction_and_recovery.md) pass.

This milestone incorporates the read-only work formerly planned as AP-M9-W14. It records the
production ownership boundary and prerequisites for a future handoff.

Requirements: AP-PR-007, AP-PR-009 through AP-PR-012; AP-QR-001, AP-QR-003 through AP-QR-009

Decisions: ADR-001, ADR-002, ADR-004, ADR-007, ADR-010 through ADR-015

Threats: AP-TM-007 through AP-TM-014

Evaluation: [AP-EVAL-M11-01](../05_evaluation_strategy.md#ap-eval-m11-01--production-isolation-and-ownership-boundary)

## Entry and authority

Verify the Accepted Source staging recovery result and use only the read-only production
preparation path in the [environment lifecycle runbook](../runbooks/environment_lifecycle.md#production).
Keep the production profile, state, identity, OAuth, DNS/TLS, evidence, and operator authority
separate from staging.

## Readiness sequence

1. Run the authorized read-only `platform-prepare` production journey. Compare the intended
   environment with the current ownership of `apps.comfforts.com`, DNS, traffic, cloud resources,
   and Terraform state. Verify `OWNERSHIP_TRANSFER_REQUIRED` while any requested resource remains
   externally owned.
2. Record which resources and decisions belong to the Platform Owner and each Application Owner.
   Document the prerequisites for future resource transfer or replacement, application adoption,
   DNS and traffic cutover, rollback, and evidence.

## Exit criteria

- `make check` passes and AP-EVAL-M11-01 records environment isolation, the ownership result,
  prerequisites, and the absence of provider or state mutation.
- Production availability, resource transfer, and cutover remain separate future checkpoints
  requiring their own accepted platform and application authority.
