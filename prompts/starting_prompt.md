# App Platform AP-M9-W12 real-application staging adoption

Continue the separately governed Comfforts App Platform from its canonical repository root.

Use this handoff after the selected application has completed its repository-owned AP-M9-W12
Slice 7 implementation and Candidate Qualification. Apps Platform platform Slices 1–6 are merged.
Integration-branch revision `efd0d009490821e7d15bab067d32e6431068c493` passed platform/fixture
candidate qualification through `platform-qualify` and separate `fixture-qualify`. Main revision
`366c7bfe4a126869a867498acc282da834958ec1` passed platform/fixture release qualification through
the same commands. Live-application qualification has not run. Those platform/fixture results do
not authorize Slice 8, platform destruction, or production work.

Finance Assistant is the intended first application. Keep Apps Platform application-neutral and
treat that intent as non-authorizing until the Finance Assistant repository records matching
adoption authority, requirements, architecture, implementation,
rollback, state, identity, evidence, and operator authority. Do not copy application-owned authority,
credentials, Terraform state, private evidence, or implementation into Apps Platform.

Read `AGENTS.md`, follow the complete order in `docs/README.md`, and read:

- `docs/plans/001-M9_interactive_platform_lifecycle.md`;
- `docs/plans/work-items/M9-W12_real_application_staging_adoption.md`;
- `docs/runbooks/application_adoption.md`;
- `docs/runbooks/environment_lifecycle.md`;
- `docs/05_evaluation_strategy.md`; and
- `docs/06_threat_model.md`.

State the active AP-M9-W12 slice and its authority: AP-PR-001 through AP-PR-012; AP-QR-001 through
AP-QR-009; ADR-001 through ADR-015 and ADR-017; AP-EVAL-M9-02, AP-EVAL-M9-06, AP-EVAL-M9-07, and
AP-EVAL-M9-10; and AP-TM-001 through AP-TM-014.

Before editing, inspect the working tree, current branch, remotes, exact relationship to
`origin/main`, and the exact platform and application qualification records. Do not pull, reset,
switch branches, commit, push, change repository settings, invoke an authenticated provider
command, or mutate staging without the applicable owner direction.

If the application-owned Slice 7 implementation is not merged or its revision-bound Candidate
Qualification is not readable, stop. Apps Platform has no intervening implementation slice. Report
the unmet application prerequisite without selecting identifiers, routes, services, or migration
behavior on the application's behalf.

When the application prerequisites pass and both owners authorize the operation, create
`evidence/multi-attachment-staging-adoption` from updated clean `main` for Slice 8. Slice 8 is a
joint Accepted Source release and evidence pass, not a defect-fix or application-implementation
branch. A discovered software defect returns to a separately reviewed fix slice and requires the
applicable Candidate and release gates to rerun.

Before the Slice 8 external operation, require all of the following:

1. the named application repository records matching accepted staging adoption, rollback, state,
   identity, migration, and evidence authority;
2. its exact implementation revision has passed Candidate Qualification with every target carrying
   `environment=qualification`, and the reviewed predecessor was restored;
3. both owners agree on the environment, stable application identifier, route and mounts, Admission
   Mode, Identity Delivery, catalogue visibility, application project, attachment identifiers,
   exact platform source revision, and active Registration Generation;
4. the Accepted Source platform qualification and separate fourth-fixture qualification remain
   readable and bound to the active generation used as the adoption prerequisite;
5. Apps Platform passes `make check`, and the application project connection plus
   `application-integration-check` pass; and
6. each repository retains authority only for its own resources and private evidence.

Follow `docs/runbooks/application_adoption.md` for the exact cross-owner journey. The Platform
Operator connects or reads back the application project, produces the Version 3 Platform
Integration Bundle, runs `application-handoff-check` on the returned Version 1 Application Handoff
Request, and publishes one Version 3 Application Attachment Bundle plus registration intent before
validating every target and activating one complete Version 2 generation. The Application Owner deploys or reconciles every release target through the
application repository with `environment=staging`, owns its migration and rollback, and returns the
complete request. Qualify every mount, longest-match routing, admission, Identity Delivery,
application authorization, direct-origin denial, target failure isolation, rollback, and ownership
boundary.

If a platform or fixture gate must be repeated for a changed source revision or generation, deploy
and register all four Version 3 fixtures first, run `platform-qualify` for the original three-fixture
suite, then run `fixture-qualify` for `fixture-multi-attachment` against that exact platform result.

Record only least-data evidence with the exact platform revision, application revision, active
generation and digest, and bundle relationship. Leave the selected real application active for
AP-M9-W13 unless its owner explicitly directs otherwise. Do not perform platform destruction,
production preparation or mutation, ownership transfer, DNS cutover, or another application's
adoption in W12.
