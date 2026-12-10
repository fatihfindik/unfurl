# Plan: accept Canva short links (canva.link)

## Problem
Canva's "Share › Copy link" now gives `https://canva.link/<code>`. Unfurl only accepts
`https://www.canva.com/design/<id>/…` (SPEC §5.4c `canva_url`, D-207), so a pasted short
link fails with "Paste the link of a Canva design". The design id is not in the short link.

Checked (2026-12-10) with the exact stdlib call inside `python:3.12-slim-bookworm` (the
app's base image), with and without a User-Agent: `GET /<code>` on `canva.link` answers
**301** with `Location: https://www.canva.com/design/<id>/<token>/edit?utm_…`, one hop.

## Decision (D-223, Fatih chose option 1)
When the pasted link is a short link, the server expands it with **one** request and takes
the design id from the redirect. Unfurl still never reads a design. This is the app's
first server-side request to Canva, so SPEC §5.4c and D-207 ("Unfurl Canva'yı çağırmaz",
"dış linki hiç çağırmaz, SSRF yok") are reworded.

- Accepted short links: `https://canva.link/<code>`, code = letters and digits, 4–64
  (Canva's codes are ~15 chars; the range is a sanity bound, both ends tested). Scheme and
  host are matched case-insensitively; an optional trailing `/` and a `?query` are allowed
  and dropped. Anything else (http, other host such as `canva.link.evil.com`, extra path)
  is not expanded and gets BAD_LINK.
- The request URL is rebuilt from the code, so it can only go to `canva.link` (no SSRF).
- One `GET /<code>` via stdlib `http.client.HTTPSConnection("canva.link", timeout=5,
  context=ssl.create_default_context())`; headers: only `Host` and a fixed generic
  `User-Agent: Unfurl-link-check/1.0`; no cookies, no redirect following, body not read,
  `close()` in `finally`. No new dependency (`httpx` stays a test dependency, SPEC §3).
- Accepted answer: status 301/302/303/307/308 with an absolute `Location` that passes the
  existing `design_id_of()` (exact host `www.canva.com`). `expand_short_link` returns
  `canva_url(design_id)` (rebuilt), never the raw `Location`: the share token and utm
  parameters never reach the form, the DB or an error page.
- Failures caught by name: `OSError` (DNS, timeout, refused, `ssl.SSLError`),
  `http.client.HTTPException`, `ValueError` → the input is returned unchanged and the form
  shows SHORT_LINK_FAILED: "Couldn't open this short link. Open it in your browser and
  paste the address from the address bar."
- Logging: only the failure type (e.g. `canva short link: timeout`); never the code or the
  `Location` (the code opens the design like a share token).
- Worst case time (accepted risk, in D-223): the socket timeout is per operation and DNS
  has none, so a request can take longer than 5 s. Sync routes run in the threadpool, so
  the event loop isn't blocked; expansion happens before the route's own DB queries
  (the login dependency has already used the session).
- Rate limit: besides the routes' 60/min, a separate `10/minute` limit per user on
  expansions (counter in canva_service, same pattern as existing per-user limits) →
  above it SHORT_LINK_FAILED without a request.

## Steps
0. Issue "Accept Canva short links (canva.link)".
1. `app/services/canva_service.py`: `_SHORT_LINK`, `SHORT_LINK_FAILED`, `expand_short_link()`
   (connection made by a small `_open_connection()` so tests replace it), per-user limit;
   `CanvaDocumentForm._link`: an unexpanded short link → SHORT_LINK_FAILED, else BAD_LINK;
   module docstring reworded.
2. Callers expand first: `routers/canva.py` create (before the DB queries at :164) and
   update (a locked copy is checked **before** expanding: 409 without a request), and MCP
   `link_canva_document` (failure → `Failed(SHORT_LINK_FAILED)`).
3. Copy: BAD_LINK → "Paste the link of a Canva design (canva.link/… or
   canva.com/design/…)."; input placeholder `app/templates/canva/_form.html:13`; MCP tool
   description `app/mcp_server.py:1233-1234`; privacy page one sentence: "A canva.link short
   link is opened once by the server to find the design; nothing else is sent to Canva."
4. Tests (no network):
   - autouse fixture in `tests/conftest.py` that makes `_open_connection` raise unless a
     test replaces it — any real connection fails the test (covers MCP tests too).
   - short link + 301 → saved as `…/design/<id>/edit`; token not in DB or response.
   - request is exactly `GET /<code>` to `canva.link`, only Host + User-Agent headers.
   - 200, 4xx/5xx, no Location, relative Location, other host
     (`www.canva.com.evil.com/design/…`), non-design path, timeout, `RemoteDisconnected`,
     `SSLError` → SHORT_LINK_FAILED, form keeps the input.
   - trailing `/`, `?query`, uppercase scheme/host accepted; http, `canva.link.evil.com`,
     extra path, code length 3 and 65, input > 2000 chars → BAD_LINK and no request.
   - short link to an already saved design → duplicate error, no token in the response.
   - update of a locked copy → 409, no request. Edit form and MCP tool expand too.
   - 11th expansion in a minute → SHORT_LINK_FAILED without a request.
5. Docs: SPEC §5.4c :465 (reword "Unfurl Canva'yı çağırmaz"), :474 `canva_url` row,
   :1085 MCP tool, :1459 M15a1 acceptance note → D-223, changelog + version; DECISIONS
   D-223 + "Güncelleme: D-223" on D-207 rewriting its rationale.
6. Full suite, ruff; test-writer and security-reviewer (new outbound network surface);
   PR "Closes #<issue>". Manual test: paste a real short link on the dev server.

## Not in scope
Other short-link services; resolving links in the Chrome extension.
