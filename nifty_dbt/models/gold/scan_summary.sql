{{ config(materialized='table') }}

-- Summary: shares and dates where Scan A, Scan B or both matched

select
    coalesce(a.symbol, b.symbol) as symbol,
    coalesce(a.trade_date, b.trade_date) as trade_date,
    a.symbol is not null as in_scan_a,
    b.symbol is not null as in_scan_b
from {{ ref('scan_a') }} a
full outer join {{ ref('scan_b') }} b
    on a.symbol = b.symbol
   and a.trade_date = b.trade_date