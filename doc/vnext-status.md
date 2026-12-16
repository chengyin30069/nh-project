# vNext 進度

| 版本 | 實作與驗證 | Benchmark |
| --- | --- | --- |
| vNext.1 | 快取索引及低水位背景淘汰、CBZ 隨機存取、ZIP_STORED、條件式圖片傳輸。Python 88 通過，Vitest 10 通過，Svelte type check 與 production build 通過。Playwright 9 首輪通過，1 個逾時案例單獨重跑通過。Docker build 及雙埠、前綴、304、重啟 smoke 通過。 | [操作說明](../profiling/README.md)，等待兩台主機的報表。 |
| vNext.2 | 閱讀進度、收藏與框選操作、執行期限額與維護、持久化佇列、Reader 增強。Python 94 通過，Vitest 10 通過，Svelte type check 與 production build 通過。Playwright 原有與新功能案例共 10 通過（修復後重跑 Reader 案例）。Playwright MCP 驗證四種 viewport，Docker 雙埠與重啟 smoke 通過。 | [操作說明](../profiling/README.md)，等待兩台主機的報表。 |
| vNext.3 | FTS5 候選與進階搜尋、inotify 和 polling、HTTPX 連線池與合併快取 miss、同源 SSE 與自適應輪詢。Python 102、Vitest 10、Playwright 12 通過。99 組 vNext.2/vNext.3 結果與排名對照通過。Svelte type check、production build、四種 viewport、Docker 雙埠及重啟 smoke 通過。 | [操作說明](../profiling/README.md)。原版與新版的 mock HTTP fixture smoke 通過，等待兩台主機的三輪 raw report。 |
| vNext.4 | 待兩台主機 profiling 後評估。 | 待執行。 |

```bash
python3 -m unittest discover -s tests -q
cd frontend
pnpm check
pnpm test
pnpm build
pnpm e2e tests/gallery.spec.ts tests/library-management.spec.ts tests/search-events.spec.ts
```

兩台目標主機各執行同一組 `baseline`、`nh-vnext.1`、`nh-vnext.2`、`nh-vnext.3` 比較。效能回歸門檻與 vNext.4 決策等 `results/` 原始報表。
