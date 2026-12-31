# AP-M9 lifecycle operator

Status: AP-M9-W10 implements and Candidate-qualifies the Version 2 lifecycle; AP-M9-W11 qualified
the staging platform and cross-project fixtures from Accepted Source at
`b43333756b509d0f35cb82938a13f6abc459f7c4`; AP-M9-W12 Version 3 handoff and atomic multi-target
operator projection plus the fourth fixture application and separate qualification interface are
implemented. Integration-branch revision `efd0d009490821e7d15bab067d32e6431068c493` passed
platform/fixture candidate qualification through `platform-qualify` and separate `fixture-qualify`;
main revision `366c7bfe4a126869a867498acc282da834958ec1` passed platform/fixture release qualification
through the same commands. Live-application qualification has not run; application-owned Candidate
Qualification and joint release qualification are next

This package keeps lifecycle orchestration behind `LifecycleOperator`. Preparation and status use
injected Git, GitHub, GCP, Terraform, DNS, terminal, filesystem, and clock boundaries. Deployment
uses an immutable `StageContext` and an injected `DeploymentExecutor`, so deterministic command
fakes and the non-fake command boundary exercise the same orchestration interface.

Shared Edge deployment carries the reviewed specification's Source Authority through
`StageContext` into the Terraform revision. Activation compares the candidate and active revision
readbacks with the reviewed environment, authority, source, image, and generation. Registration
copies the active runtime's context, and rollback validates the selected revision's own context.
Older staging revisions and private progress records can lack the authority binding.

The internal artifact retention calculator classifies one normalized registry package at a time.
It retains protected digests first, fills the five-version target by upload time, and keeps
required manifests outside the version count. Each run proposes up to ten of the oldest excess
versions per package and retains any additional versions for a later batch. The Shared Edge
registry reader uses the verified Cloud SDK account to read the staging package through Artifact
Registry's paginated API. It checks repository policy, complete tag bindings, and manifest coverage.
Staging `platform-deploy` reviews
the Shared Edge package after its image stage closes. The operator rechecks Cloud Run traffic,
resolved revision images, retained predecessor bindings, and current deployment, qualification, and
Accepted recovery bindings before displaying proposals. The two newest distinct Shared Edge
digests with matching successful Accepted deployment and qualification records also stay protected.
Terminal Candidate history corroborates
prior runtime presence. The shared formatter lists the full registry once and shows image labels,
upload times, and tags newest first within each retention group. A blocked preview leaves the deployment's own checks in
charge. Operator review evidence is private and has no approval effect on provider actions.
`make operator-check` verifies this flow without cloud access.

The fixture retention readback uses the dedicated fixture project's verified connection. It reads
the immutable `fixture` package and the service, traffic, and resolved revision images for all
five fixture attachments. `fixture-deploy` correlates these reads with retained handoff,
qualification, and recovery records before showing the optional preview. Incomplete or changed
coverage suppresses removal proposals. Review occurs before Terraform planning and writes only
private review evidence.

`platform-image-retention` runs both package previews outside deployment and groups outcomes by
package. Set `RETENTION_PACKAGE=shared-edge` or `RETENTION_PACKAGE=fixture` to review one. The command
uses one verified staging Cloud SDK session to read existing protection bindings, including
Shared Edge progress and the fixture project's reviewed active generation. The checkout and
`SOURCE_AUTHORITY` do not control standalone admission.
The command offers one acknowledgement after displaying all selected packages, writes a private
review record per package, and requires no Terraform executor.

Both staging previews compare registry inventory with existing deployment records and retain
excess images with missing or conflicting source bindings. The publishers verify immutable
registry inventory before building and reject a conflicting source tag or an absent tag with
a prior binding. Shared Edge reads its closed publication stage. Fixture deployment saves its
verified binding in the existing private fixture evidence directory before collecting a preview
or running Terraform. It keeps the fixture preview results in the `reviews/` subdirectory.
The same fixture binding reader includes the one-time approved historical evidence in
`retention-previews/fixture/publications/`. It validates references to existing fixture
preparations and reads publication evidence for the historical images without preparation records.

Both publishers acquire a generation-checked lock in the staging Platform State bucket. The
staging commands that change protected references hold the same lease through readback and
record publication. Nested image publication reuses that lease. The guarded cleanup backend can
record a restoration obligation on the same lock.
`platform-image-retention-recover` uses a fresh verified session and generation-bound typed
approval to restore immutable tags for an abandoned operation. It exposes no image deletion
interface.

