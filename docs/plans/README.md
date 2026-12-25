# App Platform implementation dashboard

Version 0.16

## Current implementation status

- **Current milestone:** [AP-M9 · Operator-driven environment lifecycle](001-M9_interactive_platform_lifecycle.md) is in progress.
- **Current work:** [AP-M9-W12 · First real-application staging adoption](work-items/M9-W12_real_application_staging_adoption.md).
  Apps Platform Slices 1–6 are implemented and merged. The joint live-application release gate
  remains open.
- **Recorded staging baseline:** AP-M9-W11 passed Accepted Source qualification at
  `b43333756b509d0f35cb82938a13f6abc459f7c4`. W12 platform and fixture qualification passed on
  Candidate Source `efd0d009490821e7d15bab067d32e6431068c493` and Accepted Source
  `366c7bfe4a126869a867498acc282da834958ec1` through `platform-qualify` and the separate
  `fixture-qualify`.
- **Next permitted work:** Record matching adoption authority in both repositories, then complete
  [application-owned Slice 7 and its Candidate Qualification](work-items/M9-W12_real_application_staging_adoption.md#slice-7--selected-application-owned-adoption-implementation).
  [Joint Accepted Source qualification in Slice 8](work-items/M9-W12_real_application_staging_adoption.md#slice-8--joint-staging-adoption-and-evidence)
  follows after the candidate and merge prerequisites pass.
- **After W12:** [W13 covers destruction, recovery, and requalification](001-M9_interactive_platform_lifecycle.md#ap-m9-w13--platform-destruction-recovery-and-requalification).
  [W14 covers read-only production readiness](001-M9_interactive_platform_lifecycle.md#ap-m9-w14--production-readiness-and-ownership-handoff).

This dashboard summarizes recorded repository delivery and revision-scoped evidence. For operating
authority and the active delivery sequence, follow the [documentation index](../README.md) and
the owning plan.

## Milestone index

| Milestone | Status | Detailed plan |
| --- | --- | --- |
| AP-M3 | Complete · system design and contracts | [System design and versioned contracts](000-origin-implementation-plan.md#ap-m3--system-design-and-versioned-contracts) |
| AP-M4 | Complete · deterministic fixture qualification | [Deterministic Fixture Applications](000-origin-implementation-plan.md#ap-m4--deterministic-fixture-applications) |
| AP-M5 | Complete · infrastructure and Live-qualification planning | [Platform infrastructure planning](000-origin-implementation-plan.md#ap-m5--platform-infrastructure-planning) |
| AP-M6 | Complete · networked runtime and local verification | [Networked provider runtime implementation](000-origin-implementation-plan.md#ap-m6--networked-provider-runtime-implementation) |
| AP-M7 | Complete · static Terraform and inert workflow templates | [Terraform and workflow implementation](000-origin-implementation-plan.md#ap-m7--terraform-and-workflow-implementation) |
| AP-M8 | Historical · W1/W2 merged, W3–W12 superseded without execution | [Manifest-driven qualification deployment](000-origin-implementation-plan.md#historical-ap-m8--manifest-driven-qualification-deployment--superseded) |
| AP-M9 | **In progress · W12 current** | [Operator-driven environment lifecycle](001-M9_interactive_platform_lifecycle.md) |

## AP-M9 work-package index

| Delivery identifier | Delivery status | Current canonical plan |
| --- | --- | --- |
| AP-M9-W1 through AP-M9-W9 | Implemented; W9 candidate-qualified under the Version 1 predecessor model | [AP-M9 milestone plan](001-M9_interactive_platform_lifecycle.md) |
| AP-M9-W10 | Complete; all seven slices merged and Version 2 Candidate Source qualified before the cumulative merge to `main` | [Platform Member Directory and explicit Identity Delivery](work-items/M9-W10_platform_member_directory.md) |
| AP-M9-W11 | Complete; Accepted Source staging platform and fixture qualification passed at `b43333756b509d0f35cb82938a13f6abc459f7c4` | [AP-M9 milestone plan](001-M9_interactive_platform_lifecycle.md#ap-m9-w11--accepted-source-staging-deployment-and-qualification--complete) |
| AP-M9-W12 | **Current** · platform slices and platform/fixture qualification complete; application Candidate and joint release gates pending | [Real-application staging adoption](work-items/M9-W12_real_application_staging_adoption.md) |
| AP-M9-W13 | Planned platform destruction, recovery, reattachment, and requalification | [AP-M9 milestone plan](001-M9_interactive_platform_lifecycle.md#ap-m9-w13--platform-destruction-recovery-and-requalification) |
| AP-M9-W14 | Planned read-only production readiness and ownership handoff | [AP-M9 milestone plan](001-M9_interactive_platform_lifecycle.md#ap-m9-w14--production-readiness-and-ownership-handoff) |

## Plan ownership

The [implementation status page](../04_implementation_plan.md) is the short entry point to this
dashboard. The milestone plan owns sequence, milestone-wide boundaries, and acceptance criteria.
When a delivery item is extracted, its individual file becomes the only current plan for that
identifier's implementation detail. The milestone plan remains canonical for work packages
without a separate file. The [origin plan](000-origin-implementation-plan.md) preserves AP-M3
through AP-M8 and historical provenance.

## Plan status and estimates

Plan status is separate from implementation and evidence status. Use the
[documentation status and delivery sequence](../README.md),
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
- Keep numbered milestone plans directly under `docs/plans/`, with the milestone identifier in the
  filename. Add an individual work-package plan under `work-items/`, named
  `M<id>-W<id>_<scope>.md`, only when the milestone summary no longer provides a practical review
  map.
- Update this dashboard's version and the [implementation status page](../04_implementation_plan.md)
  when recorded delivery status or next permitted work changes. Update the owning plan and any
  affected documentation routes, prompts, and governance tests in the same change.
- Keep implementation detail out of an ADR unless it is necessary to express the durable decision.
- Stop and re-scope before a ninth substantive commit or when work crosses a lifecycle, authority,
  contract family, or independently reviewable outcome.
