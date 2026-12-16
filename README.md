# About
This is a simple bash script to download galleries from nhentai, \
all the downloaded galleries will be stored at ~/nh/{the six digits code} folder

# Why do I need this instead of their BitTorrent Download?
We all knew, P2P is slow and vulnerable to Man-in-the-middle attack, \
You can get better download speed using our script since all it does is 
1. fetch the gallery html file
2. grep the image links
3. parallel download them via https requests

thus provides a faster and safer download experience, all you need to do is provide your cookie and \
browser agent version in the script

Current architecture, routes, metadata indexing, deployment state, and new-session
handoff notes are maintained in [`project.md`](project.md).
YAML configuration, Docker server deployment, and SQLite-only library restoration
are documented in [`doc/docker_server.md`](doc/docker_server.md).

## Branding

The library uses the [official nhentai SVG](https://nhentai.net/logo.svg) by
default. Place a `logo.png` in the repository root to override the header image,
favicon, and Apple touch icon. Rebuild the server image after adding, replacing,
or removing the override.

# Dependencies
* aria2
* wget
* bash
* procps (for alpine linux)
* python3 (for the HTTP server)

# Cookie config

Copy `cookie.example.sh` to `cookie.sh`, then fill in the cookie and user agent from
your browser. `cookie.sh` is ignored by git because it contains local secrets.

```bash
cp cookie.example.sh cookie.sh
chmod 600 cookie.sh
```

# HTTP server

The server listens on port `8765`, accepts requests only from
`192.168.50.0/24`, `192.168.193.0/24`, and localhost, then queues downloads in
the background. It also starts a local browsing server on port `8766` by
default.

```bash
docker compose up -d --build
```

Queue a download:

```bash
curl -X POST http://127.0.0.1:8765/api/download \
  -H 'Content-Type: application/json' \
  -d '{"id":"123456"}'
```

The downloader stores the final archive at `~/nh/123456.cbz`. The raw
`~/nh/123456/` folder is removed only after the archive is created successfully.

Inspect the current queue:

```bash
curl http://127.0.0.1:8765/api/queue
```

Delete a downloaded gallery and its local browsing cache:

```bash
curl -X DELETE http://127.0.0.1:8765/api/galleries/123456
```

The local browsing server is available at:

```text
http://127.0.0.1:8766/
```

For the Python backend outside Docker, install `requirements-server.txt`.

The Svelte catalog uses the same routes for the upstream catalog, downloaded
galleries, taxonomy directories, gallery details and the reader. Downloaded
galleries use the local CBZ. Other galleries use the temporary preview cache. Local pages are read directly from the CBZ.
The reader preloads the next image and remembers **Fit page** or
**Original size** per deployment path. Arrow keys and the left and right halves
of the image turn pages.

Search results and classifications can switch between **All galleries** and
**Downloaded**. Local search matches all query concepts. Quotes preserve a
phrase, configured aliases provide alternatives, and Latin spelling
correction applies if a concept has no literal match. **Advanced search** in
Downloads accepts Boolean expressions and language, page count, date, reading,
and collection filters. Search expressions can be saved. The SQLite catalog returns
50 galleries per page. Adjust **Covers per row** to change the cover size. The
setting is saved per deployment path. **Random downloads** draws five galleries
by default and lets you choose a new count before shuffling.

Press **S** or choose **Select galleries** to enter selection mode. Click covers
or drag a rectangle across cards to toggle their selection. You can start
dragging from either side of the grid. Clicking a title opens a new tab.
Selection mode stays active after batch actions, and
the local catalog fills vacancies after deletions. Press **S** or **Esc** to
return to normal browsing.
Local artist and group directories expose each name in a pipe-separated alias
as a browse link.

Use **Reading** to resume or review progress and **Collections** to organize galleries.
**Settings** shows cache, storage, and maintenance controls.

Existing URLs, including `/downloads/g/{id}/[page/]`, remain usable. The
Firefox extension and API clients still use port 8765. The new frontend uses
same-origin APIs under `/_nh-local/api/`. Existing CBZ files, the SQLite
database, YAML settings, and search aliases are used in place.

For repeatable synthetic benchmarks on each deployment host, see
[the profiling guide](profiling/README.md).

## Frontend development and testing

Run the Python server on port 8766 with a development configuration, then run
the Vite server in another terminal. Node.js and pnpm are only needed for host
development. Docker builds the production frontend.

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

For a Python backend configured with `base_path: /nh`, run
`NH_DEV_BASE_PATH=/nh pnpm dev` and open `http://localhost:5173/nh/`.
Set `NH_DEV_BACKEND` if the backend uses a different port.

```bash
python3 -m unittest discover -s tests -q
cd frontend
pnpm check
pnpm test
pnpm build
pnpm exec playwright install chromium
pnpm e2e
```

Playwright starts a separate Python server with synthetic archives and SQLite
records. The optional read-only live smoke test is documented in
[`doc/frontend-migration.md`](doc/frontend-migration.md).

To install the systemd service:

```bash
sudo cp systemd/nh-downloader.service /etc/systemd/system/nh-downloader.service
sudo systemctl daemon-reload
sudo systemctl enable --now nh-downloader.service
```

# Firefox extension

Load `firefox-extension/` temporarily from `about:debugging`. On
`https://nhentai.net/g/<id>/`, the extension injects a lower-right button that
queues the current gallery through `192.168.50.144:8765`, falling back to
`192.168.193.144:8765`. It also shows the current download queue on nhentai
pages and refreshes it once per second. Downloaded galleries get a delete
button; deletion opens an in-page confirmation dialog showing the gallery ID and
title before calling the local server.

# Using Docker

The gallery server has a separate `server.Dockerfile` and `compose.yaml`. Its
real `config.yaml` is mounted read-only and is never baked into the image. See
[`doc/docker_server.md`](doc/docker_server.md) for setup and SQLite-only library
restoration.

The original downloader-only image remains available:

For Windows users or who just want to use docker, simply build with Dockerfile we provided 
1. `docker build -t nh-project .`
2. `docker run --rm -v "${HOME}/nh:/root/nh" nh-project` (run `bash download.sh nhentai.txt` in docker)
3. (optional) `docker run --rm -it -v "${HOME}/nh:/root/nh" nh-project bash` (run interactively with our scripts)

## Disclaimer / 聲明

### English

This project is intended **solely for educational and research purposes**.  
We do not encourage, promote, or endorse any activity that violates copyright laws, licensing terms, or applicable regulations, including but not limited to piracy or unauthorized distribution of copyrighted material.  

By using this project, you agree to the following conditions:  
1. **Compliance with Laws** – You are solely responsible for ensuring that your use of this project complies with all laws and regulations in your jurisdiction.  
2. **Temporary Storage** – Any files obtained through this project must be **permanently deleted within 24 hours** of download.  
3. **Prohibition of Commercial Use** – Downloaded content must **not** be used for illegal, commercial, or profit-generating purposes.  
4. **No Liability** – The contributors of this project assume **no liability** for any misuse, damage, or legal consequences resulting from the use of this project.  

By continuing to use this project, you acknowledge and agree to the above terms in full.  

### 中文

本專案**僅供教育與研究用途**。  
我們不鼓勵、宣傳或支持任何違反著作權法、授權條款或相關法規以及侵犯他人智慧財產權之任何法律行為，包括但不限於盜版、未經授權散佈受著作權法保護之內容。 

使用本專案即表示您同意以下條款：  
1. **遵守法律** – 您必須自行確保使用本專案的行為符合您所在司法管轄區的所有法律與規定。  
2. **臨時儲存** – 透過本專案下載的任何檔案，必須在下載後 **24 小時內永久刪除**。  
3. **禁止商業用途** – 所下載的內容**不得**用於任何非法、商業或營利目的。  
4. **免責聲明** – 本專案貢獻者對於任何因使用本專案而導致的濫用、損害或法律後果，**不承擔任何責任**。  

繼續使用本專案即表示您已完整理解並同意上述所有條款。