Standalone and deployment retention reviews use `local_registry_cleanup.py` and the same
approval flow in `retention_cleanup.py`. An initial yes/no prompt precedes typed approval for
the exact batch and, for an immutable repository, separate temporary-disable approval.
Each phrase appears in quotes
on its own line. The operator names the repository when re-enabling tag immutability. The
shared lease protects batch revalidation, version deletion, and restoration. A deployment
borrows its held lease through the cleanup checkpoint. The first approved batch pins the same private operator
state directory for later staging writes. An uncertain registry mutation keeps the lease
for the settings-only recovery command.

## Implemented commands

The W9 deployed evidence describes the Version 1 predecessor operation. Repository consumers emit
and validate the complete Version 2 application-handoff family; W10 Candidate-qualified it and W11
qualified the platform/fixture boundary from Accepted Source. Neither result proves a real
Application Adoption, destructive platform recovery, or production.

The deploy target populates or verifies the checksum-bound local toolchain automatically. The
operator must already have an active `gcloud` login, user Application Default Credentials, and the
staging project selected:

```bash
make platform-preflight ENVIRONMENT=staging
make platform-preflight-check ENVIRONMENT=staging SOURCE_AUTHORITY=candidate
make platform-deploy-check ENVIRONMENT=staging SOURCE_AUTHORITY=candidate
make platform-prepare ENVIRONMENT=staging
make platform-status ENVIRONMENT=staging
make platform-generation-status ENVIRONMENT=staging
make platform-deploy ENVIRONMENT=staging
make platform-image-retention ENVIRONMENT=staging
make platform-image-retention ENVIRONMENT=staging RETENTION_PACKAGE=fixture
make fixture-project-bootstrap \
  ENVIRONMENT=staging \
  FIXTURES_PROJECT_ID=comfforts-fixtures-nonprod \
  FIXTURES_PROJECT_NAME="Comfforts Fixtures Non-Prod"
make platform-connect-project \
  ENVIRONMENT=staging \
  APPLICATION_PROJECT_ID=comfforts-fixtures-nonprod
make application-integration-check \
  ENVIRONMENT=staging \
  APPLICATION_PROJECT_ID=comfforts-fixtures-nonprod \
  APPLICATION_ID=fixture-authenticated \
  ACCESS_MODE=authenticated \
  IDENTITY_DELIVERY=required \
  HANDOFF_VERSION=3 \
  ROUTE_INTENT=/fixture-authenticated \
  PLATFORM_SOURCE_REVISION=<40-lowercase-hex> \
  PLATFORM_GENERATION=1
make platform-outputs \
  ENVIRONMENT=staging \
  APPLICATION_PROJECT_ID=comfforts-fixtures-nonprod \
  APPLICATION_ID=fixture-authenticated \
  ACCESS_MODE=authenticated \
  IDENTITY_DELIVERY=required \
  HANDOFF_VERSION=3 \
  ROUTE_INTENT=/fixture-authenticated \
  PLATFORM_SOURCE_REVISION=<40-lowercase-hex> \
  PLATFORM_GENERATION=1
make fixture-deploy \
  ENVIRONMENT=staging \
  APPLICATION_ID=fixture-authenticated \
  CATALOGUE_VISIBILITY=unlisted \
  INTEGRATION_BUNDLE=/private/path/platform-integration-bundle.v3.json
make application-handoff-check \
  ENVIRONMENT=staging \
  INTEGRATION_BUNDLE=/private/path/platform-integration-bundle.v3.json \
  APPLICATION_HANDOFF_REQUEST=/private/path/application-handoff-request.v1.json
make application-handoff \
  ENVIRONMENT=staging \
  INTEGRATION_BUNDLE=/private/path/platform-integration-bundle.v3.json \
  APPLICATION_HANDOFF_REQUEST=/private/path/application-handoff-request.v1.json
make platform-register \
  ENVIRONMENT=staging \
  INTEGRATION_BUNDLE=/private/path/platform-integration-bundle.v3.json \
  ATTACHMENT_BUNDLE=/private/path/application-attachment-bundle.v3.json \
  REGISTRATION_INTENT=/private/path/registration-intent.v3.json
make platform-detach \
  ENVIRONMENT=staging \
  APPLICATION_ID=fixture-authenticated \
  PLATFORM_SOURCE_REVISION=<40-lowercase-hex> \
  GENERATION_DIGEST=sha256:<64-lowercase-hex>
make platform-retire \
  ENVIRONMENT=staging \
  APPLICATION_ID=fixture-authenticated \
  PLATFORM_SOURCE_REVISION=<40-lowercase-hex> \
  GENERATION_DIGEST=sha256:<64-lowercase-hex>
make platform-qualify ENVIRONMENT=staging \
  OWNER_MEMBER_REFERENCE=pmr1_<64-lowercase-hex>
make platform-destroy ENVIRONMENT=staging
make fixture-status ENVIRONMENT=staging
make fixture-status ENVIRONMENT=staging APPLICATION_ID=fixture-authenticated
make fixture-destroy ENVIRONMENT=staging APPLICATION_ID=fixture-authenticated
make platform-member-status ENVIRONMENT=staging
make platform-member-identify ENVIRONMENT=staging
make platform-member-bootstrap-owner ENVIRONMENT=staging
make platform-member-add ENVIRONMENT=staging
make platform-member-status ENVIRONMENT=staging MEMBER_REFERENCE=pmr1_<64-lowercase-hex>
make platform-member-suspend ENVIRONMENT=staging MEMBER_REFERENCE=pmr1_<64-lowercase-hex>
make platform-member-reactivate ENVIRONMENT=staging MEMBER_REFERENCE=pmr1_<64-lowercase-hex>
make platform-member-remove ENVIRONMENT=staging MEMBER_REFERENCE=pmr1_<64-lowercase-hex>
```

