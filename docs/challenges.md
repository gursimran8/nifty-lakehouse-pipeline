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