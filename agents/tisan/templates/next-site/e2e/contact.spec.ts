import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

test("contact form is labelled", async ({ page }) => {
  await page.goto("/contact");
  await expect(page.getByLabel("Name")).toBeVisible();
  await expect(page.getByLabel("Email")).toBeVisible();
  await expect(page.getByLabel("Message")).toBeVisible();
});

// Figma page 17 states. The route reply is replaced; the route itself is covered by
// tests/acceptance/tisan_contact.cjs against a real enquiry folder.
async function submit(page: Page, status: number, body: object) {
  let calls = 0;
  await page.route("**/api/contact", (route) => {
    calls++;
    return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
  });
  await page.goto("/contact");
  await page.getByLabel("Name", { exact: true }).fill("Visitor");
  await page.getByLabel("Email", { exact: true }).fill("visitor@example.invalid");
  await page.getByLabel("Message", { exact: true }).fill("My enquiry");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect.poll(() => calls).toBeGreaterThan(0);
}

async function words(page: Page) {
  return (await page.getByRole("main").innerText()).split("\n").filter((line) => line.trim());
}

async function noViolations(page: Page) {
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
}

test("sent shows only the approved confirmation", async ({ page }) => {
  await submit(page, 202, { ok: true });
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Your message is sent");
  expect(await words(page)).toEqual([
    "Your message is sent",
    "Thank you. We'll reply as soon as we can.",
  ]);
  await expect(page.getByRole("button")).toHaveCount(0);
  await noViolations(page);
});

test("an acknowledgement without ok:true is not shown as sent", async ({ page }) => {
  await submit(page, 202, { ok: false });
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Your message wasn't sent");
});

test("save failed keeps the message and offers Try again", async ({ page }) => {
  await submit(page, 503, { ok: false });
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Your message wasn't sent");
  expect(await words(page)).toEqual([
    "Your message wasn't sent",
    "Please try again.",
    "Name",
    "Email",
    "Message",
    "Try again",
  ]);
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("My enquiry");
  await page.unroute("**/api/contact");
  let replayed = "";
  await page.route("**/api/contact", (route) => {
    replayed = route.request().postData() || "";
    return route.fulfill({ status: 202, contentType: "application/json", body: '{"ok":true}' });
  });
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Your message is sent");
  expect(new URLSearchParams(replayed).get("message")).toBe("My enquiry");
  await noViolations(page);
});

test("rate limited asks the visitor to wait and keeps Send", async ({ page }) => {
  await submit(page, 429, { ok: false });
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Please wait a moment");
  expect(await words(page)).toEqual([
    "Please wait a moment",
    "Too many messages were sent from here. Try again in a few minutes.",
    "Name",
    "Email",
    "Message",
    "Send",
  ]);
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("My enquiry");
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeEnabled();
  await noViolations(page);
});
