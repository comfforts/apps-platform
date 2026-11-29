# ADR-012 · Exchange versioned non-secret bundles across platform and application ownership

Status: Accepted; identity-delivery projection amended by ADR-015 and singular handoff amended by
ADR-017

Requirements: AP-PR-002, AP-PR-007, AP-PR-009, AP-PR-011, AP-PR-012, AP-QR-001 through AP-QR-004,
AP-QR-006, AP-QR-008, AP-QR-009

This record is extracted from the
[origin architecture decision record](000-origin-architecture-decision-records.md). ADR-015 is
authoritative for explicit Identity Delivery and membership exclusion. ADR-017 is authoritative
for a complete multi-attachment handoff. The remaining cross-owner bundle, digest, validation, and
ownership decisions stay accepted.

## Context

Applications require environment-specific platform values before they can deploy an eligible
runtime, while the platform cannot know the application-owned attachment until that deployment
finishes. Reading another Terraform state or sharing a hand-maintained configuration would couple
the owners and weaken provenance.

## Decision

The platform produces one Platform Integration Bundle for a named application, environment,
Admission Mode, Identity Delivery policy, and platform revision. The application consumes it under
its own authority and returns an Application Handoff Request containing only application-owned
deployment readback, catalogue choices, and route bindings. A credential-free generic compiler
combines those exact inputs and emits the Application Attachment Bundle and registration intent
bound to the platform-bundle digest. All four documents are closed, canonical, and non-secret; the
three-document handoff family remains independently versioned. ADR-017 requires Version 3 of that
family when more than one target participates in the application route.

The platform bundle contains only values the application needs, such as hostname, explicit identity
delivery, login/logout endpoints when applicable, assertion issuer, JWKS URI, application audience,
edge-caller identity, attachment contract, and qualification status. An OAuth client identifier
appears only when the consumer interface requires it. No bundle contains a member record, member
list, OAuth client secret, or application-readable reference to that secret.

The compiler derives project, network, ingress, caller, audience, Admission Mode, and Identity
Delivery fields from the exact Platform Integration Bundle rather than accepting them from the
application. Registration validates the generated family, every target's provider posture, owner,
caller grant, audience, and current platform-bundle digest before activation. No document grants
state access or transfers resource ownership.

An application deployer may persist an exact Application Handoff Request in ignored private
operator state after deployment readback. The generic compiler may then persist that request and
the exact generated handoff family in a distinct pre-registration namespace and expose their paths
and digests for inspection. Registration acceptance records remain separate. Reuse requires exact
source, platform-generation, digest, relationship, and live-target validation through the normal
lifecycle.

## Consequences

- Applications can deploy and destroy independently using an explicit platform contract.
- Bundle digests expose stale handoffs without coupling either owner to another backend.
- Fixture deployment and generic compilation are independently executable ownership steps.
- Inspection of a compiled family does not activate a route, weaken registration validation, or
  make the pre-registration family an authority record.
- Application Adoption remains application-owned and cannot be inferred from bundle generation.
