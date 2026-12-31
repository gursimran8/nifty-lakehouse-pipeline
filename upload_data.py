"""Upload local Parquet files to the Databricks volume, deleting each local copy as it arrives.

A local file is deleted only after Databricks confirms a copy of the same size.
Files that fail stay on the laptop and are picked up by the next run.
After a complete upload of daily candles, the Databricks job is started.
On the laptop the login comes from the dbt profile, and on GitHub from its secrets.

Where it fits:
    Pipeline 1, daily run: step 2 of 3. Before: fetch_data.py. Next: the Databricks job
    Pipeline 2, Yahoo backup: step 3 of 4. Before: fetch_data.py. Next: the Databricks job
    Pipeline 5, minute data, by hand: step 2 of 3. Next: notebooks 03, 04 and 05
    Reads:  the Parquet files in data/
    Writes: the raw_data volume in Databricks, and starts the job (bronze, silver, dbt gold)

Usage:
    python upload_data.py                          # upload data/kite, then start the job
    python upload_data.py --source kite_minute     # upload the 1-minute candles
    python upload_data.py --keep                   # upload, but keep the local files
    python upload_data.py --no-job                 # upload, but do not start the job
"""

import argparse
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml
from databricks.sdk import WorkspaceClient

DATA_DIR = Path("data")
SCHEMA = "nifty"
VOLUME = "raw_data"
PARALLEL_UPLOADS = 8

# The job nifty_daily_pipeline. A file arrival trigger cannot start it, because
# replacing a file with the same name does not count as a new file
JOB_ID = 683421879430660
JOB_SOURCES = ["kite", "yahoo"]  # the job reads only daily candles

# The login details dbt already uses. This file is outside the repo, so no secret goes to GitHub
DBT_PROFILES = Path.home() / ".dbt" / "profiles.yml"
DBT_PROFILE_NAME = "nifty_dbt"


def load_dbt_connection() -> dict:
    """Return the Databricks host, token and catalog from the dbt profile."""
    if not DBT_PROFILES.exists():
        raise SystemExit(f"dbt profile not found: {DBT_PROFILES}")
    profile = yaml.safe_load(DBT_PROFILES.read_text(encoding="utf-8"))[DBT_PROFILE_NAME]
    return profile["outputs"][profile["target"]]


def connect() -> tuple[WorkspaceClient, str]:
    """Return a Databricks client and the volume path."""
    if os.environ.get("DATABRICKS_TOKEN"):
        host = os.environ["DATABRICKS_HOST"]
        token = os.environ["DATABRICKS_TOKEN"]
        catalog = os.environ.get("DATABRICKS_CATALOG", "workspace")
    else:
        connection = load_dbt_connection()
        host, token, catalog = connection["host"], connection["token"], connection["catalog"]
    host = "https://" + host.strip().removeprefix("https://").rstrip("/")
    client = WorkspaceClient(host=host, token=token.strip(), auth_type="pat")
    return client, f"/Volumes/{catalog}/{SCHEMA}/{VOLUME}"


def move_to_databricks(
    client: WorkspaceClient, path: Path, remote_dir: str, keep: bool
) -> str | None:
    """Upload one file, check it, then delete it here. Return an error message, or None if fine."""
    remote_path = f"{remote_dir}/{path.name}"
    local_size = path.stat().st_size
    try:
        with path.open("rb") as file:
            client.files.upload(remote_path, file, overwrite=True)
        remote_size = client.files.get_metadata(remote_path).content_length
        if remote_size != local_size:
            return f"size differs: {local_size} here, {remote_size} in Databricks"
        if not keep:
            path.unlink()
    except Exception as exc:
        return str(exc)[:200]
    return None


def start_job(client: WorkspaceClient) -> None:
    """Start the Databricks job that builds the bronze, silver and gold tables."""
    try:
        run = client.jobs.run_now(job_id=JOB_ID)
    except Exception as exc:
        raise SystemExit(
            f"Files are uploaded, but the job did not start: {str(exc)[:200]}\n"
            "Start it in Databricks with Run now."
        ) from exc
    print(f"Job started. Run ID: {run.run_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", choices=["kite", "kite_minute", "yahoo"], default="kite")
    parser.add_argument("--keep", action="store_true", help="do not delete the local files")
    parser.add_argument("--no-job", action="store_true", help="do not start the Databricks job")
    args = parser.parse_args()

    # Only Parquet files of this source. The saved share list in data/lists is never touched
    files = sorted((DATA_DIR / args.source).glob("*.parquet"))
    if not files:
        print("Nothing to upload.")
        return

    client, volume_path = connect()
    remote_dir = f"{volume_path}/{args.source}"
    client.files.create_directory(remote_dir)
    print(f"Uploading {len(files)} files to {remote_dir}")

    with ThreadPoolExecutor(max_workers=PARALLEL_UPLOADS) as pool:
        errors = list(
            pool.map(lambda path: move_to_databricks(client, path, remote_dir, args.keep), files)
        )

    failed = 0
    for path, error in zip(files, errors):
        if error:
            failed += 1
            print(f"  [FAILED] {path.name}: {error}")

    uploaded = len(files) - failed
    print(f"\nDone. Uploaded: {uploaded}/{len(files)}, deleted here: {0 if args.keep else uploaded}")
    if failed:
        raise SystemExit("Some files failed and are still on the laptop. Run this again.")

    # Reached only when every file arrived, so the job never runs on half the data
    if args.source in JOB_SOURCES and not args.no_job:
        start_job(client)


if __name__ == "__main__":
    main()
