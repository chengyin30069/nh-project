# Server YAML、Docker 與圖庫重建

## YAML 設定

複製範例並限制檔案權限：

```bash
cp config.example.yaml config.yaml
chmod 600 config.yaml
```

將原本 `cookie.sh` 的 `NH_COOKIE`、`NH_USER_AGENT` 值填入 `auth.cookie` 與
`auth.user_agent`。Cookie 應使用引號包住；`config.yaml` 已被 `.gitignore` 排除。

若錯誤提到 `latin-1` 或 `U+2026`，請從瀏覽器開發者工具的 Network 面板複製同一筆
原站成功請求中的完整 `Cookie` 和 `User-Agent` 值。標頭預覽可能用 `…` 縮寫長字串。
將完整值存回 YAML 後，以 `docker compose up -d --force-recreate nh-server` 重新掛載設定。

服務執行時，可在 Settings 的 **Upstream connection** 更新 Cookie 或 User-Agent。
空白欄位沿用目前的值。儲存後會套用到新的上游請求與下載工作。表單更新只存於伺服器
程序記憶體，重啟會載回 YAML 或環境變數設定。

設定優先序為：命令列或既有 `NH_*` 環境變數、YAML、程式預設。若沒有 YAML auth，程式仍會讀取專案根目錄的
`cookie.sh`，因此原本的直接執行方式不會失效。

Arch Linux 的直接執行模式需要 YAML 套件：

```bash
sudo pacman -S --needed python-yaml
python3 server/nh_server.py --config config.yaml
```

也可在 Python virtual environment 安裝 `requirements-server.txt`。

## Docker server

Docker image 不會 COPY `config.yaml` 或 `cookie.sh`。Compose 將主機的設定檔唯讀掛入容器，並把
`~/nh` 掛到相同的絕對路徑，因此同一份 `config.yaml` 可供直接執行與容器使用。

先停止直接執行的 systemd 服務，避免兩個 process 同時使用相同埠與 SQLite：

```bash
sudo systemctl stop nh-downloader.service
docker compose up --build -d nh-server
docker compose ps
docker compose logs -f nh-server
```

Compose 發布主機的 `8765`、`8766` 到 Docker bridge。bridge subnet 每次重建可能改變，因此 server 會把
`server.trusted_proxies` 中的連線端視為 reverse proxy，從 `X-Forwarded-For` 由右至左剝除可信代理後，
再以最初的用戶 IP 對 `allowed_networks` 驗證。建議設定如下：

```yaml
server:
  allowed_networks:
    - "192.168.50.0/24"
    - "100.64.0.0/10"
  trusted_proxies:
    - "127.0.0.1/32"
    - "172.16.0.0/12"  # Docker 的 private bridge 範圍，不受單次 subnet 影響
```

nginx 的對應 location 必須傳入標準 header：

```nginx
location / {
    proxy_pass http://127.0.0.1:8766;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

不要把一般用戶網段放進 `trusted_proxies`；不可信連線送來的 `X-Forwarded-For` 會被忽略。

若主機使用者不是 UID/GID 1000，啟動時指定：

```bash
NH_UID=$(id -u) NH_GID=$(id -g) docker compose up --build -d nh-server
```

切回直接執行：

```bash
docker compose down
sudo systemctl start nh-downloader.service
```

## 只靠 library.sqlite3 重建圖庫

重建命令會讀取舊資料庫中的所有 gallery ID，依序重新下載；目標已有 CBZ 時不重抓。已下架、Cloudflare
阻擋或其他下載失敗會寫入報告並繼續下一本。成功項目使用新下載取得的 metadata，但恢復舊資料庫的
`downloaded_at`；若新 metadata 不完整，會沿用舊資料庫的標題與 taxonomy。

直接執行：

```bash
python3 server/nh_server.py --config config.yaml \
  --restore-library-db /path/to/old/library.sqlite3
```

Docker 執行；來源資料庫必須使用絕對路徑並唯讀掛載：

```bash
docker compose run --rm \
  -v /absolute/path/library.sqlite3:/restore/library.sqlite3:ro \
  nh-server --config /app/config.yaml \
  --restore-library-db /restore/library.sqlite3
```

預設報告寫到目標 `~/nh/.nh-local/restore-report.json`，包含 `downloaded`、`already_present` 和帶錯誤原因的
`failed`。重建可安全中斷後重跑：已存在的 CBZ 會略過，舊下載時間仍會重新套用。也可用
`--restore-report /path/report.json` 指定報告位置。

執行重建時不要同時啟動正式 server，避免兩個 process 同時修改同一個圖庫資料庫。

## 前端建置與開發

`server.Dockerfile` 的第一階段使用 Node.js 22 LTS 和 pnpm 10，依鎖檔執行
`pnpm install --frozen-lockfile`、`pnpm check` 和 `pnpm build`。正式環境只從這個
階段複製 `frontend/dist/`。既有 Docker Compose 掛載、Port、YAML 與網路設定可直接沿用。
Nginx 使用路徑前綴時，`proxy_pass` 應保留該前綴並與 `server.base_path` 一致。

直接執行 Python 的環境可從既有映像取出 `/app/frontend/dist/`，放在專案的同一路徑，
或在 `frontend/` 執行 `pnpm install --frozen-lockfile && pnpm build`。開發期間使用
`pnpm dev` 提供 HMR 與 API Proxy。後端有 `/nh` 前綴時，以
`NH_DEV_BASE_PATH=/nh pnpm dev` 啟動並開啟 `http://localhost:5173/nh/`。

