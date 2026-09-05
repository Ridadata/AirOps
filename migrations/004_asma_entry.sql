-- ASMA 40 NM ring entry, stored as another row in flight_event.
--
-- ONE EVENT TABLE, NOT TWO. `event_type` already discriminates, the ordering
-- key (airport_icao, event_time, leg_id) is exactly how these are read, and
-- pairing an entry with its touchdown becomes a self-join on leg_id rather than
-- a cross-table join. A separate table would also fork the event pipeline, and
-- the second implementation is where the two would drift apart.
--
-- The cost is columns that are NULL for touchdowns and columns that are NULL for
-- entries. At this width, in a columnar store, that is close to free -- an
-- absent value in a Nullable column costs a bit in the null map and nothing in
-- the data stream. Correctness of the join is worth more than schema tidiness.
--
-- ALTER ... ADD COLUMN IF NOT EXISTS is metadata-only here: no existing part is
-- rewritten, and touchdown rows already written simply read NULL for these.

ALTER TABLE airops.flight_event
    -- Bearing FROM the airport TO the entry point, and its 45-degree octant.
    -- The sector is the primary grouping key for reference times, so it is
    -- stored rather than recomputed: a later change to the sector definition
    -- must not silently reinterpret already-published transits.
    ADD COLUMN IF NOT EXISTS entry_bearing_deg   Nullable(Float32),
    ADD COLUMN IF NOT EXISTS entry_sector        Nullable(UInt8),

    -- How many times this leg crossed the ring inbound. 1 for an ordinary
    -- straight-in arrival; more means the aircraft left and came back, which is
    -- what holding or wide vectoring outside 40 NM looks like from here.
    ADD COLUMN IF NOT EXISTS n_inbound_crossings Nullable(UInt16),

    -- The FIRST inbound crossing, kept alongside event_time which holds the
    -- LAST. The transit is measured from the last, and storing both makes the
    -- size of that methodology choice a query rather than an argument.
    ADD COLUMN IF NOT EXISTS first_entry_time    Nullable(DateTime64(3, 'UTC')),

    -- Spacing of the two samples the ring was found between. THE field that
    -- separates a crossing seen at 10 s resolution from one interpolated across
    -- a hole where the aircraft was not observed at all. Both are stored; only
    -- the first is fit to publish a transit from.
    ADD COLUMN IF NOT EXISTS bracket_gap_s       Nullable(Float32);