`platform-connect-project` owns the only confirmation for its provider mutations. Its gcloud
adapter does not force global quiet mode and closes provider stdin so an unexpected nested prompt
fails instead of hanging invisibly. The Cloud Run service agent's host-network viewer and
application-subnet user grants remain separate: the project-level network-viewer binding is
explicitly unconditional even when the host policy contains unrelated conditional bindings, and
the subnet-user binding remains scoped to the one application subnet.

Fixture status is read-only. Each returned application includes its active Registration
Generation `catalogue_visibility` together with lifecycle, aggregate provider-target, per-
attachment provider-target, and route readiness.

Fixture deployment and destroy always require one fixture application identifier and operate only that
fixture's Application State. Destruction additionally requires a prior platform detachment.
Fixture status is suite-wide by default and accepts the same optional identifier when a
single-fixture readback is more useful.

`platform-status` is observational. It reports the current checkout source, the source recorded by
the last deployment operation, and the source serving the active Shared Edge separately. Expected
differences are source diagnostics, not command failures; unreadable or inconsistent lifecycle
state remains a blocker.
It reports `qualification_status: qualified` when passing Accepted Source evidence matches
the recorded deployment's environment, source revision, profile, specification, and progress.
The lookup uses private local evidence. A known serving-source mismatch, stale or missing
evidence, or Candidate Source leaves a deployed environment `unqualified`. Registration-only
changes leave this deployment status intact. `platform-outputs` uses the deployment status for
bundle qualification and reads the active Registration Generation separately. Registration checks
the bundle's generation against current state.

`platform-generation-status` is a narrower credential-free private-state reader. It prints the
generation recorded by the completed deployment runtime activation as
`current_progress_generation` and parses `current_generation` directly from the revision named by
`generations/current.v1.json`. It does not follow the pointer into a proposal or reconcile either
number against another record. Application registration can advance the second value without
another platform deployment, so unequal valid values are informational.
A missing `current-progress.v1.json` or `generations/current.v1.json` fails immediately and reports
neither value. Malformed or duplicate content fails with a source-specific blocker, and
the command performs no provider call or write.

`ENVIRONMENT` selects the staging or production private record family. Candidate and Accepted
Source operate against the same staging environment rather than separate candidate/release
environments, so Source Authority does not fork either generation pointer.

`platform-qualify` requires the privately retained opaque reference for the reviewed active owner.
It asks for separate `y/N` approval before each of its three routing-identity browser invocations.
Those invocations clear any stale Platform Session and authenticate, reuse the session for the
restricted fixture, then verify platform logout through server-side deletion readback and a public
fixture callback. It then calls the same `PlatformMemberLifecycle` used by the member commands to
verify the owner-only baseline and perform one temporary add/suspend/reactivate/remove journey.
Add has its normal one-use Visitor browser verification; each transition is followed by a
separately confirmed browser call that returns only the current `fixture-restricted` allow/deny
decision to loopback. Any failure attempts cleanup, rereads the baseline, and blocks generation
rollback unless the owner-only state is exact. A declined or failed browser step is reported and
no later tab is opened silently.

