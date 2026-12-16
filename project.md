# nh-project 架構與功能說明

NH Library 是使用 CBZ 儲存的本機書庫、上游匿名圖庫瀏覽及下載服務。Python 以兩個 HTTP 監聽埠共用下載佇列、SQLite 索引與快取。Svelte 5 SPA 由 Python 提供正式環境的靜態檔案。

## 1. 模組與執行模型

| 元件 | 職責 |
| --- | --- |
| `frontend/src/app` | Client-side Router、部署前綴、頁面切換 |
| `frontend/src/api` | 型別化 API、可取消請求、短期圖庫查詢快取 |
| `frontend/src/components` 與 `styles/tokens.css` | 共用控制項、導覽、圖庫卡片、Design Tokens |
| `frontend/src/features` | 矩形框選、下載狀態、批次操作、閱讀器偏好 |
| `server/catalog_api.py` | SQLite 查詢與上游 HTML 資料轉接，回傳分頁 JSON |
| `server/nh_server.py` | HTTP 靜態檔案、代理、下載管理、快取、圖片讀取、維護命令 |
| `server/library_db.py` 與 `search.py` | SQLite 索引、metadata、分類、搜尋與背景修補 |
| `firefox-extension/` | 原站下載和刪除按鈕及佇列面板 |

8765 為外掛及 CLI API。8766 為圖庫網站和同源 API。Python HTTP 請求分派至執行緒，另有下載 worker、SQLite 索引器及快取清理器。單本的多張圖由既有 Bash 下載器並行取得，CBZ 建立後以原子改名放進書庫。批次操作與單筆請求共用每本書的鎖與既有工作佇列。

## 2. 圖庫、閱讀和操作

- Discover、Downloads、搜尋、隨機下載和七種分類目錄共用圖庫元件。卡片保留語言旗子、Decensored 標記、縮圖備援及下載控制。搜尋和分類可切換 All galleries 或 Downloaded。冊數滑桿預設一列五本，會依可用寬度調整上限。隨機下載預設五本，可在抽取前調整冊數。
- Queue 與下載狀態由單一同源 SSE 連線更新，無長連線時使用自適應輪詢。維護工作亦使用 SSE 通知。
- 已下載清單每頁 50 本，預設以下載時間遞減排序。搜尋支援相符程度、ID、下載時間，並保留目前查詢及排序於 URL。SQLite 分類目錄支援名稱與冊數排序、名稱或 slug 篩選、每頁 100 筆。
- 本機搜尋涵蓋標題與分類，正規化大小寫、全形字、空格及連字號。每個概念都須命中，明確別名互為替代，雙引號保留片語。FTS5 trigram 產生長詞候選，再由原條件比對。拉丁字詞的拼字容錯僅在無字面命中時啟用。進階搜尋從 Downloads 開啟，支援 AND、OR、NOT 和儲存篩選。別名可放在 `<storage>/.nh-local/search-aliases.yaml`，或以 `NH_SEARCH_ALIASES_FILE` 指定。
- 按 S 或選取面板按鈕切換多選模式。啟用後點封面或拖曳框選可切換選取，網格兩側留白也可開始框選，點標題以新分頁開啟。已下載、執行中、等待中的項目會從下載批次排除，刪除使用一次確認。批次執行後維持多選模式，更新個別卡片並回報成功、略過與失敗，保留失敗的 Gallery ID。本機清單會在刪除後自動補齊。按 S 或 Escape 退出多選模式。
- 詳情共用本機與上游分類連結切換、頁面縮圖、閱讀和下載操作。閱讀器按需讀取 CBZ 成員，也可使用暫存預覽，支援左右方向鍵、圖片左右半邊、頁碼跳轉與下一頁預載。Fit page 顯示整張圖，Original size 可水平和垂直捲動。偏好依部署前綴保存在 localStorage，並同步其他分頁。
- Queue 共用持久化 SQLite 佇列與最近 30 項工作，支援停止與重試。Reading 與 Collections 保留進度、書籤及清單成員。Settings 提供快取及背景維護。

## 3. HTTP 介面

詳細的舊路由及新 API 對照見 [遷移清單](doc/frontend-migration.md)。前端路徑、圖片、舊圖示別名及同源 API 均接受設定的 `base_path`。Python 只有在圖庫頁面路由送出 SPA 入口。編譯後的 JS 與 CSS 使用帶雜湊檔名及 immutable cache，入口本身使用 no-cache。

