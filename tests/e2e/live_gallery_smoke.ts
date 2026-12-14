import { chromium } from "playwright";
import { assertEquals, assertMatch } from "jsr:@std/assert";

const enabled = Deno.env.get("NH_RUN_LIVE_E2E") === "1";
const base = (Deno.env.get("NH_E2E_BASE_URL") || "http://127.0.0.1:8766").replace(/\/$/, "");

Deno.test({
  name: "live read-only catalog, branding, and deep-link navigation",
  ignore: !enabled,
  fn: async () => {
    const browser = await chromium.launch({ headless: true, channel: "chromium" });
    try {
      const page = await browser.newPage();
      await page.route("**/*", route => {
        const request = route.request();
        if (request.resourceType() === "image" || request.method() !== "GET") return route.abort();
        return route.continue();
      });
      const assets: number[] = [];
      page.on("response", response => {
        if (response.url().includes("/_nh-local/app/assets/")) assets.push(response.status());
      });
      for (const [path, heading] of [["/search/?q=test", "Search results"], ["/downloads/", "Downloads"], ["/tags/", "Tags"]]) {
        await page.goto(base + path);
        await page.getByRole("heading", { name: heading, exact: true }).waitFor();
        await page.waitForFunction(() => !document.querySelector('[aria-label="Loading catalog"]'));
        assertEquals(await page.getByRole("alert").count(), 0);
      }
      await page.goto(base + "/random/");
      assertMatch(new URL(page.url()).pathname, /\/g\/\d+\/$/);
      await page.getByRole("heading", { level: 1 }).waitFor();
      assertEquals(assets.every(status => status === 200 || status === 304), true);
    } finally {
      await browser.close();
    }
  },
});
