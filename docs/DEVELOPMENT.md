# Unfurl — Development and operating notes

How to run Unfurl on your own computer, use it for real job applications (the personal
instance), work on the code, and what the app does behind the scenes (limits, emails,
security). Moved here from the main `README.md`, which is now the project's overview
(D-172).

## Setup

### Prerequisites
- [uv](https://docs.astral.sh/uv/getting-started/installation/) — installs Python 3.12 and all packages. You don't need to install Python yourself; uv uses 3.12 even if your system has another version.
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) — only for running with PostgreSQL (`docker compose`). It must be running.
- Pango — the text library WeasyPrint uses to make CV PDFs. On a Mac: `brew install pango`. On Debian/Ubuntu: `sudo apt-get install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0`. The Docker image already has it. Without it, PDF downloads and the PDF tests fail.
- git

### Run locally (SQLite)
```bash
git clone https://github.com/fatihfindik/unfurl.git
cd unfurl
uv sync                          # Python 3.12 + dependencies into .venv
cp .env.example .env             # local settings; never commit .env
scripts/build_css.sh             # Tailwind -> app/static/css/app.css
uv run alembic upgrade head      # create/update the SQLite database (unfurl.db)
uv run fastapi dev app/main.py   # http://localhost:8000
```
The first `scripts/build_css.sh` downloads the Tailwind CLI (needs internet once).

Open http://localhost:8000: every app page needs an account, so you land on **Sign in**. Use **Create account** to make your first user (any email works locally). Emails are not sent locally: with `EMAIL_BACKEND=console` they are printed in the `fastapi dev` terminal, so copy the verification or reset link from there. Open the app on `localhost:8000`, not `127.0.0.1:8000`: email links use `APP_BASE_URL` (`http://localhost:8000`), and the browser keeps separate sign-in cookies for the two addresses. After pulling new code, run `uv run alembic upgrade head` again if there are new migrations. Your profile is under the account menu (top right) › **My profile**. CVs are under **Documents**: the first CV in a language becomes its master; open a CV to edit it with a live preview (a master opens read-only until you click **Edit master**), pick a template, and download it as PDF. Profile photos are saved in `UPLOAD_DIR` (`./uploads`, not in git); with Docker they live in the `uploads` volume.

`APP_ENV` is required (`development` or `production`); the app refuses to start without it. With `APP_ENV=production` it also refuses to start when `DEBUG=true`, `SECRET_KEY` is the placeholder or shorter than 32 characters, `ENCRYPTION_KEY` is empty, `EMAIL_BACKEND` is not `smtp` or `SMTP_HOST` is empty. In production the API docs (`/docs`, `/redoc`, `/openapi.json`) are turned off.

### Run with PostgreSQL (Docker)
```bash
cp .env.example .env             # if you haven't already
docker compose up --build        # app + Postgres 16, http://localhost:8000
```
Migrations run automatically when the app container starts. The database is kept in the `pgdata` volume; `docker compose down -v` deletes it.

> **Run only one app server at a time.** The container copies the code when the image is built, so it does not see later changes; run `docker compose up --build` again after editing. If `fastapi dev` and the container both run, they share port 8000: `fastapi dev` answers on `127.0.0.1` (IPv4), the container on `::1` (IPv6), and the browser's `localhost` usually reaches the container with the old code. Stop one of them first (`docker compose stop app`, or Ctrl+C in the `fastapi dev` terminal).

## Personal local use

Use Unfurl for your own, real job applications on your computer, separate from development (D-155, D-156). It has its own Postgres database, its own photo volume and its own address: **http://127.0.0.1:8100** (127.0.0.1, not localhost, so the development server on `localhost:8000` keeps its own sign-in). Nothing is hosted and nothing costs money. Docker Desktop must be running.

**First start**
```bash
cp .env.personal.example .env.personal   # then fill in SECRET_KEY, ENCRYPTION_KEY and POSTGRES_PASSWORD (commands are in the file)
scripts/start_personal.sh                # checks the keys, builds and starts
```
Open http://127.0.0.1:8100 and create your account. Always pass `--env-file .env.personal`: without it, Docker Compose reads the development `.env`. The instance starts again by itself when Docker starts (`restart: unless-stopped`).

