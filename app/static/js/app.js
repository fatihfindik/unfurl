// Unfurl front-end behaviour.
//
// We use the CSP build of Alpine (alpine.min.js): it does not run code written
// inside HTML attributes with eval. So every component is registered here with
// Alpine.data(...) and the templates only reference it by name, e.g.
//   <div x-data="themePicker"> ... </div>
// No inline <script> tags and no eval anywhere (SPEC §10.1, CSP in M13).
//
// Load order in base.html: app.js before alpine.min.js, so this listener exists
// when Alpine fires "alpine:init".

const THEMES = ["light", "dark", "system"];
const ONE_YEAR_IN_SECONDS = 60 * 60 * 24 * 365;
const TOAST_SECONDS = 5;

document.addEventListener("alpine:init", () => {
  // Theme icon in the top bar with a Light / Dark / System menu.
  // Saves the choice in the `theme` cookie (the server reads it on pages without a
  // login), and for a logged-in user also in the account (data-save-url), and
  // switches the class on <html> right away.
  Alpine.data("themePicker", () => ({
    open: false,

    // The menu rows, in order (used for arrow-key moves).
    items() {
      return Array.from(this.$root.querySelectorAll("[role=menuitemradio]"));
    },

    toggle() {
      if (this.open) {
        this.open = false;
        return;
      }
      this.open = true;
      // Wait until x-show has made the menu visible, then focus the chosen row
      // (WAI-ARIA menu pattern: keyboard users land on the current value).
      this.$nextTick(() => {
        const checked = this.items().find((item) => item.getAttribute("aria-checked") === "true");
        (checked || this.items()[0]).focus();
      });
    },

    // Click outside or Tab: just close, focus stays where the user moved it.
    close() {
      this.open = false;
    },

    // Esc or a choice: close and put focus back on the icon button.
    closeAndFocusButton() {
      if (!this.open) return;
      this.open = false;
      this.$refs.button.focus();
    },

    focusNext() {
      this.moveFocus(1);
    },
    focusPrevious() {
      this.moveFocus(-1);
    },
    moveFocus(step) {
      const items = this.items();
      const index = items.indexOf(document.activeElement);
      // % wraps around: down on the last row goes to the first one.
      items[(index + step + items.length) % items.length].focus();
    },

    choose(event) {
      const theme = event.currentTarget.dataset.theme;
      if (!THEMES.includes(theme)) return;

      document.cookie = `theme=${theme}; Path=/; Max-Age=${ONE_YEAR_IN_SECONDS}; SameSite=Lax`;
      // Logged in: also save it with the account, so every device uses it (D-068).
      const saveUrl = this.$root.dataset.saveUrl;
      if (saveUrl) {
        htmx.ajax("POST", saveUrl, { source: this.$root, swap: "none", values: { theme } });
      }

      const html = document.documentElement;
      THEMES.forEach((name) => html.classList.remove(`theme-${name}`));
      html.classList.add(`theme-${theme}`);

      this.$refs.button.dataset.current = theme;
      this.items().forEach((item) => {
        item.setAttribute("aria-checked", String(item.dataset.theme === theme));
      });
      this.closeAndFocusButton();
    },
  }));

  // A button that opens and closes a small panel (account menu).
  Alpine.data("dropdown", () => ({
    open: false,
    toggle() {
      this.open = !this.open;
    },
    close() {
      this.open = false;
    },
  }));

  // "Copy text" in the cover letter editor (D-162): puts the hidden plain text next to
  // the preview (data-source) on the clipboard, then says so in a toast.
  Alpine.data("copyText", () => ({
    async copy() {
      const source = document.getElementById(this.$el.dataset.source);
      if (!source) return;
      try {
        await navigator.clipboard.writeText(source.value);
        Alpine.store("toast").show("Copied.");
      } catch {
        Alpine.store("toast").show("Couldn't copy. Select the text in the preview instead.");
      }
    },
  }));

  // On mobile the main menu links are hidden behind a "Menu" button.
  Alpine.data("mobileNav", () => ({
    open: false,
    toggle() {
      this.open = !this.open;
    },
  }));

  // Collapse / expand the sidebar from md up (D-216). Open by default; the choice is
  // kept in the "sidebar" cookie so the server draws the next page the same way.
  Alpine.data("sidebarToggle", () => ({
    collapsed: document.documentElement.classList.contains("sidebar-collapsed"),
    get label() {
      return this.collapsed ? "Expand sidebar" : "Collapse sidebar";
    },
    get ariaExpanded() {
      return this.collapsed ? "false" : "true";
    },
    toggle() {
      this.collapsed = !this.collapsed;
      document.documentElement.classList.toggle("sidebar-collapsed", this.collapsed);
      const value = this.collapsed ? "collapsed" : "open";
      document.cookie = `sidebar=${value}; Path=/; Max-Age=${ONE_YEAR_IN_SECONDS}; SameSite=Lax`;
    },
  }));

  // Toast + Undo (SPEC §6.0/2). A store is shared state any script can use:
  //   Alpine.store("toast").show("Archived", "/applications/12/undo")
  // The server shows one too, with the "toast" event in the HX-Trigger header (below).
  // undoToken is the signed note of what to take back; it is sent to undoUrl (D-064).
  Alpine.store("toast", {
    visible: false,
    message: "",
    undoUrl: "",
    undoToken: "",
    timer: null,
    show(message, undoUrl = "", undoToken = "") {
      this.message = message;
      this.undoUrl = undoUrl;
      this.undoToken = undoToken;
      this.visible = true;
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.hide(), TOAST_SECONDS * 1000);
    },
    hide() {
      clearTimeout(this.timer);
      this.visible = false;
    },
  });

  // The board on the Applications page: is the Rejected column open? (SPEC §6.7:
  // closed at first.) Kept here, outside the part of the page that reloads. The
  // choice is kept in the "board_rejected" cookie (D-217); the server reads it and
  // draws data-rejected, which is where this starts from.
  Alpine.data("board", () => ({
    rejectedOpen: false,
    init() {
      this.rejectedOpen = this.$el.dataset.rejected === "open";
    },
    // As text for the data-rejected attribute: Alpine removes an attribute whose
    // value is false, and the CSS needs to see "closed" too.
    get rejectedState() {
      return this.rejectedOpen ? "open" : "closed";
    },
    toggleRejected() {
      this.rejectedOpen = !this.rejectedOpen;
      const value = this.rejectedOpen ? "open" : "closed";
      document.cookie = `board_rejected=${value}; Path=/; Max-Age=${ONE_YEAR_IN_SECONDS}; SameSite=Lax`;
    },
  }));

  // An Interview stage's heading on the board (D-218): the ⋯ menu and renaming the
  // stage in place. Enter or leaving the field saves (the form posts the name; the
  // board then reloads with what is stored); Esc puts the old name back.
  Alpine.data("stageHeading", () => ({
    open: false,
    editing: false,
    toggle() {
      this.open = !this.open;
    },
    close() {
      this.open = false;
    },
    rename() {
      this.open = false;
      this.editing = true;
      this.$nextTick(() => {
        this.$refs.name.focus();
        this.$refs.name.select();
      });
    },
    cancel() {
      this.open = false;
      if (!this.editing) return;
      this.editing = false;
      this.$refs.name.value = this.$refs.name.defaultValue;
    },
    save() {
      if (!this.editing) return; // Esc already put the old name back
      this.editing = false;
      if (this.$refs.name.value.trim() === this.$refs.name.defaultValue) return;
      this.$refs.form.requestSubmit();
    },
  }));

  // The search and filter form on the Applications page. "Clear filters" loads the
  // page without filters (its own link); this empties the fields to match.
  Alpine.data("boardFilters", () => ({
    clear() {
      this.$root.querySelectorAll("input[type=search], select").forEach((field) => {
        field.value = "";
      });
      this.$root.querySelectorAll("input[name=archived]").forEach((box) => {
        box.checked = false;
      });
    },
  }));

  // Experience bullets on /profile: one input per bullet (all named "bullets").
  // The server renders the saved bullets; "Add bullet" copies the empty row from the
  // <template>, × removes a row. Empty rows are ignored by the server.
  // (The CSP build can't pass data into x-data, so the rows start in the HTML.)
  Alpine.data("bulletList", () => ({
    add() {
      const row = this.$refs.template.content.firstElementChild.cloneNode(true);
      this.$refs.list.appendChild(row);
      row.querySelector("input")?.focus();
    },
    remove(event) {
      event.target.closest("li")?.remove();
    },
  }));

  // The toast element in base.html reads the store through these getters
  // (the CSP build of Alpine only allows simple names in HTML attributes).
  Alpine.data("toast", () => ({
    get visible() {
      return Alpine.store("toast").visible;
    },
    get message() {
      return Alpine.store("toast").message;
    },
    get canUndo() {
      return Alpine.store("toast").undoUrl !== "";
    },
    undo() {
      const store = Alpine.store("toast");
      // htmx sends the POST with the same headers as any other htmx request.
      htmx.ajax("POST", store.undoUrl, { swap: "none", values: { token: store.undoToken } });
      store.hide();
    },
    hide() {
      Alpine.store("toast").hide();
    },
  }));
});

