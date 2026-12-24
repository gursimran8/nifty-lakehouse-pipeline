# Challenges and fixes

| Problem | Cause | Fix |
|---|---|---|
| Local Spark failed on Windows | Missing Hadoop files (winutils) | Moved Spark work to Databricks Free Edition |
| `Add-Content` not recognized | Command ran in Command Prompt, not PowerShell | Used PowerShell |
| Delta write failed: "Failed to merge fields Date" | `silver_prices` was saved twice, first with timestamps, then with dates | Removed the extra save; used `overwriteSchema` for schema changes |
| Helper columns saved in silver table | Save step did not drop calculation columns | Dropped helper columns before saving |
| Databricks push failed: no Git credentials | GitHub not linked to Databricks | Linked GitHub account and installed the Databricks GitHub app on the repo |
| dbt: invalid access token | Token was not saved correctly during `dbt init` | Fixed the token in `profiles.yml` (kept outside the repo) |
| dbt config warnings after deleting `example` | Old `example` config left in `dbt_project.yml` | Removed the unused config |
| RSI could divide by zero | A share with no fall in 14 days has an average loss of 0. Seen only after scaling from 10 to 497 shares (6 rows, 5 shares) | Set RSI to 100 when the average loss is 0 |
| Silver layer skipped bronze | `02_silver` read the raw files directly | Silver now reads the `bronze_prices` table |
| Scan A matched too rarely (15 rows) | The 20-day high included the current day | Compared with the previous 20 days instead (292 rows on the same data) |
| Some shares had 720 fewer 1-minute candles than others | Not a data error. NSE's closing auction ended normal trading at 3:15 PM for F&O shares until 4 Dec 2026 (48 days x 15 minutes) | Kept the data as it is: no filled gaps, and no test that expects 375 candles a day |
