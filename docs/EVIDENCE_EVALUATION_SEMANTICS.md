# Evidence evaluation semantics

An `observed` record describes collected inventory or an activity. It supplies
provenance and evidence types but does not establish a passing control. Alongside
evaluated evidence, it does not override the verdict or count toward rule evidence
presence/coverage predicates. Aggregate event and evidence counts still include
observations. Observation-only controls remain unevaluated; explicit unknown
and unevaluated outcomes still prevent a pass. An empty dataset has a zero
control pass rate. These changes affect newly evaluated generations; historical
evidence is retained. Manifests record `trustops.control_evaluation.v9`; the
incremental dependency fingerprint forces re-evaluation of older generations even
when raw inputs have not changed, while retaining the earlier generation.

Control failure follows the declared evaluation rule. For example, an open
low-severity finding does not fail a high-severity-only rule, while an open
violation rule does fail it. Unknown evidence and missing/future/stale collection
evidence can still prevent a pass. Downstream control-test results retain this
rule outcome rather than applying a second unconditional open-finding rule.

Catalog controls and explicitly bound CCF safeguards use the same rule-aware
verdict function. Observation rows cannot supply verdict evidence or override a
passing verdict; a bronze pointer is not proof that source evidence was supplied.
Freshness uses the latest observation (for imported evidence with a validity period, the most
recently performed work) per source tenant, connector, source, asset,
and evidence type. A fresh observation cannot mask another population's stale
evidence. CCF applicability, unobserved assets, and mapping-review requirements
remain additional gates; agreement is expected for identical rules and scope,
not for differently scoped requirements.

### How long evidence stays valid

| Evidence                               | Limit                                                  | Counted from                                    |
| -------------------------------------- | ------------------------------------------------------ | ----------------------------------------------- |
| Collected by a connector               | The connector's `freshness_slo_minutes`                | Collection time                                 |
| Imported, with a listed evidence type  | 92 or 366 days, from `controls/evidence_validity.json` | The earlier of `event_time` and collection time |
| Imported, with any other evidence type | One day                                                | Collection time                                 |

[`controls/evidence_validity.json`](../controls/evidence_validity.json) lists the
evidence types whose work is repeated about once a quarter or once a year, such as
assessor records and approved documents. For these, `event_time` is when the work
was done, so importing an old review again does not renew it. A record with several
evidence types uses the shortest limit, and has no longer period unless every type
is listed. FedRAMP KSI records are not listed because their indicators require
persistent measurement.

The periods are GRC Lake defaults, not requirements quoted from a framework. A
record inside its period shows that the work was done recently enough; it does not
show that nothing has changed since. Changing the file changes the evaluation
fingerprint, so an incremental run evaluates again.

### Results between pipeline runs

A pipeline run seals its results. Evidence keeps ageing afterwards, so live reads
of framework (CCF) results, control statuses, control test results and evidence
freshness are judged again whenever evidence has changed freshness status since
the run. The same evaluators run over the sealed evidence, safeguards and
controls, so a requirement or control stops passing when its evidence expires,
and keeps passing when a newer record still supports it. A control whose evidence
expired reads `stale`, its control test reads `needs_evidence`, and a failure
stays a failure.
The API, console, graphs, trust shares, CLI and live OSCAL export agree without a
new run. A re-evaluated `GET /api/v1/ccf/assessment` carries `reevaluated_at`, the
time of the latest status change.

These keep the result of their own time:

- Files in a sealed generation, including `gold/ccf_assessment.json`,
  `gold/control_posture.jsonl`, `gold/control_tests.jsonl` and the SQL marts.
- The source lineage of one evidence record, which quotes its generation.
- Snapshots, posture as of a date, OSCAL exports of a snapshot, and framework reports.

A lake that has no stored safeguard and control catalogs cannot be judged again.
Once its evidence changes status, its stored passes read `not_evaluated`, and
passing control tests read `needs_evidence`, until the next run.

### Program evidence

Program control tests can require more evidence types than a catalog control.
Materialized controls, program tests, current assessments, and reviewed CCF
requirements retain the union of catalog and applicable program evidence types.
A passing predicate alone does not clear a missing-evidence requirement. A
confirmed failure still takes precedence; missing evidence does not turn an
observation into an evaluated failure. AI framework summaries recheck current
evidence freshness and weight their aggregate by control counts, not pack counts.

Workpapers include declared assets with valid, explicitly bound safeguard
observations by the assessment cutoff, even if those observations fall outside
the testing period. Missing period samples become gaps. Unrelated assets are not
assigned to every safeguard. Standalone plans without a declared population
retain their observed-period scope; neither scope proves inventory completeness.
The result reports observed and expected asset counts and the declared population
hash separately.

## Provider observations and findings

- Okta System Log login outcomes, including `FAILURE`, are activity observations.
  A failed authentication attempt alone does not establish a broken control.
