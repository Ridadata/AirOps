-- An interval exists in this mart BECAUSE a landing was detected in it, so an
-- interval with zero arrivals is a contradiction in the grouping, not an empty
-- quarter hour. Written as a singular test rather than pulled in from a package:
-- three range checks do not justify a dependency, and the intent reads better in
-- SQL than in a YAML argument.
select airport_icao, interval_start, arrivals_landed
from {{ ref('airport_interval_15m') }}
where arrivals_landed < 1
