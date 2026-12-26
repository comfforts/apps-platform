# App Platform implementation dashboard

Version 0.31

## Current implementation status

- **Next work item:** [AP-BL-001 · Responsive Shared Edge catalogue](work-items/AP-BL-001_shared_edge_catalogue.md).
  The server-rendered catalogue is implemented locally. Expandable cards and the AP-BL-002
  deployment-context indicator are later slices.
- **Completed work item:** [AP-BL-009 · Operator-reviewed image retention](work-items/AP-BL-009_artifact_registry_retention.md).
  Both staging registry previews passed on Accepted Source revision `934b2d8`. The
  [closeout](work-items/AP-BL-009_artifact_registry_retention.md#staging-closeout)
  records successful cleanup and tag restoration, plus the remaining scope of live recovery
  evidence.
- **Completed milestone:** [AP-M9 · Operator-driven environment lifecycle](M9_interactive_platform_lifecycle.md).
  The [AP-M9-W12 staging closeout](work-items/M9-W12_real_application_staging_adoption.md#staging-closeout-record)
  records the Finance Assistant Accepted Source release and generation 35 staging exit. Accent Coach
  also has an Accepted Source staging release.
- **Next planned milestone:** [AP-M10 · Platform destruction and recovery](M10_platform_destruction_and_recovery.md),
  including live-application rollback and restoration. Its external operations require their own
  approvals.
- [AP-M11 · Production readiness](M11_production_readiness.md) follows M10.

This dashboard summarizes recorded repository delivery and revision-scoped evidence. Follow each
owning plan for its delivery sequence and the [documentation router](../README.md) for authority
and operator procedures.

## Milestone index

| Milestone | Status | Detailed plan |
| --- | --- | --- |
| AP-M3 | Complete · Version 1 contracts and deterministic compilation | [System design and versioned contracts](000-origin-implementation-plan.md#ap-m3--system-design-and-versioned-contracts) |
| AP-M4 | Complete · deterministic in-process fixture qualification | [Deterministic Fixture Applications](000-origin-implementation-plan.md#ap-m4--deterministic-fixture-applications) |
| AP-M5 | Complete · infrastructure and Live-qualification planning | [Platform infrastructure planning](000-origin-implementation-plan.md#ap-m5--platform-infrastructure-planning) |
| AP-M6 | Complete · networked runtime tested with fakes and loopback | [Networked provider runtime implementation](000-origin-implementation-plan.md#ap-m6--networked-provider-runtime-implementation) |
| AP-M7 | Complete · static Terraform and inert workflow templates | [Terraform and workflow implementation](000-origin-implementation-plan.md#ap-m7--terraform-and-workflow-implementation) |
| AP-M8 | Historical · W1/W2 merged, no real manifest accepted, W3–W12 superseded without execution | [Manifest-driven qualification deployment](000-origin-implementation-plan.md#historical-ap-m8--manifest-driven-qualification-deployment--superseded) |
| AP-M9 | **Complete · live staging release recorded** | [Operator-driven environment lifecycle](M9_interactive_platform_lifecycle.md) |
| AP-M10 | Planned · next | [Platform destruction and recovery](M10_platform_destruction_and_recovery.md) |
| AP-M11 | Planned · after AP-M10 | [Production readiness](M11_production_readiness.md) |

## AP-M9 work-package index

| Delivery identifier | Delivery status | Current canonical plan |
| --- | --- | --- |
| AP-M9-W1 through AP-M9-W9 | Implemented; W9 candidate-qualified under the Version 1 predecessor model | [AP-M9 milestone plan](M9_interactive_platform_lifecycle.md) |
| AP-M9-W10 | Complete; all seven slices merged and Version 2 Candidate Source qualified before the cumulative merge to `main` | [Platform Member Directory and explicit Identity Delivery](work-items/M9-W10_platform_member_directory.md) |
| AP-M9-W11 | Complete; Accepted Source staging platform and fixture qualification passed at `b43333756b509d0f35cb82938a13f6abc459f7c4` | [AP-M9 milestone plan](M9_interactive_platform_lifecycle.md#ap-m9-w11--accepted-source-staging-deployment-and-qualification--complete) |
| AP-M9-W12 | **Complete · M9 exit** · Accepted Source staging release and generation 35 readback recorded | [Real-application staging adoption](work-items/M9-W12_real_application_staging_adoption.md) |

## Plan ownership

The [implementation status page](../04_implementation_plan.md) is the short entry point to this
dashboard. The milestone plan owns sequence, milestone-wide boundaries, and acceptance criteria.
When a delivery item is extracted, its individual file becomes the only current plan for that
identifier's implementation detail. The milestone plan remains canonical for work packages
without a separate file. The [origin plan](000-origin-implementation-plan.md) preserves AP-M3
through AP-M8 and historical provenance.

## Plan status and estimates

Plan status is separate from implementation and evidence status. Use the
[authority and claim rules](../README.md#authority-and-claim-discipline),
[evaluation strategy](../05_evaluation_strategy.md), and the active plan to determine whether work
is planned, implemented, candidate-qualified, accepted-qualified, or historical.

File counts, working-token ranges, elapsed-time ranges, and relative percentages in an individual
plan are estimation signals. They help detect unexpected scope growth; they are not commitments,
authority, or acceptance criteria. Repeatedly touched files make per-slice file estimates
non-additive. Actual verification and evidence, not an estimate, determine completion.

## Updating plans

- Keep a completed or superseded plan as historical evidence; do not rewrite its result into a
  different outcome.
- Treat milestones and work packages as planning containers. Give each independently reviewable
  functional slice its own functionality-oriented branch and pull request, and merge ordered slices
  before beginning their successors.
- Use an integration branch only when the active work-package plan explicitly requires the entire
  multi-slice feature to remain absent from `main` until complete. Name its branch, slice bases,
  pull-request targets, synchronization rule, final qualification gate, and cumulative `main`
  handoff in that plan.
- Name milestone plans `M<id>_<scope>.md` directly under `docs/plans/`. Add an individual
  work-package plan under `work-items/`, named
  `M<id>-W<id>_<scope>.md`, only when the milestone summary no longer provides a practical review
  map. Use `AP-BL-<id>_<scope>.md` in the same folder for a backlog item with its own delivery plan.
- Update this dashboard's version and the [implementation status page](../04_implementation_plan.md)
  when recorded delivery status or next permitted work changes. Update the owning plan and any
  affected documentation routes and governance tests in the same change.
- Keep implementation detail out of an ADR unless it is necessary to express the durable decision.
- Stop and re-scope before a ninth substantive commit or when work crosses a lifecycle, authority,
  contract family, or independently reviewable outcome.
