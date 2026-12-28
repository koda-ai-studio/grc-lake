import { expect, test, type Page } from "@playwright/test";

interface Asset {
  asset_id: string;
  asset_name?: string;
  asset_type: string;
  source_account_id: string;
  sources: string[];
  graph_node_id: string;
}

async function rows<T>(page: Page, path: string): Promise<T[]> {
  const response = await page.request.get(`${path}?limit=1000`);
  expect(response.ok()).toBeTruthy();
  return (await response.json()).data;
}

const heading = (page: Page) =>
  page.getByRole("heading", { level: 1, name: "Inventory", exact: true });

test("inventory is reachable from the rail and lists every observed asset", async ({
  page,
}) => {
  const assets = await rows<Asset>(page, "/api/v1/assets");
  await page.goto("/console/evidence/");
  await page
    .getByRole("navigation", { name: "Primary" })
    .getByRole("link", { name: "Inventory", exact: true })
    .click();
  await expect(page).toHaveURL(/\/console\/inventory\/$/);
  await expect(heading(page)).toBeVisible();
  await expect(
    page.getByRole("heading", { name: `${assets.length} assets` }),
  ).toBeVisible();
  // Observed assets are not proof of a complete inventory.
  await expect(page.getByText(/Completeness is not established/)).toBeVisible();
  await expect(page.getByRole("table").getByText(/^golden:/)).toHaveCount(0);
});

test("filters narrow the list and survive a reload", async ({ page }) => {
  const assets = await rows<Asset>(page, "/api/v1/assets");
  const repositories = assets.filter((a) => a.asset_type === "repository");
  await page.goto("/console/inventory/");
  await page.getByLabel("Filter by type").selectOption("repository");
  const count = page.getByRole("heading", {
    name: `${repositories.length} assets`,
  });
  await expect(count).toBeVisible();
  await expect(page).toHaveURL(/type=repository/);
  await page.reload();
  await expect(count).toBeVisible();
  await page.getByLabel("Search assets").fill("no-such-asset");
  await expect(
    page.getByText("No assets match the current filters."),
  ).toBeVisible();
});

test("an asset opens to its findings and its own graph node", async ({
  page,
}) => {
  const assets = await rows<Asset>(page, "/api/v1/assets");
  const findings = await rows<{
    violation_id: string;
    asset_id: string;
    source_account_id: string;
  }>(page, "/api/v1/violations");
  const asset = assets.find((a) =>
    findings.some(
      (f) =>
        f.asset_id === a.asset_id &&
        f.source_account_id === a.source_account_id,
    ),
  )!;
  const own = findings.filter(
    (f) =>
      f.asset_id === asset.asset_id &&
      f.source_account_id === asset.source_account_id,
  );
  await page.goto("/console/inventory/");
  await page.getByLabel("Search assets").fill(asset.asset_id);
  await page.getByTestId("row-open").first().click();
  const drawer = page.getByRole("dialog");
  await expect(drawer.getByText(asset.asset_id, { exact: true })).toBeVisible();
  await expect(
    drawer.getByRole("heading", { name: `Open findings (${own.length})` }),
  ).toBeVisible();
  // The asset is in the URL, so the drawer can be shared.
  await page.reload();
  await expect(drawer.getByText(asset.asset_id, { exact: true })).toBeVisible();
  await drawer.getByRole("link", { name: "Investigate in graph" }).click();
  await expect(page).toHaveURL(
    new RegExp(`root=${encodeURIComponent(asset.graph_node_id)}`),
  );
  await expect(
    page.locator(`.react-flow__node[data-id="${asset.graph_node_id}"]`),
  ).toBeVisible();
});

test("a findings outage never reads as an asset with no findings", async ({
  page,
}) => {
  await page.route("**/api/v1/violations**", (route) =>
    route.fulfill({ status: 503, json: { data: null, errors: [] } }),
  );
  await page.goto("/console/inventory/");
  await expect(
    page.getByRole("table").getByText("Unavailable").first(),
  ).toBeVisible({ timeout: 45_000 });
  await expect(page.getByRole("table").getByText("None open")).toHaveCount(0);
});

test("missing owner and sources are shown as gaps", async ({ page }) => {
  await page.route("**/api/v1/assets**", (route) =>
    route.fulfill({
      json: {
        data: [
          {
            asset_id: "legacy-asset",
            asset_type: "service",
            asset_owner: "",
            environment: "",
            risk_score: 0,
            critical_open: 0,
            high_open: 0,
          },
        ],
        meta: { count: 1 },
      },
    }),
  );
  await page.goto("/console/inventory/");
  const table = page.getByRole("table");
  await expect(table.getByText("Unassigned")).toBeVisible();
  await expect(table.getByText("Not recorded").first()).toBeVisible();
});

test("inventory fits a phone without a sideways scroll", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/console/inventory/");
  await expect(page.getByTestId("data-card").first()).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
});
