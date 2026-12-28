import { expect, test, type Page } from "@playwright/test";

const finding = {
  violation_id: "SOC2-CC6.1:evt-1",
  asset_id: "role-1",
  asset_name: "Production admin role",
  asset_owner: "platform",
  source_account_id: "example",
  event_type: "cloud.config",
  severity: "critical",
  controls: "SOC2-CC6.1, ISO27001-A.5.15",
};

const pausedRun = {
  run_id: "run-1",
  workflow_id: "e2e-finding-loop",
  workflow_version: 1,
  actor: "operator@example.test",
  result: "awaiting_approval",
  started_at: "2026-01-01T00:00:00Z",
  finished_at: "2026-01-01T00:00:01Z",
  pending_node_id: "gate",
  node_results: [
    {
      node_id: "retest",
      node_type: "check.task_retests",
      params: {},
      result: "ok",
      output: {
        items: [{ task_id: "a", title: "Fix the audit log" }],
        not_ready: [
          {
            task_id: "b",
            title: "Fix the build role",
            reason: "control must pass all tests",
          },
        ],
        open_task_count: 2,
        ready_count: 1,
        not_ready_count: 1,
        truncated: false,
      },
    },
    {
      node_id: "find",
      node_type: "check.open_findings",
      params: {},
      result: "ok",
      output: {
        items: [finding],
        count: 1,
        new_count: 3,
        truncated: true,
        open_count: 5,
        already_handled_count: 2,
        awaiting_approval_count: 0,
        dismissed_count: 0,
        passed: false,
      },
    },
  ],
};

async function openTemplate(page: Page, name: string) {
  await page.goto("/console/automation/");
  await page
    .getByRole("button", { name: /templates/i })
    .first()
    .click();
  await page.getByRole("button", { name, exact: true }).click();
  await page.getByRole("button", { name: /^Load .*"/ }).click();
}

async function mockSave(page: Page) {
  const saved: { nodes: Record<string, unknown>[] }[] = [];
  await page.route("**/api/v1/workflows", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    const body = route.request().postDataJSON();
    saved.push(body);
    await route.fulfill({
      status: 201,
      json: {
        data: { ...body, workflow_id: "e2e-finding-loop", version: 1 },
      },
    });
  });
  return saved;
}

test("the loop template saves an action that repeats for each finding", async ({
  page,
}) => {
  const saved = await mockSave(page);
  await openTemplate(page, "Findings to fix tasks");
  await page.getByText("Open fix task", { exact: true }).last().click();
  const repeat = page.getByLabel("Repeat for each");
  await expect(repeat).toHaveValue("find");
  await expect(
    page.getByRole("button", { name: "Test action", exact: true }),
  ).toBeDisabled();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect.poll(() => saved.length).toBe(1);
  expect(saved[0].nodes.find((n) => n.id === "task")).toMatchObject({
    node_type: "action.create_task",
    for_each: "find",
  });

  await repeat.selectOption({ label: "Run once" });
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect.poll(() => saved.length).toBe(2);
  expect(saved[1].nodes.find((n) => n.id === "task")).not.toHaveProperty(
    "for_each",
  );
});

test("an approver reads what will happen in words", async ({ page }) => {
  await mockSave(page);
  await page.route("**/api/v1/workflows/*/run", (route) =>
    route.fulfill({ status: 201, json: { data: pausedRun } }),
  );
  await page.route("**/api/v1/auth/whoami*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.data.scopes = [...body.data.scopes, "workflow_run"];
    await route.fulfill({ response, json: body });
  });
  await openTemplate(page, "Findings to fix tasks");
  await page.getByRole("button", { name: "Save & run", exact: true }).click();
  await expect(page.getByText("Run inspector")).toBeVisible();
  await expect(
    page.getByText(finding.asset_name, { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText(/Showing 1 of 3 new findings.*2 already have a task/),
  ).toBeVisible();
  await expect(page.getByText(/fails SOC2-CC6\.1, ISO27001/)).toBeVisible();
  await expect(
    page.getByText("1 task ready to verify · 1 not ready"),
  ).toBeVisible();
  await expect(
    page.getByText("Not ready: control must pass all tests"),
  ).toBeVisible();

  await page.route("**/api/v1/workflows/runs/*/approve", (route) =>
    route.fulfill({
      status: 403,
      json: { detail: "a signed-in person must decide" },
    }),
  );
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText(/^Approval failed:/).first()).toBeVisible();
});
