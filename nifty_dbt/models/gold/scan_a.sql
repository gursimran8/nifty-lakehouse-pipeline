{{ config(materialized='table') }}

-- Dummy Scan A: close above SMA 50 and at the 20-day high

select
    symbol,
    Date as trade_date,
    Close as close,
    sma_50,
    high_20
from {{ source('silver', 'silver_indicators') }}
where sma_50 is not null
  and Close > sma_50
  and Close >= high_20