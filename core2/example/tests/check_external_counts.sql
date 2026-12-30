select 1 as failure
from (
    select count(*) as result_rows, min(observed) as observed, min(populated) as populated
    from {{ ref('external_counts') }}
) as counts
where result_rows <> 1
   or observed is null
   or populated is null
   or observed <> {{ var('expected_rows') | int }}
   or observed < 0
   or observed > 3
   or populated <> observed