// Form errors come from the server (components/forms.html marks the field with
// aria-invalid and puts the message in "<field id>-error"). As soon as the user
// changes that field, the error is out of date, so it is hidden. The form is
// still checked again on the server when it is sent.
document.addEventListener("input", (event) => {
  const field = event.target;
  if (!(field instanceof HTMLElement) || field.getAttribute("aria-invalid") !== "true") return;

  field.removeAttribute("aria-invalid");
  const errorId = `${field.id}-error`;
  document.getElementById(errorId)?.remove();

  // Screen readers should no longer read the removed message for this field.
  const describedBy = (field.getAttribute("aria-describedby") || "")
    .split(" ")
    .filter((id) => id && id !== errorId);
  if (describedBy.length) {
    field.setAttribute("aria-describedby", describedBy.join(" "));
  } else {
    field.removeAttribute("aria-describedby");
  }
});

// An htmx request that fails changes nothing on the page. The server's error answer
// carries its own toast in HX-Trigger (app/errors.py, D-125), e.g. "This item no
// longer exists". Without one (an old answer, a proxy error) show a general message,
// so the user always sees a reaction.
document.addEventListener("htmx:responseError", (event) => {
  const trigger = event.detail.xhr.getResponseHeader("HX-Trigger") || "";
  if (trigger.includes('"toast"')) return;
  Alpine.store("toast").show("Something went wrong. Please reload the page.");
});

