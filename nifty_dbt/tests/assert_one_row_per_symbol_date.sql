-- Fails if any symbol and date appears more than once in the summary

select symbol, trade_date, count(*) as row_count
from {{ ref('scan_summary') }}
group by symbol, trade_date
having count(*) > 1