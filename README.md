# scale-reader

Weight tracking from a photo of the bathroom scale. Take a picture, and a self-hosted
pipeline reads the number with a local vision model, checks that it makes sense, stores
it and graphs it. Nothing is typed in by hand and nothing leaves the home network.

```
phone photo ──► Immich ──► worker ──► Postgres ──► Grafana
                             │  ▲
               gemma4:26b ◄──┘  └── review page ◄── Home Assistant notification
               (Ollama, GPU)                        (Accept / Reject buttons)
```

## How it works

1. **Photo.** The phone's camera saves into a "Weight" album that the Immich app backs up.
2. **Discover.** Every 10 minutes the worker lists new photos on Immich's timeline and
   queues them in Postgres.
3. **Read.** Each photo goes to a vision model (gemma4:26b on Ollama, on a desktop GPU).
   It answers with the number on the display, or `NONE` if there is none. When the GPU
   machine is off, photos simply wait in the queue.
4. **Check.** The reading is compared with recent ones: the allowed change grows with the
   time since the last reading (`min(2.0 + 0.25 kg/day, 10 kg)`). Anything outside it, or
   unreadable, is marked *doubtful* instead of accepted.
5. **Review.** A doubtful reading sends a phone notification through Home Assistant with
   the photo and Accept / Reject buttons, or can be corrected on a small review page.
6. **Archive.** Settled photos are archived in Immich; the readings show up in Grafana
   with a 7-day average.

Choosing the reader was its own experiment (`spike/`): on 34 real photos (tilted,
blurry, sideways, blank displays) gemma4:26b read all 34 correctly in about a second each,
a larger gemma also 34/34 at half the speed, qwen 30/34, and classic seven-segment OCR
(ssocr with OpenCV preprocessing) 7/32.

## Design decisions

- **A vision model instead of seven-segment OCR.** On the same 34 photos the model was right
  every time; OCR needed hand-tuned crops and thresholds that break with new lighting or
  angles, and still got 7 of 32. Even well tuned it would only fit a fixed phone mount.
- **No fallback reader.** Hours of delay are fine for weight tracking, so when the GPU
  machine is off, photos just wait in the queue instead of going to a weaker backend.
- **The database is the queue, Immich's timeline is the bookmark.** Each photo is one row
  that moves from `pending` to `accepted` or `doubtful`; read photos are archived in Immich,
  so the worker only ever lists what still needs work. Restarts and downtime need no
  special handling.
- **A plausibility check that loosens with time.** Weight can't change much in a day but
  can over a month, so the allowed change is `min(2.0 + 0.25 kg × days, 10 kg)` against
  the median of the last week. It catches misreads that still look like weights, such as
  a dropped digit (`10.8` for 110.8), and photos taken in clothes or with a backpack. A small
  misread like `108.5` for 108.3 gets through, which is why the reader's accuracy matters most.
- **A person as the safety net, not a second model.** Doubtful readings go to your phone
  with the photo; accepting or rejecting is one tap, a correction one form. The model's own answer is
  kept next to any correction, so its accuracy stays measurable.
- **Photo time from EXIF, interpreted carefully.** The camera writes no timezone, and Immich
  then shows local wall-clock time labelled as UTC; the worker converts it using the home
  timezone (with daylight saving time) so readings land at the right moment.
- **Least privilege between parts.** Grafana's database user can only read; the review
  page's user can only change a reading's decision columns; its button API needs a token
  and only touches readings that are still undecided. Everything is reachable only over
  Tailscale, with HTTPS.

## Layout

| folder | what |
|---|---|
| `worker/` | the pipeline: worker loop, review page, Postgres, Grafana (one Docker Compose stack) |
| `caddy/` | HTTPS for everything with Tailscale certificates |
| `immich/` | Immich's Compose file |
| `homeassistant/` | the Home Assistant automation and REST command behind the notification buttons |
| `infra/` | creates the VM on Proxmox (cloud image + cloud-init) |
| `spike/` | the model and OCR comparison, test-set tools |
| `docs/development-log.md` | the working notes: every decision, test and dead end, as it happened |

## What's next

- Tune the plausibility settings after a month of real data.
- A trend line from comparable readings (e.g. the first one each morning), since evening
  readings can run up to 2 kg higher.
- Immich as a full phone backup, with scale photos found automatically by Immich's image
  search instead of a dedicated album.
- Meal photo tracking on the same pipeline: another filter, another reading step and
  another table (sketched in the development log).

## Stack

Python 3.13 (uv, psycopg, Flask, Waitress), Postgres 19, Grafana, Immich, Ollama,
Caddy, Docker Compose, Tailscale, Home Assistant, Proxmox.

## Running it

Everything runs on one VM reached over Tailscale; the vision model runs on another
machine with a GPU. All addresses, host names and secrets live in two `.env` files,
which are never committed:

```sh
cp worker/.env.example worker/.env   # VM's SSH and tailnet names, Ollama URL, Immich key,
                                     # passwords, Home Assistant token and phone
cp caddy/.env.example caddy/.env     # the same two VM names
./worker/deploy.sh --env             # copy to the VM, generate the dashboard, start the stack
./caddy/deploy.sh                    # HTTPS in front of Immich, Grafana and the review page
```

See `docs/development-log.md` for the full setup, including the Immich API key permissions, and
`homeassistant/weight_review.yaml` for the Home Assistant side.
