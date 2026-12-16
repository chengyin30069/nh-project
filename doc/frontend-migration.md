# 前端遷移、API 與驗證

## 路由清單

| 既有入口 | 新版處理方式 |
| --- | --- |
| `/`、`/search/`、`/{type}/{slug}/`、七種分類目錄 | Svelte 上游圖庫，沿用原站查詢與分頁。Python 從上游清單擷取卡片、分類及分頁資料。 |
| `/downloads/`、`/downloads/search/`、`/downloads/random/`、`/downloads/{type}/{slug}/`、`/downloads/{directory}/` | Svelte 本機圖庫，直接使用既有 SQLite 搜尋及分頁。 |
| `/g/{id}/`、`/g/{id}/{page}/`、舊 `/downloads/g/…` | Svelte 詳情與讀取器、既有媒體快取與舊路由 302 轉址。 |
| `/random/` | 使用原站隨機轉址，再進入本機詳情。 |
| 公開使用者頁 | 沿用唯讀代理。 |
| `/media/`、`/preview-media/`、`/preview-thumbnail/`、`/catalog-thumbnail/`、舊圖示網址 | 沿用媒體和品牌資源。 |
| 8765 下載、狀態、jobs、queue、delete、health | 沿用 Firefox Extension 與外部 client 的 API。 |
| `/api/v2/` 與 `/_nh-local/api/` | 保留代理與同源 API，新增下表的資源。 |
| Metadata 修補、還原、重建索引 | 沿用 Python 命令和 YAML 設定。 |

`/queue/` 提供下載工作和日誌，`/settings/` 可設定同一部署前綴的預設閱讀器尺寸。

## 同源 API

所有路徑均位於 `{base_path}/_nh-local/api` 之下。圖庫 API 以 JSON 傳回資料或 `{"error":"訊息"}`。ID 為字串。

| 方法與相對路徑 | 輸入和回應 |
| --- | --- |
| `GET /catalog` | `path`、`q`、`sort`、`page`。隨機下載另接受 `limit`（預設 5，上限 50）。回傳 `items`、`entries`、`page`、`pages`、`total` 與上游快取狀態。卡片包含下載狀態。上游沒有總筆數時為 `null`。 |
| `GET /catalog/g/{id}` | 詳情、分類、本機與上游計數、媒體頁碼及狀態。 |
| `GET /catalog/g/{id}/related` | 上游相關圖庫與下載狀態。 |
| `GET /catalog/g/{id}/{page}` | 目前與下一張圖、可讀頁碼及預覽模式。 |
| `POST /batch/download` | `{"ids":["9","100"]}`。略過已下載或有進行中工作者，其他交給既有佇列。 |
| `POST /batch/delete` | 同樣的 ID 陣列。逐筆確認 CBZ 存在且沒有進行中的工作，再執行刪除。 |
| `POST /settings/upstream` | 同源 JSON 更新 `cookie` 或 `user_agent`。回傳 `{"ok":true}`，更新只在目前伺服器程序有效。 |

每筆 batch 最多 100 個 ID。回應包含 `counts.succeeded`、`counts.skipped`、
`counts.failed` 和 `results`。每項結果包含 `id`、`outcome`、`error` 與目前
`state`。下載的 `succeeded` 表示工作已接受，最終結果由既有 queue 提供。
上游分類目錄使用原站 API 的冊數或名稱排序，名稱篩選套用在目前分頁。已下載分類的篩選、排序與分頁由 SQLite 完成。

## 重現測量

先執行 `pnpm build`，再於 `frontend/` 執行
`pnpm e2e tests/performance.spec.ts`。測試服務使用臨時 CBZ、模擬上游及 30,000 筆資料，
透過 Playwright Chromium 取得 50 筆分頁、量測捲動的影格間隔與圖片可解碼前的翻頁時間。
下表為本次 localhost 測試。查詢含 HTTP 往返，時間以毫秒計。

| 項目 | 樣本 | 中位數 | p95 |
| --- | ---: | ---: | ---: |
| 30,000 筆 SQLite 本機搜尋，取第 200–211 頁 | 12 | 25.4 ms | 38.8 ms |
| 50 張卡片的連續捲動影格間隔 | 59 | 16.7 ms | 16.8 ms |
| 連續閱讀器翻頁與圖片解碼 | 6 | 56.5 ms | 85.7 ms |

合成大量資料的已下載清單在 415 ms 出現首批卡片。該次觀測含 HTML 的 7 個請求，
其中 2 個為 API。多筆合成資料共用縮圖 URL。用不同合成縮圖另行擷取頁面時，
1440 × 900 的首頁共 48 個請求，詳情 17 個，閱讀器 9 個，分類目錄 6 個。
Playwright MCP 在 1920 × 1080、1440 × 900、1280 × 720、768 × 1024 和 390 × 844 的
初始載入觀測中取得 CLS 0，並檢查版面寬度、瀏覽器錯誤及失敗請求。

主 JS 為 116.71 kB，主 CSS 為 17.35 kB。兩者合計 134.06 kB，Vite gzip
合計約 46 kB。詳情、閱讀器、下載佇列、設定另用動態載入的資源。

在有設定好上游連線的服務上，可以另外執行唯讀 smoke test。
這個選用測試使用指定的 base URL，並且攔截圖片與非 GET 請求。

```bash
NH_RUN_LIVE_E2E=1 NH_E2E_BASE_URL=http://127.0.0.1:8766/nh deno task e2e:live
```
