# Iceberg on AWS Glue with one OCSF sign-in: 2026-12-28

<a id="iceberg-parquet-lake"></a>

A bounded, read-only live run of `iceberg-parquet-lake` against one temporary
table in a maintainer-owned AWS account. It is **not** an Amazon Security Lake
test and does not qualify other catalogs, tables, or production scale.

## Setup

- **Event:** one real console sign-in with MFA, taken from CloudTrail event history.
- **Conversion:** a one-off script applied OCSF's published
  [CloudTrail 1.1.0 mapping](https://github.com/ocsf/examples/tree/main/mappings/markdown/AWS/v1.1.0/CloudTrail/Authentication).
  AWS did not produce the OCSF row. As in that mapping, it had no
  `cloud.account.uid` and no `status_id`.
- **Table:** Iceberg format version 2 in the Glue catalog on S3, one row, with a
  `time_dt` column that has no time zone.
- **Reader identity:** a separate read-only identity. AWS denied its attempts to
  write an object and to delete the table.

## Results

| Check                                                     | Result                                                                  |
| --------------------------------------------------------- | ----------------------------------------------------------------------- |
| First sync, before this change                            | Failed: the time bound carried a UTC offset the column type rejects     |
| Sync with this change                                     | 1 record, no coverage gaps                                              |
| Repeat sync                                               | Still 1 stored record                                                   |
| Time, user, account, MFA, IP and region against the event | All match                                                               |
| `SG-MFASIGNIN-001`                                        | `pass`                                                                  |
| `SG-IDENTITY-001`                                         | `not_evaluated`: it declares no evidence contract                       |
| Framework requirements                                    | 0 pass, 2,198 `not_evaluated`, 86 `unmapped`: the mappings are proposed |
| Preset before the published-mapping fix, same row         | Rejected: `fields.source_account_id: no value`                          |

The table, database and bucket were deleted after the run.

## Limits

One event, one user, one point in time. A sign-in without MFA, a failed sign-in,
pagination, schema changes, assumed roles and Lake Formation permissions were not
exercised live. Account, principal, address and event identifiers are excluded.
