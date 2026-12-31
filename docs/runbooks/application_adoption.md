# Adopt a real application

Status: AP-M9-W12 application-neutral staging handoff; the closed staging target-stage readback is
implemented by Slice 1; ADR-017 Version 3 complete attachment-set contracts are implemented by
Slice 2, atomic multi-target projection is implemented by Slice 3, and the fourth fixture
application is implemented by Slice 4; Slice 5 implements its separate qualification interface;
Slice 6 implements the generic Application Handoff Request compiler and fixture-deployment
decomposition. Integration-branch revision `efd0d009490821e7d15bab067d32e6431068c493` passed
platform/fixture candidate qualification through `platform-qualify` and separate `fixture-qualify`.
Main revision `366c7bfe4a126869a867498acc282da834958ec1` passed platform/fixture release
qualification through the same commands. The
[W12 staging closeout](../plans/work-items/M9-W12_real_application_staging_adoption.md#staging-closeout-record)
records the Finance Assistant and Accent Coach staging release evidence.

This runbook explains how a real application will join one deployed App Platform environment after
the application repository has approved its own adoption requirements, architecture, migration,
tests, and release. It describes the current platform contract and the responsibilities on both
sides of the handoff. It does not authorize a real deployment merely because the commands and
contracts exist.

Do not use the Fixture Application Terraform roots or `fixture-deploy` for a real application.
Apps Platform does not deploy or destroy a real application's runtime, data, secrets, image,
Terraform state, or application-specific permissions. The application repository must own those
operations and produce the application side of the handoff.

## Current readiness boundary

AP-M9-W11 completed its Accepted Source staging platform and three-fixture qualification at
`b43333756b509d0f35cb82938a13f6abc459f7c4`. The AP-M9-W12 platform/fixture candidate and release
results are the two exact revision-bound results named above. W12 now permits selection of one real
staging application only through matching platform and application-repository authority. Before
using this procedure, all of these must be true:

- the selected Platform Environment is deployed and qualified under the required Source Authority;
- the application repository has accepted its own adoption and rollback plan;
- the application project, runtime, state, secrets, data, and release remain application-owned;
- the application emits the Version 1 Application Handoff Request after its own deployment and
  implements the Version 2 Verified Identity Context contract; and
- the platform's Cloud Run target readback accepts the closed, project-independent staging target
  stages `environment=qualification` and `environment=staging`, while rejecting a missing or other
  label; and
- the platform has implemented and deterministically verified the ADR-017 Version 3 schemas,
  compatibility loading, complete-set relationship validation, every-target provider readback, and
  atomic Version 2 registration projection; and
- the separate `fixture-multi-attachment` qualification passes against the exact readable
  Accepted Source platform qualification, complete fourth-fixture handoff, two target references,
  and active Registration Generation without replacing platform qualification status.

The platform and fixture prerequisites above are complete at the named Accepted Source revision.
Stop before a real deployment until the application repository accepts and implements Slice 7,
the complete application repository gate passes, and both owners authorize Candidate Qualification.
The operator accepts a complete V2 family by default or one explicitly selected complete V3 family.
W12 fixture operations explicitly select V3 for all four profiles; the existing three are root-only.
The platform and fixture results qualify their own targets. The W12 closeout links the distinct
application evidence.

## Distinguish candidate and release qualification

Qualification evidence always names both its subject and its source revision. “Candidate” and
“release” alone are incomplete descriptions because platform/fixture qualification does not qualify
a live application.

| Qualification subject | Candidate qualification | Release qualification |
| --- | --- | --- |
| Platform and fixtures | Integration-branch revision `efd0d009490821e7d15bab067d32e6431068c493` passed `platform-qualify` for the original three-fixture platform suite and separate `fixture-qualify` for `fixture-multi-attachment`. | Main revision `366c7bfe4a126869a867498acc282da834958ec1` passed the same two commands from Accepted Source. |
| Selected live application | The exact application branch revision must pass Candidate Qualification before merge. This is the final Slice 7 prerequisite for Slice 8. | Slice 8 owns the joint live-application release qualification after the exact application candidate is accepted and merged. |

The completed platform/fixture candidate result cannot substitute for the pending application
Candidate Qualification. The completed platform/fixture release result cannot substitute for the
live-application release result. Target labels express provider posture only:
`environment=qualification` does not prove Candidate Qualification, and `environment=staging` does
not prove release qualification. Slice 8 recorded the joint live-application release result and
closed AP-M9 with the complete Accepted Source application registered and active in staging.

## Ownership through the handoff

| Platform Operator owns | Application Owner owns |
| --- | --- |
| Platform Environment deployment and qualification | Application adoption decision and release |
| Application-project Shared VPC connection | Application project, runtime, image, state, and data |
| Platform Integration Bundle and generic request compiler | Bundle consumption and canonical Application Handoff Request |
| Shared Edge, route admission, Platform Sessions, and assertion signing | Assertion verification and Application Principal mapping |
| Registration validation and complete-generation activation | Application users, roles, permissions, and Feature Entitlements |
| Platform detachment and terminal retirement | Runtime replacement, rollback, and destruction |

Neither bundle transfers resource ownership. The platform does not read application Terraform
state, and the application does not read Platform State.

## Choose the stable application identifier

`application_id` is an Apps Platform identifier, not a field required by Cloud Run itself. Choose
it once during adoption and keep it stable for the application's lifetime.

It must:

- contain 3 through 63 lowercase letters, digits, or hyphens;
- begin with a lowercase letter and end with a lowercase letter or digit;
- be unique within the Platform Environment; and
- remain reserved through detachment and retirement.

The identifier binds all of these values:

- `APPLICATION_ID` passed to platform handoff commands;
- `application_id` in the Platform Integration Bundle, Application Handoff Request, Application Attachment Bundle, and
  registration intent;
- `owner_application_id` in the target attachment;
- the Cloud Run service label `application_id=<application-id>`;
- the assertion audience
  `urn:comfforts:app-platform:audience:<application-id>` when identity delivery is enabled; and
- application ownership within every complete Registration Generation.

The Cloud Run service name and `application_id` are different identifiers, although an owner may
choose the same text for both in a single-service application. `application_id` never points to a
service. The root attachment's `resource_reference` selects the root service, and each additional
attachment's `resource_reference` selects its additional service. An application may own one
service or several independently deployed services. Each selected service keeps its own provider
name; the handoff identifies it by exact project number, region, and service name, while the
required `application_id` service label proves that every selected service belongs to the same
application. Do not change the application identifier to represent a service, release, Cloud Run
revision, environment, display name, or catalogue title.

## Distinguish the application, services, targets, and attachments

These terms are different and must not be used interchangeably:

| Term | Exact meaning |
| --- | --- |
| Registered Application | One platform lifecycle unit with one stable `application_id`, route prefix, admission policy, Identity Delivery policy, assertion audience, catalogue entry, and detach/retire state. It remains one application regardless of how many Cloud Run services it uses. |
| Cloud Run service | One application-owned deployed runtime. Its provider service name identifies the runtime; it does not create a platform application, attachment, or route by itself. |
| Target | The exact Cloud Run service reference and platform-required posture compiled into the Application Attachment Bundle. One target names one service. |
| Attachment | One stable `attachment_id` that binds one target to one application-relative mount and forwarding mode. An attachment is a routing record inside the Registered Application, not another application and not a second state owner. |
| Required root attachment | The one mandatory attachment mounted at `/`. It supplies the default service for the application route and must appear in every initial or updated handoff. |
| Optional additional attachment | One of zero through fifteen extra attachments in the same Registered Application. Each maps a distinct selected Cloud Run service to a unique, more-specific application-relative mount such as `/api` or `/ai`. |

The platform does not inspect Application State to discover Cloud Run services, infer a backend
from a frontend, or construct names such as `<application-id>-fe` and `<application-id>-be`. The
Application Owner deploys the selected services and explicitly returns the exact service-to-mount
mapping. A single-service application returns only the required root attachment. A multi-service
application returns the required root plus the complete additional-attachment set.

## Select admission and identity delivery

Choose one supported pair before requesting the integration bundle:

| Admission Mode | Identity Delivery | Application behavior |
| --- | --- | --- |
| `public` | `none` | Accept anonymous traffic and receive no Platform Identity. |
| `public` | `optional` | Accept anonymous traffic; accept verified Platform Identity after deliberate platform login. |
| `authenticated` | `required` | Require a valid Platform Identity; platform membership is irrelevant. |
| `restricted` | `required` | Require a valid Platform Identity and current environment membership at the Shared Edge. |

Catalogue visibility is a separate decision. `listed` or `unlisted` does not change admission,
identity delivery, or application permission.

## Prepare the platform handoff

Run platform commands from the Apps Platform repository. Run application deployment commands from
the application repository. Do not switch an ambient gcloud project to cross the ownership
boundary; every provider command must name its project explicitly.

Connect the existing application project once per Platform Environment:

```bash
make platform-connect-project \
  ENVIRONMENT=<staging-or-production> \
  APPLICATION_PROJECT_ID=<application-project-id>
```

The operator confirmation is the only interactive approval in this step. The Cloud Run service
agent receives an explicitly unconditional project-level network-viewer binding even when the host
policy contains unrelated conditional bindings, plus a subnet-user binding scoped to the one
application subnet.

Read the deployed platform revision and active Registration Generation:

```bash
make platform-status ENVIRONMENT=<staging-or-production>
```

Check the proposed handoff without publishing a bundle:

```bash
make application-integration-check \
  ENVIRONMENT=<staging-or-production> \
  APPLICATION_PROJECT_ID=<application-project-id> \
  APPLICATION_ID=<application-id> \
  ACCESS_MODE=<public|authenticated|restricted> \
  IDENTITY_DELIVERY=<none|optional|required> \
  HANDOFF_VERSION=3 \
  ROUTE_INTENT=/<route-prefix> \
  PLATFORM_SOURCE_REVISION=<active-platform-revision> \
  PLATFORM_GENERATION=<active-registration-generation>
```

Resolve every blocker, then generate the canonical application-scoped bundle with the same exact
values:

```bash
make platform-outputs \
  ENVIRONMENT=<staging-or-production> \
  APPLICATION_PROJECT_ID=<application-project-id> \
  APPLICATION_ID=<application-id> \
  ACCESS_MODE=<public|authenticated|restricted> \
  IDENTITY_DELIVERY=<none|optional|required> \
  HANDOFF_VERSION=3 \
  ROUTE_INTENT=/<route-prefix> \
  PLATFORM_SOURCE_REVISION=<active-platform-revision> \
  PLATFORM_GENERATION=<active-registration-generation>
```

Inspect the generated Platform Integration Bundle. Give its exact file content and digest to the
Application Owner through an application-approved private handoff. It is non-secret, but it is
environment-, generation-, application-, and source-bound and must not be edited.
The bundle's `qualification_status` reports whether Accepted Source evidence qualifies the
serving platform deployment. Its `generation` records the active Registration Generation and
must still match at registration. If that generation advances, generate a fresh bundle and
prepare the handoff against it.

`HANDOFF_VERSION=3` makes this command write a Version 3 bundle that declares the attachment
contract: the application must return one root attachment and may return at most fifteen additional
attachments. The bundle does not list the application's Cloud Run services or assign attachment
IDs and mounts. Omitting `HANDOFF_VERSION=3` retains the Version 2 single-target compatibility
default. The application-scoped bundle supplies platform-owned posture only; the Application Owner
chooses the selected service names, stable attachment IDs, additional mounts, forwarding modes, and
application architecture.

## Deploy the application-owned Cloud Run services

The application repository consumes the bundle and deploys or reconciles its Cloud Run services
through its own exact plan, state, approval, and readback. Only services deliberately returned in
the handoff become platform targets. Every returned Cloud Run service must satisfy all of these
conditions independently; one compliant frontend does not make its backend or any other service
compliant:

- use the application project ID and provider-assigned project number from the bundle;
- run in the bundle's exact region;
- attach directly to the bundle's Shared VPC network and application subnet;
- send all egress through that network and its platform-owned NAT;
- allow internal ingress only and keep Cloud Run's Invoker IAM check enabled;
- have no `allUsers` or `allAuthenticatedUsers` Invoker grant;
- grant the bundle's exact edge-caller service account unconditional `roles/run.viewer` and
  `roles/run.invoker` on only that selected service;
- carry `state_owner=application` and `application_id=<application-id>` labels;
- carry `environment=qualification` for a staging candidate or `environment=staging` for a staging
  release, regardless of whether the connected application project is a fixture or real project;
- become provider-ready with a serving revision; and
- retain application-owned deletion protection, scaling, runtime identity, secrets, data, and
  release controls.

When Identity Delivery is `optional` or `required`, every service must also carry the exact bundle
audience in both places checked by platform readback:

- annotation `comfforts.com/identity-audience`; and
- environment variable `APP_PLATFORM_ASSERTION_AUDIENCE`.

Platform readback ignores unrelated application-owned environment entries, including secret-backed
entries whose plaintext value is absent. The exact platform audience entry must occur once as a
literal string. A missing, secret-backed, duplicated, conflicting, annotation-mismatched, or
bundle-mismatched platform audience stops registration.

For public Identity Delivery `none`, both values are absent. Do not invent an audience, use another
application's audience, or use the Cloud Run invocation-token audience as Visitor identity.

The application returns one Version 1 Application Handoff Request for the entire Registered
Application, not one request per Cloud Run service. It contains the exact
`application_source_revision`, monotonic `attachment_revision`, catalogue visibility/title/summary,
and one required `root_attachment`. That root entry binds its stable `attachment_id` to one exact
Cloud Run `resource_reference`, `mount_path=/`, and forwarding mode. When the application exposes
other services directly through the Shared Edge, the request also contains
`additional_attachments`. Each additional entry binds one different stable `attachment_id` to one
different Cloud Run resource reference, one unique more-specific mount, and one forwarding mode.
The array is sorted by `attachment_id`.
A canonical Cloud Run resource reference is:

```text
urn:comfforts:app-platform:gcp:cloud-run:<project-number>:<region>:<service-name>
```

The request does not repeat platform-owned project, network, ingress, caller, audience, Admission
Mode, or Identity Delivery posture. Duplicate IDs, resource references, or mounts are invalid;
an additional ID cannot reuse the root ID, and an additional mount cannot replace or duplicate the
root `/` mount. At most fifteen additional entries are allowed.

`additional_attachments` is a complete desired set, not an append/remove patch. On every update:

- always return the root attachment, even when only a backend changed;
- return every desired additional attachment, including unchanged services;
- omit the array only when the desired successor is intentionally root-only; and
- understand that omitting one formerly registered additional entry removes that mapping from the
  proposed successor set; it does not destroy the omitted Cloud Run service.

Transfer the canonical request beside the exact integration bundle, then run the generic compiler
from this repository:

```bash
make application-handoff-check \
  ENVIRONMENT=<staging-or-production> \
  INTEGRATION_BUNDLE=/private/path/platform-integration-bundle.v3.json \
  APPLICATION_HANDOFF_REQUEST=/private/path/application-handoff-request.v1.json

make application-handoff \
  ENVIRONMENT=<staging-or-production> \
  INTEGRATION_BUNDLE=/private/path/platform-integration-bundle.v3.json \
  APPLICATION_HANDOFF_REQUEST=/private/path/application-handoff-request.v1.json
```

Both commands perform no source, credential, Terraform, provider, or network discovery.
`application-handoff-check` derives platform-owned posture and runs the generic compiler without
writing files. Resolve every reported blocker, then use the same exact inputs for
`application-handoff`; publication repeats the compiler path and creates two complementary Version
3 documents. The Application Attachment Bundle contains the root target plus each additional
target. The registration intent contains the root attachment ID and `/` binding plus each
additional attachment ID, mount, and forwarding mode. The additional ID sets must match exactly:
no target may lack a binding, and no binding may lack a target. The compiler validates that
relationship, writes all canonical files atomically beneath private operator state, and stops.
Inspect the printed files without editing them. Only the later `platform-register` operation reads
the live Cloud Run services or activates the route mappings.

A separately deployed frontend, API, and AI service remain one Registered Application. For an
application registered at `/finance-assistant`, a representative mapping is:

| Attachment role and ID | Exact application-owned Cloud Run service | Application-relative mount | External request selection |
| --- | --- | --- | --- |
| required root `web` | `finance-assistant-fe` | `/` | `/finance-assistant` and every path not claimed by a more-specific attachment |
| optional additional `api` | `finance-assistant-be` | `/api` | `/finance-assistant/api` and `/finance-assistant/api/...` |
| optional additional `ai` | `finance-assistant-ai` | `/ai` | `/finance-assistant/ai` and `/finance-assistant/ai/...` |

These service names and attachment IDs are illustrative; the Application Owner chooses the real
values and returns the exact mapping. Mounts are relative to the application's registered route,
not global platform paths. Longest segment-bounded selection sends `/finance-assistant/api` to the
`api` service and `/finance-assistant/ai` to the `ai` service, while
`/finance-assistant/apix` remains on the root `web` service. The selected forwarding mode then
decides whether the service receives the complete external path, the path without the application
prefix, or the path without both the application prefix and selected attachment mount.

Do not create a second Registered Application merely to represent a backend or AI service. Do not
hide an additional service behind the root frontend unless the application's own architecture
deliberately chooses frontend proxying instead of a direct platform attachment.

The required root and all optional additional attachments in the initial Version 3 family share
the application project, region, Shared VPC connection, owner, edge caller, Admission Mode,
Identity Delivery, and assertion audience. A need for per-attachment values is a stop condition and
new design work. These documents contain no credential, secret, Terraform state, application data,
provider token, or member record.

Before the first real adoption, all four fixture profiles must exchange Version 3 families without
changing the application behavior, policy, runtime, or state of `fixture-public`,
`fixture-authenticated`, or `fixture-restricted`. Register `fixture-multi-attachment` first; the
other three then use root-only V3 families. Public and restricted remain listed; authenticated and
multi-attachment remain unlisted. The fourth fixture is authenticated with required
Identity Delivery and unlisted catalogue visibility. Its single independent Application State root
owns the required `web` frontend Cloud Run target at `/` and a distinct dummy `api` backend target
at `/api`.

Run its implemented `fixture-qualify` interface separately from `platform-qualify`. For a new source
revision or generation, first deploy and register all four fixture Version 3 handoffs, then run
`platform-qualify` for the original public, authenticated, and restricted suite, and finally run
`fixture-qualify` for `fixture-multi-attachment` against that exact readable platform result. The
qualifier binds the exact readable platform result, fixture source, Version 3 handoff, both targets, and active
Registration Generation; it records separate least-data fixture evidence and status. It does not
rerun the three-fixture platform suite, change platform qualification status, exercise member
lifecycle, or qualify Finance Assistant. Real-application adoption requires both exact results and
cannot use either as a substitute for the other.
The fourth fixture remains active while `platform-qualify` selects only the original three; its
registration neither enters nor blocks that platform-wide result.

## Build application identity and permissions

Cloud Run IAM authenticates the Shared Edge workload. It does not identify the Visitor. Visitor
identity arrives separately in the `X-Comfforts-Verified-Identity` header only when the selected
Identity Delivery policy allows it.

For `authenticated` and `restricted` routes, the Shared Edge starts platform login before the
request reaches the application. A public `optional` application remains reachable anonymously and
must offer an explicit visitor action, such as a **Sign in with the platform** link to:

```text
/_platform/login?return_to=/<application-route-or-subpath>
```

URL-encode the platform-relative `return_to` value and keep it under the registered route. The
Shared Edge owns the Google authorization request, callback, OAuth client secret, token validation,
Platform Session, and return-location validation. The application must not receive or process the
Google authorization code, Google token, or platform OAuth client secret. After login, the returned
request reaches the application with the short-lived platform assertion. The corresponding
platform logout link is `/_platform/logout?return_to=/<application-route-or-subpath>`; it removes
the Platform Session but does not promise to sign the Visitor out of Google.

Every attachment that consumes identity must treat that header as untrusted input until it
independently verifies:

1. the Version 2 contract shape;
2. the ES256 signature using the bundle's HTTPS JWKS URI;
3. the exact platform issuer from the bundle;
4. the exact application audience from the bundle;
5. issued-at, expiry, and allowed clock skew; and
6. key selection and refresh within the platform's bounded caching rules.

Failure to obtain current keys or validate any field fails closed when identity is required. A
public `optional` application continues anonymously when the header is absent, but it must reject an
invalid header rather than silently treating it as anonymous. Public `none` must never construct a
Platform Identity.

After successful verification, derive or look up an immutable Application Principal using the
verified issuer and subject together. Email is not the principal key. The application may retain a
separate application-owned user profile and display email under its own privacy and retention
rules, but a changed email must not create or transfer identity implicitly.

The application then applies its own authorization model:

```text
verified platform issuer + subject
    -> application-owned principal
    -> application-owned user/status
    -> application-owned roles or permissions
    -> resource- and feature-specific authorization decision
```

`platform_member: true`, when present, means only that the current Visitor passed the platform's
environment-wide restricted membership check. It is not an application role, administrator flag,
provider permission, subscription plan, or Feature Entitlement. An admitted user may still be
denied any application feature. Application permission changes and revocation remain in the
application's own runtime and data lifecycle.

A public application may instead use an independent application-owned OAuth client. That identity,
session, user database, and account-linking process remain separate. Do not merge it with Platform
Identity unless the application adopts an explicit, reviewed account-linking flow.

## Qualify the candidate before the staging release

The selected real application first deploys its Candidate Source targets with
`environment=qualification`. Under separately approved joint authority, the Platform Operator
registers the complete set, exercises every declared application-adoption check, records
revision-bound Candidate Qualification in both repositories, and completes the approved candidate
cleanup and traffic handoff. A failed or missing candidate result blocks merge and release.

After that exact candidate becomes Accepted Source, the Application Owner reconciles every target
with `environment=staging`. The Platform Operator must read the prior candidate result and repeat
the complete registration, posture, route, identity, application-authorization, and isolation
gate before recording staging release qualification. The
[live-application rollback and restoration exercise](../plans/M10_platform_destruction_and_recovery.md)
has its own approval and evidence in AP-M10. Fixture projects
may also carry `staging`, and real projects may carry `qualification`; project ownership is not a
label policy. Neither valid label proves that its corresponding evidence gate passed.

## Inspect and activate the registration

The Platform Operator inspects the exact three-document family without editing it, then runs:

```bash
make platform-register \
  ENVIRONMENT=<staging-or-production> \
  INTEGRATION_BUNDLE=/private/path/platform-integration-bundle.v3.json \
  ATTACHMENT_BUNDLE=/private/path/application-attachment-bundle.v3.json \
  REGISTRATION_INTENT=/private/path/registration-intent.v3.json
```

Registration must verify the current platform generation, the required root target and `/` binding,
the exact equality of additional target and binding IDs, unique mounts and resource references,
the connected project, and each selected Cloud Run service's environment label, project, region,
ownership labels, internal ingress, Shared VPC posture, all-traffic egress, edge-caller IAM,
identity audience, and readiness. Only then may it project the complete set into the existing
Version 2 Application Registration and publish one immutable Registration Generation. If any one
service or relationship fails, none of the root or additional mappings activate. A prepared bundle
or successful application deployment alone does not make a route active.

After activation, inspect platform status and every application mount. Verify longest-match
selection, anonymous, login, restricted membership, and application permission behavior applicable
to the selected policy. Direct `run.app` invocation of every target must remain unavailable to
ordinary Visitors.

## Update, detach, destroy, or retire

- An application release remains application-owned. Produce a new complete handoff family when its
  source revision, any selected Cloud Run service, attachment membership, mount, forwarding mode,
  or integration binding changes. There is no partial attachment update: always include the root
  and every desired additional entry, including unchanged entries, and register the full set
  atomically.
- Run `platform-detach` before destroying or replacing a currently registered target. Detachment
  suspends routing while preserving the application ID and route.
- Destroy application assets only through the application repository after detachment is read back.
- Redeploy through a current Platform Integration Bundle and register the complete replacement set
  to reactivate the suspended application.
- Use `platform-retire` only for permanent removal. Retirement is terminal and retains an ID and
  route tombstone.

Do not let platform destruction implicitly destroy Application State. Every active application must
be detached, and its Application Owner must complete the separately governed application lifecycle.

## Operator completion checklist

- The application repository owns and records its adoption approval, plans, state, and rollback.
- `application_id` is stable and matches every contract and Cloud Run ownership label.
- The required root attachment maps one exact Cloud Run service to `/` and is present in every
  handoff; each additional attachment maps one distinct service to one unique more-specific mount.
- The optional additional target and binding attributes are both absent for an intentional
  root-only application or contain the exact same unique IDs and complete desired additional set.
- Every selected service's project connection, network, subnet, environment label, ingress, egress,
  IAM, readiness, and audience pass platform readback independently.
- The selected real application's exact Candidate Source revision passed Candidate Qualification
  with `environment=qualification` before its Accepted Source targets were reconciled with
  `environment=staging` and the release gate was repeated.
- Every identity-consuming target independently verifies platform assertions before constructing a
  principal.
- Application permissions are tested independently from platform admission and membership.
- The bundle family is canonical, current, relationship-valid, inspected, and secret-free.
- Registration activates one complete generation only after all targets pass and without changing
  another application's ownership.
- Every mount, longest-match selection, admission, identity, direct-origin denial, and target
  failure check has the evidence required by the application's adoption authority.
- Detachment, rollback and restoration, and destruction have separate scope, approval, and evidence
  under their owning lifecycle plans.
