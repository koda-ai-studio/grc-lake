# OCSF mapping review

On 2026-12-29 a maintainer decided to relabel five mappings from OCSF finding
evidence as `supporting`. They claimed to satisfy a requirement; they now add
context and never count toward one. This is a narrower claim, not an approval: all
five stay `proposed`.

| Requirement        | Safeguard             | Role before | What the evidence shows                      | What it does not show                                                       |
| ------------------ | --------------------- | ----------- | -------------------------------------------- | --------------------------------------------------------------------------- |
| `NIST-800-53-RA-5` | `SG-VULNFINDINGS-001` | equivalent  | Whether reported findings are open or closed | Scan frequency, analysis, remediation within set times, sharing results     |
| `NIST-800-53-SI-2` | `SG-VULNFINDINGS-001` | primary     | Whether reported findings are open or closed | Testing updates, installation deadlines, configuration management           |
| `NIST-800-53-CM-6` | `SG-CONFIGCHECK-001`  | primary     | Whether each named provider check passed     | Documented settings, approved deviations, monitoring and control of changes |
| `SOC2-CC7.1`       | `SG-VULNFINDINGS-001` | equivalent  | Whether reported findings are open or closed | Scan coverage, frequency and remediation times; criterion text not compared |
| `ISO27001-A.8.8`   | `SG-VULNFINDINGS-001` | equivalent  | Whether reported findings are open or closed | Scan coverage, frequency and remediation times; control text not compared   |

An agent prepared the comparison. The NIST rows were compared with the SP 800-53
Rev. 5.2.0 catalog pinned in each mapping, after verifying its SHA-256. The SOC 2
and ISO 27001 texts are licensed and were not available.

`SG-MFASIGNIN-001` was relabeled earlier for the same reason.

## Effect

- The change covers every source of these two safeguards, not only OCSF: Snyk
  findings and the AWS, Azure and Google Cloud configuration checks too.
- `SG-VULNFINDINGS-001` and `SG-CONFIGCHECK-001` still report `pass` or `fail`
  for each asset.
- The five requirements were `not_evaluated` before the change and still are.
- No later review decision can turn one closed finding or one passing check into a
  pass for the whole requirement.

## How OCSF evidence can support a pass

For the NIST controls, the source-native contracts (`SG-NIST53-RA-5`,
`SG-NIST53-SI-2` and `SG-NIST53-CM-6`) hold the full assessment objectives. An
assessor records the conclusion for a stated period and can cite the OCSF results
as evidence. Those mappings are also proposed and need their own
[review](../MAPPING_REVIEW.md). SOC 2 CC7.1 and ISO 27001 A.8.8 have no equivalent
contract yet.