// Drag and drop for the sortable profile lists (experience, education, projects;
// SPEC §6.4). The <ul> has data-sort-url (where the new order goes), data-sort-target
// (the section the answer replaces) and data-sort-reload (the section's own URL).
// Only the grip (data-sort-handle) starts a drag; rows in edit mode have no grip.
// The server answers with the whole section in the saved order, so what the user
// sees is always what is stored. ↑ / ↓ buttons do the same for keyboard users.
function initSortable(root) {
  root.querySelectorAll("[data-sort-url]").forEach((list) => {
    if (list.dataset.sortReady) return; // already set up
    list.dataset.sortReady = "true";
    Sortable.create(list, {
      handle: "[data-sort-handle]",
      animation: 150,
      onEnd(event) {
        if (event.oldIndex === event.newIndex) return;
        // Row ids from the <li id="profile-<section>-<id>"> elements, in the new order.
        const ids = [...list.children].map((row) => row.id.split("-").pop());
        // `source: list` makes htmx send the same headers as any other htmx request
        // (the CSRF token from <body hx-headers>).
        htmx.ajax("POST", list.dataset.sortUrl, {
          source: list,
          target: list.dataset.sortTarget,
          swap: "outerHTML",
          values: { ids },
        });
      },
    });
  });
}

// Drag and drop on the board (SPEC §6.7, D-063). Every column's card list
// (data-board-list, data-column) is a Sortable in the same group, so a card can be
// dropped into another column or at another place in its own.
// The server is told the column and the card above (after_id), not a number: with
// filters or "Show more" the cards on screen are not the whole column.
// It answers without HTML; the "applications-changed" event then reloads the board
// from the server (the region's hx-trigger), so the screen shows what is stored.
function initBoard(root) {
  root.querySelectorAll("[data-board-list]").forEach((list) => {
    if (list.dataset.sortReady) return;
    list.dataset.sortReady = "true";
    Sortable.create(list, {
      group: "board",
      draggable: "[data-card]",
      // Archived cards stay where they are, and pressing a button (Archive, Restore)
      // doesn't start a drag.
      filter: "[data-archived], button",
      preventOnFilter: false, // ...but the buttons still get the click
      animation: 150,
      ghostClass: "opacity-40",
      // On a touch screen a drag starts after a short hold, so swiping still scrolls.
      delay: 150,
      delayOnTouchOnly: true,
      // Scroll while dragging near an edge: the column's list, then the board
      // sideways, then the page (bubbleScroll). Chrome's own drag barely scrolls an
      // inner scroll area, so Sortable's auto-scroll runs in every browser.
      forceAutoScrollFallback: true,
      scrollSensitivity: 60, // px from the edge where scrolling starts
      scrollSpeed: 12,
      bubbleScroll: true,
      // A drag is not a click: the quick view (below) ignores clicks while dragging.
      onStart() {
        boardDragging = true;
      },
      onEnd(event) {
        // Cleared after this event: a click the browser sends right after the drop is
        // still ignored, a real click later is not.
        setTimeout(() => {
          boardDragging = false;
        }, 0);
        if (event.from === event.to && event.oldIndex === event.newIndex) return;
        const card = event.item;
        // The nearest card above that is on screen and not archived. In a closed
        // column (Rejected) the cards are hidden: the card goes to the top.
        let above = card.previousElementSibling;
        while (above && (!above.dataset.card || above.dataset.archived || !above.offsetParent)) {
          above = above.previousElementSibling;
        }
        htmx.ajax("PATCH", `/applications/${card.dataset.card}/move`, {
          source: event.to,
          swap: "none",
          // The column: a status, or "interview-<id>" for an Interview stage (D-218).
          values: { column: event.to.dataset.column, after_id: above ? above.dataset.card : "" },
        });
      },
    });
  });
}

