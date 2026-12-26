# AP-BL-001 · Responsive Shared Edge catalogue

Version 0.5 | **Status: In progress · slices 1 and 2 implemented locally.** The owner selected the Shared
Edge prototype and its desktop and mobile layouts. This plan includes
[AP-BL-002](#slice-3--deployment-context-indicator-ap-bl-002) as a separate deployment-context
slice. AP-M10 remains the next planned milestone.

- Backlog scope [AP-BL-001](../../07_back_log.md#ap-bl-001) and
  [AP-BL-002](../../07_back_log.md#ap-bl-002). See the [system design](../../03_system_design.md#catalogue).
- Requirements AP-PR-001, AP-PR-003, AP-PR-004, AP-PR-010, AP-QR-002,
  AP-QR-004 through AP-QR-006, and AP-QR-008.
- Decisions [ADR-001 and ADR-002](../../adr/000-origin-architecture-decision-records.md)
  and [ADR-008](../../adr/008-activate-immutable-generations-through-one-reviewed-edge-revision.md).
  Deployment context follows [ADR-010](../../adr/010-use-one-interactive-lifecycle-module.md)
  and [ADR-011](../../adr/011-bind-interactive-mutation-to-one-verified-session.md).
- Threats AP-TM-001, AP-TM-002, AP-TM-007, and AP-TM-010 through AP-TM-012.
- Evaluation starts from [AP-EVAL-M6-03](../../05_evaluation_strategy.md#ap-eval-m6-03--immutable-generation-catalogue-and-routing)
  and the staging catalogue and routing checks in
  [AP-EVAL-M9-07](../../05_evaluation_strategy.md#ap-eval-m9-07--live-routing-identity-isolation-and-limits).

## Implementation sequence

Implement all three slices in order on `feat/responsive-edge-catalogue`. Commit each completed
slice on that branch before starting the next. The completed branch targets `main` as one
work item. Bring it up to date with `main` before running the
[shared staging verification](#shared-staging-verification) on the cumulative revision.

| Order | Slice | Status | Completion check |
| ---: | --- | --- | --- |
| 1 | [Server-rendered catalogue](#slice-1--server-rendered-catalogue) | Implemented locally | The root shows six cards per desktop row and three per mobile row. Listed applications, access labels, and canonical links work with JavaScript disabled. |
| 2 | [Expandable cards](#slice-2--expandable-cards) | Implemented locally | One card expands at a time. Desktop uses three columns with content-driven height, and mobile uses two columns and two rows. Keyboard operation and focus restoration work in both layouts. |
| 3 | [Deployment context indicator (AP-BL-002)](#slice-3--deployment-context-indicator-ap-bl-002) | Planned | The completed catalogue header displays the context verified for the running revision. Deterministic checks cover the three allowed labels and reject invalid contexts. |

## Outcome and layout

Keep the public catalogue at `/` on Shared Edge. Render it on the server with Python and
HTML. Use CSS Grid and a small vanilla JavaScript file for the interaction. Bundle both assets
in the existing Shared Edge image. The implementation uses plain browser APIs without React.

| Viewport | Compact layout | One expanded card |
| --- | --- | --- |
| Desktop web | Six cards per row | Spans three columns. The card height follows its content. |
| Mobile and narrow screens | Three cards per row | Spans two columns and two grid rows. Grid tracks can grow so the full details remain readable at narrow widths and enlarged text sizes. |

Use a breakpoint of `64rem` for the six-column layout. Keep the existing catalogue order in the
DOM. Let surrounding cards reflow in that order when a card expands.

Each compact card shows the application name, its existing plain-text summary, an access badge,
and an **Open app** link. Long summaries may be visually shortened in compact cards. Use
**Public**, **Sign-in required**, and **Members only** as the
display labels for Admission Mode. The label describes the app's access requirements and carries
no visitor identity or session state. The initial expanded view shows the full existing summary,
a plain-language explanation of the access requirement, and the same **Open app** link. Treat
any additional public description field as a separate contract decision. The page-level
deployment label belongs to [slice 3](#slice-3--deployment-context-indicator-ap-bl-002).

The page starts with all cards collapsed. Clicking or activating the card's details control
opens that card and closes any previously open card. Use an accessible button with
`aria-expanded` and a panel reference. The canonical application link is a separate control
with a clear label and stays usable in either state. Escape or the collapse button closes the
panel and restores focus to its opener. Provide visible focus, text labels for access, and a
clear empty state. Before enhancement the root remains a usable list of titles, summaries,
access requirements, and links.

## Shared Edge responsibilities

| Existing boundary | Planned change |
| --- | --- |
| [Catalogue renderer](../../../edge/_routing.py) | Preserve the existing projection checks against the bound generation. Keep rendering and presentation separate from path selection. Render one canonical link per active, listed application. Escape titles and summaries in their HTML context. |
| [Root and reserved paths](../../../edge/_runtime.py) | Keep `/` as the catalogue entry point with `Cache-Control: no-store`. Serve only the exact catalogue asset paths under the existing `/_platform` reservation. Use revisioned asset URLs so old HTML cannot silently load incompatible assets. Unknown asset paths return the existing closed response. |
| [Shared Edge image](../../../infrastructure/images/shared-edge/Dockerfile) | Package the static CSS and JavaScript with the renderer. Apply a catalogue-specific Content Security Policy for the required assets and protect against framing and base-URL changes. Browser code toggles existing markup and sends no requests for catalogue data. |
| [Registration compiler](../../../contracts/validation.py) | Reuse the existing public projection of immutable application ID, title, summary, canonical route prefix, and admission mode. Visibility and application admission remain decisions of the active Registration Generation. |

Check asset paths and headers at their exact handlers. Keep the page, scripts, and styles
first-party and ensure failure to load either asset leaves the server-rendered links useful.
A missing or invalid active generation follows the existing closed Shared Edge response.
The public catalogue excludes attachment addresses, membership, visitor identity, and private
or provider records by using only the existing projection.

## Implementation details

### Slice 1 · Server-rendered catalogue

The root `/` renders semantic cards, Admission Mode labels, and an empty state from the existing
public projection. Each card has one canonical **Open app** link. The compact stylesheet uses
the `64rem` breakpoint and is packaged in the current Shared Edge image. The runtime serves it at
the exact `/_platform/catalogue/<content-digest>.css` path. The HTML retains its `no-store`
response policy and works when the stylesheet is unavailable. The
[Shared Edge runtime tests](../../../tests/test_edge_runtime.py) cover these behaviors without
contacting a provider.

### Slice 2 · Expandable cards

The same-origin [catalogue script](../../../edge/catalogue.js) attaches the hidden details
buttons to their server-rendered panels. It keeps one expanded card, updates its accessible state,
and restores focus when the card closes. Both layouts preserve the same summary, canonical link,
and server-rendered card order. The expanded panel adds the access explanation. The compact
catalogue still works without browser enhancement.

### Slice 3 · Deployment context indicator (AP-BL-002)

Show one compact text label in the server-rendered catalogue header. The label stays visible
with an empty catalogue and at both agreed layouts. It conveys the running Shared Edge
deployment context independently of the access badges on application cards.

| Platform Environment | Reviewed hostname | Source Authority | Catalogue label |
| --- | --- | --- | --- |
| Staging | `apps-staging.comfforts.com` | Candidate Source | **Staging — Testing Candidate** |
| Staging | `apps-staging.comfforts.com` | Accepted Source from `main` | **Staging — Release Candidate** |
| Production | `apps.comfforts.com` | Accepted Source from `main` | **Production** |

Bind the pair from the reviewed Deployment Specification through the
[deployment configuration renderer](../../../infrastructure/operator/local_deployment.py)
and [Shared Edge Terraform module](../../../infrastructure/terraform/modules/shared-edge/main.tf)
to the immutable running revision. Reuse the existing deployment environment input. Add the
closed Source Authority value to the runtime configuration and verify the binding during
provider readback. Reuse the verified running context when a registration change preserves the
edge deployment. Read the context bound to the restored revision on rollback.

Validate the combination in the [live runtime configuration](../../../edge/live.py) and render
only the fixed label for a valid pair. A production deployment must fail closed before serving
if its context is Candidate Source, non-production, missing, or unknown. Source Authority comes
from the approved deployment and is never inferred from a hostname, Git checkout, browser state,
or display string. Expose only the accessible label. Branch names, repository URLs, operator
identities, private journal paths, credentials, and provider payloads stay in their existing
private boundaries. The label is informational. Routing, admission, catalogue visibility,
registration activation, and release decisions continue to use their existing authorities.

#### Deployment context acceptance

- Deterministic configuration tests cover all three valid environment and Source Authority
  pairs. Reject every invalid production pair, missing or unknown value, and mismatch between
  the reviewed deployment and runtime readback. Verify registration-only activation and
  rollback preserve the correct revision-bound context.
- Runtime tests cover escaped, accessible text, including when CSS is disabled. Verify the
  label has no effect on canonical routes, admission, or the active catalogue projection.
- Live staging evidence shows **Staging — Testing Candidate** and **Staging — Release Candidate**
  on the same hostname in separate authorized deployments. Record the exact source, revision,
  and visible label for each. Platform redeployment delivers the indicator. Fixture
  redeployment is unnecessary for the indicator alone. Production evidence remains under
  the separately approved production deployment and cutover authority.

### Shared staging verification

After owner approval, use `platform-deploy` and `platform-qualify`. Record the exact source
revision, edge image, and active Registration Generation. Use the
[staging lifecycle runbook](../../runbooks/environment_lifecycle.md#normal-staging-lifecycle)
for Candidate and Accepted Source deployment, qualification, and activation controls.
Keep the prior reviewed edge binding for the existing separately approved recovery procedure.

## Catalogue acceptance evidence

- Extend [Shared Edge runtime tests](../../../tests/test_edge_runtime.py) for active and listed
  parity, canonical link uniqueness, safe text, access labels, empty results, the catalogue
  response policy, and exact asset paths. Verify unlisted applications remain omitted,
  suspended and retired routes stay closed, and restricted admission still applies.
  Exercise asset unavailability and generation readback failure.
- Use a local browser with synthetic catalogue data to verify six compact cards and a
  content-height three-column expansion on desktop. Verify three compact cards and a
  two-column, two-row expansion on mobile. Check narrow widths, enlarged text, longer summaries,
  keyboard activation, Escape, focus restoration, and the JavaScript-disabled list. These
  layout checks supplement the credential-free `make check` gate.
- The approved staging release uses the existing
  [catalogue and routing probe](../../../infrastructure/operator/live_qualification.py) in
  `platform-qualify`. Record desktop and mobile browser evidence from that release and verify
  the same canonical links and admission results against the reviewed generation. Capture the
  visual state, fallback behavior, and any exercise of the approved rollback path separately
  from the deterministic test results.
