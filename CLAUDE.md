Fatih ile Türkçe konuş ve yeni kavramları kısaca Türkçe açıkla. Kod, dosya adları, commit mesajları, PR açıklamaları ve arayüz metinleri İngilizce kalsın.

# Unfurl — Agent Guide

Unfurl is a free web app + Chrome extension for job seekers who grow while they apply: CVs and cover letters (master + versions), application tracking, fit analysis, a Learning module (goals, resources, streaks, reminders) and an AI assistant (Claude API).

**The full specification is in `docs/SPEC.md`. It is the single source of truth. Read it before planning any work.**
The clickable prototype in `docs/prototype/` is the design reference for layout, copy and interactions (SPEC wins if they conflict).
**How we work (iterative SDLC, roles, Definition of Ready/Done, git rules) is in `docs/WORKFLOW.md`. Follow it for every milestone.**

## Working rules
- Talk to the project owner in **Turkish**. Write code, comments, commit messages and UI text in **English**.
- Implement milestones from `docs/SPEC.md` section 12 **in order**. Do not start the next milestone until the current one meets its acceptance criteria and tests pass.
- For each milestone: first propose a step-by-step plan and wait for approval, then implement.
- Keep changes small and the app runnable after each step.
- Do not add dependencies outside the stack in SPEC section 3 without writing the reason in `docs/DECISIONS.md`.
- Never put secrets (API keys, passwords, tokens) in code, logs or commits. Use `.env`; keep `.env.example` up to date.
- The owner is learning Python: write readable code, avoid unnecessary abstraction, add short explanatory comments at important spots.
- At the end of each milestone, add 3–5 bullet points of concepts learned to `docs/LEARNING_LOG.md`.
- Tests never call the real Anthropic API. Use `FakeAIClient`.
- Every database query on user data must filter by `user_id`.
- Documents: never edit a locked version (the only exception: the Undo of the status change that locked it may unlock it again, content unchanged; D-082, D-159); never edit a master in place unless the user explicitly unlocks it in the editor ("Edit master", D-048). Other changes create a new draft version.
- The assistant never hard-deletes data (the MCP server's task delete is a soft delete that `undo_changes` takes back, D-200); changes to more than 2 records go through a PendingChangeSet preview.
- Plan checks go through `app/billing/entitlements.py` (`can()`, `limit()`), never `user.plan == "pro"`.
- Any work that changes a rule in the SPEC ships in the same PR as the SPEC update and closes the related issue.

## Commands (available after M0)
- Run dev server: `uv run fastapi dev app/main.py`
- Build CSS: `scripts/build_css.sh` (once) or `scripts/build_css.sh --watch` (while editing templates)
- Tests: `uv run pytest`
- Lint/format: `uv run ruff check . && uv run ruff format --check .`
- With Postgres: `docker compose up`
- Migrations: `uv run alembic revision --autogenerate -m "..."` and `uv run alembic upgrade head`
- Personal instance (Fatih's real data, D-155): `scripts/start_personal.sh` on http://127.0.0.1:8100 (it creates the external volumes, D-190); backup `scripts/backup_personal.sh`, restore `scripts/restore_personal.sh`. Never test against it: test copies use `UNFURL_PROJECT`/`UNFURL_PORT`/`UNFURL_ENV_FILE` and are removed with `scripts/remove_test_copy.sh <project>`. Never `docker volume rm`/`prune` its volumes.

## Milestone status
The MVP ships without AI (D-150): items marked V2 are not built now. Order: M8a → M8b → M9a → M13d → M14a → M14b; no deploy for now (D-155). Next: to be picked with Fatih (UX3 done: calendar reorder, plan `docs/plans/UX3.md`; UX2 done: quick view panel, application delete).
- [x] M0 Project skeleton
- [x] M1a Authentication: session core, CSRF, redirects, entitlements
- [x] M1b Authentication: email verification, password reset, login lockout
- [x] M2a Profile: sections (add, edit, delete)
- [x] M2b Profile: reorder, photo, profile strength
- [x] M3a CV documents: master / versions / locks, editor + HTML preview
- [x] M3b CV PDF: 3 templates × 3 languages (WeasyPrint)
- [x] M4a Board: applications, add job, kanban, list, filters, archive, toast + undo, theme
- [x] M4b Application detail: next step, interview, needs attention, timeline
- [x] M4c Documents in applications: link, lock on applied, duplicate, undo for deletes
- [ ] M5 AI foundation + job extraction · V2 (D-150)
- [x] M6a Chrome extension without AI: tokens, JSON API, save jobs
- [ ] M6b Chrome extension: AI auto-fill and fit analysis · V2 (D-150)
- [ ] M7 Fit analysis (Apply › Should I apply?) · V2 (D-150)
- [x] M8a Cover letter: model and editor (no AI)
- [x] M8b Cover letter: PDF and applications
- [x] M9a Apply flow without AI: prepare documents, final check, drawer, Progress
- [x] M10 Learning
- [x] M11a Notifications: bell, panel, scheduler, job search reminders
- [x] M11b Notifications: settings, timezone, study reminder and email
- [ ] M12a AI assistant: floating panel, application + learning tools · V2 (D-150)
- [ ] M12b AI assistant: document editing · V2 (D-150)
- [x] M13a Polish: error pages, empty states, loading, Settings › Documents
- [x] M13b GDPR: legal pages, data export, account deletion, Settings › Account
- [ ] M13c Deploy · later (D-155): the MVP runs as a personal local instance
- [x] M13d Portfolio README
- [x] M14a Interview prep tab (no AI, D-175)
- [x] M14b Interview prep: STAR story bank (no AI, D-175)
- [x] M15a1 Canva documents: registry and linking (D-206, D-207)
- [x] M15a2 Canva documents: sent PDFs and locks (D-208)
- [x] M15b Claude Desktop: fit check and document review via MCP (D-209, D-210)
- [x] M15c Claude Desktop: mock interview practice via MCP (D-211)
- [x] UX1-A Remember the Rejected column toggle (D-217)
- [x] UX1-B Interview stages on the board (D-218)
- [x] UX1-C Calendar view in the Learning plan (D-219)
- [x] UX2-A Quick view panel on the board (D-225)
- [x] UX2-B Delete an application (D-226)
- [x] UX3-A Reorder tasks inside a day in the Learning calendar (D-227)
- [x] UX3-B Compact task chips in the Learning calendar Week view (D-228)

Update this checklist when a milestone is done.
