# App Platform implementation plan

## Current implementation status

- **Next work item:** [AP-BL-001 · Responsive Shared Edge catalogue](plans/work-items/AP-BL-001_shared_edge_catalogue.md).
  All three slices are implemented locally. Shared staging verification is pending.
- **Completed work item:** [AP-BL-009 · Operator-reviewed image retention](plans/work-items/AP-BL-009_artifact_registry_retention.md).
  Both staging registry previews passed on Accepted Source revision `934b2d8`.
- **Completed milestone:** [AP-M9 · Operator-driven environment lifecycle](plans/M9_interactive_platform_lifecycle.md).
  [W12 staging closeout](plans/work-items/M9-W12_real_application_staging_adoption.md#staging-closeout-record)
  records the Accepted Source application release and generation 35 staging exit.
- **Next planned milestone:** [AP-M10 · Platform destruction and recovery](plans/M10_platform_destruction_and_recovery.md)
  includes live-application rollback and restoration. External rehearsal requires its own approvals.
- [AP-M11 · Production readiness](plans/M11_production_readiness.md) follows M10.

See the [implementation dashboard in `docs/plans/README.md`](plans/README.md) for the delivery
sequence, milestone index, recorded qualification revisions, and detailed plans.

This page summarizes the recorded plan status. Before implementing or running an operator command,
follow the [documentation reading order and authority rules](README.md) and the owning plan.
