import { expect, test } from '@playwright/test';

test('advanced search can be saved and opened again', async ({ page }) => {
  await page.goto('downloads/search/?advanced=1');
  await page.getByRole('textbox', {name:'Search expression'}).fill('Atlas OR "field notes"');
  await page.getByRole('button', {name:'Apply filters'}).click();
  await expect(page).toHaveURL(/advanced=1/);
  await expect(page.locator('[data-gallery-id]').first()).toBeVisible();
  await page.getByRole('textbox', {name:'Saved search name'}).fill('Field notes');
  await page.getByRole('button', {name:'Save search'}).click();
  const saved = page.getByRole('list', {name:'Saved searches'}).getByRole('link', {name:'Field notes',exact:true});
  await expect(saved).toHaveAttribute('href', /advanced=1/);
  await page.getByRole('textbox', {name:'Search expression'}).fill('pages>=wrong');
  await page.getByRole('button', {name:'Apply filters'}).click();
  await expect(page.getByRole('alert')).toContainText('pages requires a number');
  await saved.click();
  await expect(page.locator('[data-gallery-id]').first()).toBeVisible();
});

test('same-origin events update a second tab and polling works without EventSource', async ({ page, request, browser }) => {
  const stream = page.waitForResponse(response => response.url().endsWith('/_nh-local/api/events') && response.ok());
  await page.goto('queue/');
  await stream;
  await expect(page.getByRole('heading', {name:'Download queue'})).toBeVisible();
  const id = '130001';
  const accepted = await request.post('_nh-local/api/batch/download', {data:{ids:[id]}});
  expect((await accepted.json()).counts.succeeded).toBe(1);
  await expect(page.getByRole('link',{name:'Gallery #' + id})).toBeVisible();

  const context = await browser.newContext({baseURL:'http://127.0.0.1:18866/nh/'});
  await context.addInitScript(() => Object.defineProperty(window, 'EventSource', {value:undefined}));
  const fallback = await context.newPage();
  const response = fallback.waitForResponse(result => result.url().includes('/_nh-local/api/queue?logs=0'));
  await fallback.goto('queue/');
  expect((await response).status()).toBe(200);
  await expect(fallback.getByRole('link',{name:'Gallery #' + id})).toBeVisible();
  await context.close();
});

test('completed batch appears in open Downloads and local artist pages', async ({ page, context, request }) => {
  const ids = ['140001', '140002'];
  const artist = await context.newPage();
  const watches = [page, artist].map(tab =>
    tab.waitForResponse(response => response.url().endsWith('/_nh-local/api/events') && response.ok()));
  await Promise.all([page.goto('downloads/'), artist.goto('downloads/artist/alice/')]);
  await Promise.all(watches);
  await expect(page.locator('[data-gallery-id]').first()).toBeVisible();
  await expect(artist.locator('[data-gallery-id]').first()).toBeVisible();

  const response = await request.post('_nh-local/api/batch/download', {data: {ids}});
  expect((await response.json()).counts.succeeded).toBe(2);

  for (const id of ids) {
    const selector = '[data-gallery-id="' + id + '"]';
    await expect(page.locator(selector)).toBeVisible();
    await expect(artist.locator(selector)).toBeVisible();
  }
});