// Quick view on the board (SPEC §6.7, UX2-A, D-225). A click on a card's job title
// (a button) or on an empty spot of the card opens the #peek panel on the right with
// /applications/{id}/peek. The panel is a non-modal <dialog> (dialog.show()): the
// board stays usable, so the user can click another card, scroll and drag.
let boardDragging = false; // set by the board's Sortable (initBoard)
let pointerStart = null; // where the last press started, to tell a click from a drag
const peek = { id: null, next: null, deleting: false };

document.addEventListener(
  "pointerdown",
  (event) => {
    pointerStart = { x: event.clientX, y: event.clientY };
  },
  true,
);

function movedSincePress(event) {
  if (!pointerStart) return false;
  return Math.hypot(event.clientX - pointerStart.x, event.clientY - pointerStart.y) > 5;
}

function peekDialog() {
  const dialog = document.getElementById("peek");
  return dialog instanceof HTMLDialogElement ? dialog : null;
}

function peekCard(id) {
  return id ? document.querySelector(`[data-board-list] [data-card="${id}"]`) : null;
}

// Outline the card shown in the panel, and only that one.
function markPeekCard() {
  document.querySelectorAll("[data-peek-open]").forEach((card) => {
    card.removeAttribute("data-peek-open");
  });
  peekCard(peek.id)?.setAttribute("data-peek-open", "");
}

function openPeek(id, focusTitle) {
  const dialog = peekDialog();
  if (!dialog || !/^\d+$/.test(String(id))) return;
  peek.id = String(id);
  markPeekCard();
  htmx.ajax("GET", `/applications/${peek.id}/peek`, { target: "#peek", swap: "innerHTML" }).then(
    () => {
      // Another card was clicked meanwhile, or the answer was an error (no swap).
      if (peek.id !== String(id) || !dialog.querySelector(`[data-peek-id="${id}"]`)) return;
      if (!dialog.open) dialog.show();
      if (focusTitle) document.getElementById("peek-title")?.focus();
    },
  );
}

function closePeek() {
  const dialog = peekDialog();
  const id = peek.id;
  peek.id = null;
  peek.next = null;
  peek.deleting = false;
  markPeekCard();
  if (dialog?.open) dialog.close();
  // Focus goes back to the card the panel showed (its job title button).
  peekCard(id)?.querySelector("[data-peek]")?.focus();
}

// The card `step` places away in the same column, as shown on screen (filters and
// "Show more" decide the order), wrapping at the ends. Null if there is no other card.
function peekNeighbour(step) {
  const card = peekCard(peek.id);
  const list = card?.closest("[data-board-list]");
  if (!list) return null;
  const cards = [...list.querySelectorAll("[data-card]")].filter((c) => c.offsetParent);
  const index = cards.indexOf(card);
  if (index < 0 || cards.length < 2) return null;
  return cards[(index + step + cards.length) % cards.length].dataset.card;
}

