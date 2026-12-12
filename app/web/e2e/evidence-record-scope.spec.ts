import { expect, test } from "@playwright/test";

for (const [account, asset, status] of [
  ["account-a", "shared-asset", "Expired"],
  ["account-b", "shared-asset", "Fresh"],
  ["account-a", "other-asset", "Missing"],
]) {
  test(`graph evidence retains account and freshness for ${account}/${asset}`, async ({
    page,
    request,
  }) => {
    const original = (await (await request.get("/api/v1/evidence")).json())
      .data[0];
    const rows = [
      ["account-a", "shared-asset"],
      ["account-b", "shared-asset"],
      ["account-a", "other-asset"],
    ].map(([tenant_id, asset_id]) => ({
      ...original,
      event_id: "shared-event",
      tenant_id,
      source_account_id: tenant_id,
      asset_id,
      asset_name: `${asset_id} in ${tenant_id}`,
    }));
    await page.route(/\/api\/v1\/evidence\?/, (route) =>
      route.fulfill({
        json: {
          data: rows,
          meta: { count: 3, returned: 3, limit: 500 },
        },
      }),
    );
    await page.route(/\/api\/v1\/evidence\/freshness\?/, (route) =>
      route.fulfill({
        json: {
          data: rows.map((row, i) => ({
            ...row,
            status: ["expired", "fresh", "missing"][i],
            freshness_slo_minutes: 60,
          })),
          meta: { count: 3, returned: 3, limit: 500 },
        },
      }),
    );
    await page.route("**/api/v1/graph/investigation?*", async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      const node = body.data.nodes.find(
        (n: { kind: string }) => n.kind === "evidence_type",
      );
      node.evidence_id = "shared-event";
      node.source_account_id = account;
      node.asset_id = asset;
      body.data.nodes = [node];
      body.data.edges = [];
      await route.fulfill({ response, json: body });
    });
    await page.goto("/console/graph/");
    await page.locator('.react-flow__node[data-id^="evidence:"]').click();
    await page
      .getByRole("link", { name: "Open evidence room", exact: true })
      .click();
    const drawer = page.getByRole("dialog");
    await expect(drawer).toContainText(`${asset} in ${account}`);
    await expect(drawer).toContainText(status);
    await page.reload();
    await expect(page.getByRole("dialog")).toContainText(
      `${asset} in ${account}`,
    );
    await page.goto("/console/evidence/?id=shared-event");
    await expect(page.getByRole("main").getByRole("alert")).toContainText(
      "matches multiple records",
    );
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await page
      .getByRole("row")
      .filter({ hasText: `${asset} in ${account}` })
      .getByRole("button", { name: "Open evidence shared-event", exact: false })
      .click();
    await expect(page.getByRole("dialog")).toContainText(
      `${asset} in ${account}`,
    );
    await expect(page.getByRole("dialog")).toContainText(status);
    await page.reload();
    await expect(page.getByRole("dialog")).toContainText(
      `${asset} in ${account}`,
    );
  });
}
