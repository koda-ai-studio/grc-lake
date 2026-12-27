"""Evidence type normalization for provider-specific connector events."""

from __future__ import annotations

PROVIDER_EVENT_ALIASES: dict[str, tuple[str, ...]] = {
    "intune.device.encryption": ("device.encryption",),
    "jamf.device.encryption": ("device.encryption",),
    "iam.access_review": ("identity.access_review",),
    "monitoring.detection": ("detection.alert",),
    "scanner.dependency": ("vulnerability.finding",),
    "aws.iam.user_access": ("cloud.config", "identity.access_review"),
    "aws.iam.mfa_enrollment": ("cloud.config", "identity.access_review", "identity.mfa_enrollment"),
    "aws.iam.password_policy": ("cloud.config", "configuration.check_result", "identity.access_review"),
    "azure.cloud.policy_assignment": ("cloud.config", "identity.access_review"),
    "azure.cloud.resource": ("cloud.config",),
    "azure.cloud.role_assignment": ("cloud.config", "identity.access_review"),
    "azure.security.assessment": ("cloud.config", "configuration.check_result"),
    "gcp.cloud.asset": ("cloud.config",),
    "gcp.cloud.iam_binding": ("cloud.config", "identity.access_review"),
    "gcp.cloud.org_policy": ("cloud.config", "configuration.check_result", "identity.access_review"),
    "google_workspace.identity.group_membership": ("identity.access_review",),
    "google_workspace.identity.mfa_enrollment": ("identity.access_review", "identity.mfa_enrollment"),
    "google_workspace.identity.user_access": ("identity.access_review",),
    "jira.workflow.ticket": ("remediation.ticket",),
    "jira.workflow.transition": ("remediation.ticket",),
    "ocsf.compliance_finding": ("configuration.check_result",),
    "ocsf.vulnerability_finding": ("vulnerability.finding", "vulnerability.state"),
    "okta.identity.mfa_enrollment": ("identity.access_review", "identity.mfa_enrollment"),
    "okta.identity.mfa_policy": ("identity.access_review",),
    "okta.identity.user_access": ("identity.access_review",),
    "jumpcloud.identity.mfa_enrollment": ("identity.access_review", "identity.mfa_enrollment"),
    "jumpcloud.identity.user_access": ("identity.access_review",),
    "jumpcloud.identity.group_membership": ("identity.access_review",),
    "snyk.issue": ("vulnerability.finding", "vulnerability.state"),
    "snyk.project.test_coverage": ("vulnerability.state",),
    "snowflake.audit.event": ("audit.chain",),
    "snowflake.control.posture": ("cloud.config", "compliance.evidence_bundle"),
    "snowflake.evidence.bundle": ("compliance.evidence_bundle",),
}


def expand_evidence_types(event_type: str) -> list[str]:
    """Return the raw provider event type plus generic GRC Lake aliases."""
    normalized = str(event_type or "").strip()
    if not normalized:
        return []
    return sorted({normalized, *PROVIDER_EVENT_ALIASES.get(normalized, ())})