`fixture-deploy` is only the application-owned deployment step. It consumes an existing
project-scoped Platform Integration Bundle, deploys or reconciles the selected fixture in the
dedicated fixture project, reads its Terraform attachment references, and publishes one canonical
Application Handoff Request. `application-handoff-check` is credential-free, application-neutral,
and non-writing: it combines that request with the exact integration bundle and runs the generic
compiler. `application-handoff` repeats that compiler path, derives platform-owned posture,
validates the complete family, and publishes the canonical Platform Integration Bundle, Application
Attachment Bundle, and registration intent. Registration remains the separate `platform-register`
operation.
All four fixture profiles accept Version 3; the existing three produce root-only families and retain
explicit Version 2 compatibility. `fixture-multi-attachment` requires Version 3 and returns the
required `web` root plus the optional `api` target as one atomic family. Its candidate
deployment uses `environment=qualification`; its Accepted Source release deployment uses
`environment=staging`.
The closed profiles also fix catalogue visibility: public and restricted are listed;
authenticated and multi-attachment are unlisted. `fixture-deploy` rejects a mismatch before image
or Terraform execution. `platform-qualify` selects only the original three fixtures from the
complete active generation; the fourth remains active but belongs only to `fixture-qualify`.

On success, fixture deployment and application handoff each print a concise human-readable
completion message in addition to machine-readable JSON and explicitly say that the fixture is not
yet routed. Platform registration
reports activation without claiming that registration readback is full live qualification.

Accepted Source is the default and requires exact clean current `main`. To verify a pull request
against real staging provider behavior before merge, first push the clean branch and add
`SOURCE_AUTHORITY=candidate` to every command. Candidate mode requires `origin/<branch>` to equal
`HEAD` and current `origin/main` to be an ancestor. It is refused for production. Its authority is
digest-bound in the specification, status, bundles, and evidence; qualification writes beneath the
separate `qualification/candidates/` path and never replaces accepted evidence. After merge, rerun
the journey from main with the default Accepted Source.

Standalone preflight is the readiness-only command. It verifies source, profile, tools, active
human account, user Application Default Credentials, provider project, ownership, and readable
provider prerequisites without retaining a token or writing a specification, digest, approval,
progress, plan, or deployment working state. Its stderr trace identifies the invocation, selected
fixture or lack of one, environment profile, exact source snapshot, each bounded non-secret adapter
result, and plain-language blocker guidance. Its single stdout record is the final JSON result.
Neither stream includes tokens, secret values, raw provider payloads, Terraform state, or saved
plans.

The default `PREFLIGHT_MODE=operational` enforces the selected Accepted or Candidate Source policy.

## Platform member lifecycle

W10 now contains the Version 2 contracts and repository implementation for the isolated
member-directory database, exact-read runtime IAM, Shared Edge enforcement, member lifecycle, and
application handoff/activation path.
Provider readback accepts only the
conditioned default-database session grant and the named-database custom member role containing
`datastore.entities.get`; a broader project-level runtime grant fails closed. The named W10
integration revision reconciled and Candidate-qualified these additions. Version 1 generation
documents remain readable predecessors; a reviewed application handoff creates one complete
Version 2 successor rather than a mixed generation.

`platform-deploy` reconciles the empty Firestore directory infrastructure but never enrolls a
member. `platform-member-bootstrap-owner` enrolls the first owner only after remote-empty readback,
a separately confirmed Google Visitor flow, exact review, one atomic transaction, and idempotent
remote readback. Status, add, suspend, reactivate, and remove use the same deep service without
compiling a Registration Generation or deploying an application.

`platform-member-identify` reuses the confirmed Visitor browser boundary to derive one opaque
reference and read only that exact remote member state. It is reference recovery, not directory
enumeration, and performs no mutation.

The browser flow clears any prior Platform Session and visits the Shared Edge's reserved
`/_platform/member/verify` endpoint. The edge derives the opaque environment-scoped reference from
verified Google identity and returns only that reference, environment, operation, and one-use
challenge to local loopback. The operator never accepts email as membership input and never
receives raw issuer, subject, provider tokens, cookies, or browser state. Suspend, reactivate, and
remove use the explicit `MEMBER_REFERENCE` established during enrollment and do not ask the
affected Visitor to authenticate again.

The provider adapter reads directory control plus at most one selected member. Bootstrap may also
read a boolean remote-emptiness projection; ordinary status never lists members. A mutation
transaction compares the reviewed control/member predecessor, advances the control cursor, updates
or removes the selected member, and then requires exact readback. Stale, conflicting, interrupted,
malformed, and provider-unavailable results remain distinct safe blocker classes. Removal uses an
exact typed phrase and retains initialized control so an empty private journal cannot enable owner
rebootstrap.