| Task | Command |
|---|---|
| Stop / start | `docker compose -f docker-compose.personal.yml --env-file .env.personal stop` / `scripts/start_personal.sh` |
| Email links (verify, password reset) | `docker compose -f docker-compose.personal.yml --env-file .env.personal logs app` |
| Back up (database + photos) | `scripts/backup_personal.sh` |
| Restore a backup | `scripts/restore_personal.sh ~/Backups/unfurl/unfurl-YYYYMMDD-HHMMSS.dump` |
| Update to new code | `scripts/backup_personal.sh`, then `git pull` and `scripts/start_personal.sh` |
| Remove a test copy (never the real one) | `scripts/remove_test_copy.sh unfurl-sometest` (only `unfurl-…` names with the test label; refuses `unfurl-personal`; asks `yes`) |
| Import learning goals and tasks once (JSON, D-186) | back up first, then `docker compose -f docker-compose.personal.yml --env-file .env.personal exec -T app python -m app.tools.import_learning --email you@example.com < tasks.json` (dry run; add `--apply` to write) |

- **Emails are not sent**, only written to the logs (`EMAIL_BACKEND=console`). Turn off the reminder email in Settings › Notifications; the in-app reminder still comes.
- **Backups** go to `~/Backups/unfurl/` (readable only by you); the newest 14 are kept. Back up before every update (migrations change your real data) and about once a week. To run it every week by itself, add a launchd job or a `crontab -e` line such as `0 9 * * 1 cd ~/Projects/unfurl && scripts/backup_personal.sh`. Settings › Privacy › **Export my data** gives a second, readable copy (JSON). Turn on FileVault: the backups are not encrypted.
- **Restore** checks the whole file, asks you to type `yes`, makes a backup of the current data first, then replaces everything in one transaction (if loading fails, the current data stays). An older backup is brought up to the current version when the app starts. Backup and restore never run at the same time.
- **Keep `.env.personal` safe** (e.g. in a password manager): backups don't include it.
- **Your data lives in two volumes**, `unfurl-personal_db` and `unfurl-personal_uploads`. They are *external* (D-190): Docker Compose never creates or deletes them, so even `down -v` leaves them alone; `scripts/start_personal.sh` creates them on a new machine. `docker volume rm`, `docker volume prune -a` or `docker system prune -a --volumes` (with the instance stopped) can still delete them: never run those on them. Backups are the real safety net.
- **Test copies** (to try a script or an import first): `UNFURL_PROJECT=unfurl-sometest UNFURL_PORT=8199 UNFURL_BACKUP_DIR=/tmp/somewhere scripts/start_personal.sh`, and set the same `UNFURL_PROJECT` for every command on it. Remove it with `scripts/remove_test_copy.sh unfurl-sometest`.
- **Chrome extension**: it talks to this instance by default (`extension/config.js`); its `EXTENSION_ORIGINS` is already in `.env.personal.example`. To try the extension against the development server, see `extension/TESTING.md`.
- The settings are in development mode with `DEBUG=false` (production needs a mail server, D-156); the instance is reachable only from this computer, unless you open it on your phone through Tailscale (below).

### Open it on your phone (Tailscale)

