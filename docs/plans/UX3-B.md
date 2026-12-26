# UX3-B — Compact task chips in the Learning calendar · Technical plan (Design phase)

## Context
Fatih (2026-12-26, screenshot of the Week view): in the seven narrow Week columns a long task title wraps word by word and a chip becomes a tall, thin block. A day with three such tasks fills the column and hides the rest. In the UX3-A prototype a "compact cards" switch cut the title to 2 lines with the full title in a tooltip; Fatih liked it and asked for it in the app.

### What is there today (checked in the code)
- `app/templates/learning/_calendar.html`, macro `chip(item, wrap)`:
  - **Month** (`wrap=False`): one line, cut with "…" (`truncate`). Already compact.
  - **Week** (`wrap=True`): the title wraps without limit (`break-words hyphens-auto`). This is the problem.
- Every task chip already has `title="{{ item.title }}"`, so the full title shows as a tooltip on hover.
- The chosen day's tasks are listed below the calendar as full rows (UX1-C). That is where a phone user (no hover) reads the whole title.
- Job step chips are already one line (`truncate`, a test pins it).

## Decision (to confirm)
**Week task chips show at most 3 lines, cut with "…"; the full title stays in the `title` tooltip and in the day's list below.** No switch, no setting, no new column: one rule, same for everyone. Month, Job step chips and the phone layout are not changed.

Why no switch: the prototype's switch was there to compare. A permanent switch needs a stored preference (a column or localStorage) for something nobody would turn off.

Phone Week is one column of full-width chips, so the clamp rarely shows there; no separate rule. Phone Month shows dots only and is untouched.

## Acceptance criteria
1. In Week, a task title longer than 3 lines is cut with "…" after the 3rd line. A short title looks as before.
2. The full title is in the chip's `title` attribute (as today) and in the chosen day's list.
3. Month chips, Job step chips, done chips (still struck through) and the phone dots are unchanged.
4. Drag and drop is unaffected: the whole chip is still the handle, reordering and Undo work as in UX3-A.
5. No migration, no dependency, no Python change.

## Change
- `_calendar.html`, macro `chip` (one macro for Month and Week, so every change depends on `wrap`):
  - Title span, Week only: `min-w-0 line-clamp-3 break-words` (no `hyphens-auto` on purpose: it cuts words in two narrow columns). `min-w-0` stays so a later edit cannot break the flex shrinking.
  - Outer span: `items-start` when `wrap`, `items-center` otherwise (Month and Job steps keep `items-center`). The dot gets a small top margin only when `wrap` (`mt-[4px]`: a 6px dot beside an 11px `leading-tight` line centres at about 4px; check by eye).
  - `data-task`, `data-draggable` and `title` stay as they are.
  - Update the header comment.
- Tailwind: `app/static/css/app.css` is **not tracked** (`.gitignore`, built by `scripts/build_css.sh`, also in the `Dockerfile`). `line-clamp-6` in `_peek.html` is a different class, so `line-clamp-2` is only generated once a scanned file uses it. Run `scripts/build_css.sh` (or `--watch`) before the manual test; commit no CSS.
- Docs, written in Turkish like the neighbouring entries:
  - `docs/SPEC.md` §6.10 calendar paragraph: one sentence (Week task chip shows at most 3 lines, "…" when longer; full title in the tooltip and in the day's list); version note v2.3.3; §12 UX3-B item.
  - `docs/DECISIONS.md`: `### D-228 · Takvimde kompakt görev çipleri (UX3-B)`: 3-line clamp, no switch, why, "raise to 3" fallback.
  - `CLAUDE.md` milestone line `UX3-B ... (D-228)`; `docs/LEARNING_LOG.md` 3 bullets (CSS `line-clamp`; why a tooltip is not enough on touch; a small UI rule instead of a setting).

## Tests
In `tests/test_learning_calendar.py` (exact strings, like the existing job-step test):
- (a) Week with a long task title: the title span has `line-clamp-3`, the chip has `title="<full title>"` and still `data-draggable`.
- (b) Month with the same task: the title span is `truncate` and there is no `line-clamp`.
- (c) A done task in Week keeps `line-through` and has no `data-draggable`.
- The existing UX3-A tests and the Job step test pass unchanged.
- Manual (Chrome, demo database, never the personal instance), after rebuilding the CSS: Week with a very long title → 3 lines + "…"; hover shows the full title; drag and Undo still work; phone width (resize); Month unchanged. Fatih checks on the iPhone.

## Steps (branch `ux3-b-compact-cards`, one commit per step, Fatih approves each commit)
1. Plan, SPEC, DECISIONS, CLAUDE.md line, and the GitHub issue (number goes into the PR as `Closes #<n>`).
2. Template change and tests.
3. Manual test; full `uv run pytest`, `ruff check` and `ruff format --check`; security-reviewer (no new input or route, expected clean); LEARNING_LOG; PR with `Closes #<n>`.

## Risks
- A 3-line cut hides the end of a title that differs only at the end (e.g. "Week 3 – part 1 / part 2"). Mitigation: tooltip and the day's list; if it bites, raise the limit to 3 (one class).
- Touch devices have no hover. Mitigation: tap the day to see full rows.

## plan-reviewer round 1 (2026-12-26)
Needs changes, all applied: (1) `items-start` and the dot margin only when `wrap`, so Month does not change; (2) `app.css` is untracked, rebuild before testing and commit no CSS; (3) keep `min-w-0`; (4) SPEC/DECISIONS text in Turkish; (5) named tests; (6) issue number, full suite, ruff and `Closes #` in the steps; (7) phone note reworded.

## Update after Fatih's manual look (2026-12-26)
At a 1274 px window the Week columns fit about 8 characters per line, so 2 lines (about 16 characters) hid too much. The limit is now **3 lines** (`line-clamp-3`); still no switch. A "compact / full" switch stays a possible UX3-C if 3 lines are not enough in daily use.