`application-integration-check` and `platform-outputs` require explicit Identity Delivery: `none` or
`optional` for public admission and `required` for authenticated or restricted admission.
They emit Version 2 by default for compatibility; every W12 fixture operation explicitly selects
`HANDOFF_VERSION=3`, which is also required when the application returns any additional attachment.
`platform-deploy` has no handoff-version input: it reconciles platform-owned infrastructure and
the active Version 2 registration runtime, while the application-scoped check and output commands
select the V2 or V3 cross-owner document family.
`fixture-deploy` consumes that decision and requires the application-owned
`CATALOGUE_VISIBILITY=<listed|unlisted>` registration choice to match the closed fixture profile
in its Application Handoff Request.
Catalogue visibility is not an input to `application-integration-check` or `platform-outputs`.
`application-handoff-check` and `application-handoff` accept the same request contract for fixtures
and real applications, so a visibility change produces a different request and compiled family.
The check writes no files; publication repeats the same compiler path.
`platform-register` requires one exact V2 or V3 integration, attachment, and intent relationship;
it accepts no independent identity-policy argument. For V3 it reads every root/additional target,
returns ordered redacted attachment-ID/code failures, and publishes nothing unless the whole set
passes. Mixed handoff versions fail closed. The first
successor over a readable Version 1 generation discards registration-scoped members, maps public
to `none` and protected routes to `required`, and activates one complete immutable Version 2
generation. An application whose normalized registration is unchanged keeps its existing
registration revision during that migration; only an actual application-registration change
increments the revision. W10 exercised this behavior under Candidate Source; W11 repeated it from
Accepted Source at the named protected-main revision.

For local code maintenance, `platform-preflight-check` runs the same read-only profile, Git,
GitHub, GCP, ADC, Terraform-tool, and DNS checks. It skips `SOURCE_NOT_CLEAN`, because the command
exists to inspect uncommitted changes, and reports other source-admission findings separately
without making them block the diagnostic run:

```bash
make platform-preflight-check ENVIRONMENT=staging SOURCE_AUTHORITY=candidate
```

The preflight check never arms an executor, creates or approves a specification, writes lifecycle
state, runs Terraform setup or planning, emits an operational artifact, or changes a provider.

`platform-deploy-check` constructs the separate read-only checker and uses the working tree plus
real provider and Terraform state. It validates retained specification/progress records, plans with
state locking disabled, evaluates the normal plan policy, deletes each ephemeral saved plan, and
returns stage-level `pass`, `would-change`, `manual`, `deferred`, or `blocked` results plus an
explicit platform result of `ready`, `reconciliation-required`, `incomplete`, or `blocked`.
Required platform services and the platform-owned foundation, Shared VPC egress, Shared Edge,
active runtime, TLS, and final readback belong to this module. Its interface exposes no apply,
provider-action, checkpoint-execution, approval, or lifecycle-state write method.
`SOURCE_NOT_CLEAN` is omitted; other source-admission findings remain visible but non-blocking, and
the result grants no operational authority. Default deployment consumes this result before approval
or mutation and still creates fresh exact plans for execution.

`application-integration-check` consumes the platform-ready result without interpreting stage names,
then reads the named application project, its required services, Shared VPC and subnet grants,
bundle inputs, and requested access-mode and identity projection. The command publishes no bundle,
arms no apply path, and writes no operational lifecycle state. Run it immediately before
`platform-outputs` with the same application-scoped values.

Standalone preparation repeats those checks and remains an optional specification dry run. It
writes, displays, and approves the complete private specification without an external mutation.
The normal deploy command first revalidates and automatically reuses the current approved specification when its
source, profile, environment, session, project, ownership, tools, and readable provider facts remain
valid. It does not require the operator to copy the digest. When current approved intent is absent,
stale, or unapproved, deploy builds the complete Deployment Specification, writes canonical bytes,
asks for approval, and continues in the same process. Malformed retained state and current blockers
fail closed. Status is read-only. Production remains blocked by
`OWNERSHIP_TRANSFER_REQUIRED`.