8765 的 `/health`、`/api/download`、`/api/jobs/{id}`、`/api/queue`、`/api/galleries/status`、`/api/galleries/{id}` 契約沿用。8766 相同下載 API 使用 `/_nh-local/api/`。公開使用者頁與原站隨機轉址保留代理。圖庫主要頁面直接由 Svelte 呈現。

## 4. SQLite 與索引

資料庫位於 `<storage>/.nh-local/library.sqlite3`。

| 表格 | 主要內容與約束 |
| --- | --- |
| `galleries` | 數值 ID 主鍵、media ID、三種標題、封面路徑、downloaded_at、archive mtime/size、metadata complete/pending、source、indexed_at |
| `taxonomies` | `(id,type)` 複合主鍵，`(type,slug)` 唯一，名稱、上游 URL、上游冊數與觀察時間 |
| `gallery_taxonomies` | gallery 與 taxonomy 關聯，複合主鍵去重，保留來源 ID 與原始順序，外鍵連動刪除 |
| `taxonomy_aliases` | 同 type 的上游 ID 對 canonical ID 映射 |
| `gallery_titles_fts` | FTS5 trigram 標題表與維護 triggers；現行綜合搜尋主要使用下列 document/term 表 |
| `gallery_search` | 每本正規化的標題＋分類搜尋文件 |
| `gallery_search_terms` | 依詞長和詞彙索引供拼字候選展開 |
| `gallery_search_fts` | FTS5 trigram，索引正規化搜尋文件 |
| `gallery_normalized_titles` | 正規化的三種標題，供舊搜尋排序使用 |
| `gallery_page_counts` | 背景補建的 CBZ 頁數，對應 archive mtime 和大小 |

初始化包含舊版本增欄與搜尋文件補建，不需另外執行 migration。分類以 slug 合併不同上游 ID；重新索引會更新關聯、移除孤立分類並刷新受分類名稱變更影響的搜尋文件。upsert 保留既有 `downloaded_at`，初次索引使用 CBZ mtime。

metadata 優先從 CBZ 的 `cover_page.html` 解析：支援舊 `window._gallery = JSON.parse(...)` 與 SvelteKit `data-sveltekit-fetched` gallery API envelope；失敗則用 meta title/image 建 pending 記錄。背景索引器依 mtime_ns 和 size 判斷變化、清理遺失 CBZ 的紀錄，另以有界 inotify 事件合併 CBZ 變更，預設每 30 分鐘做 reconciliation。偵測失效時預設每五分鐘用 polling 核對。Pending metadata 分批修補，失敗後退避。

## 5. 儲存與快取

```text
<storage>/
  {id}.cbz                  永久書籍
  {id}/                     尚未打包的下載內容
  .nh-local/
    library.sqlite3         書庫 metadata、閱讀進度、收藏與維護資料
    jobs.sqlite3            持久下載佇列
    search-aliases.yaml     使用者別名
    html/{id}/              詳情 HTML
    metadata/{id}.json      從詳情解析的 metadata
    proxy/                  URL SHA-256 命名的 HTML 與 API 快取
    cache.sqlite3           可重建的快取索引
    extract/{id}/           舊版留下的抽取快取
    preview/{id}/           暫存 metadata／圖片／縮圖
    restore-report.json     還原進度與失敗報告
```

| 設定 | 預設 |
| --- | --- |
| HTML freshness | 900 秒 |
| API freshness | 60 秒 |
| HTML/metadata/proxy 最久未使用時間 | 7 天 |
| HTML/metadata/proxy 合計容量 | 512 MiB |
| 抽取圖片容量 | 5 GiB |
| preview 最久未使用時間 | 24 小時 |
| preview 合計容量 | 2 GiB |
| 背景清理間隔 | 3600 秒 |

HTML 在上游取得失敗時可使用 stale 快取並顯示提示；API 在網路失敗或上游 5xx 時使用既有快取。random 不使用一般 HTML 快取。快取以暫存檔加原子 rename 寫入；清理依最後使用時間，保護目前抽取中的書籍，永不因快取容量移除 CBZ。

書庫圖片以有界的 CBZ manifest 定位，驗證成員及展開上限，僅串流所需圖片。新 CBZ 的圖片使用 ZIP_STORED。快取以增量索引計數，由單一背景 worker 各自淘汰至低水位。CDN 請求輪替設定的媒體伺服器，驗證最終 host、image content type，單原圖上限 100 MiB、縮圖 20 MiB。

## 6. 設定、部署與維護

