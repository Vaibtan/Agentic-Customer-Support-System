import { expect, test } from "@playwright/test";

test("home to chat/dashboard navigation works", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Agentic Customer Support" })).toBeVisible();
  await page.getByRole("link", { name: "Open Chat" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
  await page.goto("/");
  await page.getByRole("link", { name: "Open Dashboard" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByRole("heading", { name: "Conversation Dashboard" })).toBeVisible();
});