Deploy accepts only the exact current, approved specification. It follows one fixed readable
workflow for preflight, reviewed
bootstrap-service enablement, backend bootstrap, foundation, immutable image and closed initial
Registration Generation publication or active-generation preservation, OAuth, Shared Edge,
source-bound runtime activation, external DNS, TLS, and final readback stages. On reconciliation,
the runtime activation verifies the new revision against the active generation before moving
traffic and verifies the resulting active binding afterward. Terraform mutation requires a
fresh mode-`0600` saved plan under a
mode-`0700` private root, W5 policy acceptance, a redacted summary and digest, a `y/N`
confirmation, application of the same bound artifact, and provider/state readback. Image actions
use the same reviewed confirmation model. The operator module derives the four backend buckets,
foundation names, notification email, empty initial Registration Generation, and phase variable
files from committed profile, verified session, and prior stage outputs; the human maintains no
Terraform variable manifest. OAuth offers reuse before opening its three console pages. Approved
reuse keeps the operator's OAuth client ID attestation and the enabled Secret Manager version
readback in the same process. Declining reuse shows the numbered setup steps and waits for Enter
after each. DNS uses provider readback with bounded DNS/TLS polling.

Outputs generates one canonical application-scoped bundle beneath the private operator directory
without exposing a secret or another application's values. It defaults to V2 compatibility and
requires explicit `HANDOFF_VERSION=3` selection for W12 fixture operation or a root-plus-optionals handoff. Register accepts the exact
integration bundle, application-owned attachment bundle, and strict private registration intent.
For V3 it validates the full ID/binding relationship, reads every target through the same
environment adapter, aggregates root-first redacted attachment-ID/code failures, and projects only
a fully valid set into the existing V2 registration compiler. Publication and activation remain one
complete immutable generation; status reads every registered attachment and summarizes readiness
at application scope. Detach and retire remain app-wide and require the expected active-generation
digest. Interrupted confirmation may resume only the identical publication.

Cloud Run target readback derives its closed target-stage policy from the selected platform
environment. For staging it accepts `environment=qualification` candidates and
`environment=staging` releases for either fixture or real application projects, and reports
`TARGET_ENVIRONMENT_LABEL_MISMATCH` for a missing or other label. Project ownership does not choose
the stage. Environment readback inspects only the platform-owned
`APP_PLATFORM_ASSERTION_AUDIENCE` entry and ignores unrelated application-owned entries, including
secret-backed variables whose plaintext is not present in the Cloud Run response. For optional or
required Identity Delivery, that exact entry must occur once as a literal string and match both the
service-level audience annotation and bundle; a missing, secret-backed, duplicated, or conflicting
platform audience fails closed. Public `none` may omit both audience surfaces. This readback is
posture validation only; Candidate and Accepted Source evidence remain separate lifecycle gates.

W8 implements exact revision readback, the closed qualification profile, redacted evidence,
network fixtures, failure injection, reviewed rollback, separate destruction authority, and
create-only resume state. Qualification evaluates every non-mutating check before the reviewed
rollback can prompt or move traffic; the live rollback explains its temporary 100-percent traffic
effect and requires separate exact rollback and restoration confirmations. It constructs shell-free Cloud SDK deployment, generation, traffic,
attachment, and readback adapters through the verified active human session. Deployment covers
first-run or recovered backend bootstrap, immutable source-bound image publication, initial
generation publication, OAuth metadata, DNS propagation, and TLS readiness. The Cloud Build upload
uses a repository-root allow-list and cannot include private operator state. The qualification
and destruction live defaults retain explicit W9 authority gates; no partial external work occurs.
W10 Slice 7 expands that profile through `member_qualification.py`, the existing member service,
generation-derived fixture policy, a coarse Shared Edge member-admission callback, and a coarse
identity-presence callback. The active generation must prove public `optional`; the reviewed
predecessor must prove public `none` before the active generation is restored. A callback that
still observes successor optional identity receives at most two additional separately confirmed
observations after five-second traffic-convergence waits; other browser failures do not retry.
Before offering the rollback confirmation, the generation reader corroborates the predecessor
revision through provider readback and requires its platform source revision to equal the active
candidate source. A stale predecessor returns `ROLLBACK_PREDECESSOR_SOURCE_MISMATCH`, changes no
traffic, and directs the operator to create a fresh public-`none` generation followed by its
public-`optional` successor under the active candidate.
Predecessor failure retains its exact stable blocker while restoration remains unconditional.
Qualification output retains counts, booleans,
stable blockers, and digests only; owner and temporary references, directory records, identity,
cookies, and raw provider responses never enter evidence. Repository tests use deterministic fakes and process-local loopback only. Non-fake command adapters
are not invoked by `make check` and reject path escape, ambient credential variables, shell
interpolation, mutable scope, and raw-output persistence outside the private diagnostic boundary.

