# <u>App Platform backlog</u>

This backlog records product and maintenance proposals and links to promoted work. Before work
begins, reconcile the item with the product requirements, accepted architecture decisions, threat
model, evaluation strategy, implementation plan, and an owner-approved delivery slice. Use the
[implementation dashboard](plans/README.md) for the active delivery sequence.

## Backlog index

| ID | Backlog item |
| --- | --- |
| [AP-BL-001](#ap-bl-001) | Feature-rich catalogue experience |
| [AP-BL-002](#ap-bl-002) | Catalogue deployment context indicator |
| [AP-BL-003](#ap-bl-003) | Platform observability review and operational diagnostics |
| [AP-BL-004](#ap-bl-004) | Fixture project disconnect and clean lifecycle |
| [AP-BL-005](#ap-bl-005) | Environment-derived platform project identity and hostname |
| [AP-BL-006](#ap-bl-006) | Legacy same-project fixture state-bucket disposition |
| [AP-BL-007](#ap-bl-007) | Trusted client classification for per-client edge limits |
| [AP-BL-008](#ap-bl-008) | Shared-origin browser isolation between applications |
| [AP-BL-009](#ap-bl-009) | Operator-reviewed image retention for both registries |

<a name="ap-bl-001"></a>

## <u>AP-BL-001 · Feature-rich catalogue experience</u>

### Problem

The current root catalogue is intentionally a small, server-rendered public projection of the
active Registration Generation. It provides a safe application list and links, but it is not
designed as a polished product surface. As the number and variety of applications grow, operators
and visitors may need a more discoverable, accessible, branded, and informative catalogue without
adding catalogue concerns to the Shared Edge routing runtime.

### Proposed product and architecture review

Evaluate whether the catalogue should remain a minimal Shared Edge response or become a
feature-rich, independently deployable, platform-owned application. The review should prototype
and compare at least these experiences:

- responsive application cards, search, filtering, categories, and clear access-mode indicators;
- accessible keyboard, screen-reader, focus, contrast, loading, empty, and error states;
- safe application summaries, icons, ownership/support links, availability cues, and deep links;
- platform branding and environment identification that cannot confuse staging with production;
- a lightweight minimal catalogue for small installations; and
- a graceful fallback when a standalone catalogue runtime is unavailable.

If a standalone application is selected, define its deployment, routing, versioning, rollback,
observability, caching, cost, and availability ownership. Decide whether `/` remains a reserved
Shared Edge route that proxies to the catalogue, whether the catalogue consumes an immutable
public projection or a bounded read-only endpoint, and how the edge supplies a safe fallback
without creating a second catalogue implementation that can drift.

### Product and safety boundaries

- The active Registration Generation remains the only authority for application identity,
  lifecycle, catalogue inclusion, route, and access mode. The catalogue must not introduce a
  writable registry, discovery database, or independent routing decision.
- Expose only the reviewed public catalogue projection. Never disclose attachment references,
  target locations, restricted membership, visitor identity, application state, provider data,
  credentials, secrets, or private operator records.
- Preserve canonical application links and reserved-path handling. Catalogue rendering or failure
  must never make an unregistered, suspended, retired, or restricted route available.
- A standalone catalogue must not receive general Platform State, application deployment, or
  registration mutation authority merely because it is platform-owned.
- Dynamic content, icons, and links require bounded validation, safe escaping, a restrictive
  content-security policy, and explicit ownership. Third-party analytics, trackers, remote assets,
  or personalization require separate privacy and security review.
- Preserve a closed, useful response when the catalogue application or its data source is
  unavailable; do not redirect visitors to an application target or expose an internal failure.
- Keep the initial design proportionate to demonstrated catalogue needs. Do not add a frontend
  framework, content service, search service, or new billable dependency without a concrete UX or
  operational reason.

### Completion evidence

The review should produce an owner-approved UX prototype, an explicit architecture decision, and a
small delivery proposal before implementation. Deterministic tests must cover public-projection
parity with the active generation, canonical links, escaping and content security, accessibility,
responsive behavior, suspended and retired applications, stale data, catalogue-runtime failure,
and rollback. Live staging evidence must show that the richer catalogue does not become a second
routing authority and that its failure leaves application routes and protected admission
fail-closed.

<a name="ap-bl-002"></a>

## <u>AP-BL-002 · Catalogue deployment context indicator</u>

### Problem

The catalogue at `apps-staging.comfforts.com` does not tell a visitor or operator whether it is
serving a testing deployment from Candidate Source or a staging release candidate deployed from
Accepted Source on `main`. Both use the same staging hostname, while `apps.comfforts.com` is
reserved for production. Without an explicit indicator, screenshots, manual checks, and browser
sessions can be attributed to the wrong release context.

### Proposed behavior

Display one compact, accessible deployment-context label on the catalogue page:

- **Staging — Testing Candidate** for Candidate Source on `apps-staging.comfforts.com`;
- **Staging — Release Candidate** for Accepted Source from `main` on
  `apps-staging.comfforts.com`; and
- **Production** for Accepted Source from `main` on `apps.comfforts.com`.

Derive the label from immutable, deployment-bound Platform Environment and Source Authority
configuration. Do not infer authority from the hostname, Git checkout, browser state, or an
operator-supplied display string. Production must fail closed rather than render or serve a
Candidate Source or non-production context.

### Product and safety boundaries

- The label is informational and grants no source admission, deployment, qualification,
  registration, routing, or promotion authority.
- Keep the deployment-context vocabulary closed and validated. Do not display branch names,
  repository URLs, operator identities, private journal paths, credentials, provider payloads, or
  other mutable diagnostic data.
- Render the indicator through the minimal Shared Edge catalogue without changing application
  routes, admission behavior, catalogue membership, or Registration Generation authority.
- Preserve the context in accessible text rather than communicating it through color alone.
- A later feature-rich catalogue may reuse the same deployment-context contract but must not
  create a second source of truth.
- Implement this as a separately governed platform-runtime change. It requires a platform
  redeployment after merge; fixture redeployment is not required solely for the indicator.

### Completion evidence

Deterministic tests must cover all three valid environment/authority combinations, reject every
invalid production or unknown combination, verify safe escaping and accessible rendering, and
prove that the label cannot affect routing or admission. Live staging evidence must distinguish a
Candidate Source testing deployment from an Accepted Source release candidate. Production
evidence remains subject to its separately approved deployment and cutover authority.

<a name="ap-bl-003"></a>

## <u>AP-BL-003 · Platform observability review and operational diagnostics</u>

### Problem

The initial platform observability design intentionally minimizes retained runtime data, but its
current verification is narrower than the operational lifecycle. Candidate login testing exposed
two gaps: standalone safe diagnostics were not selected by the dedicated completion-event sink,
and completion events written through an unconfigured standard logger could be suppressed below
the logger's inherited warning level. The active correction carries fixed diagnostic codes through
an exact JSON-line completion event. A broader review is still needed to verify that every retained
signal is useful, queryable, appropriately protected, and consistent with actual operations.

### Proposed review

Inventory and test the complete staging observability path:

- Shared Edge completion events, allowlisted diagnostic codes, correlation, and adapter health;
- Cloud Run request, startup, revision, and application-proxy failure signals;
- Cloud Logging router sinks, exclusions, regional buckets, views, IAM, retention, and query paths;
- provider audit logs for IAM, Secret Manager, KMS, Cloud Run, networking, DNS/TLS, state, and
  destructive operations;
- platform deployment, application handoff, registration, qualification, rollback, and destruction
  records that operators need for diagnosis;
- budget, availability, certificate, routing, identity, and dependency signals that may warrant an
  alert only after measured staging evidence; and
- runbook commands that report a useful safe result without requiring an operator to understand
  internal logger or sink implementation.

Prefer a small stable taxonomy of actionable codes and a few task-specific read-only operator
commands over generalized telemetry machinery. Each signal must name its owner, purpose, source,
retention, reader, cost, expected response, and prohibited fields. Remove duplicate, unused, or
unqueryable telemetry instead of retaining it speculatively.

### Safety requirements

- Retain only fixed, reviewed fields; never arbitrary exception text or provider payloads.
- Exclude OAuth authorization codes, tokens, secrets, cookies, session identifiers, visitor
  identity, restricted membership, request parameters, bodies, application data, Terraform state,
  and saved plans.
- Keep runtime logs owner-readable, regional, time-bounded, and without external export unless a
  later accepted decision changes that boundary.
- Treat correlation identifiers as diagnostic labels, never identity or authorization signals.
- Verify that logging failure cannot change a visitor response or silently weaken fail-closed
  admission.
- Do not add dashboards, alerts, exports, long retention, or new paid services without measured
  need, explicit cost review, and the applicable authority.

### Completion evidence

Deterministic tests must prove exact JSON emission, fixed-code validation, prohibited-data absence,
sink-filter compatibility, and logging-failure isolation. Live staging evidence must produce and
query one event for each approved failure class, confirm bucket/view access and seven-day retention,
and prove the default exclusion and no-export posture. The review must leave a concise operator
troubleshooting map and explicitly record signals that remain unavailable or intentionally absent.

<a name="ap-bl-004"></a>

## <u>AP-BL-004 · Fixture project disconnect and clean lifecycle</u>

### Problem

The dedicated fixture application project is intended to be reused. After fixture testing, an
operator can detach the fixture routes and destroy each fixture's Application State, but there is
no bounded workflow for disconnecting the now-unused project from the platform network or removing
the bootstrap-owned resources that can retain data or incur cost.

Deleting the Google Cloud project is not the desired lifecycle. The project must remain available
for a later fixture bootstrap and deployment.

### Proposed operator interface

Add these explicit Make tasks:

```text
make fixture-project-disconnect ENVIRONMENT=<environment> APPLICATION_PROJECT_ID=<project-id>
make fixture-project-clean ENVIRONMENT=<environment> APPLICATION_PROJECT_ID=<project-id>
```

Both commands must resolve the supplied project ID to the immutable project number recorded by the
successful fixture-project bootstrap. Supplying an arbitrary project ID must never grant authority
to disconnect or clean that project.

The normal sequence is:

1. Run `platform-detach` for every active fixture registration.
2. Run `fixture-destroy` for every deployed fixture Application State root.
3. Verify that every fixture route is suspended or retired and every fixture target is absent.
4. Run `fixture-project-disconnect`.
5. Run `fixture-project-clean` only after reviewing its exact inventory and destructive plan.

### `fixture-project-disconnect`

This task should remove only the connection created for the recorded fixture project:

- detach the project as a service project from the platform Shared VPC;
- remove the fixture project's Cloud Run service-agent access to the platform network and
  application subnet;
- verify that no other project, network, subnet, IAM grant, route, runtime, or Platform State was
  changed; and
- record and read back a private non-secret disconnected state.

The task must stop when a fixture registration is active, a fixture target exists, an Application
State root is not destroyed, the project identity or ownership marker differs, an unknown network
grant exists, or provider readback is incomplete. Repeating a completed disconnect should be
idempotent.

### `fixture-project-clean`

This task should remove the resources created by `fixture-project-bootstrap` while leaving the
Google Cloud project itself active and reusable. Its reviewed inventory should cover:

- fixture container images and the fixture Artifact Registry repository;
- the fixture Terraform-state bucket and retained object versions;
- bootstrap-created IAM grants and identities that are no longer required;
- enabled APIs that are no longer needed after resource removal; and
- any other bootstrap-owned resource that can retain data or incur cost.

Cleaning the state bucket, image repository, or another retained recovery resource is a purge and
must not be implied by ordinary fixture destruction. Before implementation, the design must decide
whether cleanup exports or permanently purges retained state, whether project billing is unlinked,
and what minimal project metadata or IAM must remain for safe reuse. Until those decisions are
approved, the command must fail closed rather than claim that the project is empty or cannot incur
cost.

The task must:

- require the project to be disconnected and every fixture root to be destroyed;
- compare the provider inventory with the exact bootstrap-owned inventory and reject unknown
  resources;
- show the complete deletion and service-disable plan before mutation;
- use an exact typed confirmation naming the environment, project ID, and project number;
- delete only resources owned by the fixture-project bootstrap lifecycle;
- retain a private non-secret cleanup tombstone and final provider readback; and
- be safely repeatable when the project is already clean.

### Explicit non-goals

- Do not delete or shut down the Google Cloud project.
- Do not operate on a real application's project.
- Do not detach or destroy an active application implicitly.
- Do not delete Platform State, the Shared Edge, the platform network, DNS, TLS, OAuth, or another
  environment's resources.
- Do not treat API disablement alone as proof that billable resources or retained data are absent.

### Completion evidence

Implementation is complete only when deterministic tests cover wrong-project rejection, active
fixture rejection, unknown-resource rejection, interrupted and repeated operations, exact
inventory scoping, and redacted readback. A later live staging rehearsal must prove that the
recorded fixture project remains active, disconnected, free of the approved removable inventory,
and able to be bootstrapped and connected again without changing its project identity.

<a name="ap-bl-005"></a>

## <u>AP-BL-005 · Environment-derived platform project identity and hostname</u>

### Problem

The staging platform project ID, project number, and platform hostname are repeated as literals
across operator, configuration, backend, Terraform-policy, contract-validation, runtime, and test
code. Although the project values identify the platform Shared VPC host rather than the fixture
application project, all three values bind operations to one Platform Environment. Duplicating
them makes environment selection difficult to audit and creates a risk that one consumer retains
stale staging identity or hostname after another is updated.

The fixture project now has explicit `FIXTURES_PROJECT_ID` and `FIXTURES_PROJECT_NAME` inputs and
a provider-discovered project number. The platform project and hostname need an equally clear
environment boundary without making provider-assigned identity implicit or allowing an operator
to select an unrelated project or hostname.

### Proposed configuration interface

Introduce explicit environment inputs for the selected platform project:

```text
PLATFORM_PROJECT_ID=<exact-project-id>
PLATFORM_PROJECT_NUMBER=<provider-assigned-project-number>
PLATFORM_HOSTNAME=<exact-environment-hostname>
```

The selected environment profile remains authoritative for the allowed project identity and
hostname. Operator startup must validate all three values against the profile and the applicable
provider or DNS readback before any plan, mutation, bundle generation, registration,
qualification, or destruction. An environment variable is configuration input, not proof of
ownership. Missing, malformed, mismatched, or unreadable identity or hostname must fail closed
with a precise blocker.

Use one typed configuration resolver to supply the validated project identity and hostname to all
consumers. Remove repeated staging project-ID, project-number, and hostname literals from Python
modules, Terraform policy checks, backend naming, runtime settings, contract validation, operator
adapters, and non-synthetic tests. Derive project-number-based bucket names, provider references,
external origins, issuer and callback URLs, DNS/TLS bindings, and route URLs from those validated
values instead of embedding complete staging resource names or hostnames.

Synthetic fixtures and negative tests may retain clearly named fictional project IDs, numbers,
and hostnames. The checked-in staging environment profile may retain the reviewed real values
because it is the repository authority against which environment input and provider or DNS
readback are validated.

### Safety and migration requirements

- Preserve the distinction between the platform host project and each application or fixture
  project.
- Do not obtain authority solely from ambient `gcloud` configuration.
- Verify that `PLATFORM_PROJECT_ID` resolves to `PLATFORM_PROJECT_NUMBER` before an external
  operation.
- Require `PLATFORM_HOSTNAME` to be the exact normalized hostname selected by the environment
  profile; ambient DNS resolution alone does not establish ownership or operation authority.
- Keep production disabled until its separately approved environment profile and ownership are
  available.
- Do not rename or migrate existing buckets, Terraform state, Shared VPC resources, identities,
  DNS records, certificates, OAuth callbacks, or provider resources as a side effect of replacing
  literals.
- Ensure private historical records remain readable when they contain the same verified project
  identity and hostname.
- Keep `make check` credential-free by supplying deterministic test environment values through the
  Makefile and test helpers.

### Completion evidence

Implementation is complete when a repository-wide search finds no real staging platform project
ID, project-number, or hostname literal outside the authoritative staging profile, explicit
operator examples, and migration documentation. Deterministic tests must cover missing values,
malformed values, project-ID mismatch, project-number mismatch, hostname mismatch,
provider-readback mismatch, DNS-readback mismatch where applicable, correct derivation of resource
names and URLs, and unchanged historical-record compatibility. A later authenticated staging
readback must confirm that the resolved identity and hostname still point to the existing platform
environment and do not propose resource replacement, DNS/TLS replacement, or state migration.

<a name="ap-bl-006"></a>

## <u>AP-BL-006 · Legacy same-project fixture state-bucket disposition</u>

### Problem

The cross-project fixture transition releases the three former same-project fixture state buckets
from Platform State without destroying them. This is intentionally safer than allowing ordinary
`platform-deploy` or `fixture-destroy` to purge retained Terraform state, but it leaves the legacy
buckets and their object versions in the platform project until their disposition is reviewed.

### Proposed lifecycle

Add a separate inventory-and-disposition workflow that:

- resolves the exact former `fixture-public`, `fixture-authenticated`, and `fixture-restricted`
  bucket identities from historical provider-backed state;
- proves that no active or recoverable same-project fixture still depends on them;
- inventories object versions, retention constraints, ownership labels, IAM, and billable storage;
- lets the owner choose a documented retention period, a controlled export, or a permanent purge;
- rejects unknown buckets, objects, principals, or ownership markers; and
- requires an exact typed destructive confirmation before any purge.

The workflow must not be folded into `platform-deploy`, `platform-destroy`, `fixture-destroy`, or
fixture-project cleanup. A Terraform `forget` action is evidence only that configuration no longer
manages a resource; it is not evidence that provider data was deleted or that retention is no
longer required.

### Completion evidence

Deterministic tests must cover exact legacy-bucket selection, active dependency rejection,
retention-policy refusal, unknown-resource refusal, export-before-purge behavior, interruption,
and idempotent readback. Live evidence must identify the reviewed buckets by immutable provider
identity and prove either their approved retention posture or their completed purge without
touching the platform-state bucket or dedicated fixture-project state.

<a name="ap-bl-007"></a>

## <u>AP-BL-007 · Trusted client classification for per-client edge limits</u>

### Problem

The Shared Edge bounded-abuse profile defines per-client request, login-start, and streaming
limits keyed by a trusted client key. The runtime reads that key only from a
server-authenticated ASGI extension, `comfforts.trusted_client`, through
`ScopeTrustedClientClassifier` in `edge/_proxy.py`. The live composition in `edge/live.py` installs
that classifier, but no deployed component populates the extension: Uvicorn does not, and only
deterministic tests supply it. Every live request therefore has no client key.

The design states that only the instance-wide cap applies when trusted client metadata is
unavailable. In the current deployment that fallback is the permanent behavior, not an exception:

- the 120-per-minute per-client request bucket, the 10-per-10-minutes login-start bucket, and the
  four-streams-per-client cap are never evaluated live;
- one client can exhaust the shared 600-per-minute instance bucket and cause closed `429`
  responses for every visitor served by that instance; and
- login starts have no live per-client throttle.

The evaluation strategy lists per-client rates and bursts among the qualified limits. That evidence
is Fixture-level only and must not be read as a Live property until a real key source exists.

### Proposed review

Decide where a trustworthy client key can come from in the deployed ingress path and whether the
per-client limits should remain part of the claimed profile:

- evaluate load-balancer-authenticated metadata that the external Application Load Balancer and
  Cloud Run can actually deliver, including how a client address or derived value reaches the
  container and which hops may append or rewrite it;
- define an exact parser that accepts only the trusted hop's value and never a visitor-supplied
  `X-Forwarded-For`, `Forwarded`, or custom header;
- keep the derived key opaque, bounded, short-lived, and unlogged, consistent with the existing
  design;
- compare an edge-local key with a provider control such as a load-balancer security policy, and
  record cost, availability, and ownership for either choice; and
- if no trustworthy source is selected, correct the design and evaluation documents so that
  per-client limits are recorded as planned or Fixture-only rather than as deployed behavior.

### Product and safety boundaries

- A client key is an abuse-control label only. It never identifies a visitor, establishes
  identity, or affects admission or routing.
- Absence or rejection of trusted metadata must continue to fail toward the instance-wide cap,
  never toward unlimited admission.
- Do not trust any request header a visitor can set, and do not log or persist raw client
  addresses or derived keys.
- Do not add a distributed rate-limit store, WAF, or new billable service without measured need,
  explicit cost review, and the applicable authority.

### Completion evidence

Deterministic tests must cover the accepted metadata shape, spoofed and duplicated forwarding
headers, malformed and oversized values, absence of metadata, and per-client isolation under
instance-bucket pressure. Live staging evidence must show that two distinct clients receive
independent per-client buckets, that a spoofed forwarding header does not change the key, and
that the login-start limit applies. Until then, documentation must state that only the instance
cap is active in deployed environments.

<a name="ap-bl-008"></a>

## <u>AP-BL-008 · Shared-origin browser isolation between applications</u>

### Problem

Every registered application is served under one platform hostname and is selected by route
prefix, for example `apps-staging.comfforts.com/<route-prefix>`. All applications therefore share
one browser origin. AP-TM-009 addresses server-side lateral movement through routes, audiences,
attachments, IAM, and Platform State, but it does not address what one application's browser code
can do to another application on the same origin:

- script served by one application can issue same-origin requests to another application's route
  with the visitor's platform session cookie, and the Shared Edge then attaches the other
  application's identity assertion to those requests;
- script can read the other application's non-`HttpOnly` cookies and use its same-origin storage,
  and can open or frame its pages without cross-origin restrictions; and
- an application can set `Path=/` cookies that the Shared Edge forwards to every application,
  because only the two platform cookies are filtered from forwarded `Cookie` headers.

Fixture applications are platform-owned, so this has not been an active risk. AP-M9-W12 adopts the
first independently owned application, after which a vulnerability or compromise in one
application can affect visitors' sessions in another.

### Proposed product and architecture review

Record the residual risk in the threat model and select proportionate controls before a second
independently owned application is admitted. The review should compare at least:

- per-application subdomains, with the platform session, OIDC callback, and catalogue redesigned
  for a cross-origin model;
- keeping the shared origin with edge-enforced response headers, such as framing restrictions and
  per-application cookie path scoping or rewriting;
- edge-side request checks that reject cross-application requests identified by `Sec-Fetch-Site`,
  `Origin`, or `Referer` where they are reliable, and their failure behavior when absent; and
- an explicit application-onboarding requirement that applications scope their own cookies to
  their route prefix and avoid storing secrets in origin-wide browser storage.

Each option must state which cross-application effects it removes, which remain, and its impact
on DNS, TLS, OAuth callbacks, the catalogue, existing registrations, and application adoption.

### Product and safety boundaries

- Do not weaken existing platform cookie protection, identity-header stripping, assertion
  audiences, or fail-closed admission while evaluating an alternative.
- Edge header changes must not override an application's stricter security headers.
- A change in origin model is an architecture decision and requires an accepted ADR, contract
  review, and migration of every registration rather than a runtime-only switch.
- Do not claim origin isolation from Fixture evidence or from server-side controls alone.

### Completion evidence

The review should produce a threat-model update naming the residual risk, an owner-approved
decision, and a delivery proposal. Deterministic tests must cover the selected controls,
including cross-application request rejection or scoping, cookie forwarding behavior, and
framing restrictions. Live staging evidence must exercise a browser on the deployed hostname with
two registered applications and show which cross-application effects are prevented and which
remain documented.

<a name="ap-bl-009"></a>

## <u>AP-BL-009 · Operator-reviewed image retention for both registries</u>

**Status: Planned.** The [work-item plan](plans/work-items/AP-BL-009_artifact_registry_retention.md)
defines the preview-only rollout, delivery slices, and verification gates.
The follow-on staging cleanup compares fresh registry inventory with source-to-digest bindings
in the existing deployment records for both repositories.

### Problem

New source revisions accumulate as tagged image versions in the platform registry
(`app-platform-images/shared-edge`) and the dedicated fixture project registry
(`app-platform-images/fixture`). Both repositories enforce immutable tags. The platform's
Artifact Registry cleanup policy runs in dry-run mode. Deployments need an inventory of removable
versions while preserving the images required to qualify, serve, roll back, and recover. This
proposal covers only the two Apps Platform image packages. Application-owned registries follow
their own lifecycle.

### Retention target and protected digests

Target five image digests per package, counting protected versions first and filling the remaining
slots with the most recently uploaded versions. Keep every protected digest when protections alone
exceed five, and display the reason for the overflow. Protect:

- the image just published or reused, and images needed by in-flight deployment and qualification;
- images used by active traffic and tagged serving revisions, including a complete attachment set;
- the exact digests for reviewed rollback generations and still-eligible Candidate Qualifications;
- the two newest distinct Shared Edge release digests with successful Accepted deployments and
  matching passing qualification evidence;
- retained fixture images and source tags needed for detachment, destruction, or recovery; and
- child manifests and other image references required by any protected digest.

Resolve protections from registry, provider, and lifecycle records with explicit project and
package bindings. Incomplete or inconsistent readback blocks deletion eligibility.

### Post-publication review and approval

After publication or reuse and digest readback, both `platform-deploy` and `fixture-deploy` should
show the Human Operator (HO) the retention result for their package during the same deployment
cycle. Show the full registry package in the preview heading and list each image with its
`package@digest`, upload time, and tags. Group rows by retention reason or removal eligibility.
Propose up to ten of the oldest excess versions per package. Retain additional excess versions
for later runs and recalculate the batch from current readback.
The standalone `platform-image-retention` target exposes the same read-only review for both staging
packages, with an optional single-package filter.

Any later deletion-enabled rollout requires a separate scope decision and repository settings
review. Artifact Registry blocks deletion of tagged versions while tag immutability is enabled.
Keep the existing immutable-tag posture and the platform cleanup policy in dry run for the preview
rollout. Each future cleanup run targets one staging repository. The HO confirms up to ten exact
digests and their tags. If the repository starts with immutable tags, temporarily disable
immutability during that approved run and restore the starting setting even if deletion fails.
An already-mutable repository needs no toggle. Keep images with missing or conflicting
source-to-digest bindings out of the batch. Revalidate the approved batch against the retained
deployment records before deleting by digest and use the same records when recreating a source
tag. Crash recovery restores and verifies only the starting tag setting. Images already deleted
stay deleted. Declining cleanup lets deployment continue. Production uses immutable tags.
Approval follows the [operator mutation decision](adr/011-bind-interactive-mutation-to-one-verified-session.md).

### Preview completion evidence

Deterministic checks must cover ranking per package, protected overflow, candidate and rollback
bindings, retention of fixture source tags, missing readback, and stale or concurrent changes.
An authorized staging preview must show the exact retention result for each registry with zero
image deletions, tag changes, or repository configuration changes. Production follows its own
environment and approval boundary.