document.addEventListener("click", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const trigger = target.closest("[data-peek]");
  if (trigger) {
    openPeek(trigger.dataset.peek, false);
    return;
  }
  // An empty spot of a card: not a link or a button, and not the end of a drag.
  const card = target.closest("[data-board-list] [data-card]");
  if (card && !target.closest("a, button") && !boardDragging && !movedSincePress(event)) {
    openPeek(card.dataset.card, false);
    return;
  }
  if (!target.closest("#peek")) return;
  if (target.closest("[data-peek-close]")) {
    closePeek();
  } else if (target.closest("[data-peek-step]")) {
    const id = peekNeighbour(Number(target.closest("[data-peek-step]").dataset.peekStep));
    if (id) openPeek(id, true);
  } else if (target.closest("[data-peek-leaving]")) {
    // Archive or delete: the card leaves the board; the panel then shows the next one.
    peek.next = peekNeighbour(1);
  }
});

// Deleting the job the panel shows (from the panel or from its card, D-226): the
// panel must not reload itself, its job is gone (a 404 whose "no longer exists"
// toast would cover "Deleted …"). The board's reload then moves it on or closes it.
document.addEventListener("click", (event) => {
  const button = event.target.closest?.('button[hx-post$="/delete"]');
  const id = button?.getAttribute("hx-post").match(/^\/applications\/(\d+)\/delete$/)?.[1];
  if (id && id === peek.id && peekDialog()?.open) peek.deleting = true;
});
document.addEventListener("htmx:beforeRequest", (event) => {
  if (peek.deleting && event.detail.elt?.id === "peek-content") event.preventDefault();
});

// Esc closes the panel (a non-modal dialog doesn't close itself), but not while a
// modal is open: then Esc is for that modal.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !peekDialog()?.open) return;
  if (document.querySelector("dialog:modal")) return;
  closePeek();
});

// The board was drawn again (a drag, an Undo, a filter): keep the panel on its card,
// move on to the next card after an archive, or close it when the card is gone.
document.addEventListener("htmx:afterSettle", (event) => {
  if (!peek.id || !peekDialog()?.open) return;
  if (!(event.target instanceof Element) || !event.target.closest("#applications-region")) {
    return;
  }
  if (peekCard(peek.id)) {
    markPeekCard();
  } else if (peekCard(peek.next)) {
    openPeek(peek.next, false);
  } else {
    closePeek();
  }
  peek.next = null;
  peek.deleting = false;
});

// Interview stages are dragged by their heading (D-218): the stage list
// (data-stage-list) is a Sortable of its columns (data-stage-id) with the heading as
// handle, separate from the cards' "board" group. The server gets every stage id, left
// to right. If it refuses the order (an old screen), the board reloads from the server.
function initStages(root) {
  root.querySelectorAll("[data-stage-list]").forEach((list) => {
    if (list.dataset.sortReady) return;
    list.dataset.sortReady = "true";
    list.addEventListener("htmx:responseError", () => {
      htmx.trigger(document.body, "applications-changed");
    });
    Sortable.create(list, {
      draggable: "[data-stage-id]",
      handle: "[data-stage-handle]",
      // The ⋯ button, its menu and the rename field don't start a drag.
      filter: "input, button, [role=menu]",
      preventOnFilter: false,
      direction: "horizontal",
      animation: 150,
      ghostClass: "opacity-40",
      delay: 150,
      delayOnTouchOnly: true,
      onEnd(event) {
        if (event.oldIndex === event.newIndex) return;
        const ids = [...list.querySelectorAll(":scope > [data-stage-id]")].map(
          (column) => column.dataset.stageId,
        );
        htmx.ajax("POST", "/applications/stages/order", {
          source: list,
          swap: "none",
          values: { ids },
        });
      },
    });
  });
}

// The Learning calendar (UX1-C, D-219): an open task is dragged to another day. Each
// day's chip list (data-day-list="2026-12-04") is a Sortable in the "calendar" group;
// only open tasks (data-draggable) move, and the order inside a day doesn't matter.
// A drop sends the same request as the task menu's Reschedule; its answer (a toast
// with Undo, "learning-changed") reloads the region with the server's dates.
let calendarDragging = false;

// A click anywhere in a calendar day (an empty spot, a task chip) chooses that day:
// it follows the day's own link (data-day-link). Links and buttons inside the day,
// like a job step chip or "+n more", keep their own click.
document.addEventListener("click", (event) => {
  if (calendarDragging) return;
  const day = event.target.closest("[data-calendar] [data-day]");
  if (!day || event.target.closest("a, button, input")) return;
  day.querySelector("[data-day-link]")?.click();
});