## Private local state

Generated specifications, approval bindings, atomic progress, current pointers,
create-only application-scoped integration bundles, and inspectable fixture preparation pairs use
the ignored `.platform-operator/` directory by default. Directories use mode `0700` and files use
mode `0600`. Registration intent is a strict
private operator input; restricted members are never echoed in terminal results. Documents contain
no credential, secret payload, Terraform state, saved plan, raw provider response, or browser
state. Private plans and raw command results never become progress content.

A failed Terraform init, plan, or apply, persistent gcloud session read, or Cloud Build submission
stores its exact stdout and stderr only beneath
`.platform-operator/diagnostics/<environment>/`. Each
event has a mode-`0700` directory, mode-`0600` stream files, a timestamp, and a SHA-256 manifest.
The terminal reports only the stdout/stderr paths and content digest plus a warning that the local
files may contain sensitive provider data. Successful and retry-recovered session reads create no
diagnostic artifact. Diagnostic files are troubleshooting artifacts: they are never lifecycle
documents, progress, evidence, qualification output, bundle content, or Git input, and the
operator must not commit or share them without reviewing and redacting their contents.

The current deployment progress remains the single resume record. Its latest succeeded, failed, or
cancelled value is also retained once per specification beneath `progress/`; a later terminal
result for the same specification replaces that snapshot. Waiting and intermediate values are not
retained as history.

Deployment specifications also name their exact executable workflow. The recognized
`platform-deploy-v1` predecessor has 11 stages; current `platform-deploy-v2` has 12 and includes
explicit runtime activation. A structurally and digest-valid terminal Version 1 record is loaded as
immutable historical state and reported by status, never resumed and never padded with a synthetic
runtime-activation result. Preparing Version 2 requires a separate `y/N` confirmation before the
private current pointers move. Declining changes no file. Accepting keeps the predecessor
specification and terminal snapshot at their content-addressed paths; fresh progress is written
only when Version 2 execution begins. A running or waiting predecessor remains an active-operation
conflict and uses `platform-cancel` rather than this supersession path.

An interruption leaves the current stage open and resumes after the last closed stage. A closed
mutation is never repeated. Waiting, cancellation, command failure, policy refusal, mismatched
readback, unsafe output, and production refusal remain truthful terminal states rather than being
converted into success or automatic recovery.

A same-source, same-specification rerun of cancelled progress is not automatic recovery. The
operator first displays the last closed stage, open stage, and retained blocker, then asks whether
to resume. Approval changes only private progress back to running and retries the open stage; all
remaining plan and action confirmations still apply. Declining retains the cancelled record byte
for byte and returns `CANCELLED_OPERATION_RESUME_DECLINED`.

When changed source conflicts with a running or waiting deployment, `platform-cancel` is the only
supported local reset. It displays and confirms the exact active source, specification, last closed
stage, and active stage, then atomically marks that progress record cancelled. It never constructs
an executor, invokes Terraform, calls a provider, edits Terraform state, or changes a cloud
resource. A repeated cancellation is unchanged. The next deployment creates fresh source-bound
intent when source changed, or uses the explicit cancelled-resume prompt when the exact source and
specification remain selected. Both paths reconcile existing resources through normal exact plans
and readback; operators never
hand-edit or delete progress to bypass the conflict.

Reconciliation treats the empty first Registration Generation as independently versioned
configuration. If its create-only object already exists, deployment validates its complete schema,
empty registration posture, immutable object generation, content digest, and generation digest,
then reuses that exact reference across source revisions. It never overwrites or deletes the
generation. Invalid or non-empty content fails closed.

The foundation planner recognizes one bounded state-recovery case: the exact protected signing key
ring is live under its expected immutable identity but Terraform retained a taint marker after a
partial apply. The command boundary deletes the failed saved-plan artifact, provider readback
verifies the identity before and after the prompt, and an exact allow-listed `terraform untaint`
runs only after separate operator confirmation. The executor then produces a new plan; it never
disables `prevent_destroy`, applies the failed plan, or generalizes this path to another resource.

