import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

const cards = (page: Page) => page.locator('[data-gallery-id]');
const card = (page: Page, id: string) => page.locator(`[data-gallery-id="${id}"]`);
const menu = (page: Page) => page.getByRole('region', { name: 'Batch actions' });

async function drag(page: Page, from: string, to: string) {
  if (!await menu(page).isVisible()) await page.keyboard.press('s');
  await card(page, from).scrollIntoViewIfNeeded();
  const start = await card(page, from).boundingBox();
  const end = await card(page, to).boundingBox();
  if (!start || !end) throw new Error('Missing card bounds');
  await page.mouse.move(start.x + start.width / 2, start.y + 30);
  await page.mouse.down();
  await page.mouse.move(end.x + end.width / 2, end.y + 100, { steps: 10 });
  await page.mouse.up();
  await expect(menu(page)).toBeVisible();
}

test('catalog navigation, deep links, search, taxonomy and large pagination', async ({ page }) => {
  await page.goto('./');
  await expect(page.getByRole('heading', { name: 'Discover' })).toBeVisible();
  await expect(cards(page)).toHaveCount(42);
  await expect(card(page, '9').getByRole('img', { name: 'English', exact: true })).toBeVisible();
  await expect(card(page, '100').getByRole('img', { name: 'Japanese', exact: true })).toBeVisible();
  await page.getByRole('link', { name: 'Downloads', exact: true }).click();
  await expect(page.getByText('30,063 galleries')).toBeVisible();
  await expect(cards(page)).toHaveCount(50);
  await page.getByRole('combobox', { name: 'Sort', exact: true }).selectOption('id');
  await expect(cards(page).first()).toHaveAttribute('data-gallery-id', '59999');
  await page.getByRole('link', { name: 'Next page', exact: true }).click();
  await expect(page).toHaveURL(/page=2/);
  await expect(cards(page).first()).toHaveAttribute('data-gallery-id', '59949');
  await page.getByRole('spinbutton', { name: 'Page number' }).fill('600');
  await page.getByRole('button', { name: 'Go', exact: true }).click();
  await expect(page.getByText('Page 600 of 602')).toBeVisible();

  const search = page.getByRole('searchbox', { name: 'Search galleries' });
  await search.fill('Atlas specimen 59990');
  await expect(page.getByRole('heading', { name: 'Search results' })).toBeVisible();
  await expect(cards(page)).toHaveCount(1);
  await page.getByText('Classifications', { exact: true }).click();
  await page.getByRole('link', { name: 'Artists', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Artists' })).toBeVisible();
  await page.getByRole('searchbox', { name: 'Find a classification' }).fill('Ali');
  await expect(page).toHaveURL(/q=Ali/);
  await page.getByRole('link', { name: /Alice/ }).click();
  await expect(page.getByRole('heading', { name: 'Alice' })).toBeVisible();
  await expect(page).toHaveURL(/downloads\/artist\/alice/);
  await page.getByRole('link', { name: 'All galleries', exact: true }).click();
  await expect(page).toHaveURL(/\/nh\/artist\/alice/);

  await page.goto('./downloads/g/9/?bookmarked=1');
  await expect(page).toHaveURL(/\/nh\/g\/9\/\?bookmarked=1/);
  await expect(page.getByRole('heading', { name: 'Moss Atlas' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Read locally' })).toBeVisible();
  await page.getByRole('combobox', { name: 'Classification scope' }).selectOption('remote');
  await expect(page.locator('dd').getByRole('link', { name: 'Alice 782' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('combobox', { name: 'Classification scope' })).toHaveValue('remote');
  await page.getByRole('button', { name: 'Show related galleries' }).click();
  await expect(cards(page)).toHaveCount(3);
  await expect(card(page, '1080').getByRole('link')).toHaveText('Cabin in the Cloud Forest · 1080');
  await expect(card(page, '1080').getByRole('img', { name: 'English', exact: true })).toBeVisible();
  await expect.poll(() => card(page, '1080').locator('img').evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0);
  await drag(page, '1080', '1082');
  await menu(page).getByRole('button', { name: 'Download items (3)' }).click();
  await expect(card(page, '1082').getByText('Downloaded', { exact: true })).toBeVisible({ timeout: 10000 });
  await drag(page, '1080', '1082');
  await menu(page).getByRole('button', { name: 'Delete downloaded (3)' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Delete 3 galleries' }).click();
  await expect(page.getByRole('status').filter({ hasText: '3 deleted · 0 skipped · 0 failed' })).toBeVisible();
});

test('reader supports jump bounds, original size, keyboard, image halves and remote preview', async ({ page }) => {
  await page.goto('./g/9/1/');
  const image = page.getByAltText('Page 1', { exact: true });
  await expect(image).toBeVisible();
  const fitted = await image.boundingBox();
  expect(fitted?.height).toBeLessThan(900);
  await page.getByRole('combobox', { name: 'Reader size' }).selectOption('original');
  await expect.poll(async () => (await image.boundingBox())?.height).toBeGreaterThan(1000);
  await page.locator('.stage').evaluate(element => { element.scrollLeft = 130; });
  const visibleImage = await image.boundingBox();
  if (!visibleImage) throw new Error('Missing original image');
  await page.mouse.click(Math.max(20, visibleImage.x + 40), visibleImage.y + 30);
  await expect(page).toHaveURL(/\/g\/9\/$/);
  await page.getByRole('link', { name: 'Read locally' }).click();
  await expect(page.getByRole('combobox', { name: 'Reader size' })).toHaveValue('original');
  await page.getByRole('combobox', { name: 'Reader size' }).selectOption('fit');
  await page.getByRole('spinbutton', { name: 'Reader page number' }).fill('999');
  await page.getByRole('button', { name: 'Go', exact: true }).click();
  await expect(page).toHaveURL(/\/g\/9\/1\//);
  await page.getByRole('spinbutton', { name: 'Reader page number' }).fill('5');
  await page.getByRole('button', { name: 'Go', exact: true }).click();
  await expect(page.getByAltText('Page 5')).toBeVisible();
  await page.locator('.stage').click({ position: { x: 2, y: 2 } });
  for (const number of [6, 7, 8]) {
    await page.keyboard.press('ArrowRight');
    await expect(page.getByAltText('Page ' + number)).toBeVisible();
  }
  await page.keyboard.press('ArrowRight');
  await expect(page).toHaveURL(/\/g\/9\/$/);

  await page.goto('./g/1088/1/');
  await expect(page.getByText('Temporary preview')).toBeVisible();
  await expect(page.getByAltText('Page 1')).toBeVisible();
  const picture = await page.getByAltText('Page 1').boundingBox();
  if (!picture) throw new Error('Missing preview');
  await page.mouse.click(picture.x + picture.width * .8, picture.y + 25);
  await expect(page.getByAltText('Page 2')).toBeVisible();
});

test('normal clicks, selection tabs, reverse marquee and auto-scroll', async ({ page, context }) => {
  await page.goto('./search/');
  await expect(cards(page)).toHaveCount(36);
  const link = card(page, '9').getByRole('link');
  await link.click();
  await expect(page).toHaveURL(/\/g\/9\//);
  await page.goBack();
  await expect(page).toHaveURL(/\/nh\/search\//);
  await expect(cards(page)).toHaveCount(36);
  await page.bringToFront();
  const [opened] = await Promise.all([
    context.waitForEvent('page'),
    link.click({ modifiers: ['Control'] }),
  ]);
  await expect(opened).toHaveURL(/\/nh\/g\/9\//, { timeout: 15000 });
  await opened.close();
  await page.bringToFront();
  await drag(page, '1001', '9');
  await expect(menu(page).getByText('5 selected', { exact: true })).toBeVisible();
  await drag(page, '1002', '1003');
  await expect(menu(page).getByText('7 selected', { exact: true })).toBeVisible();
  await expect(card(page, '9')).toHaveAttribute('data-selected', 'true');
  await expect(card(page, '1003')).toHaveAttribute('data-selected', 'true');
  await page.keyboard.press('Escape');
  await expect(menu(page)).not.toBeVisible();
  await expect(page.locator('[data-selected="true"]')).toHaveCount(0);
  await page.keyboard.press('s');
  const cover = card(page, '9').getByRole('button', { name: 'Select Moss Atlas', exact: true });
  await cover.click();
  await expect(cover).toHaveAttribute('aria-pressed', 'true');
  await expect(menu(page).getByText('1 selected', { exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/nh\/search\//);
  const newTab = page.waitForEvent('popup');
  await link.click();
  const selectionTab = await newTab;
  await selectionTab.waitForURL(/\/nh\/g\/9\//, { waitUntil: 'commit', timeout: 15000 });
  await selectionTab.close();
  await page.bringToFront();
  await expect(page).toHaveURL(/\/nh\/search\//);
  await expect(cover).toHaveAttribute('aria-pressed', 'true');
  await cover.click();
  await expect(menu(page).getByText('0 selected', { exact: true })).toBeVisible();

  await cover.focus();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('button', { name: 'Select galleries' })).toBeFocused();
  await page.keyboard.press('s');

  const from = await card(page, '9').boundingBox();
  if (!from) throw new Error('Missing start card');
  await page.mouse.move(from.x + from.width / 2, from.y + 60);
  await page.mouse.down();
  await page.mouse.move(1370, 895, { steps: 12 });
  await expect.poll(async () => page.evaluate(() => window.scrollY)).toBeGreaterThan(560);
  await page.mouse.up();
  await expect(menu(page)).toBeVisible();
  expect(await page.locator('[data-selected="true"]').count()).toBeGreaterThan(10);
  expect(await page.evaluate(() => window.getSelection()?.toString())).toBe('');
  const menuBounds = await menu(page).boundingBox();
  expect((menuBounds?.y ?? 900) + (menuBounds?.height ?? 0)).toBeLessThanOrEqual(900);
  await page.keyboard.press('Escape');
});

test('marquee starts from both gutters and toggles only cards inside the current rectangle', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.goto('./search/');
  await expect(cards(page)).toHaveCount(36);
  await page.keyboard.press('s');
  for (const id of ['9', '1001']) await card(page, id).getByRole('button', { name: /^Select / }).click();

  const middle = await card(page, '101').boundingBox();
  const last = await card(page, '1001').boundingBox();
  if (!middle || !last) throw new Error('Missing card bounds');
  const y = middle.y + 30;
  const selectedIds = () => page.locator('[data-selected="true"]').evaluateAll(elements => elements.map(element => element.getAttribute('data-gallery-id')));
  const rightGutter = await page.evaluate(() => document.documentElement.clientWidth - 4);

  await page.mouse.move(4, y);
  await page.mouse.down();
  await page.mouse.move(last.x + last.width / 2, y + 60, { steps: 10 });
  await expect.poll(selectedIds).toEqual(['100', '101', '1000']);
  await page.mouse.move(middle.x + middle.width / 2, y + 60, { steps: 5 });
  await page.mouse.up();
  await expect.poll(selectedIds).toEqual(['100', '101', '1001']);

  await page.mouse.move(rightGutter, y);
  await page.mouse.down();
  await page.mouse.move(middle.x + middle.width / 2, y + 60, { steps: 10 });
  await page.mouse.up();
  await expect.poll(selectedIds).toEqual(['100', '1000']);
});

test('mixed selections, queued downloads, one confirmation, and a partial delete failure', async ({ page }) => {
  await page.goto('./search/');
  await expect(cards(page)).toHaveCount(36);
  await drag(page, '9', '1001');
  await expect(menu(page).getByText('5 selected', { exact: true })).toBeVisible();
  await menu(page).getByRole('button', { name: 'Download items (2)' }).click();
  await expect(page.getByRole('status').filter({ hasText: '2 queued · 0 skipped · 0 failed' })).toBeVisible();
  await expect(menu(page).getByText('0 selected', { exact: true })).toBeVisible();
  await expect(card(page, '1000').getByText('Downloaded', { exact: true })).toBeVisible({ timeout: 10000 });

  await drag(page, '9', '101');
  await menu(page).getByRole('button', { name: 'Delete downloaded (3)' }).click();
  const confirmation = page.getByRole('dialog');
  await expect(confirmation.getByRole('heading', { name: 'Delete 3 galleries?' })).toBeVisible();
  await expect(confirmation.getByRole('button', { name: 'Cancel' })).toBeFocused();
  await confirmation.getByRole('button', { name: 'Cancel' }).click();
  await expect(menu(page).getByRole('button', { name: 'Delete downloaded (3)' })).toBeFocused();
  await expect(card(page, '9').getByText('Downloaded', { exact: true })).toBeVisible();
  await menu(page).getByRole('button', { name: 'Delete downloaded (3)' }).click();
  await confirmation.getByRole('button', { name: 'Delete 3 galleries' }).click();
  await expect(page.getByRole('alert').filter({ hasText: '2 deleted · 0 skipped · 1 failed (#101)' })).toBeVisible();
  await expect(menu(page).getByText('0 selected', { exact: true })).toBeVisible();
  await expect(card(page, '9').getByRole('button', { name: 'Download Moss Atlas' })).toBeEnabled();
  await expect(card(page, '101').getByText('Downloaded', { exact: true })).toBeVisible();

  await card(page, '1004').getByRole('button', { name: /^Download / }).click();
  await expect(card(page, '1004').getByText('Downloaded', { exact: true })).toBeVisible({ timeout: 10000 });
  await card(page, '1004').getByRole('button', { name: /^Delete / }).click();
  await confirmation.getByRole('button', { name: 'Delete gallery', exact: true }).click();
  await expect(card(page, '1004').getByRole('button', { name: /^Download / })).toBeEnabled();

  await page.getByRole('link', { name: /^Download queue/ }).first().click();
  await expect(page.getByRole('heading', { name: 'Download queue' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Gallery #1000' })).toBeVisible();
});

test('local batch deletion fills vacancies without leaving selection mode', async ({ page, request }) => {
  const ids = ['60000', '60001'];
  const batch = await request.post('./_nh-local/api/batch/download', { data: { ids } });
  expect((await batch.json()).counts.succeeded).toBe(2);
  await expect.poll(async () => {
    const response = await request.post('./_nh-local/api/galleries/status', { data: { ids } });
    const { galleries } = await response.json();
    return ids.every(id => galleries[id]?.downloaded);
  }).toBe(true);

  await page.goto('./downloads/?sort=id');
  await expect(cards(page)).toHaveCount(50);
  await expect(cards(page).last()).toHaveAttribute('data-gallery-id', '59952');
  await drag(page, '60001', '60000');
  await menu(page).getByRole('button', { name: 'Delete downloaded (2)' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Delete 2 galleries' }).click();
  await expect(cards(page).first()).toHaveAttribute('data-gallery-id', '59999');
  await expect(cards(page).last()).toHaveAttribute('data-gallery-id', '59950');
  await expect(cards(page)).toHaveCount(50);
  await expect(page.getByText('30,063 galleries')).toBeVisible();
  await expect(menu(page).getByText('0 selected', { exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/downloads\/\?sort=id$/);
});

test('handles server errors and cancels stale search results', async ({ page }) => {
  await page.goto('./search/?q=error');
  await expect(page.getByRole('alert')).toContainText('Catalog data is unavailable');
  const search = page.getByRole('searchbox', { name: 'Search galleries' });
  await search.fill('slow');
  await search.press('Enter');
  await search.fill('Moss Atlas');
  await search.press('Enter');
  await expect(page).toHaveURL(/q=Moss\+Atlas/);
  await expect(card(page, '9')).toBeVisible();
  await expect(page.getByRole('alert')).toHaveCount(0);
});

test('grid, detail and mobile navigation fit the requested viewports', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  for (const [width, height] of [[1920, 1080], [1440, 900], [1280, 720], [768, 1024], [390, 844]]) {
    await page.setViewportSize({ width, height });
    await page.goto('./downloads/');
    await expect(cards(page)).toHaveCount(50);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    const rect = await cards(page).first().boundingBox();
    expect(rect?.y).toBeLessThan(height);
    await page.goto('./g/101/');
    await expect(page.getByRole('heading', { level: 1 })).toContainText('Almanac');
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  }
  await page.getByRole('link', { name: 'Settings' }).click();
  await expect(page.getByRole('heading', { name: 'Settings' })).toBeVisible();
  await page.getByRole('combobox', { name: 'Default page size' }).selectOption('original');
  await page.getByLabel('Cookie', { exact: true }).fill('synthetic=fixture');
  await page.getByLabel('User-Agent', { exact: true }).fill('Fixture Browser');
  await page.getByRole('button', { name: 'Save headers' }).click();
  await expect(page.getByRole('status')).toContainText('New requests will use these headers');
  await expect(page.getByLabel('Cookie', { exact: true })).toHaveValue('');
  expect(errors).toEqual([]);
});

test('upstream directories, cover density, full titles, and configurable random draws', async ({ page }) => {
  await page.goto('./tags/');
  await expect(page.getByRole('link', { name: 'Field notes 782' })).toBeVisible();
  await page.getByRole('combobox', { name: 'Sort', exact: true }).selectOption('name');
  await expect(page.getByRole('link', { name: 'Field notes 782' })).toBeVisible();
  await page.getByText('Classifications', { exact: true }).click();
  await page.getByRole('link', { name: 'Artists', exact: true }).click();
  await expect(page.getByRole('link', { name: 'Alice 782' })).toBeVisible();

  await page.goto('./search/');
  const slider = page.getByRole('slider', { name: 'Covers per row' });
  const columns = () => page.locator('.gallery-list .grid').first().evaluate(node => getComputedStyle(node).gridTemplateColumns.split(' ').length);
  await expect.poll(columns).toBe(5);
  await slider.press('ArrowLeft');
  await expect.poll(columns).toBe(4);
  await page.reload();
  await expect.poll(columns).toBe(4);
  const longTitle = card(page, '101').locator('.name');
  expect(await longTitle.evaluate(element => element.scrollHeight <= element.clientHeight)).toBe(true);
  await expect(card(page, '1000').getByText('Decensored')).toBeVisible();
  await expect(card(page, '1002').getByRole('button', { name: /^Download / })).toHaveClass(/primary/);
  await expect(card(page, '101').getByRole('button', { name: /^Delete / })).toHaveClass(/danger/);
  await expect(page.getByRole('link', { name: 'Community', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Info', exact: true })).toHaveCount(0);

  await page.getByRole('link', { name: 'Random downloads', exact: true }).click();
  await expect(cards(page)).toHaveCount(5);
  const count = page.getByRole('slider', { name: 'Random galleries' });
  await count.press('ArrowRight');
  await count.press('ArrowRight');
  await page.getByRole('button', { name: 'Shuffle', exact: true }).click();
  await expect(cards(page)).toHaveCount(7);
  await expect(page).toHaveURL(/limit=7$/);

  await page.goto('./g/101/');
  await expect(page.getByRole('heading', { name: 'Page previews', exact: true })).toBeVisible();
  const previewColumns = await page.locator('.preview-grid').evaluate(element => getComputedStyle(element).gridTemplateColumns.split(' ').length);
  expect(previewColumns).toBe(5);
});