// A task was dropped on a day (UX3-A, D-227): another day or another place in the
// same day. The server gets the day and "before this task": the next open task chip
// after the dropped one, or nothing for the end of the day. A number on the screen
// would be wrong with a goal filter (it hides tasks) and next to job steps, but a task
// id is always the same. Done chips and job steps aren't draggable, so never picked.
function calendarDrop(event) {
  const task = event.item.dataset.task;
  const day = event.to.dataset.dayList;
  if (!/^\d+$/.test(task) || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return;
  let next = event.item.nextElementSibling;
  while (next && !next.hasAttribute("data-draggable")) next = next.nextElementSibling;
  htmx.ajax("POST", `/learning/tasks/${task}/reschedule`, {
    source: event.to,
    swap: "none",
    values: { due_date: day, before: next ? next.dataset.task : "" },
  });
}

function initCalendar(root) {
  root.querySelectorAll("[data-day-list]").forEach((list) => {
    if (list.dataset.sortReady) return;
    list.dataset.sortReady = "true";
    Sortable.create(list, {
      group: "calendar",
      draggable: "[data-draggable]",
      // Mouse events instead of the browser's own drag: a chip is small text, and a
      // native drag started on text becomes a text selection (manual test, UX1-C).
      forceFallback: true,
      fallbackOnBody: true,
      animation: 150,
      ghostClass: "opacity-40",
      delay: 150,
      delayOnTouchOnly: true,
      // Job steps and done chips stay where they are: an open task can't be placed
      // on them. The empty part of a day (the list itself) is fine.
      onMove(event) {
        return event.related === event.to || event.related.hasAttribute("data-draggable");
      },
      // A drop can end in a click on the day; the click must not also choose that day.
      onStart() {
        calendarDragging = true;
      },
      onEnd() {
        setTimeout(() => {
          calendarDragging = false;
        }, 0);
      },
      onAdd: calendarDrop,
      onUpdate: calendarDrop,
    });
  });
}

// After a change (archive, move, undo) the region reloads itself from the server
// ("applications-changed"). The new HTML would start every column at its top, so
// a card archived at the end of a long column sent you back to its first card
// (Fatih). Keep where each column, and the board sideways, was scrolled to.
// Only for that reload: a filter or another page starts at the top as before.
let boardScroll = null;
document.addEventListener("htmx:beforeSwap", (event) => {
  const region = event.detail.target;
  if (region.id !== "applications-region" || event.detail.elt !== region) return;
  boardScroll = { lists: {}, x: region.querySelector("[data-board-scroll]")?.scrollLeft || 0 };
  region.querySelectorAll("[data-board-list]").forEach((list) => {
    boardScroll.lists[list.id] = list.scrollTop;
  });
});
document.addEventListener("htmx:afterSettle", () => {
  if (!boardScroll) return;
  const region = document.getElementById("applications-region");
  const board = region?.querySelector("[data-board-scroll]");
  if (board) board.scrollLeft = boardScroll.x;
  Object.entries(boardScroll.lists).forEach(([id, top]) => {
    const list = document.getElementById(id);
    if (list) list.scrollTop = top;
  });
  boardScroll = null;
});

// htmx.onLoad runs for the first page and for every piece of HTML htmx puts in,
// so lists that come back after a save or a move get drag and drop again.
htmx.onLoad(initSortable);
htmx.onLoad(initBoard);
htmx.onLoad(initStages);
htmx.onLoad(initCalendar);

// The filter form sends every field, also the empty ones. Leaving out empty fields
// and the default view keeps the address short ("/?q=acme", not
// "/?q=acme&source=&mode=&view=board"); the server reads a missing field as "all".
document.addEventListener("htmx:configRequest", (event) => {
  if (!event.detail.elt.closest?.("#board-filters")) return;
  const params = event.detail.parameters;
  // htmx 2 gives a FormData here; delete() works on it like on a plain object.
  const board = params.get("view") !== "list";
  for (const [name, value] of [...params.entries()]) {
    if (value === "" || (name === "view" && value === "board")) params.delete(name);
    // Sort, status and page belong to the list; the server ignores them on the board.
    else if (board && ["sort", "status", "page"].includes(name)) params.delete(name);
  }
});

// The Learning goal filter (D-188): "All goals" sends goal="", which is left out so
// the address stays "/learning?view=week".
document.addEventListener("htmx:configRequest", (event) => {
  if (event.detail.elt.id !== "learning-goal-filter") return;
  const params = event.detail.parameters;
  if (params.get("goal") === "") params.delete("goal");
});

// If saving a move fails, the card is in the wrong place on screen: reload the board.
document.addEventListener("htmx:responseError", (event) => {
  if (event.detail.elt?.dataset?.boardList !== undefined) {
    htmx.trigger(document.body, "applications-changed");
  }
});

// If saving the order fails (e.g. a row was deleted in another tab), the dragged
// order on screen is wrong. Load the section again so it shows the stored order.
document.addEventListener("htmx:responseError", (event) => {
  const list = event.detail.elt;
  if (!list?.dataset?.sortReload) return;
  htmx.ajax("GET", list.dataset.sortReload, {
    source: list,
    target: list.dataset.sortTarget,
    swap: "outerHTML",
  });
});

// "Download PDF" in the CV and cover letter editors (D-057, D-161). Autosave waits
// 500 ms after the last key, so a click right after typing would download the PDF
// without that text. The click saves the form at once (the same request autosave
// sends), then downloads. Without a form that can change (a locked document or a
// closed master) it just downloads.
document.addEventListener("click", (event) => {
  const link = event.target.closest("[data-cv-download], [data-letter-download]");
  if (!link) return;
  const kind = link.hasAttribute("data-letter-download") ? "letter" : "cv";
  const form = document.getElementById(`${kind}-form`);
  if (!form || form.querySelector("fieldset:disabled")) return;
  event.preventDefault();
  htmx
    .ajax("POST", form.getAttribute("hx-post"), {
      source: form,
      target: `#${kind}-preview`,
      swap: "innerHTML",
    })
    .finally(() => {
      window.location.href = link.href;
    });
});

// Events the server sends in the HX-Trigger header after a change (D-065).
// htmx fires them on the page with the header's value as event.detail.
//   "toast": {message, undo_url, undo_token}  -> show the toast
//   "close-dialog": "<id>"                    -> close that modal (a string arrives as detail.value)
document.addEventListener("toast", (event) => {
  const { message, undo_url: undoUrl, undo_token: undoToken } = event.detail;
  if (message) Alpine.store("toast").show(message, undoUrl || "", undoToken || "");
});
// The interview modal (D-076): after a move to Interview the server sends
// "open-interview" with the application id; the "Add interview details" button does
// the same. The form for that application is loaded into the modal, then it opens.
function openInterview(applicationId) {
  const dialog = document.getElementById("interview");
  if (!dialog || !/^\d+$/.test(String(applicationId))) return;
  htmx
    .ajax("GET", `/applications/${applicationId}/interview`, {
      target: "#interview-body",
      swap: "innerHTML",
    })
    .then(() => {
      if (!dialog.open) dialog.showModal();
      dialog.querySelector("input[name=date]")?.focus();
    });
}
document.addEventListener("open-interview", (event) => openInterview(event.detail.value));
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-interview-open]");
  if (button) openInterview(button.dataset.interviewOpen);
});

