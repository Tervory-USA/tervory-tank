import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// The quote page is public: no menu, no sign-in. The route reply is replaced here;
// the route itself is covered by tests/quote.test.ts against a real folder.
async function fill(page: Page) {
  await page.goto("/quote");
  await expect(page.getByRole("navigation")).toHaveCount(0);
  await page.getByLabel("Name", { exact: true }).fill("Visitor");
  await page.getByRole("textbox", { name: "Email", exact: true }).fill("visitor@example.invalid");
  await page.getByLabel("Description", { exact: true }).fill("Placeholder product");
}

async function noViolations(page: Page) {
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
}

test("the quote form is labelled and has no violations", async ({ page }) => {
  await page.goto("/quote");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Request a quote");
  for (const label of ["Name", "Email", "Phone", "Company", "Description", "Notes"]) {
    await expect(page.getByRole("textbox", { name: label, exact: true })).toBeVisible();
  }
  await expect(page.getByRole("spinbutton", { name: "Quantity", exact: true })).toHaveValue("1");
  await expect(page.getByRole("radio", { name: "Email" })).toBeChecked();
  await expect(page.getByRole("radio", { name: "Product" })).toBeChecked();
  await noViolations(page);
});

test("items can be added and removed", async ({ page }) => {
  await page.goto("/quote");
  await page.getByRole("button", { name: "Add another item" }).click();
  await expect(page.getByRole("group", { name: "Item 2" })).toBeVisible();
  await page.getByRole("button", { name: "Remove this item" }).first().click();
  await expect(page.getByRole("group", { name: "Item 2" })).toHaveCount(0);
});

test("a phone reply needs a phone number; nothing is sent without one", async ({ page }) => {
  let calls = 0;
  await page.route("**/api/quote", (route) => {
    calls++;
    return route.fulfill({ status: 202, contentType: "application/json", body: '{"ok":true}' });
  });
  await fill(page);
  await page.getByRole("radio", { name: "Phone" }).check();
  await page.getByRole("button", { name: "Send request" }).click();
  expect(calls).toBe(0);
  expect(
    await page
      .getByRole("textbox", { name: "Phone", exact: true })
      .evaluate((input) => (input as HTMLInputElement).validationMessage),
  ).toBe("Enter a phone number so we can reply by phone.");
});

test("sent replaces the form with the confirmation", async ({ page }) => {
  const bodies: unknown[] = [];
  await page.route("**/api/quote", (route) => {
    bodies.push(route.request().postDataJSON());
    return route.fulfill({ status: 202, contentType: "application/json", body: '{"ok":true}' });
  });
  await fill(page);
  await page.getByRole("button", { name: "Send request" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Request sent");
  await expect(page.getByRole("main")).toContainText("Your quote request has been sent");
  await expect(page.getByRole("textbox")).toHaveCount(0);
  expect(bodies).toHaveLength(1);
  expect(bodies[0]).toMatchObject({
    contact: { name: "Visitor", email: "visitor@example.invalid", reply_method: "email" },
    items: [{ type: "product", description: "Placeholder product", quantity: 1 }],
  });
  await noViolations(page);
});

test("a failed send keeps the entries and offers Try again with the same request", async ({
  page,
}) => {
  const ids: string[] = [];
  let status = 503;
  await page.route("**/api/quote", (route) => {
    ids.push((route.request().postDataJSON() as { submission: string }).submission);
    return route.fulfill({
      status,
      contentType: "application/json",
      body: JSON.stringify({ ok: status === 202 }),
    });
  });
  await fill(page);
  await page.getByRole("button", { name: "Send request" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "Your request could not be sent",
  );
  await expect(page.getByLabel("Name", { exact: true })).toHaveValue("Visitor");
  await noViolations(page);
  status = 202;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Request sent");
  expect(ids).toHaveLength(2);
  expect(ids[0]).toBe(ids[1]);
});

test("rate limited asks the shopper to wait", async ({ page }) => {
  await page.route("**/api/quote", (route) =>
    route.fulfill({ status: 429, contentType: "application/json", body: '{"ok":false}' }),
  );
  await fill(page);
  await page.getByRole("button", { name: "Send request" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Please wait a moment");
});
