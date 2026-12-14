import { expect, test } from '@playwright/test';

test('profiles a 30,000-gallery SQLite catalog and reader', async ({ page, request }, testInfo) => {
  await page.addInitScript(() => {
    const observations = { cls: 0 };
    Object.assign(window, { nhProfile: observations });
    new PerformanceObserver(list => {
      for (const entry of list.getEntries()) {
        const shift = entry as PerformanceEntry & { value: number; hadRecentInput: boolean };
        if (!shift.hadRecentInput) observations.cls += shift.value;
      }
    }).observe({ type: 'layout-shift', buffered: true });
  });

  const start = performance.now();
  await page.goto('./downloads/?sort=id');
  const gallery = page.locator('[data-gallery-id]');
  await expect(gallery).toHaveCount(50);
  const visibleMs = performance.now() - start;
  await expect(page.getByText('30,063 galleries')).toBeVisible();

  const requests = await page.evaluate(() => {
    const entries = performance.getEntriesByType('resource') as PerformanceResourceTiming[];
    return {
      total: entries.length + 1,
      api: entries.filter(item => item.name.includes('/_nh-local/api/')).length,
      images: entries.filter(item => item.initiatorType === 'img').length,
      cls: (window as Window & { nhProfile?: { cls: number } }).nhProfile?.cls ?? 0,
    };
  });
  const frameGaps = await page.evaluate(async () => {
    const durations: number[] = [];
    let previous = performance.now();
    for (let frame = 0; frame < 60; frame++) {
      window.scrollBy(0, 48);
      const now = await new Promise<number>(resolve => requestAnimationFrame(resolve));
      if (frame) durations.push(now - previous);
      previous = now;
    }
    return durations;
  });

  const trials = [];
  for (let pageNumber = 200; pageNumber < 212; pageNumber++) {
    const started = performance.now();
    const response = await request.get(`./_nh-local/api/catalog?path=/downloads/search&q=Atlas+specimen&sort=id&page=${pageNumber}`);
    expect(response.ok()).toBeTruthy();
    const data = await response.json();
    expect(data.total).toBe(30000);
    expect(data.items).toHaveLength(50);
    trials.push(performance.now() - started);
  }

  await page.goto('./g/9/1/');
  await expect(page.getByAltText('Page 1', { exact: true })).toBeVisible();
  const turns = [];
  for (let number = 2; number <= 7; number++) {
    const started = performance.now();
    await page.keyboard.press('ArrowRight');
    const image = page.getByAltText('Page ' + number, { exact: true });
    await expect(image).toBeVisible();
    await image.evaluate(async (element: HTMLImageElement) => element.decode());
    turns.push(performance.now() - started);
  }

  function stats(values: number[]) {
    const sorted = [...values].sort((a, b) => a - b);
    const percentile = (p: number) => Math.round(sorted[Math.ceil(values.length * p) - 1] * 10) / 10;
    return { samples: values.length, median: percentile(.5), p95: percentile(.95), max: percentile(1) };
  }

  const profile = { visibleMs: Math.round(visibleMs), requests,
    scrollFramesMs: stats(frameGaps), sqliteSearchMs: stats(trials), readerTurnsMs: stats(turns) };
  console.log(JSON.stringify(profile));
  await testInfo.attach('performance', { body: JSON.stringify(profile, null, 2), contentType: 'application/json' });
});
