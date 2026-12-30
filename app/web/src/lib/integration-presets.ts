export type IntegrationPreset = {
  connectorId: string;
  title: string;
  authLabel: string;
  badges: string[];
  summary: string;
  providerSetup: string;
  trustOpsInput: string;
  advancedTitle: string;
  advancedDetails: string[];
};

const PRESETS: Record<string, IntegrationPreset> = {
  "aws-posture": {
    connectorId: "aws-posture",
    title: "AWS account",
    authLabel: "STS assume-role",
    badges: ["STS", "No long-lived keys"],
    summary:
      "Deploy the customer-owned AWS role, then save the account target. GRC Lake verifies STS assume-role after deployment.",
    providerSetup:
      "CloudFormation, Terraform, or StackSets creates a read-only IAM role in the target account.",
    trustOpsInput: "Account ID for the default role, or a full Role ARN.",
    advancedTitle: "AWS account scope",
    advancedDetails: [
      "One active AWS account role is configured per workspace; changing the target replaces that connection.",
      "Role deployment across an organization does not register member accounts or schedule collection for them.",
    ],
  },
  "gcp-posture": {
    connectorId: "gcp-posture",
    title: "GCP project",
    authLabel: "Workload identity federation",
    badges: ["Workload identity federation", "No long-lived keys"],
    summary:
      "Apply the read-only Terraform reader identity in your GCP project, then enter the project ID to stage the connector.",
    providerSetup:
      "Terraform grants Cloud Asset and IAM read permissions to the GRC Lake workload identity.",
    trustOpsInput: "Project ID for the target project.",
    advancedTitle: "Folder or organization rollout",
    advancedDetails: [
      "Apply the same reader module across projects from Terraform or your platform workspace.",
      "GRC Lake probes the configured project before sync lands IAM and asset posture evidence.",
      "Optional service-account inventory also needs iam.serviceAccounts.list and the IAM API. Project-role bindings retain their conditions; effective permissions and last use are not collected.",
    ],
  },
  "azure-posture": {
    connectorId: "azure-posture",
    title: "Azure subscription",
    authLabel: "Reader role",
    badges: ["Reader role", "No secrets stored"],
    summary:
      "Grant Reader to the GRC Lake Entra app or workload identity, then confirm the subscription. Scheduled sync uses fresh Azure tokens; no passwords are stored.",
    providerSetup:
      "Azure Cloud Shell grants Reader at subscription or management-group scope.",
    trustOpsInput:
      "Subscription ID printed by setup or returned after admin consent.",
    advancedTitle: "Management-group rollout",
    advancedDetails: [
      "Use management-group scope when the same GRC Lake identity should read many subscriptions.",
      "No Azure password or client secret is stored in GRC Lake.",
    ],
  },
  "entra-identity": {
    connectorId: "entra-identity",
    title: "Entra machine identities",
    authLabel: "Graph read-only permission",
    badges: ["Application.Read.All", "Metadata only"],
    summary:
      "Read service principals, managed identities, and application credential-expiry metadata in your Entra tenant.",
    providerSetup:
      "An Entra administrator grants Application.Read.All admin consent to your app registration. Azure subscription Reader access does not grant this directory permission.",
    trustOpsInput:
      "Entra tenant ID and your app registration's credential reference.",
    advancedTitle: "Evidence boundaries",
    advancedDetails: [
      "Credential values are excluded from evidence. Expiry is metadata, not a last-use observation or a passing control.",
      "Uncollected owners, permissions and usage remain unknown; denied listings appear as coverage gaps.",
    ],
  },
  "intune-devices": {
    connectorId: "intune-devices",
    title: "Intune devices",
    authLabel: "Graph read-only permission",
    badges: ["DeviceManagementManagedDevices.Read.All", "No long-lived keys"],
    summary:
      "Grant the GRC Lake Entra app or managed identity the Graph application permission DeviceManagementManagedDevices.Read.All, then confirm the tenant. Sync reads encryption, compliance, and jailbreak state only.",
    providerSetup:
      "An Entra admin grants admin consent for DeviceManagementManagedDevices.Read.All on the GRC Lake app registration.",
    trustOpsInput: "Microsoft Entra tenant ID.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Device ID and name, user principal name, OS and version, ownership, encryption, compliance, and jailbreak state.",
      "Hardware identifiers (IMEI, serial, MAC), phone numbers, and admin notes are never requested.",
    ],
  },
  "bamboohr-personnel": {
    connectorId: "bamboohr-personnel",
    title: "BambooHR employees",
    authLabel: "Dedicated read-only user",
    badges: ["Minimal HR fields", "Secret reference only"],
    summary:
      "Create a BambooHR user whose access level can view only employment fields, store its API key as a secret, then enter the company domain. Sync reads status, hire and termination dates, department, and manager.",
    providerSetup:
      "A BambooHR admin creates a dedicated user with a custom access level limited to the employment fields, then generates its API key.",
    trustOpsInput: "Company domain and the API key secret reference.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Employee ID and number, work email, employment status, hire and termination dates, department, and manager ID.",
      "Names, dates of birth, government IDs, compensation, addresses, and personal contact details are never requested.",
    ],
  },
  "rippling-personnel": {
    connectorId: "rippling-personnel",
    title: "Rippling workers",
    authLabel: "workers.read token",
    badges: ["workers.read only", "Secret reference only"],
    summary:
      "Create a Rippling API token limited to the workers.read scope and store it as a secret. Sync keeps worker status, start and end dates, department, and manager; every other field is discarded before anything is stored.",
    providerSetup:
      "A Rippling admin creates an API token with only the workers.read scope.",
    trustOpsInput: "The API token secret reference.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Worker ID and number, work email, status, start and end dates, department ID, and manager ID.",
      "Date of birth, gender, compensation, personal email, and all other worker fields are never stored.",
    ],
  },
  "workday-personnel": {
    connectorId: "workday-personnel",
    title: "Workday employment report",
    authLabel: "Integration system user",
    badges: ["RaaS report", "Secret reference only"],
    summary:
      "Build a Workday custom report with the GRC Lake column contract, share it with a read-only integration system user, and enter its JSON URL. Only the contract columns are stored.",
    providerSetup:
      "A Workday admin creates the custom report, enables it as a web service, and grants the integration system user view access.",
    trustOpsInput:
      "Report JSON URL, integration system user, and its password secret reference.",
    advancedTitle: "Report column contract",
    advancedDetails: [
      "Employee_ID, Work_Email, Worker_Status, Hire_Date, Termination_Date, Department, Manager_ID.",
      "Any other report column is ignored and never stored.",
    ],
  },
  "training-completion": {
    connectorId: "training-completion",
    title: "Training completion export",
    authLabel: "Local export path",
    badges: ["CSV or JSON", "No provider credentials"],
    summary:
      "Schedule your LMS or training platform to export assignments and completions with the GRC Lake column contract, then point this connector at the file or directory. Results are joined to HR personnel when an HR connector is enabled.",
    providerSetup:
      "A training admin schedules a recurring export (CSV or JSON) into the directory GRC Lake may read.",
    trustOpsInput:
      "Absolute path of the export file or directory under the allowed local root.",
    advancedTitle: "Export column contract",
    advancedDetails: [
      "person_email or employee_id, course_id, course_name, assigned_at, due_at, completed_at, status, score, required.",
      "Any other column is ignored and never stored. Malformed or empty exports fail the sync.",
    ],
  },
  "jamf-devices": {
    connectorId: "jamf-devices",
    title: "Jamf Pro devices",
    authLabel: "API client (read-only role)",
    badges: ["Read Computers", "Read Mobile Devices", "Secret reference only"],
    summary:
      "Create a Jamf Pro API role with only Read Computers and Read Mobile Devices, assign it to an API client, store the client secret, then enter the Jamf Pro URL and client ID. Sync reads encryption, OS version, passcode, firewall, and check-in state.",
    providerSetup:
      "A Jamf Pro admin creates the API role and API client under Settings > System > API roles and clients, enables the client, and generates its secret.",
    trustOpsInput:
      "Jamf Pro URL, API client ID, and the client secret reference.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Device ID and name, platform, OS version, FileVault or data-protection state, firewall, passcode compliance, managed and check-in state, and the assigned user's email.",
      "IP addresses, serial numbers, usernames, real names, phone numbers, recovery keys, and locations are dropped before anything is stored.",
    ],
  },
  "crowdstrike-falcon": {
    connectorId: "crowdstrike-falcon",
    title: "CrowdStrike Falcon",
    authLabel: "API client (read scopes)",
    badges: ["Hosts: Read", "Prevention policies: Read", "Alerts: Read"],
    summary:
      "Create a Falcon API client with the Hosts, Prevention policies, and Alerts read scopes, store its secret, then enter the cloud and client ID. Sync reads sensor coverage, prevention policy status, and unresolved alert counts.",
    providerSetup:
      "A Falcon administrator creates an API client with only the three read scopes.",
    trustOpsInput:
      "Falcon cloud, API client ID, and the client secret reference.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Host ID and name, platform, OS and sensor version, last seen, reduced functionality mode, and prevention policy; unresolved alert counts by severity for the last 30 days.",
      "MAC and IP addresses, serial numbers, user names, and alert details beyond status and severity are never stored.",
    ],
  },
  "cloudflare-zones": {
    connectorId: "cloudflare-zones",
    title: "Cloudflare zone security",
    authLabel: "Read-only API token",
    badges: ["Zone Read", "Zone Settings Read", "Zone WAF Read", "DNS Read"],
    summary:
      "Read TLS, HTTPS, HSTS, DNSSEC and managed WAF deployment configuration for visible zones.",
    providerSetup:
      "Create a token limited to the required zones with Zone Read, Zone Settings Read, Zone WAF Read and DNS Read permissions.",
    trustOpsInput: "The environment variable holding the token.",
    advancedTitle: "Assessment limits",
    advancedDetails: [
      "Unreadable or unknown configuration is a collection gap. No live qualification is claimed.",
      "WAF deployment is observational: rule expressions, overrides and account-level rules are not evaluated. Existing CCF contracts remain not evaluated.",
    ],
  },
  "jumpcloud-identity": {
    connectorId: "jumpcloud-identity",
    title: "JumpCloud identity",
    authLabel: "Read-only administrator key",
    badges: ["users.readonly", "groups.readonly"],
    summary:
      "Collect account state, TOTP/WebAuthn enrollment, administrator roles and user-group memberships.",
    providerSetup:
      "Use a read-only administrator API key scoped to the intended organization, with users.readonly and groups.readonly access.",
    trustOpsInput:
      "API key reference, organization ID and region (us, eu or in).",
    advancedTitle: "Assessment limits",
    advancedDetails: [
      "Suspended and staged users are excluded from the active MFA population. Missing or contradictory state is a gap.",
      "Enrollment is not proof of MFA enforcement. Roles and memberships are observations, not completed access reviews. Existing CCF contracts remain not evaluated.",
    ],
  },
  "pagerduty-incidents": {
    connectorId: "pagerduty-incidents",
    title: "PagerDuty incident response",
    authLabel: "Read-only REST API key",
    badges: ["Incidents", "Services", "On-calls", "Read-only"],
    summary:
      "Collect retained incidents, response timestamps, escalation-policy references and current on-call coverage.",
    providerSetup:
      "Create a REST API key with read-only access to incidents, services and on-calls.",
    trustOpsInput: "API token reference and a stable account label.",
    advancedTitle: "Assessment limits",
    advancedDetails: [
      "Unresolved incidents older than the configured threshold are open. Missing policies, logs or on-call data are gaps.",
      "Resolution and current on-call coverage are observations, not proof of containment, root cause or historical SLA compliance. Existing CCF contracts remain not evaluated.",
    ],
  },
  "snyk-vulnerabilities": {
    connectorId: "snyk-vulnerabilities",
    title: "Snyk vulnerabilities",
    authLabel: "Read-only API token",
    badges: ["View Organization", "View Project", "Read-only"],
    summary:
      "Create a read-only Snyk token, store it as a secret reference, then pick the Snyk region. Sync reads organizations, projects, and their open-source, container, and code vulnerability issues.",
    providerSetup:
      "A Snyk group administrator creates a Group Viewer service account, or a user whose role can only view organizations and projects.",
    trustOpsInput: "Snyk region and the API token reference.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Per active project: name, type, origin, last test time, and issue counts. Per vulnerability issue: severity, status, ignore flag, problem and CVE IDs, fixability, risk score, and created and resolved times.",
      "A project passes only when Snyk tested it within the configured window (7 days by default). Ignored issues and untested projects never pass.",
      "Issue descriptions, code flows, and dependency coordinates are never stored. License, IaC, cloud, and secrets issues are counted, not evaluated.",
    ],
  },
  "kubernetes-cluster": {
    connectorId: "kubernetes-cluster",
    title: "Kubernetes cluster",
    authLabel: "Read-only ClusterRole",
    badges: ["get/list only", "No Secret access"],
    summary:
      "Bind a dedicated service account to a get/list-only ClusterRole, then name the cluster. Sync reads RBAC bindings, pod security settings, network policies, image sources, API server audit flags where visible, GPU workloads, and LoadBalancer, NodePort, and KServe endpoint exposure. Works with CoreWeave and Nebius managed Kubernetes.",
    providerSetup:
      "A cluster admin applies the grc-lake-config-reader ClusterRole and binding (docs/CONNECTORS.md), then issues a kubeconfig for that identity or runs GRC Lake in-cluster.",
    trustOpsInput:
      "Cluster name, optional kubeconfig context and path reference, optional allowed registries.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Binding subjects, workload security settings, image references, names of Secret-backed env vars, NetworkPolicy counts, audit flag presence, GPU and InfiniBand requests, Service types and ports, and whether load balancer addresses are public.",
      "Secrets, env values, container arguments, IP addresses, labels, and annotations are never stored. Selectors and labels are read only to match Services to GPU workloads and to detect KServe cluster-local visibility.",
    ],
  },
  "lambda-cloud": {
    connectorId: "lambda-cloud",
    title: "Lambda Cloud",
    authLabel: "API key reference",
    badges: ["GET only", "Paced to 1 request/s"],
    summary:
      "Store a Lambda Cloud API key as a secret reference. Sync reads instances, the global and attached firewall rulesets, SSH keys, and API key metadata to judge inbound exposure and access hygiene.",
    providerSetup:
      "Create an API key in the Lambda Cloud console for a dedicated identity. Lambda keys are not scoped, so keep the key for GRC Lake only; without API-key read permission, key hygiene is recorded as a coverage gap.",
    trustOpsInput:
      "Name of the environment variable or secret file holding the API key.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Instance ID, name, status, region, instance type and GPU, image family, attached firewall rulesets, SSH key names and algorithms, whether a public IP and Jupyter URL exist, and API key expiry, last use, and owning identity ID.",
      "Jupyter tokens, IP addresses, host names, tags, rule descriptions, public key material, and person names are never stored.",
    ],
  },
  "databricks-evidence-lake": {
    connectorId: "databricks-evidence-lake",
    title: "Databricks evidence lake",
    authLabel: "Service principal (OAuth M2M)",
    badges: ["Unity Catalog SELECT only", "Short-lived tokens"],
    summary:
      "Run the Unity Catalog bootstrap to create the four GRC Lake evidence views, grant a service principal CAN USE on one SQL warehouse and SELECT on the views, then enter the workspace, warehouse, and schema.",
    providerSetup:
      "deploy/databricks/bootstrap_poc.sql creates the views over system.access.audit and the read grants; a workspace admin grants CAN USE on the SQL warehouse.",
    trustOpsInput:
      "Workspace host, SQL warehouse ID, catalog, schema, and the service principal's application ID and secret reference.",
    advancedTitle: "How reads work",
    advancedDetails: [
      "Reads use the SQL Statement Execution API; no driver or SDK is installed.",
      "OAuth tokens last one hour and are minted per sync; nothing is written to the workspace.",
    ],
  },
  "bigquery-evidence-lake": {
    connectorId: "bigquery-evidence-lake",
    title: "BigQuery evidence lake (preview)",
    authLabel: "Workload identity / ADC",
    badges: ["Read-only queries", "Bytes-billed cap"],
    summary:
      "Read security tables you already keep in BigQuery. Grant the runtime identity BigQuery Job User on the query project and Data Viewer on the dataset, then supply a mapping through the API or CLI.",
    providerSetup:
      "Attach a service account (or workload identity) with roles/bigquery.jobUser on the query project and roles/bigquery.dataViewer on the source dataset.",
    trustOpsInput:
      "Query project ID, optional default dataset and location, and a mapping (a preset such as ocsf/api_activity or your own spec).",
    advancedTitle: "How reads work",
    advancedDetails: [
      "Each mapping runs one parameterized SELECT; values are bound as query parameters.",
      "Every query sets maximum_bytes_billed, so an oversized scan fails instead of running.",
    ],
  },
  "postgres-evidence-db": {
    connectorId: "postgres-evidence-db",
    title: "PostgreSQL evidence database (preview)",
    authLabel: "Read-only database role",
    badges: ["Read-only queries", "Verified TLS"],
    summary:
      "Read evidence from PostgreSQL tables or views you already keep. Create a dedicated role with SELECT on them, then supply a mapping through the API or CLI.",
    providerSetup:
      "Create a login role with CONNECT on the database, USAGE on the schema and SELECT on the mapped tables or views.",
    trustOpsInput:
      "Host, database, role name, a password reference, and a mapping (a preset such as ocsf/authentication or your own spec).",
    advancedTitle: "How reads work",
    advancedDetails: [
      "Each mapping runs one parameterized SELECT in a read-only transaction with a statement timeout.",
      "The server certificate and host name are verified; a private CA is named by reference.",
      "If a row-level security policy would hide rows from the role, the read fails instead of returning part of the table.",
    ],
  },
  "iceberg-parquet-lake": {
    connectorId: "iceberg-parquet-lake",
    title: "Iceberg / Parquet lake (preview)",
    authLabel: "Read-only IAM role or catalog token",
    badges: ["Read-only scans", "OCSF presets"],
    summary:
      "Point GRC Lake at the Iceberg tables or Parquet data you already run. For Amazon Security Lake, choose Glue and the region; the OCSF presets map CloudTrail and Security Hub tables to evidence.",
    providerSetup:
      "Grant a read-only role glue:GetDatabase and glue:GetTable on the lake database plus s3:GetObject and s3:ListBucket on the data prefix, or create a read-only client in your REST catalog, such as Polaris.",
    trustOpsInput:
      "Source type, region or catalog URI, optional role ARN or client ID and secret reference, and, for sources other than Security Lake, a mapping supplied through the API or CLI.",
    advancedTitle: "How reads work",
    advancedDetails: [
      "Filters and the watermark are pushed into Iceberg or Parquet scans; nothing is written to the lake.",
      "The first sync reads a recent window; later syncs continue from the watermark with a lookback for late data.",
    ],
  },
  "snowflake-evidence-lake": {
    connectorId: "snowflake-evidence-lake",
    title: "Snowflake evidence lake",
    authLabel: "Key-pair or OAuth reference",
    badges: ["Key-pair or OAuth reference", "Secret reference only"],
    summary:
      "Connect a read-only Snowflake service identity, discover visible objects, then select the evidence views.",
    providerSetup:
      "Create a service user and role with USAGE plus SELECT on the evidence database, schema, and views.",
    trustOpsInput:
      "Account, service user, and secret reference for a mounted key-pair or OAuth token.",
    advancedTitle: "Evidence view mapping",
    advancedDetails: [
      "Discovery shows only objects visible to the read-only role.",
      "Advanced view names stay collapsed unless the warehouse schema is custom.",
    ],
  },
  "okta-identity": {
    connectorId: "okta-identity",
    title: "Okta identity",
    authLabel: "Okta API token reference",
    badges: ["Okta API token reference", "Read-only authority"],
    summary:
      "Read users, factors, and MFA policy evidence, with optional non-human identity metadata.",
    providerSetup:
      "Create an API token from an administrator with the required user, factor, and policy read permissions.",
    trustOpsInput: "Okta org URL and the runtime secret reference name.",
    advancedTitle: "System Log option",
    advancedDetails: [
      "Use Okta System Log as a separate event-stream connector when login events are needed.",
      "GRC Lake stores the reference name, not the token value.",
      "Optional non-human identity collection also needs application and API-token metadata read authority.",
    ],
  },
  "okta-system-log": {
    connectorId: "okta-system-log",
    title: "Okta System Log",
    authLabel: "Okta API token reference",
    badges: ["Okta API token reference", "Event stream"],
    summary:
      "Use a scoped Okta token reference to read authentication and session events.",
    providerSetup: "Grant okta.logs.read to a service token in Okta.",
    trustOpsInput: "Okta org URL and the runtime secret reference name.",
    advancedTitle: "Event freshness",
    advancedDetails: [
      "System Log has a shorter freshness SLO than identity posture.",
      "Keep the token read-only and rotate it in your secret manager.",
    ],
  },
  "identity-provider": {
    connectorId: "identity-provider",
    title: "Entra identity",
    authLabel: "Entra app or workload identity",
    badges: ["Entra app or workload identity", "Read-only directory"],
    summary:
      "Use provider-native OAuth client credentials or workload identity to read users, groups, assignments, and access reviews.",
    providerSetup:
      "Register an Entra application or managed identity with read-only Graph permissions.",
    trustOpsInput:
      "Tenant, client identity, and secret or federated credential reference.",
    advancedTitle: "SSO provider preset",
    advancedDetails: [
      "Use the same preset pattern for Okta, Entra, and Google Workspace identity sources.",
      "Human console SSO is separate from read-only evidence collection.",
    ],
  },
  "google-workspace-identity": {
    connectorId: "google-workspace-identity",
    title: "Google Workspace identity",
    authLabel: "Google Workspace OAuth reference",
    badges: ["Google Workspace OAuth reference", "Read-only directory"],
    summary:
      "Use a mounted OAuth token reference to read Workspace users, groups, and MFA posture.",
    providerSetup:
      "Authorize read-only Admin SDK Directory scopes for a service identity.",
    trustOpsInput:
      "Workspace customer ID, plus either a runtime OAuth token reference or the refresh token, client ID, and client secret for unattended sync.",
    advancedTitle: "Directory scopes",
    advancedDetails: [
      "Use directory.users.readonly, directory.groups.readonly, and directory.user.security.readonly.",
      "GRC Lake stores the reference name, not the token value.",
      "Unattended sync needs all three refresh fields; GRC Lake mints access tokens on demand and never persists them.",
    ],
  },
  "kandji-devices": {
    connectorId: "kandji-devices",
    title: "Kandji Devices",
    authLabel: "Read-only API token",
    badges: ["Read-only", "Preview"],
    summary:
      "Collects Mac encryption, firewall, management and configured policy checks.",
    providerSetup:
      "In Settings → Access, grant read access to device listing, details, parameters and Prism Application Firewall.",
    trustOpsInput:
      "Tenant subdomain, region, token reference and optional screen-lock / OS-policy parameter IDs.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Mac posture older than 30 days is not evaluated. Screen-lock and OS checks use explicitly configured policy parameter IDs.",
      "Denied, incomplete or empty reads are recorded as collection gaps, never as a pass.",
    ],
  },
  "bitbucket-repos": {
    connectorId: "bitbucket-repos",
    title: "Bitbucket Repositories",
    authLabel: "Workspace access token",
    badges: ["Read-only collector", "Preview"],
    summary:
      "Repository visibility and default-branch approval, push and deletion restrictions.",
    providerSetup:
      "Create a workspace access token with Repository Read and Admin. Bitbucket requires Admin even to read branch restrictions; collection uses GET only.",
    trustOpsInput: "Workspace slug and access token secret reference.",
    advancedTitle: "What is assessed",
    advancedDetails: [
      "Change approval requires approvals, enforced merge checks, no force pushes/deletion and no direct-push exceptions.",
      "Overlapping rules, branching-model matchers and denied reads remain not evaluated. Visibility is observed, not a compliance verdict.",
    ],
  },
  "defender-endpoint": {
    connectorId: "defender-endpoint",
    title: "Microsoft Defender for Endpoint",
    authLabel: "Read-only API token",
    badges: ["Read-only", "Preview"],
    summary:
      "Collect device onboarding, antivirus versions and unresolved alerts.",
    providerSetup:
      "Use an Entra application token with Machine.Read.All and Alert.Read.All.",
    trustOpsInput: "API token reference.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Healthy, recent device inventory is observed evidence; stale or missing health is not evaluated.",
      "Denied, incomplete or empty reads are recorded as collection gaps, never as a pass.",
    ],
  },
  "sentinelone-endpoint": {
    connectorId: "sentinelone-endpoint",
    title: "SentinelOne Endpoint",
    authLabel: "Read-only API token",
    badges: ["Read-only", "Preview"],
    summary: "Collect agent protection modes and unresolved threats.",
    providerSetup:
      "Create a read-only service user with Agents and Threats read access.",
    trustOpsInput: "API token reference.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Detect-only protection and unresolved threats remain open; unknown or stale activity is not evaluated.",
      "Denied, incomplete or empty reads are recorded as collection gaps, never as a pass.",
    ],
  },
  "datadog-monitoring": {
    connectorId: "datadog-monitoring",
    title: "Datadog Monitoring",
    authLabel: "Read-only API token",
    badges: ["Read-only", "Preview"],
    summary:
      "Collect log retention, monitor readiness and security signal observations.",
    providerSetup:
      "Create an API key and an application key with the listed read-only scopes.",
    trustOpsInput: "API token reference.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Muted monitors and missing notification targets remain open. Audit-event availability does not prove current Audit Trail enablement.",
      "Denied, incomplete or empty reads are recorded as collection gaps, never as a pass.",
    ],
  },
  "servicenow-operations": {
    connectorId: "servicenow-operations",
    title: "ServiceNow Changes and Incidents",
    authLabel: "Read-only API token",
    badges: ["Read-only", "Preview"],
    summary:
      "Collect change approval timing and incident target/resolution evidence.",
    providerSetup:
      "Use an OAuth integration user with read-only access to change_request and incident.",
    trustOpsInput: "API token reference.",
    advancedTitle: "What is collected",
    advancedDetails: [
      "Implemented changes without prior approval and overdue unresolved incidents remain open. Missing fields remain unknown.",
      "Denied, incomplete or empty reads are recorded as collection gaps, never as a pass.",
    ],
  },
};

export function getIntegrationPreset(
  connectorId: string,
): IntegrationPreset | null {
  return PRESETS[connectorId] ?? null;
}
