"""Pure compiler for application-owned deployment readback and route intent."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from contracts.lifecycle import (
    validate_lifecycle_document,
    validate_versioned_lifecycle_document,
    validate_versioned_lifecycle_relationships,
    versioned_lifecycle_digest,
)


@dataclass(frozen=True, slots=True)
class ApplicationHandoffCompilation:
    """One compiled canonical handoff family or deterministic safe blockers."""

    outcome: str
    integration_bundle: dict[str, Any] | None = None
    attachment_bundle: dict[str, Any] | None = None
    registration_intent: dict[str, Any] | None = None
    blockers: tuple[str, ...] = ()


class ApplicationHandoffCompiler:
    """Compile a generic application request against exact platform-owned posture.

    The compiler performs no filesystem, repository, credential, Terraform, or
    provider access.  The application request supplies only application-owned
    deployment and route facts.  Project, network, caller, audience, Admission
    Mode, and Identity Delivery values are projected from the validated Platform
    Integration Bundle.  Any invalid or mixed-version family fails atomically.
    """

    @staticmethod
    def _blockers(prefix: str, violations: tuple[object, ...]) -> tuple[str, ...]:
        """Project contract violations into stable deduplicated blocker codes."""

        return tuple(
            sorted(
                {
                    f"{prefix}_{getattr(item, 'code', 'INVALID')}"
                    for item in violations
                }
            )
        )

    @staticmethod
    def _target(
        integration_bundle: dict[str, Any],
        resource_reference: str,
    ) -> dict[str, Any]:
        """Build one complete target using only platform-owned integration posture."""

        application_project = integration_bundle["application_project"]
        attachment_contract = integration_bundle["attachment_contract"]
        identity = integration_bundle["identity"]
        network = integration_bundle["network"]
        return {
            "owner_application_id": integration_bundle["application_id"],
            "adapter_kind": attachment_contract["adapter_kind"],
            "resource_reference": resource_reference,
            "application_project_id": application_project["project_id"],
            "network_reference": network["network_reference"],
            "subnetwork_reference": network["subnetwork_reference"],
            "egress_mode": network["egress_mode"],
            "ingress_mode": attachment_contract["ingress_mode"],
            "caller_grant": identity["edge_caller_reference"],
            "audience": identity["audience"],
        }

    def compile(
        self,
        integration_bundle: dict[str, Any],
        handoff_request: dict[str, Any],
    ) -> ApplicationHandoffCompilation:
        """Return one validated three-document family without external interaction.

        Inputs are validated before projection.  Version 2 accepts only the
        required root attachment; Version 3 accepts the root plus the optional
        complete additional set.  Environment, application, resource project,
        and region bindings are enforced by the final family validator.  On any
        failure no partial output documents are returned.
        """

        integration_violations = validate_versioned_lifecycle_document(
            integration_bundle,
            "platform-integration-bundle",
        )
        if integration_violations:
            return ApplicationHandoffCompilation(
                "blocked",
                blockers=self._blockers(
                    "INTEGRATION_BUNDLE",
                    integration_violations,
                ),
            )
        request_violations = validate_lifecycle_document(
            handoff_request,
            "application-handoff-request",
        )
        if request_violations:
            return ApplicationHandoffCompilation(
                "blocked",
                blockers=self._blockers(
                    "APPLICATION_HANDOFF_REQUEST",
                    request_violations,
                ),
            )
        if any(
            handoff_request.get(field) != integration_bundle.get(field)
            for field in ("environment", "application_id")
        ):
            return ApplicationHandoffCompilation(
                "blocked",
                blockers=("APPLICATION_HANDOFF_REQUEST_BINDING_INVALID",),
            )
        version = int(integration_bundle["contract_version"])
        additional = handoff_request.get("additional_attachments", [])
        if version == 2 and additional:
            return ApplicationHandoffCompilation(
                "blocked",
                blockers=("APPLICATION_HANDOFF_VERSION_REQUIRES_V3",),
            )
        root = handoff_request["root_attachment"]
        attachment: dict[str, Any] = {
            "contract_version": version,
            "document_kind": "application-attachment-bundle",
            "environment": integration_bundle["environment"],
            "application_id": integration_bundle["application_id"],
            "attachment_revision": handoff_request["attachment_revision"],
            "platform_integration_bundle_digest": versioned_lifecycle_digest(
                integration_bundle,
                "platform-integration-bundle",
            ),
            "application_source_revision": handoff_request[
                "application_source_revision"
            ],
            "target": self._target(
                integration_bundle,
                root["resource_reference"],
            ),
        }
        intent: dict[str, Any] = {
            "contract_version": version,
            "document_kind": "registration-intent",
            "application_id": integration_bundle["application_id"],
            "access_mode": integration_bundle["access_mode"],
            "identity_delivery": integration_bundle["identity_delivery"],
            "catalogue_visibility": handoff_request["catalogue_visibility"],
            "catalogue_title": handoff_request["catalogue_title"],
            "catalogue_summary": handoff_request["catalogue_summary"],
            "attachment_id": root["attachment_id"],
            "mount_path": root["mount_path"],
            "forwarding_mode": root["forwarding_mode"],
        }
        if additional:
            attachment["additional_attachments"] = [
                {
                    "attachment_id": item["attachment_id"],
                    "target": self._target(
                        integration_bundle,
                        item["resource_reference"],
                    ),
                }
                for item in additional
            ]
            intent["additional_attachment_bindings"] = [
                {
                    "attachment_id": item["attachment_id"],
                    "mount_path": item["mount_path"],
                    "forwarding_mode": item["forwarding_mode"],
                }
                for item in additional
            ]
        family_violations = validate_versioned_lifecycle_relationships(
            integration_bundle=integration_bundle,
            attachment_bundle=attachment,
            registration_intent=intent,
        )
        if family_violations:
            return ApplicationHandoffCompilation(
                "blocked",
                blockers=self._blockers(
                    "APPLICATION_HANDOFF_FAMILY",
                    family_violations,
                ),
            )
        return ApplicationHandoffCompilation(
            "compiled",
            integration_bundle=integration_bundle,
            attachment_bundle=attachment,
            registration_intent=intent,
        )


__all__ = (
    "ApplicationHandoffCompilation",
    "ApplicationHandoffCompiler",
)
