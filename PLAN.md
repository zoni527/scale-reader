# Decisions so far
- Latency: hours to days is fine. The desktop (and so gpu-host) is on several times a day, so the pipeline is a
  queue that catches up, not real time
- Immich is initially only for weight photos, maybe later a secondary backup next to Google Photos
- Start with a manual "Weight" album, upgrade to automatic detection later
- Hosting: new VM for Immich + worker (option B), Jellyfin VM (media-vm) stays separate
- Inference: fallback order gpu-host (WSL) → GTX 970 in media-vm → CPU on proxmox
- Scale display shows only the weight
- Storage: Postgres (own instance, not Immich's), graphs in Grafana (container in worker VM to start)
- Processed photos are archived in Immich, not deleted
- Fixing misreads is a stretch goal

# Sequence of operations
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
    - Phone → Immich over Tailscale
3. Detect scale photos
    - Now: every synced asset is a candidate (only the Weight album is backed up)
    - Later (when Immich backs up everything): swappable filter step
        1. Asset is in the Weight album, or
        2. Immich CLIP smart search ("digital scale display") above a threshold
    - Worker polls the Immich API on a timer for assets newer than its checkpoint
        - Survives proxmox/gpu-host downtime, catches up on its own
4. Read weight and datetime
    - Weight: try backends in order, recording which one produced the reading
        1. gpu-host (WSL) Ollama (RTX 3090), checked with a short-timeout request
            - Reached over the tailnet (gpu-host is a tailnet node)
            - Ollama must listen beyond localhost (`OLLAMA_HOST=0.0.0.0` or the tailnet IP)
            - Worker VM runs Tailscale itself, like nas and media-vm
        2. Ollama container in media-vm (GTX 970, 4 GB VRAM → small 2–4B vision model)
            - Shares the GPU with Jellyfin inside the VM
            - Verify Ollama still supports Maxwell (compute 5.2)
        3. ssocr (seven-segment OCR) on CPU in the worker VM
            - Tuned once for this scale's display, might be good enough as the main backend
    - Fall back from gpu-host only after the photo has been pending for N hours (e.g. 6)
    - Datetime: from EXIF (Immich asset metadata), not OCR
        - Open Camera on the phone writes no timezone offset (Immich `exifInfo.timeZone` is null), so
          Immich treats the wall-clock time as UTC: `localDateTime`, `fileCreatedAt` and
          `dateTimeOriginal` all show Helsinki time with a misleading `Z` / `+00:00`
          (checked 2026-12-04: photo at 10:08 local, all three say 10:08Z)
        - So: take `localDateTime`, treat it as Europe/Helsinki wall-clock time and convert to UTC
          with zoneinfo (handles DST). If `exifInfo.timeZone` is ever set, use that zone instead
        - Not `fileModifiedAt`: it is real UTC today, but changes if the file is ever edited
5. Save weight reading to database
    - Postgres, own container in the worker VM (Immich's Postgres stays Immich's)
    - Each reading stores: asset id, measured_at (UTC), weight, backend/model, status
        - Status (e.g. accepted / doubtful) from day one, even before there is a review step,
          so fixing misreads can be added later without changing the schema
    - Plausibility check before accepting; a failed check gives status `doubtful`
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
            - First reading ever: only the absolute range applies (or always ask approval to seed)
        - Photos within ~10 minutes count as one weigh-in, and must agree within ~0.3 kg
        - Backend unsure, or two backends disagree
    - Doubtful readings
        - Saved, but drawn in Grafana as separate points, not part of the line
        - Home Assistant phone notification with Approve / Reject buttons (actionable notification)
            - Button press → HA automation → MQTT message → worker sets status accepted / rejected
            - Notification includes the reading, the reference value and a link to the photo in Immich
6. Archive image
    - Archive in Immich (hidden from timeline, kept for fixing misreads)
    - Originals kept indefinitely (decided): about 1 photo a day is only ~1–2 GB a year on the VM disk
        - If space ever matters: worker stores a small cropped copy of the display next to the reading,
          then originals can be deleted

# To test first (spike)
- Run ~20–30 real scale photos through each backend (gpu-host VLM, small VLM on the 970,
  ssocr) and compare accuracy
- Check that Ollama runs on the GTX 970
- Code in `spike/` (uv project, Python 3.13, runs on gpu-host), done in stages:
    1. Connect to Immich with an API key (`check_immich.py`) ✅
    2. Download originals + upright copies to `data/`, create `data/truth.csv` for true weights
       (`fetch_photos.py`) ✅
        - True weight is written in each photo's description in the Immich web UI (e.g. `78.4`),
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
    4. Backend: ssocr (crop + tune to this scale's display)
    5. Backend: GTX 970 (needs Ollama in media-vm first)
    6. Comparison: correct / wrong / unreadable and time per backend

# Status (2026-12-04)
- Done: immich-vm (VM 104) running Immich v3.4.2 in /srv/immich, phone backs up DCIM/Weight
  (Open Camera saves there), spike stages 1–2 work (also from laptop, own API key)
- Test set so far: 10 photos from 2 mornings (106.9–108.2 kg)
- Next: grow the test set to 20–30 varied photos (lighting, angle, different days), rerun
  `fetch_photos.py`, then spike stage 3 (gpu-host Ollama)
- immich-vm setup leftovers to confirm: account password, Immich's own DB dumps
  (Administration → Settings → Backup)
    - Confirmed 2026-12-04: Tailscale, guest agent (in the VM + `qm agent 104 ping`),
      real DB password, no ML container, in "Nightly to PBS" with nightly backups on PBS-Storage

# Still open
- (nothing at the moment)

# Other possible functionality

## API?
- CLI server?

## Web UI
- Grafana with a Postgres data source
    - Weight line graph, Grafana's time picker for periods
    - Container in the worker VM to start
        - Data source and dashboards provisioned from files kept in git, data in a named volume
        - Moving to its own VM later = copy compose file + volume, point data source at Postgres over the tailnet

## Future: meal photo tracking
- Reusable as is: phone → Immich sync, polling worker and its queue,
  gpu-host → GTX 970 → CPU fallback order, Postgres, Grafana
    - Meals would mostly be another filter, another "read the photo" step and another table
- Harder:
    - Detection: meal photos vary far more than one scale display, so a "Meals" album or
      Immich's image search has to do more work
    - Reading: no ssocr-style shortcut, needs a vision model. Calorie and portion estimates
      from a photo are rough, so fixing readings becomes a core feature, not a stretch goal
    - Data: less structured output (meal description, food items, estimated amount),
      needs its own table design

## Stretch: fixing misreads
- Review doubtful readings and correct or reject them
- Needs the original photo, which affects archive vs delete
