
from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import FileResponse
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from dotenv import load_dotenv

from app.users.permissions import role_required

load_dotenv()

router = APIRouter(
    prefix="/backup",
    tags=["Database Backup"],
    dependencies=[
        Depends(role_required(["super_admin"], bypass_admin=False))
    ]
)

# ---------------- CONFIG ----------------

RAW_DB_URL = os.getenv("DB_URL3") or os.getenv("DATABASE_URL")

PG_DUMP_PATH = os.getenv("PG_DUMP_PATH", "pg_dump")
PG_RESTORE_PATH = os.getenv("PG_RESTORE_PATH", "pg_restore")

if not RAW_DB_URL:
    raise ValueError("DATABASE_URL / DB_URL3 is not set")


def normalize_db_url(url: str) -> str:
    prefixes = [
        "postgresql+psycopg2://",
        "postgresql+psycopg://",
        "postgresql+asyncpg://",
        "postgres://",
    ]

    for prefix in prefixes:
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix):]

    return url


DB_URL = normalize_db_url(RAW_DB_URL)

# Never print the complete database URL.
parsed_url = urlsplit(DB_URL)
SAFE_DB_INFO = urlunsplit((
    parsed_url.scheme,
    parsed_url.hostname or "",
    parsed_url.path,
    "",
    ""
))

print(f"Backup database target: {SAFE_DB_INFO}")

# ---------------- BACKUP DIRECTORY ----------------

BACKUP_DIR = Path(os.getcwd()) / "backup_files"
BACKUP_DIR.mkdir(parents=True, exist_ok=True)


# ---------------- ENVIRONMENT ----------------

def get_pg_environment():
    env = os.environ.copy()
    env["PGSSLMODE"] = "require"
    return env


# ---------------- CHECK UTILITIES ----------------

def check_command(command):
    try:
        result = subprocess.run(
            [command, "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True
        )

        print(f"Available: {result.stdout.strip()}")
        return True

    except Exception as e:
        print(f"Required PostgreSQL utility unavailable: {command}: {e}")
        return False


# ---------------- CLEANUP OLD BACKUPS ----------------

def cleanup_old_backups(days=7):
    now = datetime.now()

    for file in BACKUP_DIR.glob("*.backup"):
        try:
            file_time = datetime.fromtimestamp(file.stat().st_mtime)

            if now - file_time > timedelta(days=days):
                file.unlink()
                print(f"Deleted old backup: {file.name}")

        except Exception as e:
            print(f"Backup cleanup warning: {e}")


# ---------------- RUN BACKUP ----------------

def run_auto_backup():

    if not check_command(PG_DUMP_PATH):
        raise RuntimeError("pg_dump is unavailable on the server.")

    if not check_command(PG_RESTORE_PATH):
        raise RuntimeError("pg_restore is unavailable on the server.")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    filename = f"backup_{timestamp}.backup"
    final_path = BACKUP_DIR / filename

    # Temporary file prevents incomplete backups from being served.
    temp_path = BACKUP_DIR / f"{filename}.tmp"

    env = get_pg_environment()

    command = [
        PG_DUMP_PATH,
        "--dbname", DB_URL,
        "-F", "c",
        "-f", str(temp_path),
        "--no-owner",
        "--no-privileges",
        "--verbose"
    ]

    try:
        print("Starting PostgreSQL database backup...")

        result = subprocess.run(
            command,
            env=env,
            capture_output=True,
            text=True,
            timeout=600
        )

        if result.stderr:
            print("PG_DUMP LOG:", result.stderr[-5000:])

        if result.returncode != 0:
            error_message = result.stderr or result.stdout or "No error details returned"

            print("========== PG_DUMP FAILURE ==========")
            print(error_message)
            print("=====================================")

            raise RuntimeError(
                f"pg_dump failed: {error_message[-3000:]}"
            )

        # Check file exists.
        if not temp_path.exists():
            raise RuntimeError("pg_dump did not create a backup file.")

        # Check file is not empty.
        file_size = temp_path.stat().st_size

        if file_size <= 0:
            raise RuntimeError("pg_dump created an empty backup file.")

        print(f"Backup file size: {file_size} bytes")

        # Verify that PostgreSQL can read the archive structure.
        verify_command = [
            PG_RESTORE_PATH,
            "--list",
            str(temp_path)
        ]

        verification = subprocess.run(
            verify_command,
            env=env,
            capture_output=True,
            text=True,
            timeout=60
        )

        if verification.returncode != 0:
            raise RuntimeError(
                "Backup archive verification failed: "
                + verification.stderr[-2000:]
            )

        if not verification.stdout.strip():
            raise RuntimeError("Backup archive contains no readable entries.")

        # Only publish the file after successful verification.
        os.replace(temp_path, final_path)

        print(
            f"BACKUP SUCCESS: {filename} "
            f"({final_path.stat().st_size} bytes)"
        )

        cleanup_old_backups()

        return str(final_path)

    except subprocess.TimeoutExpired:
        raise RuntimeError("Database backup timed out after 10 minutes.")

    except Exception as e:
        print(f"BACKUP FAILED: {e}")
        raise

    finally:
        # Never leave incomplete temporary files behind.
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


# ---------------- GET LATEST BACKUP ----------------

def get_latest_backup():

    files = [
        file for file in BACKUP_DIR.glob("*.backup")
        if file.is_file() and file.stat().st_size > 0
    ]

    if not files:
        return None

    files.sort(
        key=lambda file: file.stat().st_mtime,
        reverse=True
    )

    return str(files[0])


# ---------------- DOWNLOAD ENDPOINT ----------------

@router.get("/db")
def backup_database():

    try:
        filepath = run_auto_backup()

        if not filepath:
            raise RuntimeError("Backup generation returned no file.")

        path = Path(filepath)

        if not path.exists() or path.stat().st_size <= 0:
            raise RuntimeError("Verified backup file is missing or empty.")

        return FileResponse(
            path=str(path),
            filename=path.name,
            media_type="application/octet-stream",
            headers={
                "Content-Length": str(path.stat().st_size)
            }
        )

    except Exception as e:
        print(f"Database backup endpoint error: {e}")

        raise HTTPException(
            status_code=500,
            detail=f"Database backup failed: {str(e)}"
        )
