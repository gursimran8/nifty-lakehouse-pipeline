{{ config(materialized='table') }}

-- Dummy Scan B: close above SMA 20 with volume at least 1.5x the 20-day average

select
    symbol,
    trade_date,
    close,
    sma_20,
    volume,
    vol_avg_20
from {{ ref('base_indicators') }}
where vol_avg_20 is not null
  and close > sma_20
  and volume >= 1.5 * vol_avg_20