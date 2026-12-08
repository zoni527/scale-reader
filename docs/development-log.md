# Development log

The working notes kept while building scale-reader, in the order things were decided and
tested, and kept as written. For the summary, see the README.

## Decisions so far
- Latency: hours to days is fine. The desktop (and so gpu-host) is on several times a day, so the pipeline is a
  queue that catches up, not real time
- Immich is initially only for weight photos, maybe later a secondary backup next to Google Photos
- Start with a manual "Weight" album, upgrade to automatic detection later
- Hosting: new VM for Immich + worker (option B), Jellyfin VM (media-vm) stays separate
- Inference: gemma4:26b on gpu-host (WSL) Ollama only, no fallback backend (decided 2026-12-08).
  Photos wait in the queue while gpu-host is off
  (GTX 970 dropped 2026-12-04: no vision model fits; ssocr dropped 2026-12-08: see spike stage 4)
- Scale display shows only the weight
- Storage: Postgres (own instance, not Immich's), graphs in Grafana (container in worker VM to start)
- Processed photos are archived in Immich, not deleted
- Fixing misreads: correcting or rejecting a reading by hand is the safety net, instead of a
  second model checking every reading (decided 2026-12-08, holds as long as gemma's accuracy
  stays high). Done with a small review page, not Grafana: Grafana's database user only reads
- One photo per weigh-in in real tracking (the spike's bursts were on purpose, for variety)
- Access: HTTPS through Caddy with Tailscale's certificate, one port per service instead of
  sub-paths (Immich can't run under one, and new services shouldn't need special setup)

## Sequence of operations
1. Take photo of the scale's display with the phone
    - Add it to a "Weight" album on the phone
2. Sync with Immich to proxmox
    - New VM immich-vm on proxmox (VMID 104, Immich in Docker + weight worker)
        - Created with infra/create_vm.sh (Ubuntu cloud image + cloud-init)
        - 6 GiB RAM, 2 cores, 100 GB disk, Ubuntu Server 26.04, q35, no GPU
        - Guest agent enabled + qemu-guest-agent installed (clean backups with Postgres)
        - Static 10.0.0.156 + Tailscale
        - Immich machine learning off at first, turn on for automatic detection later
          (locally, or remote on gpu-host)
    - Storage: the VM's own disk in local-lvm (Samsung 2 TB SSD, ~4% used)
        - Immich Postgres, thumbnails and originals all on the VM disk for now
        - Keep the container path for originals fixed, so they can move to NFS on nas later
          (when Immich becomes a full phone backup) by only changing what is mounted there
        - Backed up by the "Nightly to PBS" job: add 104 to it when the VM exists
        - If originals move to nas later, they need their own restic backup (Syncthing is not a backup)
    - Immich app backs up only the "Weight" phone album for now
    - Phone → Immich over Tailscale, app server address https://immich-vm.example.ts.net
3. Detect scale photos
    - Now: every synced asset is a candidate (only the Weight album is backed up)
    - Later (when Immich backs up everything): swappable filter step
        1. Asset is in the Weight album, or
        2. Immich CLIP smart search ("digital scale display") above a threshold
    - Worker polls the Immich API every 10 minutes (`discover.py`)
        - Lists only photos still on the timeline: read photos get archived, so the timeline
          itself is the checkpoint, no separate "last seen" bookmark
        - New photos become `pending` rows: the `readings` table is the queue, so the worker
          survives proxmox/gpu-host downtime and catches up on its own
        - `is_scale_photo()` is the swappable filter (always true for now)
        - Optional `TRACKING_START` (local date) ignores older photos. Not set: the spike's
          test photos are the first real data (decided 2026-12-08)
4. Read weight and datetime
    - Weight: one backend, its model name recorded with each reading
        - gpu-host (WSL) Ollama (RTX 3090), checked with a short-timeout request (`read.py`)
            - Only contacted when photos are waiting; same settings as the spike (1024 px,
              prompt with NONE, `think: false`, `num_predict: 16`, temperature 0)
            - A failed read counts an attempt; after 5 the photo becomes doubtful. gpu-host
              going away mid-run doesn't count, the rest just waits
            - Reached over the tailnet at its full name, gpu-host.example.ts.net (the worker
              container uses Tailscale's resolver 100.100.100.100 for that)
            - Ollama must listen beyond localhost (`OLLAMA_HOST=0.0.0.0` or the tailnet IP)
            - Worker VM runs Tailscale itself, like nas and media-vm
        - Dropped (2026-12-08): ssocr (seven-segment OCR) on CPU in the worker VM, see spike stage 4
        - Dropped (2026-12-04): Ollama on the GTX 970 in media-vm (4 GB VRAM)
            - Shares the GPU with Jellyfin inside the VM
            - Maxwell (compute 5.2) checked 2026-12-04 with Ollama 0.40.21: the CUDA 13 runner skips
              it, the bundled CUDA 12 runner picks it up (3.9 GiB available). Will break when Ollama
              drops its CUDA 12 runner: pin the Ollama version, or try its Vulkan backend then
            - VRAM limit is the image encoder, not the model: qwen3-vl:2b (1.8 GB, 100% GPU) fails,
              its encoder reserves 4.7 GB and Ollama upscales images to ≥ 1 MP, then segfaults.
            - gemma3:4b (fixed 896×896 input) fails too: Ollama fills the GPU with layers, then the
              1.1 GB image encoder can't fit and it crashes. With `num_gpu: 12` it runs, but 70% on
              media-vm's 2 CPU cores and no answer after 5 minutes for one photo
            - Conclusion (2026-12-04): no usable vision model on the 970 with Ollama
            - Could come back with a bigger GPU in proxmox, or a vision model on CPU on proxmox
              (4 cores, minutes per photo would still be fine for this pipeline)
    - No fallback: a photo stays pending until gpu-host answers (the queue catches up)
    - Datetime: from EXIF (Immich asset metadata), not OCR
        - Open Camera on the phone writes no timezone offset (Immich `exifInfo.timeZone` is null), so
          Immich treats the wall-clock time as UTC: `localDateTime`, `fileCreatedAt` and
          `dateTimeOriginal` all show Helsinki time with a misleading `Z` / `+00:00`
          (checked 2026-12-04: photo at 10:08 local, all three say 10:08Z)
        - So: take `localDateTime`, treat it as Europe/Helsinki wall-clock time and convert to UTC
          with zoneinfo (handles DST). If `exifInfo.timeZone` is ever set, use that zone instead
        - Not `fileModifiedAt`: it is real UTC today, but changes if the file is ever edited
5. Save weight reading to database
    - Postgres 19, own container in the worker VM (Immich's Postgres stays Immich's)
    - One row per photo in `readings` (`schema.sql`): asset id, taken_at (UTC), status, reason,
      weight_kg (model), corrected_kg (by hand), model, raw_answer, attempts/last_error,
      archived_at, review_note, reviewed_at
        - Status: `pending` (waiting to be read, or read but not checked) → `accepted` /
          `doubtful`; a human can also set `rejected`
        - Graph and reference use `coalesce(corrected_kg, weight_kg)`: the model's answer is
          kept, so how often gemma is wrong stays measurable
        - Weigh-ins are not stored as groups: one photo per weigh-in now, and grouping by time
          can be a view if ever needed
    - Plausibility check before accepting; a failed check gives status `doubtful` (`check.py`)
        - Checked strictly in the order photos were taken, never past an unread earlier photo.
          Later photos aren't re-checked when an earlier one is corrected or arrives late
        - Absolute range, e.g. 40–200 kg
        - Allowed change grows with the time since the reference reading:
          `allowed_change(Δt) = min(a + b · Δt_days, cap)`
            - a = 2.0 kg (daily fluctuation: water, food, time of day)
            - b = 0.25 kg/day (≈ 1.75 kg/week, generous for real change)
            - cap = 10 kg (above this, always ask)
            - Examples: minutes → 2.0, 1 day → 2.25, 1 week → 3.75, 2 weeks → 5.5, 1 month → 9.5 kg
            - a, b and cap live in the worker's config, tune after a month of real data
        - Reference: median of accepted readings from the last 7 days, Δt from the newest of them
            - None in the last 7 days → last accepted reading, Δt from it
            - First reading ever: only the absolute range applies (decided 2026-12-08)
        - Photos within ~10 minutes count as one weigh-in, and must agree within ~0.3 kg
        - Model answers NONE (unreadable)
        - All numbers are settings in .env (`CHECK_*`), compared as exact decimals
        - Morning and evening readings differ by up to ~2 kg (food, drink, clothes): evening
          photos may be flagged now and then. Raise `CHECK_A_KG` if it happens often
    - Doubtful readings
        - Saved, drawn in Grafana as yellow points, not part of the line
        - Review page (https://immich-vm.example.ts.net:8080, `review.py`): photo, what was read,
          why it was flagged; Accept / Correct to [kg] / Reject with an optional note. Works for
          accepted readings too ("Last 14 days" list)
        - Phone notification through Home Assistant (`notify.py`, built 2026-12-08), once per
          doubtful reading: photo, reading, reason, buttons Accept / Reject / Review
            - Worker → HA REST API (long-lived token) → notify.mobile_app_phone. No MQTT: REST both
              ways needed nothing new exposed
            - Button → HA automation → rest_command → review page API (`/api/readings/<id>`,
              bearer token) → status accepted / rejected, note "from phone notification"
            - The API only changes readings that are still doubtful (409 otherwise), so an old
              notification can't undo a decision made on the page; HA then says it wasn't saved
            - Decided on the review page instead: the worker removes the notification next round
            - HA config on ha-host (secrets.yaml, configuration.yaml, automations.yaml): copy in
              `homeassistant/weight_review.yaml`
6. Archive image
    - Archive in Immich (hidden from timeline, kept for fixing misreads) (`archive.py`)
        - Only accepted and rejected photos. Doubtful ones stay on the timeline until decided,
          so the timeline doubles as the "needs a look" list
    - Originals kept indefinitely (decided): about 1 photo a day is only ~1–2 GB a year on the VM disk
        - If space ever matters: worker stores a small cropped copy of the display next to the reading,
          then originals can be deleted

## To test first (spike)
- Run ~20–30 real scale photos through each backend (gpu-host VLM, ssocr) and compare accuracy
- ~~Check that Ollama runs on the GTX 970~~ checked, dropped (see step 4)
- Code in `spike/` (uv project, Python 3.13, runs on gpu-host), done in stages:
    1. Connect to Immich with an API key (`check_immich.py`) ✅
    2. Download originals + upright copies to `data/`, create `data/truth.csv` for true weights
       (`fetch_photos.py`) ✅
        - True weight is written in each photo's description in the Immich web UI (e.g. `78.4`),
          or `???` for a photo of a display with no number (scored as correct only if the backend
          says unreadable),
          the script reads it from `exifInfo.description` and flags photos without one
        - UTC handling checked against `fileModifiedAt`: all within 1 s (see Datetime above)
        - Rerunnable: only new photos are downloaded, truth.csv is rewritten from Immich each time
        - Photos are a mix of EXIF orientation 1 and 6, so the upright copies are needed
        - Scale display is small in the frame, with reflections on the glass: ssocr will need a crop.
          Scale is marked "Max. 150 kg, d=100g" (always one decimal)
    3. Backend: gpu-host Ollama
        - Reachable from the tailnet at http://gpu-host:11434 (checked from laptop 2026-12-04)
        - Vision models: qwen3.8:27b, gemma4:26b/31b. `ollama show gemma4:26b` lists `vision`
          even though /api/tags doesn't, so trust `ollama show` (stage 3 sends a real image anyway)
        - Smoke test 2026-12-04 (2 photos × 3 models × 1024 px / full size): 11/12 correct
            - The miss: qwen3.8:27b at full size answered `1079` for 107.9. Accept only answers
              shaped like `\d{2,3}\.\d` (scale always shows one decimal), anything else is unreadable
            - Downscale to 1024 px: qwen's image tokens scale with size (796 vs 4043 tokens, 2 s vs 8 s),
              gemma4 uses a fixed 295 tokens either way
            - Model load 13–35 s on first use, then 1.5–3 s per photo. Worker: quick reachability
              check on `/api/version`, generous timeout (≥ 60 s) on the actual request
            - gemma4:26b fastest and 4/4 correct, first candidate for the main model
        - Second check 2026-12-04 (6 evening photos at 1024 px, prompt allows answering `NONE`, incl. one
          very blurry photo and one blank display tagged `???`):
            - gemma4:26b 6/6 (blank → NONE, blurry one read right), ~1.1 s per photo
            - gemma4:31b 5/6: answered NONE on a clear 108.0, ~2 s per photo
            - qwen3.8:27b 4/6: `82.0` (blurry) and `10.0` (dropped digit) for 108.0. Both pass the
              `\d{2,3}\.\d` shape check, so the plausibility check has to catch those
            - All three said NONE for the blank display, none made up a number
        - Full run 2026-12-07 (`read_ollama.py`, 34 photos: sideways, tilted 30–45°, ghosted/shaky,
          blurry, socks, clothed/backpack 114.4 and 120.5, 2 blank displays):
            - gemma4:26b 34/34, ~1.0 s per photo
            - gemma4:31b 34/34, ~1.9 s
            - qwen3.8:27b 30/34: `18.8` and `108.5` for 108.3, `10.8` for 110.8 (dropped digit),
              NONE on the blurry 108.0. `108.5` passes both the shape and plausibility checks:
              the dangerous kind of miss
            - Photos with the phone pointing at the floor sometimes get the wrong EXIF orientation
              (the "upright" copy is sideways: 12-07 08:27:13, 09:05:37). gemma reads them anyway,
              ssocr will need to try rotations
            - Request must send `"think": false` and a small `num_predict` (16): with thinking on,
              gemma4:26b once ran 298 s on a blurry photo and answered nothing
            - Unload each model before the next (`keep_alive: 0`): with 26b still loaded, 31b
              spilled to the CPU and ran 5× slower
            - Decided (2026-12-08): gemma4:26b as the only model. No second model checking
              readings: correcting a reading by hand is enough while accuracy stays high
    4. Backend: ssocr (crop + tune to this scale's display), tested and dropped 2026-12-08
        - Drafts kept as evidence: `find_display.py` (finds and straightens the display with OpenCV),
          `read_ssocr.py` (cleans the crop, runs ssocr, scores against truth.csv). Settings are
          hard-coded in both, ssocr itself has no config file
        - Finding the display: the LCD is slightly green (Lab a* −11..−1), skin and floor are
          red-orange (≥ +6), socks neutral (+2..+3). Colour gate + local (adaptive) threshold +
          rectangle shape found it in 21/34 photos. A single global brightness threshold failed
          (uneven light merges the LCD with the scale's grey plastic)
        - Reading: each LCD segment is its own blob and the digits are slanted, so the crop is
          cleaned, de-slanted and the decimal point re-added before ssocr (always one decimal)
        - Result: 7/32 correct, 6 wrong, rest unreadable. Wrong ones: dropped leading 1 (`60.1`
          for 109.2), 8 read as 0 (`100.0` for 108.0), and `68.8` for a blank display
        - Estimate to improve: 1–2 days for maybe 75–90%, the display finder being most of the
          work. Even then not a main-backend candidate: gemma is 34/34 on the same photos, and
          hand-tuned thresholds break silently on new lighting, angles or a new phone.
          Would only make sense with a fixed phone mount (same framing every time)
        - Not worth it as a fallback either: latency of hours to days is fine, so the queue
          simply waits for gpu-host
    5. ~~Comparison~~: covered by stages 3 and 4, nothing left to compare

## Built (2026-12-08)
Everything runs on immich-vm in Docker. Code and config in this folder, deployed with rsync scripts.

- `worker/` → /srv/weight (`./deploy.sh`, `--env` also copies .env)
    - `worker`: the loop, every 10 min: discover → read → check → archive → notify (`worker.py`)
    - `db`: Postgres 19, data in a Docker volume, only reachable from immich-vm (127.0.0.1:5432)
    - `review`: review page, same image, own database user `reviewer` that may only change
      status, corrected_kg, review_note and reviewed_at; refuses form posts from other sites
    - `grafana`: Grafana 13, database user `grafana` that may only read. Data source and the
      Weight dashboard come from files in git: edit `grafana/make_dashboard.py` and deploy
      (deploy.sh generates `grafana/dashboards/weight.json` with this install's review page
      address). UI edits aren't saved back
    - Host names and addresses are settings: `DEPLOY_HOST`, `PUBLIC_HOST`, `OLLAMA_URL`,
      `HA_URL`, `HA_NOTIFY_SERVICE` in worker/.env, the first two also in caddy/.env
    - `./setup.sh` creates or completes the three .env files: generates the internal
      passwords and tokens, asks for the rest, never changes a value that's set. The home
      timezone is a setting too (`HOME_TIMEZONE`, also Immich's `TZ`)
    - Settings and secrets in `worker/.env` (never committed, see `.env.example`)
    - Logs: `docker compose logs worker` (or `review`, `grafana`) in /srv/weight
- `caddy/` → /srv/caddy (`./deploy.sh` validates the Caddyfile first): HTTPS for everything
    - https://immich-vm.example.ts.net          Immich (also the phone app's address)
    - https://immich-vm.example.ts.net:3000     Grafana (user admin, password in worker/.env)
    - https://immich-vm.example.ts.net:8080     review page
    - No app publishes its own port: Caddy joins the immich and weight Docker networks
- `immich/` → /srv/immich (`./deploy.sh`: only docker-compose.yml and .env; the library and
  database folders next to them are never touched)
- `./deploy.sh` at the root runs all three in order: Immich, worker stack, Caddy
- Immich API key for the worker: asset.read, asset.download, asset.update (archive),
  asset.view (previews on the review page). The spike keeps its own read-only key
- Backups: the whole VM, nightly to PBS (includes both Postgres volumes)
- Checked end to end 2026-12-08: phone photo 11:35:25 → read 109.2 → accepted → archived by 11:36.
  Notification buttons checked the same day: Reject on a settled reading → 409 → "not saved" reply
- Home Assistant (ha-host) at http://ha-host.example.ts.net, the worker's token in worker/.env

## Status (2026-12-08)
- Real tracking running. 36 readings so far (the spike's photos + new ones), 9 reviewed by hand,
  nothing waiting for a look
- Spike finished: gemma4:26b 35/35 on the test set, ssocr dropped
- immich-vm setup leftovers to confirm: account password, Immich's own DB dumps
  (Administration → Settings → Backup)
    - Confirmed 2026-12-04: Tailscale, guest agent (in the VM + `qm agent 104 ping`),
      real DB password, no ML container, in "Nightly to PBS" with nightly backups on PBS-Storage

## Still open
- Tune the plausibility settings after a month of real data
- Grafana trend from comparable readings (e.g. first reading of each morning) once there are
  evening photos too; for now the 7-day average over all accepted readings
- Small leftovers: done 2026-12-08 (dev database on gpu-host removed, immich-vm's search
  domain fixed, /srv/immich/.env readable only by its owner)

## Other possible functionality

### API?
- CLI server?

### Web UI
- Grafana and the review page are built (see Built). Moving Grafana to its own VM later = copy
  its compose service + volume, point the data source at Postgres over the tailnet

### Other model backends (idea, 2026-12-08)
- Ollama-specific: `ollama_available()` (`/api/version`) and `ask()` (`/api/generate` with
  `think: false`, `num_predict`) in read.py, plus the setting names. Everything else is
  backend-neutral
- Way to open it up: the OpenAI-compatible `/v1/chat/completions` (Ollama serves it too).
  Check that thinking can be switched off there, and re-run the test set for accuracy
- Cloud models see the photos: HTTPS only protects them in transit. Private options: a model
  self-hosted on a rented GPU over Tailscale, or a confidential-computing service
- Not built: the coupling is small and in one place, easy for someone to adapt

### Future: meal photo tracking
- Reusable as is: phone → Immich sync, polling worker and its queue,
  gpu-host Ollama, Postgres, Grafana
    - Meals would mostly be another filter, another "read the photo" step and another table
- Harder:
    - Detection: meal photos vary far more than one scale display, so a "Meals" album or
      Immich's image search has to do more work
    - Reading: no ssocr-style shortcut, needs a vision model. Calorie and portion estimates
      from a photo are rough, so fixing readings becomes a core feature, not a stretch goal
    - Data: less structured output (meal description, food items, estimated amount),
      needs its own table design

### Fixing misreads (the safety net, see Decisions)
- Built: the review page (see Built). Needs the original photo, which is why photos are
  archived, not deleted
