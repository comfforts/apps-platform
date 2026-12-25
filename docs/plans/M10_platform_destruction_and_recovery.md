# AP-M10 · Platform destruction and recovery

Version 0.2 | Status: Planned. AP-M9 recorded the live staging release. Work starts only after
both owners approve the exact rollback, restoration, and destruction scope.

This milestone incorporates the work formerly planned as AP-M9-W13 and the live-application
rollback and restoration check moved from AP-EVAL-M9-10. The fixture rollback result stays in
AP-EVAL-M9-08. This plan records no live result or approval.

Requirements: AP-PR-001 through AP-PR-003, AP-PR-007 through AP-PR-012; AP-QR-001,
AP-QR-003 through AP-QR-009

Decisions: ADR-001, ADR-002, ADR-004, ADR-007, ADR-008, ADR-010 through ADR-015

Threats: AP-TM-007 through AP-TM-014

Evaluation: [AP-EVAL-M10-01](../05_evaluation_strategy.md#ap-eval-m10-01--platform-destruction-recovery-reattachment-and-requalification)

## Entry and authority

Read the [AP-M9 exit record](M9_interactive_platform_lifecycle.md#acceptance-criteria), the
[live-application adoption record](work-items/M9-W12_real_application_staging_adoption.md), and
the [environment lifecycle runbook](../runbooks/environment_lifecycle.md). Verify the selected
application and approved fixture set, exact staging source and active generation, retained resource
inventory, and readable recovery inputs. Obtain separate approval for the exact destructive scope
from the responsible owners before executing their operations.

The existing `platform-qualify` entry point exercises the public fixture. AP-M10 must establish and
deterministically verify a supported operator path for the selected live application before any
traffic change. Its rollback and restoration must use the existing whole-generation controls and
exact confirmations.

## Rehearsal sequence

1. Before destruction, rehearse rollback and restoration of one complete staging generation with
   the selected live application. Bind the reviewed predecessor and active generation to the
   same Accepted Source revision. Confirm each traffic change separately and verify the
   expected application behavior on the predecessor and restored active generation, preserving
   Application State and verifying the other registrations. Follow AP-EVAL-M10-01 for evidence.
2. Verify `platform-destroy` refuses the environment while an attachment is active. Detach the
   selected live application and the fixtures through the platform lifecycle, preserving the
   application's runtime, data, secrets, and Application State.
3. Use `fixture-destroy` only through fixture-owner authority. Destroy the reviewed staging
   platform scope through `platform-destroy` and its typed confirmation. Verify the real
   application resources are untouched and the backends, recovery material, evidence, and
   connected Shared VPC foundation are retained.
4. Redeploy from Accepted Source through `platform-deploy`, read back or restore the owner-member
   baseline, and verify the project connections. Generate fresh bundles, redeploy and register the
   fixtures, and reattach the retained live application by registering its complete attachment set.
5. Repeat the mandatory platform, separate multi-attachment fixture, and application checks against
   the recovered staging environment.

This rehearsal excludes retained-resource purge, Shared VPC disconnection, destruction of real
Application State, and production operations. A failed or discrepant step stops dependent work.

## Exit criteria

- `make check` passes. AP-EVAL-M10-01 records the rollback and restoration results, exact
  approved scope, retained resources and ownership readbacks, and the final source and Registration
  Generation with least-data evidence.
- Staging is again deployed, qualified, and ready. The selected application and its complete
  attachment set are active, and their application-owned resources remained intact.

The successful rehearsal is the entry dependency for [AP-M11](M11_production_readiness.md).
