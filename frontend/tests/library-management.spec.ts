import { expect, test } from '@playwright/test';

test('reading progress, bookmarks, collections, and storage controls', async ({ page, request }) => {
  const id = '130000';
  const accepted = await request.post('_nh-local/api/batch/download', {data:{ids:[id]}});
  expect((await accepted.json()).counts.succeeded).toBe(1);
  await expect.poll(async () => (await (await request.get('_nh-local/api/galleries/' + id)).json()).downloaded).toBe(true);
  await page.goto('g/' + id + '/3/');
  await expect(page.getByRole('img', {name:'Page 3', exact:true})).toBeVisible();
  await page.getByRole('button', {name:'Bookmark', exact:true}).click();
  await expect(page.getByRole('button', {name:'Remove bookmark'})).toBeVisible();
  await expect.poll(async () => (await (await request.get('_nh-local/api/reading/' + id)).json()).progress?.last_page).toBe('3');
  await page.getByRole('link', {name:'Gallery', exact:true}).click();
  await expect(page.getByRole('link', {name:'Continue reading'})).toHaveAttribute('href', '/nh/g/' + id + '/3/');
  const preview = page.getByRole('link', {name:'Read page 1', exact:true}).locator('img');
  await expect(preview).toHaveAttribute('src', new RegExp(`/nh/local-thumbnail/${id}/1\\.png\\?v=`));
  await expect.poll(() => preview.evaluate(img => (img as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);

  await page.goto('collections/');
  await page.getByRole('textbox', {name:'Collection name'}).fill('Field notebook');
  await page.getByRole('button', {name:'Create collection'}).click();
  await expect(page.getByRole('link', {name:'Field notebook'})).toBeVisible();
  await page.goto('g/' + id + '/');
  await page.getByRole('button', {name:'Collections', exact:true}).click();
  await page.getByLabel('Choose a collection').selectOption({label:'Field notebook'});
  await page.getByRole('button', {name:'Add', exact:true}).click();
  await expect(page.getByText('Added to collection.')).toBeVisible();

  await page.goto('collections/');
  await page.getByRole('link', {name:'Field notebook'}).click();
  await expect(page.locator('main a[href="/nh/g/' + id + '/"]')).toBeVisible();
  await page.getByRole('button', {name:'Delete collection'}).click();
  const collectionDialog = page.getByRole('dialog');
  await expect(collectionDialog.getByRole('button', {name:'Cancel'})).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(collectionDialog).not.toBeVisible();
  await expect(page.getByRole('button', {name:'Delete collection'})).toBeFocused();

  await page.route('**/_nh-local/api/storage', async route => {
    const response = await route.fetch();
    const storage = await response.json();
    await route.fulfill({response, json: {...storage, available_bytes: 2 * 1024 ** 4,
      database_bytes: 512 * 1024, library_bytes: 8 * 1024 ** 3}});
  }, {times: 1});
  await page.goto('settings/');
  await expect(page.getByRole('heading', {name:'Storage & performance'})).toBeVisible();
  await expect(page.getByText('2 TiB', {exact:true})).toBeVisible();
  await expect(page.getByText('512 KiB', {exact:true})).toBeVisible();
  await expect(page.getByText(/galleries · 8 GiB/)).toBeVisible();
  await page.getByRole('button', {name:'Low Resource Mode'}).click();
  await expect(page.getByLabel('Download connections')).toHaveValue('8');
  await page.goto('reading/');
  await expect(page.locator('main a[href="/nh/g/' + id + '/3/"]')).toBeVisible();
  for (const [width,height] of [[1920,1080],[1280,720],[768,1024],[390,844]]) {
    await page.setViewportSize({width,height});
    for (const path of ['reading/', 'collections/', 'settings/', 'g/' + id + '/3/']) {
      await page.goto(path);
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    }
  }
  await page.goto('reading/');
  await page.getByRole('button', {name:'Clear history'}).click();
  await expect(page.getByRole('dialog').getByRole('button', {name:'Cancel'})).toBeFocused();
  await page.getByRole('dialog').getByRole('button', {name:'Clear history'}).click();
  await expect(page.getByText('No reading activity')).toBeVisible();
  const removed = await request.post('_nh-local/api/batch/delete', {data:{ids:[id]}});
  expect((await removed.json()).counts.succeeded).toBe(1);
});
