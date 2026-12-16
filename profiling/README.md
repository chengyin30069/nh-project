# 本機與遠端 Docker profiling

在本機與遠端各自跑完整比較。使用同一 checkout、Git refs、Docker CPU/RAM 限額與並行數。工作目錄請放在各主機要評估的書庫磁碟。每台主機的數據應各自比較，避免把不同 CPU 或磁碟的差異算成版本收益。

在 Linux 主機上先確認 `docker version` 能顯示 Server 資訊。每次執行請使用新的工作目錄。以下 commit 都包含在 `feat/backend-v2` 的歷史中。

```bash
git switch feat/backend-v2
mkdir -p "$HOME/nh-profiling"
./profiling/run.sh "$HOME/nh-profiling/$(uname -n)-$(date +%Y%m%d-%H%M%S)" \
  baseline=f44e6b0 vnext1=c01d765 vnext2=e11aa65 vnext3=671e5c4
```

遠端工作目錄也需要包含四個 Git 版本與本目錄。可在本機建立 Git bundle，將檔案傳到遠端，再從 bundle clone。若 runner 仍為舊版，可直接傳入上方的 commit ID。

```bash
git bundle create nh-backend-v2.bundle feat/backend-v2
git clone -b feat/backend-v2 /path/to/nh-backend-v2.bundle nh-project-profiling
```

每個版本都由指定 commit 的 `server.Dockerfile` 建 image。自訂 Docker 限額可設 `NH_PROFILE_CPUS=2`、`NH_PROFILE_MEMORY=1g`、`NH_PROFILE_CONCURRENCY=4`。兩台請用一致設定。執行中勿同時跑其他壓測或大量磁碟工作。預留至少 2 GiB 可用空間，包含合成種子、每次 trial 的副本與報表。測試容器無外部網路、無正式 volume，模擬上游由容器內獨立的 loopback HTTP 服務回應。首次 build 需要拉取 Docker image 與 build 依賴。

每個版本在 15,000、30,000 筆合成 metadata 的情境各跑三次。第一批測資含 50 本實體 CBZ，每本 36 頁合成 PNG，另預置約 4,000 個 cache entry。每次 trial 使用全新的獨立資料複本。報表的 cold 是應用快取冷啟動，檔案系統 page cache 會受 fixture 複製、先前試跑與 Host 負載影響。搜尋樣本分布含英文、中文、日文、片語、拼字與深頁。額外 metadata 列使用合成 CBZ 的硬連結，以保留實際檔案目錄與 stat 負載。圖片場景從 50 本實體 CBZ 讀取。各 trial 共用唯讀的合成 CBZ inode，SQLite 和快取獨立複製。

啟動和 workload 後各有一個資源取樣區間。vNext.3 首次開啟 seed SQLite 時會建立新搜尋索引，並在背景補頁數。報表中的 `startup_seconds` 和 `startup_window` 可和 `idle_after_workload` 一起判讀。

- `results/summary.csv` 有各情境的三次 trial 中位數。欄位 `p95_ms` 是各次 p95 的中位數。
- `results/<version>-<rows>-<trial>.json` 包含原始 latency / status / response bytes、CPU user/system、RSS/HWM、`/proc/<pid>/io` 和可用的 cgroup 計數。缺少的 cgroup 指標記為 null。檔案系統的 bytes 與 syscall 計數分開列。Cgroup 包含容器內 client 與 fixture 程序，Python PID 欄位只計算服務。
- `results/images.tsv`、`host.txt` 與 `parameters.txt` 記錄 commit、image 大小、主機環境與限額。兩台各自將整個 `results/` 帶回。
- `NH_PROFILE_INSTRUMENT=1` 追加第 4 次診斷執行，記錄 logical stat/lstat/scandir/rglob 計數，並自延遲摘要排除。原版的 cache hit/miss、淘汰次數和清理量缺少內部計數，JSON 以 null 表示。
- `package` 時間含固定的合成下載 fixture 檔案複製及 queue 等待，另記 CBZ 大小與新打包檔案的隨機讀取。報表的失敗樣本保留，腳本在彙整後傳回非零狀態。

收到兩台數據後，先檢查試跑間的離散度、失敗與 >10% 的非目標回歸，再用剩餘瓶頸決定是否展開 Go prototype。

低負載主機若出現非目標場景 p95 或資源耗用惡化超過 10%，保留該次 raw report。可用同一設定重跑並比對是否集中在檔案系統、搜尋、上游或啟動區間。兩台都完成前，Go 評估保留在決策門檻前。
