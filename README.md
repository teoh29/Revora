# Revora

Revora is a cloud platform where a team uploads creative files (PDF, PNG, JPEG), keeps every version, and sends versions for review and approval. It was built by Group 37 for CSC3074 Cloud Computing.

On AWS it runs on EC2 instances behind an Application Load Balancer, in an Auto Scaling group across two Availability Zones. Files are stored in a versioned S3 bucket and data in RDS MySQL 8.0. Secrets come from SSM Parameter Store.

## Features

| Area | What users can do | Requirement |
|---|---|---|
| Accounts | Register, log in and log out. Duplicate emails and wrong passwords are rejected with a generic message | FR01 |
| Access control | Every request is checked on the server against the user's project role: Owner, Contributor or Reviewer | FR02, Table 7 |
| Projects | Create a project, add members, change roles, remove members, archive a project | FR03 |
| Assets | Upload, preview, download and archive PDF, PNG and JPEG files of up to 20 MB | FR04 |
| Search | Search assets by name, and filter by project, file type and approval status | FR05 |
| Sharing | Downloads use time-limited links (S3 presigned URLs, 5 minutes) | FR06 |
| Versions | Each upload creates a new version, and older versions stay available | FR07 |
| Restore | An old version can be restored as a new Draft, and the history is kept | FR08 |
| Reviews | Submit or withdraw your own upload; Reviewers approve or request changes. Nobody can approve their own upload | FR09, FR10 |
| Dashboard | Shows approval progress for each project | FR11 |
| Admin | Disable accounts, view storage statistics and the activity log, and run upload reconciliation | FR12 |

## Run it on your laptop

Requirements: Python 3.12 or newer, and Git.

```powershell
git clone <repo-url>
cd revora
py -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env          # macOS/Linux: cp .env.example .env
```

Open `.env` and **delete the `DATABASE_URL` line**. The app then uses a local SQLite file, and with `S3_BUCKET` left empty, uploads go to a local `local_uploads/` folder instead of S3.

```powershell
python run.py
```

Open http://127.0.0.1:8000 and register an account.

To make an account a System Admin (there is no web form for this on purpose):

```powershell
flask --app run make-admin you@example.com
```

## Run the tests

```powershell
pytest
```

Each test uses its own temporary database and upload folder, so your local data is never touched.

| File | Covers |
|---|---|
| `tests/test_t01_functional.py` | T01: the functional workflow for FR01 to FR12 and the Table 7 permissions |
| `tests/test_t04_t11_versions.py` | T04 version recovery; T11 upload reconciliation (commit failure, duplicate retry, S3 timeout, out-of-order completion, checksum mismatch) |
| `tests/test_security.py` | CSRF tokens, the login rate limit, and the SECRET_KEY check |

To run one group, use `pytest -k T11`.

## Configuration

All settings are environment variables. On a laptop they come from `.env`; on AWS they are loaded from SSM Parameter Store (`/revora/*`) when the instance starts. **Never commit `.env` or real secrets.**

| Variable | Purpose | Laptop | AWS |
|---|---|---|---|
| `FLASK_ENV` | `development` relaxes settings for a laptop | `development` | not set |
| `SECRET_KEY` | Signs session cookies. **The app refuses to start on AWS without it** | any text | SSM SecureString |
| `DATABASE_URL` | `mysql+pymysql://user:pass@host:3306/revora` | leave out (SQLite) | SSM SecureString |
| `S3_BUCKET` | Versioned bucket for files | leave empty (local folder) | bucket name |
| `AWS_REGION` | Region | `us-east-1` | `us-east-1` |
| `MAX_UPLOAD_MB` | Upload size limit | `20` | `20` |
| `RECONCILE_AFTER_MINUTES` | Age at which a stuck upload is checked | `15` | `15` |
| `SIMULATE_CRASH` | Testing only: `before_store` or `after_store`. Ignored outside development | empty | never set |

## How an upload stays consistent (S3 and RDS)

A database transaction cannot include the S3 write, so every upload runs in three steps:

1. **Reserve.** The app inserts an `UPLOADING` row with a new `upload_id` and commits it before it touches S3.
2. **Store.** A single PutObject call writes the file with a SHA-256 checksum, and the `upload_id` is saved in the object's metadata.
3. **Confirm.** The row records the S3 VersionId, size and hash, and becomes `DRAFT`. This step only changes the row if it is still `UPLOADING`.

If a server crashes between these steps, the **reconciliation job** repairs the stuck row. It looks for the S3 version whose metadata carries that `upload_id`. If it finds one, the row becomes DRAFT; if not, the row becomes FAILED. A MySQL `GET_LOCK` makes sure only one instance runs the job at a time. The job never deletes files.

```powershell
flask --app run reconcile                 # uploads stuck for more than 15 minutes
flask --app run reconcile --older-than 0  # testing: check every stuck upload now
flask --app run reconcile --dry-run       # report only
```

On EC2, a timer (cron or systemd) should run `flask --app run reconcile` every 10 minutes.

## Security measures in the application

- Every POST form carries a per-session **CSRF token**.
- A login is **locked for 10 minutes after 5 failed attempts** from the same address for the same email.
- Passwords are stored as salted hashes (Werkzeug).
- Session cookies are `HttpOnly` and `SameSite=Lax`, and `Secure` on AWS.
- Project pages return **404 rather than 403** to non-members, so project IDs cannot be probed.
- Only PDF, PNG and JPEG are accepted, and only these types are ever shown inside the browser.
- Downloads use 5-minute presigned links for one exact S3 version.

## Project structure

```
app/
  __init__.py          app factory, CSRF, production checks
  models.py            database tables (ERD)
  blueprints/          auth, projects, assets, reviews, search, admin, health
  services/storage.py  S3, with a local-folder fallback
  services/reconcile.py  upload reconciliation job
  templates/  static/  pages and styles
tests/                 pytest suites (T01, T04, T11, security)
config.py  run.py  requirements.txt  requirements-dev.txt
```

## Production start command

```bash
gunicorn -w 2 -b 0.0.0.0:8000 "app:create_app()"
```

The ALB health check calls `/health`, and `/ready` also checks the database and S3.
