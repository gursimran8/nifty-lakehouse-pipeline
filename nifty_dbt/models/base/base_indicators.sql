{{ config(materialized='view') }}

-- Base model: clean column names on top of silver

select
    symbol,
    Date as trade_date,
    Open as open,
    High as high,
    Low as low,
    Close as close,
    Volume as volume,
    sma_10,
    sma_20,
    sma_50,
    sma_100,
    high_20,
    rsi_14,
    vol_avg_20
from {{ source('silver', 'silver_indicators') }}