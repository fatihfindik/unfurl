# Unfurl — Learning Log

> 3–5 points at the end of every milestone (WORKFLOW §6), in my own words.

---

## M0 — Project skeleton (2026-11-10 – 2026-11-13)

**What I learned**
- Git flow: I create a branch, write code and commit it on my own machine, then push it to GitHub. I open a PR: CI runs the tests there and I review the changes. Then the branch is merged into main.
- Different checks catch different risks. Automated tests only check the scenarios someone wrote. That is why, with all tests passing, I still found the hover problem in my own UX test and the shutdown problem in the Docker test.
- The server is like a call center waiting for requests: while it runs the site exists, when it stops the site is gone. FastAPI is the brain that makes the decisions. The database only stores the data.
- SQLite is a single file: fast for development, but only one write at a time. Postgres is a separate server: it handles many users and the data survives when the app is rebuilt. That is why production uses Postgres.
- `fastapi dev` is for daily development and is fast. Docker is a rehearsal in a production-like setup. Only the Docker test showed that the app ignored the shutdown signal (exit 137).

**What was hard**
- Too many steps and terminal tabs at once got confusing; going one step at a time fixed it.
- When Claude Code started the server in the background, my changes did not show up; it took time to understand what was running where.
- Docker, databases and servers felt abstract at first; concrete examples and analogies made them click.

**What I will do differently**
- Check that a version tag really exists before using it (the first CI run failed because `setup-uv@v10` did not exist).
- Always run the server in my own terminal: left tab Claude Code, right tab server.
- Give Claude Code explicit instructions instead of "continue": "push" / "don't push, show me first".
- Check the permission mode (manual / auto) at the start of every session.

**SPEC / WORKFLOW changes?**
- SPEC: yes. v2.1.1 (focus ring on all interactive elements) and v2.1.2 (theme picker as a single icon + dropdown). The claude.ai project copy will be refreshed after the merge.
- WORKFLOW: yes. The §6 learning log template is now in English.

## M1a — Auth core (2026-11-13 – 2026-11-14)

**What I learned**
- A spec that looks clear is not always ready. A second review found 8 open
  questions in M1 (open redirect, login lockout, session invalidation…).
  The one who writes the plan should not be the only one who checks it.
- The repo is the single source of truth. The claude.ai copy of SPEC is only
  a mirror: changes are committed in the repo first, then the copy is refreshed.
- Each document answers one question: SPEC = what, DECISIONS = why,
  plans/M{n}.md = how (for one milestone).
- Security is mostly small details: resetting the session on login (session
  fixation), allowing only local paths in `next=` (open redirect), a max
  password length, and the same response time for unknown emails.
- A subagent is just a markdown file in `.claude/agents/`. The description
  says when it is used, the tools say what it may touch.

**What was hard**
- It was not clear what to do in claude.ai and what in Claude Code; I lost
  time passing screenshots between them.
- Long plans in the terminal are hard to read in full.
- The subagent idea felt complicated when it came at the end of a long session.

**What I will do differently**
- Code and commits in Claude Code; claude.ai only for decisions, summaries
  and this log.
- Plans are reviewed by a `plan-reviewer` subagent before I approve them.
  I read its report and answer its questions instead of scrolling the
  whole plan in the terminal.
- Even in auto mode, ask Claude Code to stop before every commit.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.3 (M1 split into M1a/M1b, auth rules in §6.1, `session_version`).
- WORKFLOW: yes, to do in the retro: new roles (§1, §4) and the
  `plan-reviewer` subagent.

## M1b — Auth email flows (2026-11-14)

**What I learned**
- A link can carry its own proof. Verify and reset tokens are signed with the
  secret key: anyone can read them, nobody can change or forge them, so the
  database doesn't store them. A different "salt" per purpose means a verify
  link can never reset a password.
- A reset link can be single use without a table: it carries a fingerprint of
  the current password hash, so it stops working the moment the password changes.
- Security can depend on timing. Sending the email after the response means
  "forgot password" takes the same time for known and unknown emails, so nobody
  can find out which emails have an account.
- Reviews catch what the author can't see. `plan-reviewer` found that my lockout
  could end after 1 minute instead of 15 (before any code was written);
  `security-reviewer` found reset tokens in the server log. Its first fix would
  not have worked, so a reviewer's suggestion needs checking too.
- Tests can fake the outside world: monkeypatch swaps the email sender for a
  list (`outbox`), freezegun moves the clock 48 hours forward, and an autouse
  fixture resets the in-memory counters before every test.

**What was hard**
- Many new security ideas at once (tokens, salt, enumeration, lockout). I needed
  them explained from the beginning before I could follow the decisions.
- It was not always clear why a step was needed (updating the README, how much
  of the manual test to do).
- Many approval stops in one session.

**What I will do differently**
- Ask for a short plain-language explanation of the new ideas at the start of
  the milestone, not at the end.
- Keep the manual test short: look at the screens and the main flow; the
  automated tests cover the rules.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.4 (§6.1: fixed 15-minute lock, forgot-password limit per IP,
  after a reset the email counts as verified and the lockout is cleared).
- WORKFLOW: maybe, to discuss in the retro: define the manual acceptance test
  as a short check of screens and main flows.

## M2a — Profile sections (2026-11-15)

**What I learned**
- One route pattern can serve many similar things. Six list sections (experience,
  education, skills, languages, certifications, projects) share five routes
  `/profile/{section}/...` and a small `SECTIONS` table (D-031), instead of about
  30 almost identical routes. The tests loop over the same table.
- Ownership can be checked through a join. Profile rows have no `user_id`; every
  lookup joins to `Profile` and filters by `Profile.user_id` (`get_owned_item`,
  D-032). Someone else's row, a missing row and a bad id all give the same 404.
- SQLite ignores foreign keys unless you turn them on per connection
  (`PRAGMA foreign_keys=ON`, D-034). But not in migrations: a batch migration
  copies and drops a table, and with foreign keys on, that drop would delete the
  linked rows too.
- htmx does not put 4xx answers into the page, so form errors come back with 200
  and the error message; tests check the message and that the database did not
  change, not the status code.
- A manual test finds what automated tests can't: the page had no max width,
  Save and Cancel had different heights, and the "Resend email" button didn't
  look like a button. All tests were green, but the screens still needed work.

**What was hard**
- The manual test checklist was long; I got lost in it and asked for it several
  times. Rate limits (register 5 per hour) blocked me in the middle of testing.