Python runtime 使用標準庫 HTTP、sqlite3、zipfile、threading 等模組。設定用 PyYAML，上游連線池用 HTTPX，依賴列於 `requirements-server.txt`。SQLite 需支援 FTS5/trigram。現行下載器使用 Bash、wget、aria2c、procps 與標準文字處理工具。

YAML 分為 `auth`、`server`、`paths`、`download`、`cache`，拒絕未知區塊／key。設定檔依 `--config`、`NH_CONFIG_FILE`、repo 根目錄 `config.yaml` 選擇；一般設定優先序為 CLI > 既有環境變數 > YAML > 預設值。YAML paths 相對設定檔目錄解析，支援 `~`。auth 缺少時相容 legacy `cookie.sh`；明確 `--cookie-file` 走既有 shell 載入流程。

預設 API／library 埠為 8765／8766；程式預設 allowed networks 包含 localhost、192.168.50.0/24、172.17.0.0/16、100.64.0.0/10，實際可被 YAML／環境／CLI 覆寫。只有 trusted proxy socket peer 可提供 `X-Forwarded-For`，由右往左剝除可信 hop 後驗證來源。8765 拒絕一般瀏覽器 Origin，允許無 Origin 客戶端與 `moz-extension://`；8766 前端使用同源 API。

`server.Dockerfile` 先以 Node.js 22 LTS 與固定版本的 pnpm 執行凍結依賴安裝、型別檢查及 Vite 編譯，再把 `dist/` 複製到 Alpine 3.23 的 Python runtime。第二階段安裝既有下載依賴，並複製 server、現行下載器，及存在時的 repo 根目錄 `logo.png`。預設使用隨 server 打包的官網 SVG。Compose 掛入唯讀設定及 storage，指定 UID/GID、重啟策略與 healthcheck。更換 logo 後必須重建 server image。原始 `Dockerfile` 是另一路下載器 image，不等同 server image。systemd 範例有固定帳號與工作路徑，部署時需配合環境。

`deploy/` 提供 nginx 與 Copyparty 範例；它被 gitignore 排除，是本機部署參考，不是已追蹤的 server 原始碼。nginx `/nh/` 保留前綴轉發，server 必須設定對應 base path。現場 `/etc/nginx/html/index.html` 已改成相同品牌配色，並以 `/etc/nginx/html/logo.png` 同時顯示頁面 logo 與 favicon；此二檔不在 Git worktree，替換 repo logo 時需另行同步。實際 compose 掛載應以現場檔案為準。

```bash
python3 server/nh_server.py --config config.yaml
python3 server/nh_server.py --config config.yaml --reindex-library
python3 server/nh_server.py --config config.yaml --refresh-gallery 123456
python3 server/nh_server.py --config config.yaml --restore-library-db /path/library.sqlite3
```

還原逐本處理 source DB 的 ID，略過已有 CBZ，保留來源 downloaded_at；新 metadata 不完整時沿用來源 metadata，失敗記入 JSON 後繼續。可中斷重跑，支援 `--restore-report`。維護操作不應與正式 server 同時修改同一書庫。

### Firefox 與歷史工具

Firefox Manifest v2 content script 安裝在原站，background script 依序嘗試設定的三個 LAN/Tailscale API 位址。外掛提供下載／刪除與每秒更新的 queue panel，獨立於本機網站前端，本次不修改其顯示規則。

`download.sh` 從文字檔逐行送 ID 給現行下載器；`folder2cbz.sh` 使用 zip 移動檔案打包。`nh2.sh`、`nh2_old.sh` 為歷史實作，不能視為現行 server 路徑；`test.sh` 是會移動／刪除下載檔案的歷史 benchmark，不是安全的回歸測試入口。

### 已知限制

- 上游 HTML、API、CDN 及 Cloudflare 行為可能改變；cookie 有效性與原站可用性不是本機測試能保證的。
- metadata 索引採最終一致：新檔案或外部移除可能需等背景掃描；pending 記錄缺少分類資訊。
- 本機卡片與詳情有 CBZ 圖片備援。上游瀏覽與預覽依賴上游頁面、API、CDN 和既有快取。

## 7. 測試

測試流程與環境參數見 [README](README.md)。隔離的 Playwright fixture 使用模擬的上游 HTML／metadata、本機合成 CBZ 和 30,000 筆 SQLite 測試資料。測試覆蓋現有書籤、前綴、分頁、搜尋、分類、閱讀器、單筆及批次操作、錯誤、五種 viewport，再另外量測查詢和渲染效能。
