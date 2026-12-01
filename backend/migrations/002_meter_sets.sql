-- Multi-meter alignment after a meter replacement and the change-notice
-- lifecycle. All money-free operational state lives next to the existing
-- runs/reviews tables; the versioned migrator applies this file once.

CREATE TABLE meter_sets (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    state text NOT NULL CHECK (state IN ('stitched','suspended')),
    parameters jsonb NOT NULL,
    input_checksum char(64) NOT NULL,
    offsets jsonb NOT NULL,
    stitched_rows jsonb,
    provenance jsonb,
    consensus jsonb NOT NULL DEFAULT '[]'::jsonb,
    boundaries jsonb NOT NULL DEFAULT '[]'::jsonb,
    suspend_reason text,
    suspend_detail jsonb,
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    recomputed_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((state='stitched') = (stitched_rows IS NOT NULL)),
    CHECK ((state='suspended') = (suspend_reason IS NOT NULL))
);

CREATE TABLE meter_logs (
    id uuid PRIMARY KEY,
    meter_set_id uuid NOT NULL REFERENCES meter_sets(id) ON DELETE CASCADE,
    meter_id text NOT NULL,
    allowed_offsets jsonb NOT NULL,
    rows jsonb NOT NULL CHECK (jsonb_typeof(rows) = 'array'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (meter_set_id, meter_id)
);

CREATE TABLE time_sync_records (
    id uuid PRIMARY KEY,
    meter_set_id uuid NOT NULL REFERENCES meter_sets(id) ON DELETE CASCADE,
    meter_id text NOT NULL,
    local_slot integer,
    reference_slot integer,
    offset integer,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','superseded')),
    submitted_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (
        (local_slot IS NULL AND reference_slot IS NULL)
        OR (local_slot IS NOT NULL AND reference_slot IS NOT NULL)
    )
);

CREATE INDEX time_sync_active
    ON time_sync_records (meter_set_id, meter_id) WHERE status = 'active';

CREATE TABLE change_notices (
    id uuid PRIMARY KEY,
    meter_set_id uuid NOT NULL REFERENCES meter_sets(id) ON DELETE CASCADE,
    boundary_slot integer NOT NULL,
    dominant_reading text NOT NULL,
    direction smallint NOT NULL CHECK (direction IN (-1, 1)),
    window_start_slot integer NOT NULL,
    window_end_slot integer NOT NULL,
    confirmation_strength double precision NOT NULL,
    confirming_sources jsonb NOT NULL,
    state text NOT NULL CHECK (
        state IN ('held','issued','signed','withdrawing','withheld','revoked')
    ),
    created_at timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz,
    UNIQUE (meter_set_id, boundary_slot, dominant_reading, direction)
);

CREATE INDEX change_notices_state ON change_notices (meter_set_id, state);

CREATE TABLE notice_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    notice_id uuid NOT NULL REFERENCES change_notices(id) ON DELETE CASCADE,
    meter_set_id uuid NOT NULL REFERENCES meter_sets(id),
    event text NOT NULL,
    actor_id uuid REFERENCES users(id),
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX notice_events_history ON notice_events (notice_id, id);
