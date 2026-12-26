# AP-BL-009 · Operator-reviewed image retention

Version 0.20 | **Status: Complete.** The [Accepted Source staging closeout](#staging-closeout)
records the passing preview gate for both registries. The cleanup flow merged with the preview
and has verified successful staging batches. Live contention and independent crash recovery
remain separate, approval-gated evidence.

The implementation was developed on `feat/artifact-registry-retention` and merged into `main`.
The owner selected this work item before the AP-M10 rehearsal in the delivery queue.
[AP-M10](../M10_platform_destruction_and_recovery.md) keeps its own entry and evidence requirements.

- [Backlog scope](../../07_back_log.md#ap-bl-009) and [evaluation](../../05_evaluation_strategy.md#ap-eval-bl-009--operator-reviewed-image-retention-preview).
- Requirements AP-PR-010 and AP-QR-001, AP-QR-003 through AP-QR-009.
- Decisions [ADR-010](../../adr/010-use-one-interactive-lifecycle-module.md) and
  [ADR-011](../../adr/011-bind-interactive-mutation-to-one-verified-session.md).
- Threats AP-TM-007, AP-TM-008, and AP-TM-010 through AP-TM-013.

## Outcome and scope

The deployment command publishes a new image or reuses an existing one, then verifies its
digest in Artifact Registry. It shows the Human Operator (HO) a read-only preview of the image
versions to keep and any proposed removals.

The platform deployment reviews `app-platform-images/shared-edge` in the selected
platform project. A fixture deployment reviews `app-platform-images/fixture` in the verified
fixture project. The fixture preview checks the shared package against references from every
fixture deployment, including both attachments of `fixture-multi-attachment`. Real application
repositories retain their own registry lifecycle.

The HO can also preview either package independently of deployment through the same readback
and review. The rollout is staging-only. Deployment previews follow Candidate or Accepted Source
admission. Standalone previews use the verified staging operator session and existing deployment
records without checkout admission. The preview rollout uses the existing immutable-tag settings
and leaves the platform's native cleanup policy in dry run. Repository mutations, IAM changes,
image or tag deletion, automatic cleanup, and production operations require separate authority.
The preview produces a reviewed inventory. The cleanup run can reclaim storage using a
separately approved temporary repository setting change.

## Retention policy

Count unique deployable image versions by full package and digest. Keep protected versions first,
then add the newest remaining versions by registry upload time until the package reaches five.
Select at most the ten oldest excess versions per package. Show any remaining excess in
`Retained (later removal batch)`. Sort equal timestamps by ascending digest. Each review recalculates
the batch from fresh inventory and protection readback. Keep all protected versions even when
they exceed five. Report how many of the latest five are kept and count any protected versions
older than those five. A child manifest required by any retained image, including
images held for a later batch, stays protected and is reported separately from the deployable
version count. List proposals at the deployable image level so a shared child manifest cannot
become an independent removal proposal.

| Protected reference | Required evidence |
| --- | --- |
| The published or reused image and in-flight releases | Exact digest read back from publication or verified reuse and any readable pending deployment bindings for that package. |
| Active traffic and tagged Cloud Run revisions | Observed service traffic and revision image digests for the in-scope Shared Edge service or complete fixture service inventory. Protect tagged revisions even when they serve zero percent of traffic. |
| Reviewed rollback and recovery images | Existing reviewed Registration Generation, retained deployment or fixture records, and matching provider revision and image readback. Include retained fixture source tags still required by fixture detachment, destruction, or recovery. |
| Qualified Shared Edge releases | The two newest distinct image digests from successful Accepted deployments with passing qualification evidence bound to the same source, profile, specification, progress, and image. |
| Still-eligible candidates | Exact Candidate Source and a current deployment, pending runtime, or current passing qualification binding with a corroborated digest. Incomplete readback of a required binding blocks eligibility. |
| Dependent manifests | Registry manifest relationships for retained roots. An unresolved relationship blocks eligibility. |

Use the full `project/location/repository/package@digest` as the key. Treat source tags as
references to verify, and use the digest for version identity. Keep distinct Candidate and Accepted
Source bindings even when both refer to the same image. When a required page, source record,
revision binding, or manifest reference is missing, inconsistent, or changed during readback,
show a blocked preview for the affected package with no proposed deletions. A missing local record
alone is insufficient to classify a version as unreferenced. On a first deployment, count a
runtime as absent only when the verified target is absent in provider readback and lifecycle
records agree that it has no deployment to protect.

## Make tasks

| Task | Planned behavior |
| --- | --- |
| `make platform-deploy ENVIRONMENT=staging SOURCE_AUTHORITY=<accepted-or-candidate>` | Review and optionally clean up `shared-edge` after verified publication or reuse, before the next provider mutation. |
| `make fixture-deploy ENVIRONMENT=staging SOURCE_AUTHORITY=<accepted-or-candidate> APPLICATION_ID=<fixture> INTEGRATION_BUNDLE=<path>` | Review and optionally clean up `fixture` after image readback and evidence publication, before planning the fixture's Application State. |
| `make platform-image-retention ENVIRONMENT=staging` | Review both staging packages and offer approval per eligible batch. Set `RETENTION_PACKAGE=shared-edge` or `RETENTION_PACKAGE=fixture` to select one. |
| `make platform-image-retention-recover ENVIRONMENT=staging` | Read the shared lock and request exact approval to recover an abandoned operation. Restore and verify immutable tags when the lock records a restoration obligation. |
| `make platform-deploy-check ENVIRONMENT=staging` | Keep the existing readiness rehearsal. The preview hook belongs to the deploy path once a digest has been verified. |
| `make operator-check` and `make check` | Run deterministic retention and operator-flow checks with injected readback fakes. |

Deployment derives its package from verified context. The standalone target reviews the two
packages above when no package is selected. Its combined output groups results by package and
exits with status 2 if either package is blocked.

## Modules and interfaces

| Proposed location | Responsibility and interface |
| --- | --- |
| `infrastructure/operator/artifact_retention.py` | Calculate one package preview from normalized registry inventory and protection facts. Own ranking, manifest closure, overflow, and classification. Keep this calculation deterministic. |
| `infrastructure/operator/artifact_registry.py` | Read and normalize paginated Artifact Registry inventory and tag bindings. Verify repository ownership and policy around the read. |
| `infrastructure/operator/deployment_image_bindings.py` | Validate existing fixture image evidence and index exact source-to-digest mappings from both Source Authorities. Apply the same binding checks to publication and removal proposals. |
| `infrastructure/operator/registry_coordination.py` and `registry_lock_storage.py` | Serialize both staging publishers and the guarded cleanup backend through a generation-checked object in the Platform State bucket. Record a restoration obligation before a toggle and provide a settings-only recovery path. |
| `infrastructure/operator/retention_cleanup.py` | Bind two typed approvals to the selected staging package and execute one exact batch under a guarded repository session. Verify deletion and restoration, and signal when restoration is pending. |
| `infrastructure/operator/cloud_run_retention.py` | Verify exact staging service readback and normalize traffic, revision identity, and resolved digests. |
| `infrastructure/operator/local_artifact_retention.py` | Coordinate the read-only provider and lifecycle reads, validate exact package and source bindings, check consistency, and display the result through the existing operator terminal. Keep provider response parsing and local record details behind this interface. |
| `infrastructure/operator/local_fixture_retention.py` | Corroborate fixture-suite runtime, deployment requests, accepted handoffs, reviewed generations, and separate qualification records. Reuse the shared calculator and review output. |
| `infrastructure/operator/deployment_provider.py` and `provider_commands.py` | Reuse the verified operator session and closed readback adapters for exact registry and Cloud Run reads. Keep the registry and runtime targets derived from the existing deployment configuration. |
| `infrastructure/operator/_core.py` and `fixture_lifecycle.py` | Invoke the same preview after their respective image readbacks. Each workflow supplies its own typed deployment context and preserves its existing progress and handoff behavior. |
| `Makefile`, `infrastructure/operator/cli.py`, and `local.py` | Dispatch the standalone preview using the verified staging operator session. Wire the same package readers and review without creating a deployment executor. |

The operator interface is `preview(request) -> result`. The request binds the environment, and
the selected reader binds the package. Deployment adds its Source Authority, source revision,
specification reference, and published or reused digest. Standalone review verifies the existing
protection bindings without an initiating source. The result contains
protected versions and reasons, recent and deferred retained versions, proposed removal rows, and
overflow count. Show the fully qualified registry package once in the heading. Each image row shows
`package@digest`, upload time, and tags. List rows newest first within each group. The headings show
the retention reason or whether immutable tags block a proposed removal. Incomplete coverage produces a blocked result
with reason codes and no proposed removals. The preview has no mutation interface and does not
become a public handoff contract.

### Provider APIs

- **Artifact Registry.** Use paginated `dockerImages.list` on the selected repository, match the
  exact package, and retain upload time, digest, media type, manifest references, and tags. Use
  paginated package `tags.list` when required to prove the full tag set and its version bindings.
  Use `repositories.get` to confirm location, format, tag policy, and applicable ownership labels.
  Keep provider reads within the existing session. [Docker image list](https://docs.cloud.google.com/artifact-registry/docs/reference/rest/v1/projects.locations.repositories.dockerImages/list) ·
  [Docker image metadata](https://docs.cloud.google.com/artifact-registry/docs/reference/rest/v1/projects.locations.repositories.dockerImages) ·
  [Package tag list](https://docs.cloud.google.com/artifact-registry/docs/reference/rest/v1/projects.locations.repositories.packages.tags/list)
- **Cloud Run.** Use the v1 locational endpoint to read the exact service with `services.get` and enumerate its observed traffic and
  tagged revisions. Read each selected revision to verify Cloud Run's resolved digest. Use the
  registration, fixture, and qualification records to find reviewed generations and pending
  candidates. Recheck binding and traffic identity across the inventory read. An ambiguous tag,
  missing digest, or observed drift blocks eligibility. [Cloud Run service readback](https://docs.cloud.google.com/run/docs/reference/rest/v1/namespaces.services/get) ·
  [Cloud Run revision readback](https://docs.cloud.google.com/run/docs/reference/rest/v1/namespaces.revisions) ·
  [Cloud Run Admin API endpoints](https://docs.cloud.google.com/run/docs/reference/rest#service-endpoint) ·
  [Cloud Run revisions and traffic](https://docs.cloud.google.com/run/docs/managing/revisions)

The Shared Edge reader uses the read-only REST adapter because the Cloud SDK image list omits
manifest relationships. It reads tags through the separate package endpoint and uses the verified
Cloud SDK account for authentication. Deterministic tests cover the REST reads and the session
boundary. Repository update, untag, and image deletion operations are outside this interface.

For Shared Edge, protect images used by the current and reviewed predecessor generations, published
successors still eligible for activation, the in-flight deployment, and the latest successful
Accepted deployment for recovery. Use the retained qualification history to protect the two newest
distinct qualified Accepted deployment digests. Show them with the `qualified-release` reason.
When only one release has matching passing evidence, protect that release. Current passing
qualification evidence pins its corroborated source and image independently. Completed Candidate
deployment records corroborate prior runtime presence.
A Candidate version with only a terminal deployment record enters the normal five-version ranking.
Recheck the protection bindings together with the full registry inventory, including tag bindings.
Private review records live under
`environments/staging/retention-previews/shared-edge/` in the selected operator state directory.

The fixture provider readback checks the configured fixture project's staging connection and the
bootstrap-owned repository's immutable tags. It reads every fixture attachment from the same
project, including both multi-attachment services, and resolves traffic and candidate revisions
against the exact `fixture` package. The preview protects the latest private deployment request
and current compiled handoff per fixture. It also protects source tags used by the active,
reviewed predecessor, and pending registration generations and by current Accepted and Candidate
qualification results. A required handoff, source tag, or attachment must resolve before removal
proposals can be shown. Verified image bindings live under
`environments/staging/retention-previews/fixture/<application-id>/`. Preview results from
deployment live in that directory's `reviews/` subdirectory.

## Operator execution flow

1. Admit the staging deployment and verify its exact package, project, Source Authority, and
   published or reused image digest through the normal workflow.
2. For Shared Edge, run the preview after the `image-publish` result closes and before the next
   provider mutation. For fixtures, run it after the image digest readback and before the apply
   plan. A resumed invocation can use a verified closed image result. An unchanged deployment
   may preview the retained image once its source and digest readback agree.
3. Read the registry inventory and protected references, validate consistency, then display the
   retention result. Recheck the relevant inventory and bindings before displaying proposals. If
   another change invalidates the readback, show a blocked preview. Show a bounded reason when
   the preview is blocked or there are no candidates.
4. Ask `Proceed with recommended digests removal [y/N]` for each eligible batch. If the
   operator proceeds, request typed approval for the exact deletion batch. If the repository
   starts with immutable tags, obtain separate typed approval to disable them temporarily. With
   no eligible batch, offer acknowledgement of the preview. A resumed review uses fresh
   readback and approvals.
5. After a decline or verified restoration, continue when the deployment's prerequisites pass.
   An unresolved recovery obligation stops deployment before the next provider mutation. A
   publication or digest mismatch follows the existing deployment failure handling.

For a standalone review, verify the staging session once and run the readback in step 3 for each
selected package. Shared Edge requires valid current deployment progress and protects
any image already recorded for an in-flight deployment. The fixture package uses the verified
project connection and reviewed active generation. The checkout need not have a published
image. Display all selected previews before asking for approval on each eligible package.
If there are no eligible batches, ask once to acknowledge the completed previews. Record each
cleanup result and leave any package with incomplete coverage blocked. Standalone fixture preview records use
`environments/staging/retention-previews/fixture/package/`.

## Staging cleanup policy

Temporarily disable immutability during an HO-approved cleanup run for one staging repository.
The approval covers at most ten exact image digests and all their tags. The deployment or
standalone command executes the batch in the same invocation. If both repositories are
selected, complete and verify the restoration for the first before opening the next approved run.
Production uses immutable tags. Keep native registry cleanup in dry run.

### Source bindings from existing deployment records

Reuse the existing private deployment evidence for both staging packages. For Shared Edge, read
the current progress and retained terminal snapshots with a verified `image-publish` result.
For fixtures, use the exact post-publication image readback in existing fixture deployment
review evidence. The fixture handoff request supplies the source revision and target. The
fixture operator saves and rereads the verified binding in the existing deployment evidence
directory before collecting or displaying the retention preview. The binding survives a later
failure or interruption in review or Terraform. Older images whose records lack a verified
digest stay out of the batch.

Cleanup compares fresh Artifact Registry inventory directly with the same protected deployment
history that publishing consults, including after an image is deleted. Each proposed digest needs
a verified deployment-history binding, including an image with no current tags. Match every
`source-<SHA>` tag on a proposed image by fully qualified
package, source revision, and exact digest. Reconcile Candidate and Accepted records for the same
package and source tag. A record with a verified publication can supply the binding even if a
later deployment stage failed. Apply the runtime protection rules independently.

Retain any image with a missing, conflicting, or mismatched source binding and display its reason.
Select up to ten of the oldest eligible images after that filter. Other eligible images in the
package may proceed when the required inventory and protection readbacks are complete. An
unreadable or incomplete required package-level readback blocks the batch. Before a publisher
can build, it must verify immutable repository posture and read the source tag from complete
registry inventory. It can reuse an existing tag that agrees with history or build the first tag
for an unused source. If history records a digest and the tag is absent, the operator stops
before Cloud Build. Preserve the existing deployment records for as long as the binding must be
enforced.

The first approved and revalidated cleanup pins the verified private state directory to the
shared lock record. Later publishing and protected workflows must use that same directory on
the same host. This prevents independent checkouts with incomplete history from recreating a
deleted source tag. Retain and back up that directory's deployment evidence. Moving or replacing
the authoritative directory requires a reviewed handoff before staging mutations resume.

### One-time staging fixture backfill

On 2026-12-26, the operator imported and reread all 19 reviewed historical bindings from
the private staging state directory. The backfill populated the source-binding check for
subsequent fixture retention reviews.

For the owner-approved set of 19 historical fixture digests, recheck the exact source revisions,
tags and digests against successful Cloud Build output and a fresh immutable Artifact Registry
inventory. Use the verified staging session, the pinned operator state directory, and the existing
protected-change lease for the fixture package. Stop on a missing or conflicting binding.

Use `record_fixture_backfill` with the reviewed selection and verified readbacks to save one
content-addressed record in
`environments/staging/retention-previews/fixture/publications/`. The record references 17
existing content-addressed preparation records directly. It retains publication evidence for the
two remaining digests using their Cloud Build IDs, source revisions, and exact digests.
Publication-only evidence carries no inferred application deployment or Source Authority.
Verify the record through the shared reader. Then run a fixture retention preview and decline
cleanup. This is a one-time record import with no Terraform or registry mutation.

### Approved batch and recovery

Use one shared lock for both registries under the reserved
`operator/registry-retention/coordination.v1.json` object in the existing staging Platform State
bucket. The backend verifies the bucket owner and privacy controls. Cloud Storage generation
preconditions fence acquisition, journal updates, recovery claims, and release. A lock has no
automatic expiry. Keep a lock after an uncertain build or setting update until a fresh operator
session verifies and authorizes recovery. [Cloud Storage request preconditions](https://docs.cloud.google.com/storage/docs/request-preconditions)

### Workflows that change protected references

The staging operator commands hold the same lease for Shared Edge and fixture deployment,
registration, detach and retire, platform and fixture qualification, runtime destruction, and
the handoff and project-connection writes used to derive protected fixture sources. Deployment
cancellation holds the lease when bootstrap is already closed and progress can carry a protected
image reference. Existing fixture registry settings are repaired under the lease. Initial fixture
project bootstrap can create a previously absent repository with immutable tags.

For a first platform deployment, backend bootstrap creates the lock bucket. The deployment
acquires the lease before foundation and keeps it through image publication, runtime changes,
provider readback, and progress writes. A resumed deployment with closed bootstrap acquires it
before changing progress. Publication inside either deployment reuses its enclosing lease for the
same package. Standalone status, readiness checks, and retention previews can read while the lease
is held. An interrupted provider write or uncertain build keeps the lock for independent recovery.

### Deletion and restoration

1. Read the selected repository's starting tag setting, exact image digests and tags, and current
   protection records. Filter out images with missing or conflicting bindings. If the HO
   proceeds after the preview, show the exact remaining batch for typed deletion approval.
   If the reviewed repository has immutable
   tags enabled, ask the HO for separate typed approval to temporarily disable immutability
   for that repository.
2. Once all required approvals are granted, serialize the batch with publication and other
   operations that can change tag mappings or protected digests. Recheck the starting setting
   and exact batch. Revalidate the source-to-digest bindings from deployment history before
   making changes. If the reviewed scope changes, require fresh approval.
3. If immutability was enabled at the start, record the restoration obligation and arm the
   recovery action before disabling it. Verify the changed setting. A repository that started
   mutable needs no toggle. Recheck protections and exact tag bindings before deleting by digest.
   Wait for the exact version deletion operation to finish, then verify the version and its
   approved tags are absent.
   If the proposed batch changes, close the run and restore any changed setting before requesting
   fresh approval. [Repository update API](https://docs.cloud.google.com/artifact-registry/docs/reference/rest/v1/projects.locations.repositories/patch) ·
   [Version deletion API](https://docs.cloud.google.com/artifact-registry/docs/reference/rest/v1/projects.locations.repositories.packages.versions/delete)
4. Restore the starting setting even if deletion fails, times out, or is interrupted. If the
   disable request has an uncertain outcome, attempt restoration and verify readback. A separately
   authorized recovery action restores and verifies only the repository's starting tag
   immutability setting after a process crash. Images and tags already deleted stay deleted.
   If a submitted mutation may still complete or restoration cannot be verified, keep the shared
   lock and report recovery pending. Stop any deployment at its verified image checkpoint.
5. Record the reviewed batch, verified deletions, and final repository setting under the
   private `environments/staging/retention-cleanup/` directory. After a crash, any further
   deletion starts with fresh inventory and fresh HO approval.

The recovery command shows the affected package and requires typed confirmation tied to the
record's observed generation. Before confirming, the HO verifies that the original operator
process and any submitted Cloud Build or repository request have stopped. A changed record
requires fresh approval. An abandoned publication can release its lock with no settings write.
An abandoned cleanup with an armed obligation restores immutable tags, verifies the result, and
then releases the lock. Recovery constructs no image deletion operations.

## Staging cleanup implementation slices

The owner approved starting repository implementation for Shared Edge and fixture staging only.
Production uses immutable tags. Terraform apply, live repository setting changes, and image
deletion have their own external-operation gates.

| Slice | Scope and verification |
| --- | --- |
| 1. Deployment-history bindings and guarded publication | Implemented in the repository. Both staging publishers and previews use verified deployment records. Publication requires immutable registry inventory and fails closed for conflicting bindings or a missing previously bound tag. Verify the common history and guard across all authorized publishers before enabling live cleanup under ADR-011. |
| 2. Shared lock and tag-setting recovery | Implemented in the repository. Both publishers, the staging commands that change protected references, and the cleanup backend share the Cloud Storage lock. Successful staging batches exercised the lock and normal tag-setting restoration. Deterministic tests exercise the separate recovery command. Live contention and independent crash recovery still require separate evidence. |
| 3. HO-approved cleanup | Implemented in the repository. The standalone and deployment commands use the same typed approvals and exact-digest mutation adapter. Deployment cleanup borrows the enclosing lease and returns it after verified restoration. Deterministic tests cover package selection, revalidation, interrupted cleanup, and blocking further work while recovery is pending. |

Use separately approved live runs for contention and independent crash recovery. The
[staging closeout](#staging-closeout) records the verified operation and its evidence limits.
Keep native registry cleanup in dry run where configured and production tags immutable.

## Ordered slices

| Slice | Reviewable outcome on `feat/artifact-registry-retention` |
| --- | --- |
| 1. Plan and status | Record AP-BL-009 as the next work item, with preview scope, interfaces, authority, and evaluation. |
| 2. Shared Edge preview | Deliver the reusable retention calculation, approved registry and runtime readbacks, and the platform-deploy review. Cover publication, reuse, resume, and blocked readback with deterministic tests. |
| 3. Fixture preview | Read the complete fixture suite, protect retained source and recovery bindings, and display the read-only preview in `fixture-deploy`. |
| 3a. Standalone preview | Add the package selector and reuse deployment's read-only inventory, protection, and review flow outside deployment. |
| 4. Staging preview evidence | Complete. [Recorded](#staging-closeout) both post-publication previews after merge from Accepted Source. |

## Staging closeout

On 2026-12-26, the retention implementation merged in PR #43 at
`934b2d8416b9d8a4519d14b48067acf0c89d706a`. Staging deployed and qualified that exact
Accepted Source revision. The active runtime readback agreed with the recorded deployment.
Platform qualification evidence
`sha256:15edf392f0bd070e7ddabf6aa0eca7a406cb6a5b31cc158c79f417d77b5e9620`
binds to deployment progress
`sha256:70d2c76449f8ea5e246cbc86170d55251c57bcf72b8fc457d2fdafb2700fe715`.
Separate multi-attachment fixture qualification
`sha256:5975bdfa1bf393e71c9d3d734f90769c9973b63aa476f3f58c28ab479c3b4c44`
binds to the same platform qualification and registration generation 37
(`sha256:e7ad8e44c95c0031be7b7f05822e600ea7e1a8c8a2c366571e437bf50b93503b`).

The Accepted Source deployment checkpoints verified these exact published or reused images.
The operator declined both cleanup batches. All four fixture deployments used the same image,
and their previews covered all five fixture attachment services.

| Staging package | Post-publication image digest | Protected | Recent | Later batch | Held for missing binding | Proposed |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `us-west1-docker.pkg.dev/comfforts-platform-non-prod/app-platform-images/shared-edge` | `sha256:9ee489ff51c9d6dc85aa001c18de91c5d35ed5ebbaf3c587c4537c32907f5486` | 5 | 0 | 15 | 0 | 10 |
| `us-west1-docker.pkg.dev/comfforts-fixtures-nonprod/app-platform-images/fixture` | `sha256:4f56fb28576f85fccfbbc9cf079f4f86880567effb6943d745c8480e4e09a90e` | 3 | 2 | 0 | 1 | 9 |

The Shared Edge preview was bound to specification
`sha256:8040bb42cda971f5246e61f4c09570e7d73716d7b8a3c26dd2cd7828cb38c05b`.
The multi-attachment fixture preview was bound to specification
`sha256:5e881f60476ec038b6f16fc8fba6a742f25430044d9a7009d1fee381b35ea776`.
Both reviews kept the current, active, rollback, recovery, and Candidate images indicated by
readback. Shared Edge also protected qualified releases, and the fixture suite protected
retained fixture sources. Detailed review and qualification records stay in private operator
state.

A standalone review of both packages reproduced the proposal counts. Before-and-after
readbacks matched for image versions, tag bindings, repository settings, and repository IAM.
Both repositories had immutable tags enabled. Shared Edge's native cleanup was in dry run,
and the fixture repository had no native cleanup policy.

Separately approved earlier staging batches removed 20 Shared Edge versions across two runs
and 10 fixture versions in one run. The cleanup records show verified restoration to immutable
tags. The closeout readback confirmed all 30 digests and their approved source tags remained
absent. These runs exercise successful cleanup and restoration. Live contention during
cleanup and independent crash recovery after a partial batch still require separate approval
and evidence. AP-M10 keeps its own entry and rehearsal requirements.

## Exit evidence

- Focused operator tests and `make check` pass. Cover package isolation, digest and upload-time
  ranking, shared manifests, protected overflow, Candidate and Accepted Source bindings, reuse,
  interruption, missing records, stale inventory, and HO acknowledgement or skip.
- Shared Edge tests verify that terminal Candidate history contributes runtime presence while
  current qualification, in-flight deployment, and Accepted recovery still protect their images.
- Historical Accepted qualification is matched to the exact successful deployment. Repeated
  deployments of one digest take one qualified-release slot.
- Both packages cap each proposal at ten and keep dependencies of deferred versions. Deterministic
  tests simulate successive inventories to verify that the next batch follows observed removals.
- Standalone CLI checks cover both package selections, review blocking, and readback independent
  of source admission and the deployment executor. Fixture and Shared Edge tests cover protection
  from existing staging records.
- The separately approved staging review covers both registries. Capture the post-publication
  baseline, exact package and digest, retained and proposed counts, coverage, and HO review
  outcome. Verify that the preview makes no artifact, tag, repository configuration, or IAM changes.
- Evidence records its exact source and deployment reference, readback coverage and limitations,
  and stays under the applicable private operator evidence rules. Report the result as a preview.
