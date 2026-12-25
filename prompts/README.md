# App Platform prompts

Prompts are bounded task entry points, not architecture authority. Each prompt must link to the
platform documentation required for its task instead of copying requirements, decisions, or
acceptance criteria.

- [AP-M9-W12 real-application staging adoption](starting_prompt.md) starts a returning chat after
  the exact integration revision passes platform/fixture candidate qualification and the exact main
  revision passes platform/fixture release qualification through `platform-qualify` and separate
  `fixture-qualify`. It stops while the intended application lacks matching repository authority, a
  merged Slice 7 implementation, or Candidate Qualification; after those prerequisites pass, it
  guides joint live-application release qualification in Slice 8 without authorizing platform
  destruction or production. The handoff is subordinate to the
  [current W12 delivery plan](../docs/plans/work-items/M9-W12_real_application_staging_adoption.md).

The handoff does not itself authorize the external operation; the owner must deliberately begin it
after the prompt's prerequisites pass. It excludes platform destruction/recovery, production,
operator-state recovery, and every application not selected through matching authority. A defect
found during the operation returns to a reviewed fix slice rather than broadening W12 in place.
