{{ config(materialized='table') }}

-- Dummy Scan A: close above SMA 50 and at the 20-day high

select
    symbol,
    trade_date,
    close,
    sma_50,
    high_20
from {{ ref('base_indicators') }}
where sma_50 is not null
  and close > sma_50
  and close >= high_20