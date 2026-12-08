-- One row per scale photo. The table is also the worker's queue: a photo is
-- added as 'pending' when Immich has it, and stays pending until it is read.
-- Safe to run again: nothing is created twice.

create table if not exists readings (
    -- Which photo: Immich's asset id (unique, never changes)
    asset_id      uuid primary key,
    -- When the photo was taken, in real UTC (from EXIF, see docs/development-log.md step 4)
    taken_at      timestamptz not null,

    --   pending   waiting to be read (e.g. gpu-host is off)
    --   accepted  passed the plausibility check, part of the graph
    --   doubtful  failed it, or the model couldn't read the display: needs a look
    --   rejected  a human said it's wrong and there's no right value (blank display, ...)
    status        text not null default 'pending'
                  check (status in ('pending', 'accepted', 'doubtful', 'rejected')),
    -- Why it is doubtful, in words, e.g. 'jump +2.8 kg, allowed 2.2' or 'unreadable'
    reason        text,

    -- What the model read: null while pending, or when it answered NONE
    weight_kg     numeric(4, 1),
    -- Set by hand when the model got it wrong. The graph uses
    -- coalesce(corrected_kg, weight_kg), so the model's answer is kept for comparison
    corrected_kg  numeric(4, 1),
    -- Which model read it, and its answer exactly as given (for debugging misreads)
    model         text,
    raw_answer    text,

    discovered_at timestamptz not null default now(),
    read_at       timestamptz,
    -- Failed read attempts (gpu-host errors, timeouts), so a broken photo can't loop forever
    attempts      integer not null default 0,
    last_error    text
);

-- Added in step 5: when the photo was archived in Immich (null = still on the timeline).
-- "add column if not exists" also updates tables created before this line existed.
alter table readings add column if not exists archived_at timestamptz;

-- Added in step 8: what a human decided on the review page, and when. Kept apart
-- from `reason`, so both the worker's flag and the human's decision stay visible.
alter table readings add column if not exists review_note text;
alter table readings add column if not exists reviewed_at timestamptz;

-- Added in step 9: when the phone notification for a doubtful reading was sent
alter table readings add column if not exists notified_at timestamptz;
-- ...and when it was removed from the phone again, once the reading was decided
alter table readings add column if not exists notification_cleared_at timestamptz;

-- The two questions the worker keeps asking: "what is still pending?" and
-- "what was accepted lately?" (the plausibility check's reference)
create index if not exists readings_status_taken_at on readings (status, taken_at);