// A modal whose content comes from the server when it opens (Learning page: "Add
// task" with the current goals, the goal delete confirmation):
//   <button data-dialog-load="add-task" data-dialog-url="/learning/tasks/new?goal=3">
// The modal opens at once with a "Loading…" skeleton (D-126); the content then goes
// into "#<dialog id>-body". If loading fails (e.g. the goal was deleted in another
// tab), the skeleton is still there: the modal closes and the server's toast says
// why. The URLs are written by our templates; only the ones in LOADABLE_URL load.
// Learning's forms, the Canva document forms (D-207), on an application only the
// document drawer (D-166), and the Interview stage delete confirmation (D-218).
const LOADABLE_URL =
  /^\/(learning\/|canva\/(new(\?[a-z_]+=[A-Za-z0-9_]+(&[a-z_]+=[A-Za-z0-9_]+)*)?|\d+\/edit)$|applications\/\d+\/drawer\?doc=(cv|cover_letter)$|applications\/stages\/\d+\/delete$)/;
function openLoadedDialog(dialogId, url) {
  const dialog = document.getElementById(dialogId);
  const body = document.getElementById(`${dialogId}-body`);
  const skeleton = document.getElementById("dialog-skeleton");
  if (!(dialog instanceof HTMLDialogElement) || !body || !LOADABLE_URL.test(String(url))) {
    return;
  }
  if (skeleton) body.replaceChildren(skeleton.content.cloneNode(true));
  if (!dialog.open) dialog.showModal();
  htmx.ajax("GET", url, { target: body, swap: "innerHTML" }).then(() => {
    if (body.querySelector("[data-dialog-skeleton]")) {
      dialog.close();
      return;
    }
    dialog.querySelector("input[type=text], button[type=submit]")?.focus();
  });
}
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-dialog-load]");
  if (button) openLoadedDialog(button.dataset.dialogLoad, button.dataset.dialogUrl);
});

