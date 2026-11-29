# App Platform prompts

Prompts are bounded task entry points, not architecture authority. Each prompt must link to the
platform documentation required for its task instead of copying requirements, decisions, or
acceptance criteria.

- [AP-M9-W12 real-application staging adoption](starting_prompt.md) starts a returning chat after
  platform Slices 1–6 and their Candidate/Accepted fixture gates complete. It stops while the
  intended application lacks matching repository authority, a merged Slice 7 implementation, or
  Candidate Qualification; after those prerequisites pass, it guides the joint Slice 8 Accepted
  Source staging handoff and least-data evidence without authorizing platform destruction or
  production. The handoff is subordinate to the
  [current W12 delivery plan](../docs/plans/ap_m9/w12_real_application_staging_adoption.md).

The handoff does not itself authorize the external operation; the owner must deliberately begin it
after the prompt's prerequisites pass. It excludes platform destruction/recovery, production,
operator-state recovery, and every application not selected through matching authority. A defect
found during the operation returns to a reviewed fix slice rather than broadening W12 in place.