[Tailscale](https://tailscale.com) puts your Mac and your phone in a private, encrypted network (a *tailnet*, built on WireGuard). `tailscale serve` then passes HTTPS from that network to `127.0.0.1:8100`. Nothing opens to the internet or to your Wi-Fi: the Docker port stays on 127.0.0.1 (D-205). The free plan is enough.

1. Install Tailscale on the Mac and on the phone and sign in to **the same account** on both. In the Mac app, turn on **Start at login** (Settings), or the phone loses access after a restart.
2. In the admin console (login.tailscale.com) › **DNS**: keep **MagicDNS** on and click **Enable HTTPS** under HTTPS Certificates.
3. On the Mac: `tailscale serve --bg 8100`. It prints the address, e.g. `https://your-mac.tailXXXX.ts.net/`, and keeps running in the background, also after a restart.
4. In `.env.personal`, set `APP_BASE_URL` to that address (no trailing slash), back up and run `scripts/start_personal.sh`. The app only answers to the host name in `APP_BASE_URL` besides localhost and 127.0.0.1 (D-168); without this step the phone gets "Invalid host header".
5. On the phone, with Tailscale connected, open the address in any browser and sign in. Share › **Add to Home Screen** gives it an icon.

| | |
|---|---|
| Phone can't open the address | In the phone's Tailscale app, turn on **Use Tailscale DNS**; check that it shows Connected |
| "Invalid host header" | `APP_BASE_URL` doesn't match the ts.net address; fix it and restart |
| Check / stop the proxy | `tailscale serve status` / `tailscale serve reset` (then set `APP_BASE_URL` back to `http://127.0.0.1:8100`) |

- It works from anywhere (home Wi-Fi, mobile data, other networks) **while the Mac is awake** and Docker and Tailscale run. There are no push notifications (PWA is V2).
- Never use `tailscale funnel`: it puts the app on the public internet.
- The two addresses keep separate sign-ins. Email links and the extension's "open in Unfurl" link go to the ts.net address.

## Development

| Task | Command |
|---|---|
| Dev server (auto-reload) | `uv run fastapi dev app/main.py` |
| Rebuild CSS on every change (second terminal) | `scripts/build_css.sh --watch` |
| Tests | `uv run pytest` |
| Postgres-only tests (cascade, row locks), with any empty Postgres | `TEST_POSTGRES_URL=postgresql+psycopg://user:pass@127.0.0.1:5432/db uv run pytest tests/test_postgres.py` |
| Lint + format check (same as CI) | `uv run ruff check . && uv run ruff format --check .` |
| Fix formatting | `uv run ruff format .` |
| New migration after a model change | `uv run alembic revision --autogenerate -m "add user table"` |
| Apply migrations | `uv run alembic upgrade head` |
| Redraw the extension's icons after a logo change | `uv run python scripts/make_extension_icons.py` |
| Give a user the Pro plan by hand (testing) | `uv run python -m app.billing.grant --email you@example.com --plan pro --days 90` |

CI (GitHub Actions) runs lint and tests on every push; on pull requests to `main` it also runs `tests/test_postgres.py` on Postgres 16 and a Docker + Postgres check.

### Emails and limits
- **Emails** (verification, password reset) are sent after the response, in the background. The daily study reminder email is sent by the scheduler, only to verified addresses; its "Turn off these emails" link opens a page with a button (`/reminders/off`). `EMAIL_BACKEND=console` prints them in the terminal; `EMAIL_BACKEND=smtp` sends them with the `SMTP_*` settings (STARTTLS, usually port 587). Sending errors are logged as `unfurl.email`, without the address. Tests never send email: they use the `outbox` fixture.
- **Limits** (SPEC §6.1): 5 failed sign-ins for the same IP + email lock that pair for 15 minutes; at most 3 verification or reset emails per address per hour; per IP: sign in 10/minute, create account 5/hour, forgot password 5/hour. Applications: add job 30/minute, move a card 120/minute, archive, restore, status, interview, next step, details and snooze 60/minute each, notes 30/minute, undo 60/minute, theme 30/minute, notification settings 30/minute, document settings 30/minute, name 30/minute, password change 10/minute, data export 5/hour, account deletion 5/hour, extension sign-in 5/minute (IP), other extension requests 60/minute (per token), revoking an extension token 30/minute; the email's turn-off page 30/minute (open) and 10/minute (button).
- The sign-in and email limits live in memory: restarting the server clears them, and they only work with one app process.
- **Dates and times** are stored in UTC and shown in each user's time zone: detected by the browser at sign up (or the first sign in), changed in **Settings**. Without one, `DEFAULT_TIMEZONE` (Europe/Vienna) is used. Reminders come at the user's own time.
- **Security headers** (D-120): every answer gets a strict Content-Security-Policy (own origin only, no inline scripts or styles), `nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: same-origin`; everything outside `/static/` is `Cache-Control: no-store`. Templates must not use `style=""`, `<style>`, inline `<script>` or `on…=` handlers (`tests/test_security_headers.py` checks).
- **Error pages** (D-125): 404, 422 and 500 are the app's own pages (no stack trace, also with `DEBUG=false`); htmx requests get an empty answer and a toast in `HX-Trigger`. Paths under `/api/` answer JSON `{"error": {"code", "message"}}`. A server error is logged with the method and path only.
- **Sign out** ends the session on every device (D-128): the session lives in the cookie, so `session_version` goes up.
- **Your data** (D-130, D-131): Settings › Privacy streams everything as one JSON file (`tests/test_export.py` fails when a new table is neither exported nor excluded with a reason) and deletes the account after the password; the password checks there and in Settings › Account share the sign-in lockout.
- **Legal pages** (D-133): drafted texts with a "Draft" band until `LEGAL_REVIEWED=true`. The Impressum's name, address and email come from `LEGAL_OPERATOR_NAME`, `LEGAL_ADDRESS`, `LEGAL_EMAIL` in `.env`; never put them in the repository.
- **Chrome extension** (D-135…D-141): install it from `extension/` as described in `extension/README.md` ("Load unpacked"); `EXTENSION_ORIGINS` in `.env` must name its id. It talks to `/api/ext` with a Bearer token only (no cookies, no CORS); requests from other origins get 403 and bodies over 256 KB get 413. Tokens last 90 days and end with Sign out, a password or email change, or Revoke in Settings › Browser extension. "Already saved" compares `Application.canonical_url` (`app/services/url_service.py`). Manual test list: `extension/TESTING.md`.
- **Locked yourself out?** Wrong passwords are counted in the database (D-198), so a restart no longer clears a lock. Wait 15 minutes (or an hour after 20 failures), or use Forgot password: on the personal instance the reset link is in `docker logs unfurl-personal-app`.
- **Behind a proxy** (deploy, M13c, later: D-155) the app sees the proxy's IP address unless the proxy is trusted: `fastapi run` reads `X-Forwarded-For` only from the addresses in `FORWARDED_ALLOW_IPS` (Render: `*`). Production refuses to start without it, and without an `https://` `APP_BASE_URL` (D-199); otherwise all users would share one IP limit.

## Claude app (local MCP server)

Unfurl has a small MCP server (D-191, #107): the Claude Desktop app (or Claude Code) can
read and change your Learning plan in a chat, like the Notion connector. It runs inside
the personal instance's container and talks over stdin/stdout; nothing is opened to the
internet. Claude uses your own Claude subscription (no Anthropic API key).

1. Start the personal instance (`scripts/start_personal.sh`).
2. Claude Desktop › Settings › Developer › **Edit Config**, and add (use your account's
   email; `which docker` shows the path, Claude Desktop does not read your shell's PATH):

   ```json
   {
     "mcpServers": {
       "unfurl": {
         "command": "/usr/local/bin/docker",
         "args": ["exec", "-i", "unfurl-personal-app",
                  "python", "-m", "app.mcp_server", "--email", "you@example.com"]
       }
     }
   }
   ```
3. Restart Claude Desktop. Ask e.g. "What's on my learning plan this week?"

- **Allow carefully:** reading tools can be allowed always. `apply_changes` and
  `undo_changes` change many tasks at once: never choose "Always allow" for them, so you
  confirm every bulk change after reading its preview. The same for `delete_task` and
  `archive_goal`: they hide a task or a whole goal (both can be undone with
  `undo_changes` for 24 hours; a deleted task is never removed from the database).
- **Archived goals** disappear from the plan, the reminders and the weekly target, with
  their tasks; their history stays. On the Learning page, "Show archived (n)" under the
  Goals card lists them with "Unarchive".
- **Applications:** Claude can add a job you ask for (`add_application`: a link, the posting text or both; the same link is never added twice, and without a link it asks you first when the company and title are already there), list and read your applications (the posting text only through `get_job_posting`), add notes, set or finish the next step, save an interview and change the status. A change that would lock a linked CV or cover letter for good asks Claude to check with you first (`confirm_lock`). `schedule_interview` and `update_application_status` also ask for permission each time: don't "Always allow" them. **AMS:** a job from AMS has the source `ams` (an `ams.at` link, or "it came from AMS" when adding; `set_application_source` marks an older one). Ask "list my AMS applications" for the AMS reports; editing the job on the web keeps the label.
- **Canva documents (D-207):** with Settings › Documents set to Canva, Claude can list your Canva masters and job copies (`list_canva_documents`) and add one by its link (`link_canva_document`, e.g. "add https://www.canva.com/design/… as the CV copy for Northwind"). A job copy given an application is used for it unless a sent document is in the way. Unfurl only stores the link and the title; Claude reads or edits the design itself through Claude's own Canva connector (Settings › Connectors in Claude Desktop), which is separate from Unfurl.
- **Fit check and document review (M15b, D-209, D-210):** pick the prompt `fit_check` or `review_documents` in Claude Desktop (the "+" menu, then Unfurl) and give the application's number, or paste the text the Apply tab shows under "Ask Claude". Claude reads the saved posting (`get_job_posting`; the text is marked as data, not instructions), your Canva copies (`get_application_documents`, then its Canva connector), answers in the chat and saves the result (`save_fit_analysis`, `save_document_review`). Each save adds a new result; Claude never changes or deletes one. Come back to the Unfurl tab and the Apply tab shows it; tick the comments while you edit in Canva. Delete old results in the app (with Undo); at 50 per application or document saving is refused.
- **Mock interview (M15c, D-211):** pick the prompt `mock_interview` (application number, optional number of questions) or paste the text from Interview prep › Practice with Claude. Claude reads `get_interview_prep` (your answer drafts, notes, stories and what needed work last time) and `list_stories`, asks one question at a time (also in voice mode) and saves the session with `save_practice_session`. In Interview prep, "Save as answer draft" keeps an answer for a likely question; it never overwrites a draft you wrote (it goes below it) and has Undo.
- **More than two tasks** (shift the plan, add a block) always go through a preview
  (`propose_learning_changes`) that changes nothing until you say yes. An applied change
  can be undone within 24 hours. Nothing can be deleted.
- After `scripts/start_personal.sh` rebuilds the container, Claude Desktop reconnects on
  its next restart.
- Claude Code: `claude mcp add unfurl -- /usr/local/bin/docker exec -i unfurl-personal-app python -m app.mcp_server --email you@example.com`.
- Development: `uv run python -m app.mcp_server --email you@example.com` uses the
  development database.