- Browser differences: Safari's AutoFill icon and "Save password" popup looked
  like app bugs, DevTools had to be turned on in Safari, and `localhost` and
  `127.0.0.1` keep separate cookies.

**What I will do differently**
- Get a short manual checklist per milestone (screens and main flow), in the
  order I will click through it, and say up front which limits can block me.
- Use Chrome and `localhost:8000` for testing.
- Compare the screens with the prototype before the PR, not only the features.

**SPEC / WORKFLOW changes?**
- SPEC: no. Personal info redesign and footer position go to M2b (#21).
- WORKFLOW: maybe, to discuss in the retro: the manual acceptance test should be a
  short, ordered checklist with test accounts and known limits listed first.

## M2b — Profile order, photo and strength (2026-11-15)

**What I learned**
- An uploaded file is never stored as it came. Pillow reads what the file really is
  (the name can lie), checks the size and the pixel count before decoding (a small
  file can claim a huge image), and draws the pixels into a brand-new image, so no
  EXIF, GPS or other metadata survives. The file gets a random name, and the photo is
  served only to its owner, through a URL without an id.
- When code runs matters as much as what it does. FastAPI reads a request body before
  the dependencies run if the route has `Form(...)` parameters, and our CSRF check
  read file uploads before refusing them. The security review found this; now a file
  upload without the htmx header is refused without being read.
- Drag and drop needs a keyboard way too. The ↑ / ↓ buttons are hidden with opacity
  (not removed), so mouse users see a clean row and keyboard users still reach them
  with Tab; htmx puts the focus back with `autofocus` after the swap.
- One small event can keep the page in sync: every save answers with
  `HX-Trigger: profile-changed`, and the Profile strength card reloads itself.
- Reviews at both ends pay off. `plan-reviewer` found two blockers before any code
  (the size check would run too late, the Docker volume would not be writable), and
  `security-reviewer` found five more things after the code was written.

**What was hard**
- Many small UI decisions came up while testing (arrows, icons, the footer, the
  Personal info card), on top of the planned work.
- Some behaviour can only be checked in a real browser (drag and drop, file picker),
  because the automated tests don't run JavaScript.

**What I will do differently**
- Look at the prototype and decide the icons and button style during Design, so
  fewer UI changes come up in the middle of Build.
- Try the JavaScript parts in the browser right after each step, not at the end.

**SPEC / WORKFLOW changes?**
- SPEC: no. New decisions D-036…D-041 in DECISIONS (Pillow, SortableJS, photo storage
  and upload rules, strength card refresh, Personal info card redesign).
- WORKFLOW: maybe, to discuss in the retro: add "icons and button style" to the
  Design checklist for screens with many actions.

## M3a — CV documents, editor and preview (2026-11-15)

**What I learned**
- A document can be a frozen copy of other data. A CV is a snapshot of the profile
  stored as JSON (`CVContent`), so editing the CV never changes the profile, and
  changing the profile never changes a CV that was already made.
- Rules belong in one place. Every master, version and lock rule lives in
  `document_service`; routes only call it. "A locked CV never changes" and "a
  master changes only after Edit master" are checked there, so no route can forget.
- The database can enforce rules too: a partial unique index allows only one master
  per language, and a unique (master, version) pair stops two clicks at the same
  moment from creating the same version number. Autogenerate wrote the index
  condition in SQLite's dialect, which would have broken Postgres; the plan reviewer
  had warned about exactly this.
- Using the app finds what tests can't: an empty title blocked every other change,
  "Save as new version" made identical copies (v8…v13), and two buttons did the same
  thing before applications exist. Each became a small rule (partial save, "nothing
  changed", Duplicate waits for M4).
- The same HTML template drives the live preview now and the PDF later, so what the
  user sees is what they will download.

**What was hard**
- Deciding how a master may be edited: SPEC, CLAUDE.md and my first plan didn't
  agree. The plan reviewer caught it before any code.
- Many UI rounds on the editor (read-only look, error box, icons, tooltips, page
  width).

**What I will do differently**
- Click through a new screen right after it is built, before moving on, so UI
  feedback comes one step at a time.
- Ask Claude to run the browser checks when the change is mostly JavaScript.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.6 (M3 split into M3a/M3b) and v2.1.7 (Duplicate and "All
  documents" wait for M4, no new version from an unchanged draft). Decisions D-042…D-050.
- WORKFLOW: maybe, to discuss in the retro: a short browser check by Claude at the
  end of each Build step that changes JavaScript.

## M3b — CV as PDF: 3 templates × 3 languages (2026-11-16)

**What I learned**
- A PDF can be made from the same HTML and CSS as the web page. WeasyPrint turns
  the preview template into an A4 PDF, so the download looks like the preview. It
  needs a system library (Pango), which must be installed on my Mac, in Docker and
  in CI: a Python package can depend on things `uv` can't install.
- A tool that reads HTML can also fetch files and URLs. The PDF renderer gets an
  allow-list (our stylesheets, our fonts, the CV photo) and refuses everything
  else, so no CV content can make the server read a local file or call an address.
- "Looks right" and "reads right" are different tests for a PDF. Turkish letters
  were drawn wrong while the text layer was correct, and bullet marks came at the
  end of the text an ATS reads. Both needed a look at the real PDF and then a test
  that fails with the old setup.
- Private data is copied only when asked for. Photo, date of birth and nationality
  go into a CV only while their box is on, and are removed when it goes off. The
  security review still found one path that forgot the rule (copies lost the
  nationality box but kept the value): a rule needs a test on every path.
- Text in a response header must be cleaned like text in HTML. The file name comes
  from the user's name, so only letters, digits, "_" and "-" survive, with a plain
  ASCII name for old browsers and the real letters in `filename*`.

**What was hard**
- Pango on macOS: `uv run` drops the variable that tells the system where Homebrew
  libraries are, so the app sets it itself before loading WeasyPrint.
- The photo hint on the profile page took three designs before the GitHub-style
  "Edit" menu felt right.

**What I will do differently**
- Open the real output (PDF, email, file) early, not only the tests.
- Show a reference I like (as with GitHub's photo menu) at the start of a UI
  discussion instead of after two rounds.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.8 (`show_nationality`, private details off by default and copied
  only while on, CV language fixed at creation). Decisions D-051…D-059.
- WORKFLOW: no. Notes for M13: rate limit per user for the PDF route, a cap on
  parallel PDF renders, a request body size limit, delete photo files with the account.

## M4a — Applications board (2026-11-16)

**What I learned**
- Undo without a table: the server writes "what to take back" into a small note,
  signs it with SECRET_KEY and gives it to the toast. Anyone can read the note, but
  nobody can change or forge it. Undo only works while that action is still the
  newest change, so an old Undo never overwrites a newer one.
- The server can tell the page what happened through a response header
  (`HX-Trigger`): show a toast, reload the board, close the modal. The page listens
  and asks for the board again, so the screen always shows what is stored. HTTP
  headers only carry ASCII, so "Şişecam" is written as \u escapes (json.dumps).
- Sorting and numbering: dragging a card sends "the card above it", not a number,
  because with filters or "Show more" the screen is not the whole column. A separate
  `last_activity_at` keeps "Updated" honest when neighbours are renumbered.
- Comparing text for people is harder than `lower()`: "İstanbul".casefold() is not
  "istanbul". One `search_key()` (Turkish letters, accents removed, casefold) is
  used for search and sorting, the same in SQLite and Postgres.
- Browsers keep old files: after a change the page came with an old stylesheet.
  A `?v=<time changed>` on our own CSS and JS fixes it for good. And with
  hx-history="false" the back button asks the server again, which then has to send
  the whole page, not a piece.

**What was hard**
- Things only a real browser shows: the old cached stylesheet, a card that couldn't
  be dropped into the closed Rejected column (it was hidden while dragged), the back
  button returning half a page.
- Seeing the same information twice on the board (summary cards and column
  headings) only became obvious on the real screen.

**What I will do differently**
- Look at the first screen of a milestone early, before the details, so layout
  questions (like the summary cards) come up in step 2, not step 6.
- Keep a test account with a known password for local testing.

**SPEC / WORKFLOW changes?**
- SPEC: yes. v2.1.9 (M4 split into M4a/M4b/M4c), v2.1.10 (M4a Design decisions:
  `last_activity_at`, work mode in Add job, archive from the list row, keyboard
  status change in M4b), v2.1.11 (summary cards only above the list). Decisions
  D-060…D-070.
- WORKFLOW: no. Notes for M13: key the rate limits by user behind a proxy, the
  2,000-job cap can be passed by a few with parallel requests (D-061).

## M4b — Application detail and next step (2026-11-17)

**What I learned**
- Compute instead of store: the next step ("Apply by", "Follow up", "Send a
  thank-you note") is worked out from the status every time. Rules that change
  with time ("the interview is over") then need no background job and are never out
  of date. Only what the user sets by hand is saved.
- Pure functions are easy to test: the rules get the application and "now" as
  arguments and never read the clock or the database, so 30 tests run in a tenth of
  a second without freezing time.
- Time zones: store UTC, show local. "Today" is the user's today (00:30 in Vienna is
  still yesterday in UTC), and twice a year a local time happens twice or not at all.
- A safer Undo: each token keeps only the fields its action changed, with their
  values before and after. Undo writes the old values back only while the fields
  still hold the "after" values (compare-and-set), so a token works once and never
  overwrites a newer change, even for actions that write no timeline entry (Snooze).
- htmx attributes are inherited: an `hx-select` on the page wrapper also applied to
  the buttons inside and swallowed their answers. `hx-disinherit="*"` stops that.

**What was hard**
- Getting "Done" right: one "done" timestamp could not tell which step was finished
  and the thank-you → follow-up rule looped. The plan reviewer caught it before code.
- Testing the browser parts while the dev server was off: they are listed for the
  manual test.

**What I will do differently**
- Write the edge cases of a rule (Done, all-day, DST) into the plan as a table, then
  turn each row into a test.
- Keep the dev server running (or ask) before a long build session, so every step can
  be checked in the browser.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.12 (computed next step, Done rule, time zone, `snoozed_until`,
  Needs attention labels, Details form, no Apply tab until M7). Decisions D-071…D-079.
- WORKFLOW: no. Notes for M11: reminders narrow down in SQL, then call the same
  `next_step()`; deduplicate notifications by (application, type, date).

## M4c — Documents in applications (2026-11-17, built overnight by Claude)

**What I learned**
- Two links that look the same can mean different things: `CVDocument.application_id`
  says "made for this job" (several versions), `Application.cv_id` says "the one used
  now" (one). Writing that rule down first kept the code simple.
- "What did I send?" needs a frozen copy: locking the CV is not enough, because a
  document could later be deleted. `ApplicationDocument` keeps the content itself.
- Undo of a delete without soft-delete flags: the row goes to a small trash table for
  two minutes and comes back as a new row. No query anywhere has to learn about
  "deleted" rows, and deleted personal data really goes away soon after.
- Putting a row back is harder than deleting it: its version number, its master or
  its language's master may have been taken meanwhile. Each case needs a rule and a test.
- One transaction for one user action: status change, lock, sent copy and timeline
  entry are saved together, or not at all.

**What was hard**
- Deciding alone: Fatih was asleep, so every product choice is written in the plan as
  "Claude karar verdi", for him to review in the morning.

**What I will do differently**
- Fatih: read `docs/plans/M4c.md` (decisions) and try the manual list in the PR.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.13 (application_id vs cv_id, lock on every move into a sent status,
  version numbers per master, trash for undo, AI milestones later). D-080…D-088.
- WORKFLOW: D-087 (overnight: Claude merges) and D-088 (AI milestones after M10/M11)
  are exceptions to discuss in the retro. CLAUDE.md: the rule "never edit a locked
  version" has one exception now (Undo of the lock within 60 s, D-082); Fatih may want
  to add that sentence to CLAUDE.md himself.


## M10 — Learning (2026-11-18, log written by Claude at Fatih's request)

**What I learned**
- A computed value can't go stale: the streak and a goal's progress are worked out on
  every request instead of being stored, so ticking or deleting a task never leaves an
  old number behind (D-091, D-096).
- `CASCADE` and `SET NULL` mean different things on delete: a goal takes its tasks
  with it, but the study logs stay with an empty link, so past hours and the streak
  don't change (D-095).
- Send the wanted state, not "toggle": the task box posts `done=yes` or `done=no`, so a
  double click can't flip it twice.
- Compare, then write: Undo only acts if the task is still as the action left it;
  otherwise it says "Nothing to undo." instead of overwriting a newer change.
- A separate salt per kind of undo token keeps one kind from passing as another.

**What was hard**
- Code was started before the plan was approved; the plan-reviewer caught it, and the
  draft was reviewed again in step 1.
- Restoring a goal is more than one row: goal, resource, tasks and logs come back with
  new ids and have to be linked to each other again.

**What I will do differently**
- Write the plan and the decisions first, code only after approval (WORKFLOW Design).
- Keep test helpers tied to clear markers in the HTML; a helper that cut the page at
  the first `<details>` broke when the task menu (also `<details>`) was added.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.14 (streak computed per request, rest days count when studied,
  NotificationPreference with `rest_days` only, reschedule and delete with Undo,
  fit-gap goals moved to M7, Next reminder to M11). D-089…D-096.
- WORKFLOW: no.

## M11a — Notifications: bell, panel, scheduler (2026-11-18, log written by Claude)

**What I learned**
- One rule, one place: the reminders come from the same `next_step()` as Needs
  attention, so the bell and the Applications page can never disagree about a day.
- A unique key with the step's day plus a short window (7 days) stops duplicates
  without a separate "sent" table, and survives the cleanup of old notifications.
- A background job needs its own session and small commits: one user's problem is
  rolled back alone, the other users still get their reminders.
- Times on a server: Docker runs in UTC, so the scheduler gets the Vienna time zone
  explicitly, or "03:00" would be 04:00 or 05:00 for the user.
- Testing a race needs the second writer to come at the right moment (after the
  "does it exist?" check), from its own session; otherwise the test proves nothing.

**What was hard**
- The first plan kept the duplicate key only on the notification row; after the
  cleanup the same reminder would have come back. plan-reviewer caught it.

**What I will do differently**
- Check generated migrations against Postgres types (autogenerate wrote a SQLite
  default `sa.text("1")` for a boolean).
- Run time-zone tests with `TZ=UTC` too: my Mac is in Vienna, so a cron trigger without
  its own time zone passed locally and failed on CI (it would have run at 04:00 in Docker).

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.15 (M11 split into M11a/M11b, reminders from `next_step()`, 7-day
  window, `application_id` and `dedupe_key`, the 200 cap deletes read ones only).
  D-097…D-106.
- WORKFLOW: D-097, manual testing once at the end of the app.

## M11b — Notifications: settings, time zone, study reminder (2026-11-18, log written by Claude overnight)

**What I learned**
- A `ContextVar` is a "global per request": the middleware puts the user's time zone
  in it, every `clock` function reads it, and 60 call sites didn't have to change.
  Sync routes run on a thread pool, but each call gets a copy of the context.
- A copy goes one way only: a sync dependency (`current_user`) runs in its own copy,
  so a value it sets never reaches the route. That is why a zone changed on another
  device is used from the next request.
- "All day" dates stored as 00:00 belong to a time zone; when the zone changes they
  have to move with it, while real times (an interview at 10:00) stay the same moment.
- An email link that changes something must not do it on GET: mail programs open
  links by themselves. GET shows a button, POST does the change.
- Side effects after the commit: the email goes out only when this run wrote the
  reminder row and the commit worked, so two runs can never send two emails.

**What was hard**
- Keeping three time zones apart in tests (the test machine's, Vienna, the user's);
  `TZ=UTC` runs catch mix-ups.

**What I will do differently**
- Write the "when is the next one?" logic next to the "is one due now?" logic, from
  the same helpers, so the Learning card and the scheduler can't disagree.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.16 (`User.timezone` nullable and detected, all-day dates move,
  study reminder only with a planned task, email turn-off page, streak milestones,
  Settings › Notifications, Next reminder card). D-107…D-115.
- WORKFLOW: no.

## M13a — Polish: error pages, loading, empty states, sign out, Settings › Documents (2026-11-18, log written by Claude)

**What I learned**
- Starlette has two places for errors: `ExceptionMiddleware` (404, 403, … inside all
  other middleware) and `ServerErrorMiddleware` (500, the outermost). A 500 handler
  runs outside our `SecurityHeaders`, so it has to add the headers itself, and it must
  not touch the session or the database: they may be what broke.
- htmx reads `HX-Trigger` on every answer, errors too. So the server can explain an
  error with a toast and the page stays as it is.
- `hx-disabled-elt` is inherited like most htmx attributes: one rule on `<body>` guards
  every form, `this` covers a button that sends its own request, `unset` opts a form out.
- With the session in a signed cookie, the server can't "delete" one session. A
  version number per user is the switch: raising it ends every copy of the cookie.
- A test that freezes time can still meet real time: a library's background thread
  (the rate limiter's cleanup) doesn't see freezegun's clock.

**What was hard**
- Finding every element that sends a request: tags span lines and contain Jinja, so a
  regex was too slow; a small tag scanner in the test does it.

**What I will do differently**
- Check each test's text against random data in the page (a CSRF token can contain "B1").

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.21 (error pages, spinner, empty states, sign out on every device,
  Settings › Documents). D-125…D-129. Earlier the same day: M13 split (D-123, D-124).
- WORKFLOW: no.

## M13b — GDPR: export, account deletion, Settings › Account, legal pages (2026-11-18, log written by Claude)

**What I learned**
- A big download doesn't have to fit in memory: a generator yields the JSON piece by
  piece and `StreamingResponse` sends each piece; rows come in batches (`yield_per`).
  The stream needs its own database session, because the route's one closes first.
- "No table forgotten" can be a test: walking the foreign keys back from `user` finds
  every table that belongs to a user, also the ones without a `user_id` column.
- `ON DELETE CASCADE` turns "delete everything of this user" into one `DELETE`, but
  files on disk are outside the transaction: delete them only after the commit.
- Rotating the whole session after a password change would also rotate the CSRF
  token, and the open page would get 403 on its next request; updating only the
  version number is enough for a user who is already signed in.
- Personal data (the Impressum) belongs in `.env`, not in a repository that may be
  public; tests set those variables to empty so the real values never show up.

**What was hard**
- Comparing table counts on Postgres: the "before" snapshot has to be taken before
  the user being deleted exists.

**What I will do differently**
- Keep one helper that fills every table (`tests/account_data.py`) and reuse it for
  every "all of a user's data" test.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.22 (export format and exclusions, deletion with the login lockout,
  Settings › Account, legal pages with `LEGAL_*`, minimum age 16). D-130…D-133.
- WORKFLOW: no.


## M6a — Chrome extension without AI (2026-11-18, log written by Claude)

**Concepts**
- A browser extension popup is its own small web page. With Manifest V3 and
  `host_permissions`, its `fetch` to Unfurl isn't blocked by CORS, so the server
  sends no CORS headers; an `Origin` check is only a second wall behind the token.
- API tokens: the raw value is shown once and only its SHA-256 hash is stored. A
  random 32-byte token needs no slow, salted hash like a password does. Tying each
  token to `session_version` means every "sign out everywhere" event also signs the
  extension out, with one check in one place.
- Bearer token instead of the session cookie: a web page can make the browser send
  cookies, but not a token it doesn't know, so the API needs no CSRF protection.
- An ASGI middleware sees the raw request before FastAPI parses it; that is the place
  for a body size limit, because FastAPI reads the JSON body before any dependency runs.
- `activeTab` + `chrome.scripting.executeScript`: the extension gets access to a tab
  only when the user clicks, and the injected script runs in an isolated world.
  Data from the page (JSON-LD) is untrusted: parse it in `try`, cap its size, turn
  HTML into text with `DOMParser`, and only ever use `textContent` and `.value`.
- A migration that fills a new column keeps a frozen copy of the function it uses;
  a test checks that the copy and the app's function still agree.

**What was hard**
- A `ContextVar` set inside a sync FastAPI dependency doesn't reach the route (sync
  dependencies run in a worker thread), so the user's time zone is set in the route.
- Normalizing job links: dropping the query string works for LinkedIn but merges
  different jobs on company pages (`?jobId=17` vs `?jobId=18`).

**What I will do differently**
- Run only the related tests while working and the full suite once before each commit.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.24 (M6 split into M6a/M6b, tokens tied to the session version,
  Bearer-only API without CORS, body limit, URL rules). D-135…D-141.
- WORKFLOW: no.

### M6a — Manual test addendum (2026-11-20, written by Claude)
- Automated tests don't show that the extension works on real sites: LinkedIn had
  changed its job page (random class names, no JSON-LD), and only the manual test
  found it. Fixed in PR #71 (D-144) before the tag.
- On sites that change often, read what stays stable instead of CSS classes:
  accessibility labels (`aria-label`), the page title, `data-testid`.
- A job opened next to search results lives at another address (karriere.at keeps
  its id in `#…`). "Already saved" must use the job's own link, or different jobs
  look like the same one.
- A fix that changes a product rule (here SPEC §7.2) is approved before it is coded,
  and the SPEC changes in the same PR.

## M8a — Cover letters: model and editor, no AI (2026-11-21, log written by Claude)

**Concepts**
- A refactor that only moves code (the CV rules into `lineage.py`) is its own commit,
  proved by the old tests passing unchanged. The second document type then reuses the
  rules instead of copying them, so CVs and letters can't drift apart.
- Rules live in the service, not only in the template: a locked letter or a master
  without "Edit master" is refused there (409), whatever the request looks like.
- User text is shown escaped (`{{ }}`, never `|safe`); line breaks are kept with CSS
  `white-space: pre-line` instead of turning `\n` into `<br>` by hand.
- "Today" depends on where the user is: at 23:30 UTC it is already the next day in
  Vienna, so the date line uses the user's time zone (tested with a frozen clock).
- Autosave with htmx: `hx-trigger="input delay:500ms"` waits until typing pauses, and
  `hx-sync="this:replace"` cancels an older save that is still running.

**What was hard**
- Undo for letters has the same edge cases as CVs (master gone, newer master, version
  number taken, the 100-letter limit); they only showed up when listed one by one.

**What I will do differently**
- Read the browser console during the visual check: it showed an htmx warning on
  every page (`hx-disabled-elt` inherited by elements without a submit button).

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.33 (cover letter fields, shared lineage rules, date and salutation
  by language, "Refresh from profile"). D-152…D-154.
- WORKFLOW: no.

## M8b — Cover letter: PDF and applications (2026-11-23, log written by Claude)

**Concepts**
- Two tables that point at each other (`application.cover_letter_id` ↔
  `coverletter.application_id`) need a named foreign key created after both tables
  (`use_alter=True`), and `ON DELETE SET NULL` on both sides, so deleting either row
  never fails.
- A shared helper for the second document type: `copy_groups` and `has_sent` take a
  CV or a letter, so the rule is written once and both types behave the same.
- Undo stores what it needs on the server (`_used_by` in the trash row) and checks
  everything again when it runs: the application is still the user's, its place is
  still empty, and it was not sent meanwhile.
- `Content-Disposition` with a user-chosen file name: an ASCII fallback with only safe
  characters plus a percent-encoded UTF-8 name (`filename*`), so quotes, `;` or line
  breaks can't break the header.
- A frozen date: a sent letter shows the day it was locked (in the user's time
  zone), a draft shows today.

**What was hard**
- A rule the page enforces is not a rule yet: the page hid the picker for a sent
  letter, but a hand-made request could still replace it. The test-writer and the
  security review both found it; the check now lives in the service and the router.

**What I will do differently**
- For every "the button is hidden when…" ask: what does the endpoint do if someone
  sends the request anyway? Write that test with the feature.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.34 (cover letters on applications, lock on send, PDF, Duplicate,
  Copy text, grouping). D-157…D-163.
- WORKFLOW: no.

## M9a — Apply flow without AI (2026-11-23, log written by Claude)

**Concepts**
- Tabs as plain links with the tab in the address (`?tab=details`): no JS, a reload or
  a shared link keeps the tab, and the page's own htmx reload asks for the same tab.
- One Jinja macro for a repeated piece of UI (`document_block`): the Documents card,
  Apply › Prepare and Progress all show the same CV/letter block. An `id` prefix keeps
  the ids unique when the macro is used twice on one page (`<label for>` needs that).
- A rule-based checklist as a small, pure service (`final_check_service.run`): it gets
  the objects and "today", returns plain dataclasses, and is unit-tested without a
  database.
- Reuse instead of new endpoints: "Mark as applied" and "I got an interview" send the
  status picker's request, so locking, sent copies and Undo stay in one place.
- A `<dialog>` that loads its content with htmx and lives outside the part of the
  page that reloads, so a change on the page doesn't close it.

**What was hard**
- Where a "fix" link should go: name, email and experience come from the profile,
  not the CV editor. The plan-reviewer caught it before any code was written.

**What I will do differently**
- Look for an existing component before planning a new one (`components/drawer.html`
  and `data-dialog-load` were already there).

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.35 (tabs, Apply flow, rule-based Final check, drawer, Progress).
  D-151, D-164…D-167.
- WORKFLOW: no.

## T1 — Four small fixes: #85, #88, #89, #90 (2026-11-23, log written by Claude)

**Concepts**
- DNS rebinding: a page points its own domain at 127.0.0.1, so the browser treats our
  local app as "same origin". Checking the Host header (Starlette
  `TrustedHostMiddleware`) stops it; the order of middlewares decides whether the 400
  still gets the security headers.
- Starlette parses a form once and caches it. The first parse decides the limit, so a
  route's smaller limit has to count the fields again afterwards.
- A confirmation that lives in the URL can be skipped by any link. A value kept in the
  session and given out only by a CSRF-protected POST can't be guessed from outside.
- `secrets.compare_digest` refuses `str` with non-ASCII characters: compare bytes.
- Inherited htmx attributes apply to every request below them; putting a rule where it
  is needed keeps the console clean.

**What was hard**
- The first #88 idea (read the raw body in the CSRF check) would have broken every
  normal form: FastAPI reads `Form()` bodies before dependencies run. The
  plan-reviewer caught it before any code was written.

**What I will do differently**
- When a value goes into a URL, also ask: does it end up in logs and browser history?

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.36 (§10.1: Host check, form field limit). D-168…D-171.
- WORKFLOW: no.

## M13d — Portfolio README (2026-11-25, log written by Claude)

**Concepts**
- A README has a reader: a portfolio visitor wants what it is, pictures and how it was
  built; operating notes belong in a separate file (`docs/DEVELOPMENT.md`, D-172).
- Screenshots from a fictional demo account in its own database (`demo.db`), never from
  real data. The seed script refuses any other database and any database with users.
- Playwright drives a fresh browser profile from a script: same viewport and theme for
  every shot, and no bookmarks or extensions in the picture.
- A Mermaid diagram is text in the README; GitHub draws it, and it changes with the code
  in the same PR (D-174).
- Taking screenshots is also a test: the empty notification panel showed a bug that
  every pytest test missed (#95). htmx children inherit `hx-target`, so the badge
  inside the bell button replaced the panel body.

**What was hard**
- Claims in a README go stale or are slightly wrong ("tests run on Postgres in CI");
  every sentence was checked against the code and `ci.yml`.

**What I will do differently**
- Look at the real page in a browser for any htmx change, not only at the test results.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.37 (M13d details, §4 tree). D-172…D-174.
- WORKFLOW: no.

## M14a — Interview prep tab (2026-11-26, log written by Claude)

**Concepts**
- A GET request must never write: "open the tab and the starter questions appear"
  became a "Start interview prep" button (POST). Browsers, link previews and HEAD
  requests may open a page without the user asking (D-142, D-178).
- A race condition: two clicks at the same moment can both see "not started yet".
  One conditional `UPDATE … WHERE interview_prep_started_at IS NULL` checks and writes
  in a single step; only the request that changed a row adds the questions.
- A row lock (`SELECT … FOR UPDATE`, Postgres) makes two "Add" requests wait for each
  other, so a limit like 100 questions can't be passed by sending them together.
- Saving while typing without losing the text: the answer to an autosave is only the
  "Saved" note, and `hx-swap-oob` updates the "{n} of {m} answered" count elsewhere on
  the page. Reloading the whole page would have thrown away the cursor and new text.
- HTML rules matter for accessibility: a `<form>` can't sit inside a `<label>`, so the
  label points at the checkbox with `for`/`id` instead.

**What was hard**
- The issue was written for an AI version; finding the useful no-AI core and splitting
  it into two milestones (M14a, M14b) came before any code.

**What I will do differently**
- Check the URL space before naming routes: `/applications/{id}/interview` already
  existed, so the new routes became `/prep/…`.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.38 (M14a, M14b, §5.5b, §6.7, §6.11, §17.1). D-175…D-180.
- WORKFLOW: no.

## M14b — Interview prep: STAR story bank (2026-11-26, log written by Claude)

**Concepts**
- Reusing a generic design: Stories became one more `Section(...)` on the profile, so
  add, edit, delete + Undo and reorder came from the existing routes. Leaving a model
  out of a list (`CV_SECTIONS`, profile strength) is as important as adding it (D-181).
- A foreign key only checks that a row exists, not who owns it: `experience_id` must
  also belong to the same profile, both in the form and in Undo (D-182).
- A link table (`InterviewStory`) joins two things many-to-many; `ondelete=CASCADE`
  removes the links with the story, and Undo has to bring them back by hand (D-184).
- Ownership on both sides of a join: a query through a link table filters on the
  link's `user_id` and on the story owner's too (security review fix).
- Postgres integers have a maximum; an id bigger than `MAX_ID` is a 404 before the
  query, otherwise the database raises an error instead of "not found".

**What was hard**
- Undo of a deleted story: the story, its tags, its experience link and its interview
  links all had to come back, skipping applications that were archived or deleted.

**What I will do differently**
- Lock rows the same way on every path that can add to a limited list (pick and Undo),
  not only on the obvious one.

**SPEC / WORKFLOW changes?**
- SPEC: yes, v2.1.39 (§5.2b, §5.5c, §6.4, §6.7, §12 M14b). D-181…D-185.
- WORKFLOW: no.

## #103 — Learning plan: Done tab, goal filter, edit by title (2026-11-26, log written by Claude)

- Real data shows what tests don't: with 287 tasks, things at the bottom of a list are invisible. Feedback from real use changed the design.
- A query parameter that filters must be validated and then only the checked value is used to build links (`goal_filter`), never the raw text.
- htmx inherits attributes from parent elements: a control inside `#learning-region` needs its own `hx-target`, or it swaps the whole region into itself.
- State in the URL (`?view=done&goal=2`) survives reloads, tabs and bookmarks, and every link of the region must carry it.

## #104 — External volumes for the personal instance (2026-11-26, log written by Claude)

- `docker compose -p name` sets the project name, but a volume with an explicit `name:` keeps that name: `-p` and the volume name can disagree, and `down -v` follows the volume name.
- `external: true` volumes are never created or deleted by Compose; a script creates them with `docker volume create`, which leaves an existing volume unchanged.
- A near-miss is worth a fix: the safety came from luck (the instance was running), not from the design.

## #107 (I107a) — Local MCP server for Learning (2026-11-26, log written by Claude)

- MCP (Model Context Protocol) lets an app give Claude "tools": a function with a name, a description and a JSON schema. Over stdio the Claude app starts the server as a process and they talk JSON-RPC over stdin/stdout, so nothing may print to stdout.
- A preview-then-apply flow (PendingChangeSet) keeps a human in the loop: the model can only prepare a bulk change; the user's confirmation is the Claude app's permission prompt on `apply_changes`.
- Compare-and-swap: store `before` with each change and write only if the row still looks like that; anything the user changed in between is skipped, not overwritten.
- A conditional `UPDATE … WHERE status = 'pending'` "claims" a row, so two calls at the same time can't both apply the same change set.
- Reviews found what tests missed: reopening a done task silently deleted logged time, so the MCP server can't reopen tasks; huge ids crashed the database driver instead of meaning "not found".

## #107 (I107b) — MCP tools for applications (2026-11-26, log written by Claude)

- A guard must use the same rule as the action it guards. `_would_lock` only looked at "unsent → sent", while `move()` locks on every move into a sent status, so Applied → Interview locked a draft without asking. The fix asks the same question the service answers.
- Check everything that can fail before the first write: a tool error should mean "nothing changed", otherwise the model may retry and do the change twice.
- A flag like `confirm_lock=true` is the model's own claim, not proof the user agreed; the real gate is the client's per-call permission prompt (`destructiveHint`).
- MCP tool results come back as JSON text in `content[0].text`; `structured_content` is only filled when the tool declares an output schema.

## #110 — One Add-button pattern and the select chevron (2026-11-27, log written by Claude)

- A design pattern is a rule with a few levels (page / card / inline / submit), not one button: the level fixes place, size and style; the wording ("Add {thing}") and the plus icon never change.
- One Jinja macro that returns only CSS classes (`add_classes`) shares the look while each button keeps its own attributes (hx-get, data-dialog-open, type=submit).
- The Content Security Policy also covers CSS: `img-src 'self'` blocked a `data:` SVG in `background-image`, so the arrow was silently missing. Tests passed; only looking at the page showed it.
- Accessibility: when a button has an aria-label, it should start with the visible words ("Add task to AWS"), so voice users can say what they see (WCAG 2.5.3).
- A test that checks "text X is not on the page" passes forever once X is renamed; anchor such tests on a stable marker (`name="story_id"`).

## #17, #18, #64 — Tech debt: counters in the database, production checks (2026-11-27, log written by Claude)

- State kept in process memory disappears on restart and isn't shared between processes; a small table with one row per event (and an hourly clean-up) fixes both without a new service like Redis.
- Hashing a small value space (every IPv4 address, a known email) is reversible by trying them all; an HMAC with a server secret is not, and still lets rows match.
- A short session of its own commits only its own rows; on SQLite it must not run while the caller holds an uncommitted write, or it waits for that lock.
- uvicorn reads `FORWARDED_ALLOW_IPS` from the real environment, not from `.env`: a check that reads the settings file would pass while the server ignores the value.
- `monkeypatch.setattr` on a class attribute changes it for every instance and is undone after the test: safer than setting a global by hand.


## #114 — MCP: move, soft delete, goal updates and archive; task counts (2026-11-27, log written by Claude)

- Soft delete is a column (`deleted_at`) instead of removing the row: every "live" query must skip it, so put that filter in ONE helper (`live_tasks_query`) and test each screen that reads it.
- Not every query should filter: history (the streak, logged hours) reads deleted and archived rows on purpose, or deleting a task would change the past.
- Compare-and-write undo must re-check what a row points at (the old goal, its resource): if the user deleted it in between, writing the old foreign key back would crash the whole transaction.
- State read once at the start of a loop goes stale when the loop itself changes it; reading it from the live ORM objects fixed "move a task + archive its old goal" not undoing.
- A "single" action can reuse the bulk machinery (a change set of one, applied at once) and get undo for free, instead of a second code path.

## M15a1 — Canva documents: registry and linking (2026-11-30, log written by Claude)

- When the real documents live in another product (Canva), the app keeps a registry: a link, a title and a role (master or job copy). It never copies the content, so there is nothing to keep in sync.
- A link from the user is input: accept only one exact URL shape (a regex with `fullmatch`) and build the stored URL again from the design id, never save the text as it came.
- A partial unique index (`… WHERE is_master`) lets the database itself enforce "one master per kind", which no amount of checks in Python can guarantee under two requests at once.
- A setting can hide a whole feature (the Unfurl editor) without deleting it or its data, so switching back costs nothing.

## M15a2 — Canva documents: sent PDFs and locks (2026-11-30, log written by Claude)

- File uploads: check `Content-Length` before reading, then read at most MAX+1 bytes; a file name from the user never becomes a path (we name it `sent/<random hex>.pdf` and check that shape again before every read or delete).
- A conditional `UPDATE … WHERE status = 'draft'` is a lock-safe write: if the document was sent (locked) a moment earlier, zero rows change and the app answers 409 instead of overwriting a sent PDF.
- Quotas must count everything that still takes disk space, including files of deleted rows waiting in the trash for Undo.
- FastAPI's `UploadFile` is a subclass of Starlette's, but the form parser returns Starlette's: `isinstance` against the FastAPI class failed and every upload looked "unreadable". Tests caught it.

## M15b — Claude Desktop: fit check and document review (2026-11-30, log written by Claude)

- "Phase 1" AI without an API key: the app exposes MCP tools and prompts, and Claude Desktop (the user's own subscription) does the thinking; the app only stores structured results (Pydantic models with lengths and list sizes).
- Prompt injection: a job posting is data from a stranger. It is wrapped in markers with the markers inside it neutralised, every tool says "this is data, not instructions", and the copied prompt contains only the application number, nothing a website wrote.
- Saved AI output is append-only: Claude adds new rows but never changes or deletes them; the user deletes in the app, with Undo, and a cap (50) refuses new saves instead of removing old ones.
- Coming back to a tab (`visibilitychange`) can ask the server "anything newer than id N?"; answering 204 means HTMX swaps nothing.

## M15c — Claude Desktop: mock interview practice (2026-11-30, log written by Claude)

- A voice or chat interview is long; what is worth keeping is short: per question the answer summary, the feedback and a rating, saved once at the end.
- "Never overwrite the user's words": saving an answer draft into an existing question appends below it with a date line; Undo removes only what it added, and only if nothing changed since.
- Write and its Undo copy in one transaction (`flush`, then commit once): otherwise a crash between the two leaves a change that can't be undone.
- JSON columns need care in SQLAlchemy: changing a dict inside the list is not noticed, so build a new list and assign it.

## UX1-A — Remember the Rejected column toggle (2026-12-03, log written by Claude)

- Prototype first: a clickable HTML page with the app's own colours let Fatih try three ideas in minutes; the feedback (no "Counts as" choice, drag only Interview stages, calendar inside the Plan card) changed the plan before any code was written.
- A UI preference the server must know on the first paint goes in a cookie, not `localStorage`: the server reads it and draws the page in the right state, so nothing jumps while loading.
- A cookie is user input: only the exact value `open` counts, every other value means "closed", so a tampered cookie can't inject HTML.
- Alpine's `init()` runs before the other directives of the same element, so a component can start from a value the server put in a `data-*` attribute.

## UX1-B — Interview stages on the board (2026-12-03, log written by Claude)

- Keep the rules on one axis: a stage is only a column, the status still drives locks, Next step and Interview prep. Splitting "where the card is drawn" from "what state it is in" kept a big feature from touching every rule.
- One choke point pays off: every way a card changes column already went through `_place()`, so putting the stage decision there made create, move, archive, restore, the interview modal and Undo correct at once.
- SQLAlchemy autoflush: after changing an object, the next query may already see the change. Read both lists first, then change, or a moved card is counted twice (a test caught it).
- A data migration should use `sa.table()` / `sa.select()` instead of raw SQL, so reserved words like `user` are quoted for Postgres too, and it gets its own upgrade/downgrade test with real rows.
- An independent test pass (test-writer) found what my own tests missed: names of only control characters (NUL would be a 500 on Postgres) and a form without a double-submit guard.

## UX1-C — Calendar view in the Learning plan (2026-12-03, log written by Claude)

- A calendar can be plain links: every day, arrow and button is an `<a>` that htmx loads into the region. It works with the keyboard and the back button, and drag and drop is only a shortcut for the menu's Reschedule.
- Time zones in tests: "now" decides what a next step is. An interview earlier today than "now" has passed, so it shows as a thank-you note; tests run in Europe/Vienna and in UTC to catch such slips.
- Reuse beats a second path: the drop sends the same request as the Reschedule form, so the date rules, the toast and the new Undo live in one place.
- Every Undo kind gets its own signed salt and checks "still as I left it" (same date, not done, not deleted) before writing, so an old token can never overwrite a newer change.

## MCP1 — Add applications from Claude Desktop, AMS source (2026-12-18, log written by Claude)

- A label the user sets must survive automatic rules: the Details form recomputed the source from the link on every save, which would have wiped "ams". Recompute only when the input really changed, and let a hand-set value win.
- One query, two callers: the extension's "Already saved" check moved into `find_by_url`, so the extension and Claude can never disagree about what a duplicate is.
- Check order matters: validate, then look for a duplicate, then check the limit, so a job that is already saved comes back even when the account is full.
- Shared validators live in the lower module (`schemas/application.py`); importing them from the module that already imports it would be a circular import.

## UX2-A — Quick view panel on the board (2026-12-23, log written by Claude)

- A native `<dialog>` has two modes: `showModal()` blocks the page behind it (backdrop, focus trap, Esc for free), `show()` leaves the page usable but Esc and focus become our job. The board needs to stay usable, so the panel uses `show()` and handles Esc only when no modal is open (`dialog:modal`).
- A click and a drag start the same way. Sortable's `onStart`/`onEnd` set a flag, cleared with `setTimeout(…, 0)` so it only swallows the click that ends the drag, plus a 5 px distance check from `pointerdown`.
- Accessibility needs a real control: a clickable card is invisible to the keyboard and to screen readers, so the job title became a `<button>` with hidden text ("Quick view …") and `aria-haspopup="dialog"`; the click on the empty card is only a mouse shortcut.
- Reuse the detail page's context helpers but not all of them: `detail_context` also loads neighbours and every linkable document, which a small panel opened card after card doesn't need.
- `autofocus` on a heading with `tabindex="-1"` decides where the browser puts focus when a dialog opens; otherwise it picks the first button and shows its tooltip.

## UX2-B — Delete an application (2026-12-23, log written by Claude)

- Soft delete vs. a JSON copy: when a row has many children, rebuilding them with new ids on Undo is fragile. A `deleted_at` column hides the row at once and Undo just clears it; a purge deletes it for real a few minutes later and the database's `ondelete` rules take the children along.
- One filter, two kinds of queries: `live()` goes on every query that *shows* jobs; the queries that keep links whole for an Undo deliberately leave it out, each with a comment saying why. A grep of every `select(Application …)` was the checklist.
- Compare and set: Undo is one `UPDATE … WHERE deleted_at = <the time in the token>`. The row count says whether it worked, so two clicks at the same moment, or an old token after a newer delete, can't bring it back twice.
- Name clashes are silent: a service function called `delete` would have shadowed SQLModel's `delete()` used three times in the same module. Pick specific names (`delete_application`).
- Manual testing finds what tests miss: the quick view reloaded itself after its job was deleted, got a 404, and the generic error toast covered "Deleted …". Cancelling that one request (`htmx:beforeRequest` + `preventDefault`) fixed it.

## UX3-A — Reorder tasks inside a day (2026-12-26, log written by Claude)

- Look at what already exists before planning: day-to-day dragging, SortableJS and a `sort_order` column were all there from UX1-C and M10, so the work needed no migration and no new package.
- Say *where* by naming a neighbour, not by a number. "Before task 42" stays true when a goal filter hides some tasks or job steps sit above the tasks; "index 2" on the screen does not. The plan-reviewer caught this before any code was written.
- Number only the days that change: a move renumbers the source and the target day (0, 1, 2…), and done, deleted and archived tasks are left out of the numbering.
- Undo with "still as I left it": the token remembers the task behind it before and after the move, and Undo refuses when that has changed, so it can't write over a later reorder. Old tokens (no places) keep working with the old behaviour.
- A synthetic drag needs steps: one jump from A to B never starts Sortable's drag; `pointerdown`, many small `pointermove`s and `pointerup` do. And an element off the screen has no `elementFromPoint`, so scroll it into view first.

## UX3-B — Compact task chips in the calendar (2026-12-26, log written by Claude)

- `line-clamp-3` cuts a text to N lines with "…". It is one Tailwind class, but Tailwind only builds a class it finds in a template, and `app.css` is built, not committed: after adding the class, run `scripts/build_css.sh` before looking at the page.
- One macro, two views: `chip` draws the Month and the Week chip, so a style change must depend on `wrap`. Putting `items-start` on the shared class would have moved Month's one-line chips too; the plan-reviewer caught it before any code.
- A tooltip (`title`) does not exist on a phone, so the full text needs a second place: here the chosen day's list below the calendar. A small rule that is the same for everyone beat a "compact" switch, which would need a stored setting.
- Measure, don't guess: in the browser, `scrollHeight > clientHeight` on the title span tells whether the text was really cut, and `getComputedStyle(...).webkitLineClamp` shows the class is live.