- Kubernetes cluster-admin grants to all authenticated users, unauthenticated
  users, anonymous users, or all service accounts are reviewable findings.
  The built-in `system:masters` group remains inventory. Kubernetes documents
  [authentication identities](https://kubernetes.io/docs/reference/access-authn-authz/authentication/)
  and [RBAC scope](https://kubernetes.io/docs/reference/access-authn-authz/rbac/).
- GCP IAM collection requests policy version 3 and retains conditions. Conditional
  bindings have distinct identities; existing unconditional binding IDs remain
  stable. Public members (`allUsers` and `allAuthenticatedUsers`) are reviewable
  findings even with non-privileged roles. Expressions are retained for human
  review, not evaluated as proof of effective access. See the
  [policy contract](https://docs.cloud.google.com/iam/docs/reference/rest/v1/Policy)
  and [conditional policy reads](https://docs.cloud.google.com/iam/docs/managing-conditional-role-bindings).
- Azure privileged root, management-group and subscription assignments are broad
  grants requiring review. Resource-group grants and non-privileged roles remain
  inventory in this rule. See the
  [Azure scope hierarchy](https://learn.microsoft.com/en-gb/azure/role-based-access-control/scope-overview).
- Repository security findings retain the highest known severity among open
  alerts. Closed/dismissed alerts do not raise the open severity. Collection
  failures and inventory-only records cannot establish passing evidence. See
  [GitHub code scanning alerts](https://docs.github.com/en/code-security/concepts/code-scanning/code-scanning-alerts).

These rules are bounded signal classifications, not comprehensive provider
security assessments or authenticated deployment qualification.

## Scores and external summaries

Current framework scores are `100 × fresh passing controls / observed controls`.
Failing, stale, unknown and observation-only controls receive no credit. The
assessment score uses the same counts across frameworks, avoiding rounding
artifacts from intermediate framework percentages. A Ready state requires every
observed control to pass with current evidence. Catalog coverage is separate:
100% within a small observed scope does not establish full framework coverage.

A control's posture `status` is a control test: rules over evidence tagged with
the control. It is not a framework result. `/api/v1/controls`,
`/api/v1/control-tests` and `/api/v1/frameworks/{framework_id}/detail` carry the
framework result next to it: `ccf_status` is the control's requirement result in
`gold/ccf_assessment.json` (`not_evaluated` when absent), with
`reviewed_safeguard_count` and `proposed_safeguard_count`. Framework detail keeps
`passing_control_count` (control tests passing) and adds `attested_pass_count`
(controls whose `ccf_status` is `pass`). Proposed mappings never attest, so the
console shows a passing control test without a CCF pass as "Control test passing
· Not attested".

Severity remains available in violation and control-risk metrics; passing
observations do not increase failure risk. A newly failing control cannot improve
the score, and refreshing a stale/unknown control into a failure grants no credit.
New assessments and snapshots identify `trustops.assessment_scoring.v2` with
`score_scope: observed_controls`. Historical snapshots retain their original
scores and metadata; snapshots without a scoring version used the legacy formula
and must not be treated as directly comparable score trends across this change.

SPRS reports distinguish passing, failing, and unevaluated requirements. Missing,
observed, stale, or conflicting evidence does not count as met. An incomplete
assessment returns `score: null` and `assessment_complete: false`; known failure
deductions remain available. A complete assessment retains the weighted score.
Metrics count explicit current passes, with a zero pass rate when no controls
are present.

Public framework shares expose only the selected framework and derive their
summary from that subset. Their issuer comes from the authenticated principal.
Observed control counts, evaluated counts, catalog counts, and coverage ratios
are separate: limited evidence is labeled `partial_evidence`, not full framework
readiness. Catalog coverage does not establish inventory completeness or an
auditor's opinion.

New evidence timestamps must normalize to UTC years 0002 through 9998, reserving
boundary years for freshness expiry and grace arithmetic. Validation rejects
out-of-range timestamps before normalization or pipeline writes.

## Connector applicability and provider fields

MFA observations for suspended/deprovisioned identities and AWS users without a
console password are not passing evidence. They remain observations outside the
checked population; unknown lifecycle or enrollment fields remain unevaluated.
Active applicable identities require affirmative enrollment evidence to pass.
See the [AWS console-MFA scope](https://docs.aws.amazon.com/securityhub/latest/userguide/iam-controls.html),
[Okta lifecycle statuses](https://developer.okta.com/okta-sdk-java/20.0.1/apidocs/com/okta/sdk/resource/model/UserStatus.html),
and [Google Directory enrollment fields](https://developers.google.com/workspace/admin/directory/reference/rest/v1/users).

GCP organization-policy v2 resource names and fixture constraint names resolve
to the same constraint. Only a recognized relevant constraint with an explicit
unconditional boolean enforcement rule establishes this policy signal's pass.
Conditional, reset and unsupported rule shapes remain unevaluated; unrelated
constraints remain observations. A relevant constraint not set on the project
is evaluated from its effective (inherited) policy. Neither proves the state of
existing resources. See [GCP policy rules](https://docs.cloud.google.com/organization-policy/create-organization-policies).

## Collection and version boundaries

Inventory is an observation. AWS CloudTrail's explicit `multi_region=false`
setting is a finding; the presence of a resource is not a pass. Absence is a
finding only after a successful read: when the CloudTrail read for a region
returns no trail, shadow trails included, the connector emits an account-scoped
`aws.inventory.absent.cloudtrail` row that fails `CIS-AWS-3.1`. When the AWS
Config read returns no customer-managed configuration recorder, an
`aws.inventory.absent.config` row fails `CIS-AWS-3.3`. A failed read stays a
coverage gap and never claims absence. Runtime gateway
blocked/denied/rejected events retain their original status in attributes and
count as observations of enforcement. Okta factor-read errors remain unknown;
a security question alone does not establish independent-factor enrollment.
Pagination exhaustion fails collection rather than silently returning a complete
result. These contracts are fixture-tested; they do not qualify a live provider.

Coverage-gap and absence rows sit on their own assets, never on the asset that
carries a verdict, so a denied read cannot turn a failing verdict into
`not_evaluated`. A source's coverage gap keeps every safeguard that source binds
from passing; a failure still wins.

A provider benchmark is assessed only from its own provider's evidence. The
framework registry declares the accepted evidence sources (`provider_sources`;
CIS AWS accepts `aws` and `aws_config`). For such a requirement, only asset
results from those sources count: GCP or identity-provider evidence on a shared
safeguard can neither pass nor fail a CIS AWS requirement, which stays
`not_evaluated` until AWS evidence is assessed. Cross-framework requirements
(SOC 2, ISO 27001, NIST) keep every source.

A bronze pointer always preserves lineage. `evidence_available` separately records
whether source evidence was supplied, so a missing-evidence rule can fail even
when the raw record remains inspectable. Framework risk scores use the same
per-control aggregate regardless of the detail cap.

Connectors can declare `options.safeguard_bindings`, an object mapping an exact
event type to a list of safeguard IDs. Bindings must match the safeguard's asset
types. For example, an operator may explicitly bind `iam.access_review` to
`SG-IDENTITY-001`. Framework tags alone never create safeguard assertions. Review
this configuration against the source contract; it is not automatic assurance.

Mapping decisions pin the control and mapping definitions. Changes require a new
organization review. Shipped mappings carry their control version, retaining
historical versions where the catalog records them; mismatched versions become
proposed. The `fedramp-moderate` compatibility ID labels the NIST SP 800-53B
Moderate baseline only, without the FedRAMP overlay or an authorization claim.

## Connector verdict boundaries

Jira terminal status alone does not establish remediation. A done-category issue
passes only with an explicit Fixed, Done, or Resolved resolution; cancellation,
duplication, Won't Do, and unknown resolutions remain unevaluated. Transition
activity remains an observation. See [Jira resolutions](https://support.atlassian.com/jira-cloud-administration/docs/what-is-a-resolution-in-jira/).

Snyk evidence never passes on absence alone. A project without issues passes
only when Snyk's last test is inside the configured window and the issue listing
was complete. An open issue that is ignored in Snyk is `not_evaluated`, not a
pass, and an incomplete listing turns every project in that organization into
`not_evaluated` with a coverage gap.

Azure role assignments whose role definitions cannot be resolved remain
unevaluated. The published Owner, Contributor, and User Access Administrator
built-in IDs can identify those privileged roles even when their display names
are absent. See [Azure privileged roles](https://learn.microsoft.com/en-us/azure/role-based-access-control/built-in-roles/privileged).

Kubernetes workload checks report added Linux capabilities outside the
[Pod Security Baseline allowlist](https://kubernetes.io/docs/concepts/security/pod-security-standards/)
for application, init, and ephemeral containers. This is a bounded configuration
check, not a complete Restricted-profile assessment.

S3, Snowflake, and ClickHouse evidence readers preserve an explicit control
mapping instead of adding unrelated defaults. A list of nonempty strings or a
comma/pipe-delimited string is accepted. Empty or malformed explicit mappings
are rejected; default mappings apply only when no mapping field was provided.
Read projections compare timestamps as UTC instants, including offsets and
fractional seconds. SQL posture timestamps use fixed-width microseconds so
text-backed aggregation retains the same ordering. Evaluation v8 regenerates
those projections when older unchanged inputs are evaluated incrementally.
Historical generations retain their original bytes. Missing or invalid dates in
operational display feeds sort oldest; this fallback never establishes freshness.

## Catalog reference corrections

ISO/IEC 42001 management clause 6.1.3 and Annex A.6.1.3 have different obligations.
The clause keeps `ISO42001-6.1.3`; the restored Annex entry is
`ISO42001-A.6.1.3`, proposed and unmapped pending review. Other existing IDs remain
stable. Historical evidence is not relabeled as evidence for the new requirement.

SOC 2 CC6.6 is summarized as protection against threats originating outside the
system; CC7.5 concerns recovery from identified security incidents. Catalog,
reference mappings, and compatibility titles share these short internal summaries
of the [AICPA Trust Services Criteria](https://www.aicpa-cima.com/resources/download/2017-trust-services-criteria-with-revised-points-of-focus-2022).
Correcting a title does not create a new organizational review or certification.
