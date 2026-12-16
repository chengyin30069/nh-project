# vNext 進度

| 版本 | 實作與驗證 | Benchmark |
| --- | --- | --- |
| vNext.1 | 快取索引及低水位背景淘汰、CBZ 隨機存取、ZIP_STORED、條件式圖片傳輸。Python 88 通過，Vitest 10 通過，Svelte type check 與 production build 通過。Playwright 9 首輪通過，1 個逾時案例單獨重跑通過。Docker build 及雙埠、前綴、304、重啟 smoke 通過。 | 雙主機三輪完整。[比較結果](../profiling/evaluation.md) |
| vNext.2 | 閱讀進度、收藏與框選操作、執行期限額與維護、持久化佇列、Reader 增強。Python 94 通過，Vitest 10 通過，Svelte type check 與 production build 通過。Playwright 原有與新功能案例共 10 通過（修復後重跑 Reader 案例）。Playwright MCP 驗證四種 viewport，Docker 雙埠與重啟 smoke 通過。 | 雙主機三輪完整。[比較結果](../profiling/evaluation.md) |
| vNext.3 | FTS5 候選與進階搜尋、inotify 和 polling、HTTPX 連線池與合併快取 miss、同源 SSE 與自適應輪詢。Python 102、Vitest 10、Playwright 12 通過。99 組 vNext.2/vNext.3 結果與排名對照通過。Svelte type check、production build、四種 viewport、Docker 雙埠及重啟 smoke 通過。 | 雙主機三輪完整。詳情及預覽尾延遲待排查。[比較結果](../profiling/evaluation.md) |
| vNext.4 | 保留 Python，暫緩 prototype。 | Go 和 Python 的比較尚未執行，正式遷移門檻未能決策。 |

```bash
python3 -m unittest discover -s tests -q
cd frontend
pnpm check
pnpm test
pnpm build
pnpm e2e tests/gallery.spec.ts tests/library-management.spec.ts tests/search-events.spec.ts
```

下一步以回填完成的穩態資料及預先建立的上游連線做對照，排查 i3 預覽尾延遲。[效能評估與原始報表路徑](../profiling/evaluation.md)