Executor construction returns explicit safe prerequisite blockers instead of collapsing every
missing executable, session, configuration, command adapter, or private-state error into one
unavailable result. Terraform planning classifies a closed allow-list of state, backend,
authentication, permission, quota, configuration, plugin, and protected-taint diagnostics. The
terminal prints guidance for the selected code while raw command output remains absent from the
terminal and retained records; an unmatched diagnostic becomes `TERRAFORM_PLAN_FAILED_UNKNOWN`.
The private diagnostic boundary retains exact failed init/plan/apply streams for local inspection.
Terraform apply
failures use a separate closed classifier and may print only the bounded resource address,
operation, HTTP status, provider status, and service name extracted from stderr. Arbitrary provider
messages remain suppressed. A provider result inconsistent with the reviewed plan reports
`TERRAFORM_APPLY_PROVIDER_INCONSISTENT_RESULT` with the bounded resource address; an unmatched
apply response becomes `TERRAFORM_APPLY_FAILED_UNKNOWN`. A Cloud Run response that rejects changed
configuration under an existing immutable revision name reports
`TERRAFORM_APPLY_IMMUTABLE_REVISION_CONFLICT` rather than the generic concurrent/existing-operation
conflict. A Cloud Run revision that exits or never listens on its configured port reports
`TERRAFORM_APPLY_CONTAINER_STARTUP_FAILED` and directs the operator to the private revision
diagnostic rather than collapsing the failure into the unknown classifier.

The CLI reports every returned blocker to stderr with a derived component before serializing the
result JSON. Its outer exception boundary catches otherwise unhandled adapter or operator errors,
prints only the operation and exception class, and returns `OPERATOR_INTERNAL_ERROR`; raw exception
messages and tracebacks are not operator output.

Known retained-state failures do not use that outer fallback. Invalid current specification
pointers or records return `SPECIFICATION_READBACK_FAILED`; malformed, digest-mismatched, or
unrecognized progress first reports the exact safe structural invariant that failed and then
returns `PROGRESS_READBACK_FAILED`. A blocked execution likewise narrates its exact blocker codes
and their operator guidance before returning the final machine result. These blockers preserve the
private records for local inspection. Shared final-result formatting lives in the operator output
module so entry points do not duplicate blocker-component mapping or JSON presentation.

Safe `ACTION`, `READBACK`, and `PLAN` narration uses multiline, sorted, two-space-indented JSON for
operator inspection. Digest binding continues to use canonical compact serialization independently
of this display-only formatting.

`platform-deploy` presents seven numbered operator stages while retaining twelve internal
readback-closed resume checkpoints. Related internal actions share one human stage, including DNS
creation and TLS planning/readiness as `Stage 6/7 · Configure DNS and TLS`. A new process announces
the stage containing its first pending checkpoint, making resume position visible without
replaying a completed mutation.

## Member lifecycle module map

| Module | Responsibility |
| --- | --- |
| `member_lifecycle.py` | Deep provider-neutral status, authorization, transition, confirmation, idempotency, atomic-mutation, and exact-readback service. |
| `member_browser.py` | One-use browser launch and loopback callback that receive only an opaque environment/operation-bound member reference. |
| `member_qualification.py` | Cleanup-safe composition of the existing member service for the temporary second-member journey; returns only counts, booleans, and blocker codes. |
| `live_qualification.py` | Bounded staging HTTP/browser probes, including the coarse restricted-admission loopback callback and the complete closed qualification profile. |
| `local_members.py` | Verified local Cloud Operator composition, named Firestore transaction adapter, strict platform URL launcher, and source-authority binding. |
| `cli.py` | Shallow operation dispatch and least-data human/machine result formatting. |
| `local.py` | Composition root for the existing lifecycle and the separate member service. |

The Shared Edge runtime's member-verification endpoint is documented in
[`edge/README.md`](../../edge/README.md). The edge derives a reference but never mutates membership;
the operator adapter mutates membership but never receives raw Visitor identity.

## Fixture-scoped qualification

W12 implements a shallow `fixture-qualify` command over one fixture-scoped qualification module. Its
initial interface accepts only the selected environment and
`APPLICATION_ID=fixture-multi-attachment`; the module derives and reads back source authority, the
exact Accepted Source platform qualification, fixture source, complete Version 3 handoff, both
Cloud Run targets, and the active Version 2 Registration Generation.

The module reuses provider, browser, route, and evidence adapters behind internal seams while
keeping one test surface at the command interface. It writes a private fixture result and
fixture status separate from the existing platform qualification record. It must not invoke
`platform-qualify`, change platform qualification status, rerun the three-fixture suite, exercise
member lifecycle, or claim platform-wide rollback. The implementation adds no provider mutation
to the qualifier: posture, routes, identity, and two missing-target candidates are observed through
injected seams, while generation publication and activation are deliberately unreachable after a
target failure. No Live Candidate or Accepted fixture result was produced by the implementation
slice.
