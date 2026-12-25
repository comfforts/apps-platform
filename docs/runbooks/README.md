# App Platform runbooks

Status: subordinate operator procedures; no action is authorized merely because a runbook exists

Runbooks translate accepted App Platform authority into explicit human-operated procedures. They do
not replace requirements, accepted architecture decisions, system design, implementation plans, or
evaluation gates. Every external mutation still requires the approval named by its runbook.

- [Repository extraction](repository_extraction.md) governs the history-preserving extraction that
  established `https://github.com/comfforts/apps-platform.git`; all five checkpoints are complete.
  It performed no cloud, DNS, identity, Terraform, deployment, or Application Adoption action.
- [Repository extraction handoff](../history/repository_extraction_handoff.md) records the secret-free
  extraction, workflow, repository-setting, reconciliation, cutover, and cleanup evidence.
- [Environment lifecycle](environment_lifecycle.md) is the operator guide for checking readiness,
  preparing, deploying, inspecting, qualifying, recovering, and destroying one isolated staging or
  production environment.
- [Real application adoption](application_adoption.md) is the AP-M9-W12 operator handoff for the
  first separately governed staging application. It describes the cross-owner handoff, stable
  application identifier, Version 3 complete attachment set, per-target Cloud Run posture,
  verified identity consumption, and application-owned permission boundary. It does not authorize
  an application operation until a named application completes matching authority in its own
  repository, implements Slice 7, and passes Candidate Qualification. The platform implementation
  blockers and separate fourth-fixture gates are complete, but neither substitutes for the selected
  application's authority or Candidate result.
- [Historical AP-M8 qualification deployment](qualification_deployment.md) preserves the
  superseded manifest-driven procedure. It is excluded from the active reading order and provides
  no current action authority.

Runbooks never contain credentials, Terraform state, saved plans, authenticated browser state, or
unredacted provider output. A failed or incomplete procedure stops for inspection and does not
silently advance project status.
