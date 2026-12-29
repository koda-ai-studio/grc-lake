# OCSF mapping review

The [review packet](2026-12-29-ocsf-mapping-review.json) covers the five pending
mappings that let OCSF finding evidence count toward a framework requirement.
Every decision, reviewer and rationale is empty. This page gives a recommendation
prepared with an agent; it is not a review, and it changes no mapping.

**Recommendation: do not approve the five mappings as they stand. Relabel them
as `supporting`.** Each safeguard answers a narrower question than the
requirement, and its own rationale already calls it partial evidence.

| Requirement        | Safeguard             | Claimed role | What the evidence shows                      | What the requirement also needs                                                          |
| ------------------ | --------------------- | ------------ | -------------------------------------------- | ---------------------------------------------------------------------------------------- |
| `NIST-800-53-RA-5` | `SG-VULNFINDINGS-001` | equivalent   | Whether reported findings are open or closed | Scan frequency, analysis, remediation within set times, sharing results, updatable tools |
| `NIST-800-53-SI-2` | `SG-VULNFINDINGS-001` | primary      | Whether reported findings are open or closed | Testing updates before installation, installation deadlines, configuration management    |
| `NIST-800-53-CM-6` | `SG-CONFIGCHECK-001`  | primary      | Whether each named provider check passed     | Documented settings, approved deviations, monitoring and control of changes              |
| `SOC2-CC7.1`       | `SG-VULNFINDINGS-001` | equivalent   | Whether reported findings are open or closed | Check the licensed criterion text; the catalog title alone is not enough to decide       |
| `ISO27001-A.8.8`   | `SG-VULNFINDINGS-001` | equivalent   | Whether reported findings are open or closed | Check the licensed control text; the catalog title alone is not enough to decide         |

The NIST rows were compared with the pinned SP 800-53 Rev. 5.2.0 catalog named in
the packet, after verifying its SHA-256. The SOC 2 and ISO 27001 texts are
licensed and were not available, so those two rows need a reviewer who has them.

`SG-MFASIGNIN-001` is not in the packet. Its four mappings are already
`supporting` and never count toward a requirement.

## What each decision would do

Each decision set was run through the evaluator with one current passing record
per safeguard:

| Decision                                                               | Result for the five requirements |
| ---------------------------------------------------------------------- | -------------------------------- |
| None (today)                                                           | `not_evaluated`                  |
| Approve these five                                                     | `not_evaluated`                  |
| Approve every mapping on the five requirements                         | `not_evaluated`                  |
| Relabel these five as `supporting`                                     | `not_evaluated`                  |
| Approve these five **and reject every other mapping** on the same rows | `pass`                           |

The last row is the one to avoid. One asset with no open finding would then pass
RA-5 and SI-2 without any evidence of deadlines, testing or settings.

Approving the five alone has no effect because each requirement has other mappings
that also have to be settled. Several of those safeguards declare no evidence
types, so they stay `not_evaluated` whatever their review state.

## How OCSF evidence can support a pass

For the NIST controls, the source-native contracts (`SG-NIST53-RA-5`,
`SG-NIST53-SI-2` and `SG-NIST53-CM-6`) hold the full assessment objectives. An
assessor records the conclusion for a stated period and can cite the OCSF results
as evidence. Those mappings are also proposed and need their own review. SOC 2
CC7.1 and ISO 27001 A.8.8 have no equivalent contract yet.

## Record decisions

Use the steps in [Mapping review](../MAPPING_REVIEW.md). A relabel to `supporting`
is a change to `controls/safeguards.json` and needs a maintainer's agreement.

Reproduce the packet from the current catalog:

```bash
grc-lake frameworks review packet --safeguard SG-VULNFINDINGS-001 \
  --safeguard SG-CONFIGCHECK-001 --batch-size 10 \
  --out docs/reviews/2026-12-29-ocsf-mapping-review.json
```