// A toast from the previous request (templating.set_flash), e.g. after deleting a CV
// in the editor the Documents page opens and offers Undo.
document.addEventListener("alpine:initialized", () => {
  const flash = document.getElementById("page-flash");
  if (flash) {
    const { message, undoUrl, undoToken } = flash.dataset;
    Alpine.store("toast").show(message, undoUrl || "", undoToken || "");
  }
});

document.addEventListener("close-dialog", (event) => {
  const dialog = document.getElementById(event.detail.value);
  if (dialog instanceof HTMLDialogElement && dialog.open) dialog.close();
});

// Modals and drawers are native <dialog> elements (templates/components/).
// - Any element with data-dialog-open="<id>" opens that dialog.
// - Any element with data-dialog-close closes the dialog it is in (Cancel buttons).
// - A click on the dark backdrop closes it. The dialog's content is wrapped in a
//   div that fills it, so only a backdrop click has the <dialog> itself as target.
// Esc, focus handling and the close button (<form method="dialog">) are built into the browser.
//
// A drag that starts inside the dialog and ends on the backdrop (e.g. selecting a long
// input's text with the mouse) also fires a click whose target is the <dialog>, because
// the browser uses the common ancestor. So we remember where the press started and only
// close when both the press and the release were on the backdrop.
let pressStartedOnBackdrop = false;
document.addEventListener("pointerdown", (event) => {
  pressStartedOnBackdrop = event.target instanceof HTMLDialogElement;
});

document.addEventListener("click", (event) => {
  const opener = event.target.closest("[data-dialog-open]");
  if (opener) {
    const dialog = document.getElementById(opener.dataset.dialogOpen);
    dialog?.showModal();
    // The browser focuses the first button (the ✕); start in the first field so the
    // user can type right away (manual test UX1-B: "Add an interview stage").
    dialog?.querySelector("form:not([method=dialog]) :is(input:not([type=hidden]), textarea, select)")?.focus();
    return;
  }
  if (event.target.closest("[data-dialog-close]")) {
    event.target.closest("dialog")?.close();
    return;
  }
  if (event.target instanceof HTMLDialogElement && event.target.open && pressStartedOnBackdrop) {
    event.target.close();
  }
});

// Login and register send the browser's time zone (e.g. "Europe/Istanbul") in a
// hidden field, so reminders come at the user's own time (D-108).
document.addEventListener("DOMContentLoaded", () => {
  let zone = "";
  try {
    zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch {
    return; // a very old browser: the server uses the default zone
  }
  document.querySelectorAll("[data-browser-timezone]").forEach((field) => {
    field.value = zone;
  });
});

// A link to a folded part (<details>, e.g. Apply › Prepare documents: "#prepare")
// opens it, so the user sees what the link points at (D-151 fix links). Works when the
// link is on the same page and when the page opens with that #part in the address.
function openLinkedDetails(hash) {
  const target = hash && document.getElementById(decodeURIComponent(hash.slice(1)));
  if (target instanceof HTMLDetailsElement) target.open = true;
}
document.addEventListener("click", (event) => {
  const link = event.target.closest("a[href*='#']");
  if (link && link.pathname === window.location.pathname) openLinkedDetails(link.hash);
});
document.addEventListener("DOMContentLoaded", () => openLinkedDetails(window.location.hash));

// An unlocked master's editor (D-169): the unlock value stays in the form, but leaves
// the address, so the browser's history and address bar don't offer a link that
// opens the master unlocked without the "Edit master?" dialog (security review T1, W2).
document.addEventListener("DOMContentLoaded", () => {
  const url = new URL(window.location.href);
  if (!url.searchParams.has("unlock")) return;
  url.searchParams.delete("unlock");
  window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
});

// Back from Claude Desktop (D-213): when the tab is shown again, the parts that show
// Claude's results ask the server for a newer one (hx-trigger="page-visible from:body";
// the server answers 204 when there is none, so nothing is replaced).
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") htmx.trigger(document.body, "page-visible");
});