## Cache index and CBZ updates

The server opens existing stored and deflated CBZ files directly. Upgrading does
not convert the library. It creates a disposable `.nh-local/cache.sqlite3` and
adopts the existing cache in the background. Stop the server before removing
the disposable index and its WAL/SHM files. The next startup rebuilds it from
the cache directories. Keep `library.sqlite3`, the CBZ directory, and any
download folders.

HTML/API cache freshness still uses content modification time. Cache pool
watermarks use bytes and least recent access. `cache.eviction_target_percent`
sets Low relative to each existing capacity. `cache.min_free_bytes` defaults
to 64 MiB. An oversized entry or insufficient free space bypasses persistence
for the fetched response. Filesystem activity outside the service can change
available space between the check and the write.

To roll back vNext.1, stop the new container and start the previous image
with the same mounts. Older releases read ZIP_STORED CBZs and resume their
legacy extraction behavior. Remove new cache configuration keys from a copy
of the mounted YAML before giving it to the old image. Use [profiling](../profiling/README.md)
to collect comparable results with synthetic data.

## vNext.2 library state and recovery

`library.sqlite3` now also stores reading history, bookmarks, collections,
and maintenance reports. The additive upgrade runs on startup. Library
deletion preserves reading progress and collection memberships, which show
the archive as unavailable until it returns. Reset progress clears one
record, and Clear history removes reading history while retaining bookmarks.

Settings → Storage & performance shows indexed bytes, cache activity, and
runtime limits. Runtime limits reset after restart. For persistent lower
download concurrency, add `low_resource_mode: true` under `server:` and
omit `download.parallel`, or explicitly set `download.parallel: 8`.
The quick archive check inspects the ZIP directory. Full CRC reads all
supported pages and can take substantially longer. CRC reports, duplicate
hashes, and pending metadata are available in the maintenance panel.

The background **Back up library database** action uses SQLite's backup API.
The last five archives are in `.nh-local/backups/library-*.sqlite3`. To restore,
stop the application, retain the existing database and any sidecars together
as a recovery copy, and install a copy of the chosen backup as
`.nh-local/library.sqlite3`. Check that the restored file is writable by the
Compose UID/GID and contains the intended snapshot before starting the service.

The active queue is in a separate `.nh-local/jobs.sqlite3`, with a process
lock in `jobs.lock`. Keep this database with the storage volume. A stopped
service permits a direct filesystem copy of the queue and its sidecars.
Queued jobs resume on startup. A previously running job is validated if it
published an archive, or marked failed for explicit retry. **Stop** terminates
the download process group. Retry retains completed pages and resumes
`.part` files handled by aria2. Existing incomplete archives are reported
without replacement. Recent history retains the last 30 terminal jobs.

To downgrade, stop the container and preserve both databases and sidecars
before starting the earlier image. Older images ignore vNext.2 reading
state and the durable queue, and new work submitted while downgraded will
use that older queue behavior. Remove `server.low_resource_mode` from the
older image's YAML copy and keep the vNext.2 database backups.

## vNext.3 search, indexing, and SSE

The additive vNext.3 migration builds a trigram index from existing search
documents and materializes normalized titles. The background indexer fills
archive page counts, so a `pages` filter can omit entries whose page count
is still pending. Back up `library.sqlite3` before upgrading. Previous images
ignore the new search features and can keep updating the compatibility
tables. Keep the vNext.3 backup if you will return to this version later.

Linux uses archive directory notifications when available. Set
`server.index_reconcile_seconds` to control full reconciliation and
`server.index_poll_seconds` to control polling on systems where the watcher
cannot start. Defaults are 1800 and 300 seconds. Low Resource Mode defaults
to 3600 and 900 seconds unless explicitly configured.

The browser listens on `{base_path}/_nh-local/api/events`. The server
disables response buffering via `X-Accel-Buffering` and sends a heartbeat
every 15 seconds. If a reverse proxy is configured to ignore this header,
check the stream through that proxy and give its read timeout room for
several heartbeats. The SPA falls back to adaptive polling. Legacy clients
still use the REST routes and original default job logs. The same-origin
queue and job endpoints accept `?logs=0` through `?logs=80`.

Advanced searches support implicit or explicit uppercase AND, OR, unary NOT
and parentheses. The following example is valid in Downloads → Advanced search.

```text
("field notes" OR atlas) AND language:japanese pages>=20 downloaded>=2025-01-01 NOT reading:completed
```

Use `collection:"Field notes"` or `collection:12` to scope a collection.
Date filters use UTC calendar days. Save an expression to reuse it from the
advanced search form.
