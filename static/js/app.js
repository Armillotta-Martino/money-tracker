// Installs the service worker and handles the offline queue of quick add.
//
// How "sync" works: the server database is the only source of truth.
// When the phone cannot reach the server, a quick-add entry is kept in
// localStorage and sent as soon as the connection is back. Each entry has a
// unique client_uuid, so sending it twice never creates a duplicate.
// The server answers "201 Created" only when the entry is really stored.

// Errors in the page are sent to the server's log (data/logs/app.log), so a
// problem seen on the phone can be found later. At most 5 per page.
(function () {
  const meta = document.querySelector('meta[name="client-log"]');
  if (!meta || !window.fetch) return;
  let sent = 0;
  const seen = new Set();
  function report(message, source, line, column, stack) {
    const key = `${message}|${source}|${line}`;
    if (sent >= 5 || seen.has(key)) return;
    seen.add(key);
    sent += 1;
    try {
      fetch(meta.content, {
        method: "POST",
        credentials: "same-origin",
        keepalive: true,
        headers: { "Content-Type": "application/json", "X-CSRFToken": meta.dataset.token },
        body: JSON.stringify({
          page: location.pathname + location.search, message: String(message || ""),
          source: String(source || ""), line: line || "", column: column || "",
          stack: String(stack || "").slice(0, 2000),
        }),
      }).catch(() => {});
    } catch (e) { /* never break the page because of the report */ }
  }
  window.addEventListener("error", (e) => {
    if (!e.message) return;                     // a picture or script that did not load
    report(e.message, e.filename, e.lineno, e.colno, e.error && e.error.stack);
  });
  window.addEventListener("unhandledrejection", (e) => {
    const r = e.reason || {};
    if (r.name === "AbortError") return;        // a request cancelled on purpose
    report(`Unhandled promise: ${r.message || r}`, "", "", "", r.stack);
  });
  window.reportClientError = report;            // for code that catches its own errors
})();

// Sections that fold away on a phone are open on a wide screen, and when a
// link points at them (#new).
document.querySelectorAll("details[data-open-wide]").forEach((d) => {
  if (window.matchMedia("(min-width: 900px)").matches) d.open = true;
  const box = d.closest("[id]");
  if (box && location.hash === `#${box.id}`) d.open = true;
});
document.querySelectorAll('a[href^="#"]').forEach((a) => a.addEventListener("click", () => {
  const target = document.querySelector(a.getAttribute("href"));
  const fold = target && target.querySelector("details[data-open-wide]");
  if (fold) fold.open = true;
}));

// Long lists of the same choices (the categories of every import row) are
// sent once in a <template>; each <select data-options="id"> gets them right
// after the page shows, or at once when it is touched. Its choice is kept.
(() => {
  const selects = [...document.querySelectorAll("select[data-options]")];
  if (!selects.length) return;
  const fill = (sel) => {
    if (sel.dataset.filled) return;
    const tpl = document.getElementById(sel.dataset.options);
    if (!tpl) return;
    sel.dataset.filled = "1";
    const chosen = sel.value;
    while (sel.options.length > 1) sel.remove(1);        // keep the empty choice
    sel.appendChild(tpl.content.cloneNode(true));
    sel.value = chosen;
  };
  selects.forEach((sel) => ["pointerdown", "focus", "keydown"].forEach((ev) =>
    sel.addEventListener(ev, () => fill(sel), { once: true })));
  let i = 0;
  const step = () => {
    const end = Math.min(i + 40, selects.length);
    for (; i < end; i++) fill(selects[i]);
    if (i < selects.length) setTimeout(step, 0);
  };
  setTimeout(step, 0);
})();

// Edit movement: "Use" on an earlier movement with the same bank text fills
// in its description and category (saved only with Save).
document.querySelectorAll(".use-earlier").forEach((b) => b.addEventListener("click", () => {
  const form = document.querySelector("form.card");
  if (!form) return;
  const desc = form.querySelector('[name="description"]');
  const cat = form.querySelector('select[name="category"]');
  if (desc && b.dataset.description) desc.value = b.dataset.description;
  if (cat && b.dataset.category) {
    cat.value = b.dataset.category;
    cat.dispatchEvent(new Event("change", { bubbles: true }));
  }
  (desc || form).scrollIntoView({ behavior: "smooth", block: "center" });
  b.textContent = "✓";
}));

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

const QUEUE_KEY = "money-pending";
const FLASH_KEY = "money-flash";

function readQueue() {
  try { return JSON.parse(localStorage.getItem(QUEUE_KEY)) || []; }
  catch (e) { return []; }
}

function writeQueue(items) {
  localStorage.setItem(QUEUE_KEY, JSON.stringify(items));
  showPending();
}

function showPending() {
  const box = document.getElementById("pending");
  if (!box) return;
  const n = readQueue().length;
  box.hidden = n === 0;
  box.textContent = `${window.MSG_PENDING || "Waiting to be sent:"} ${n}`;
}

function newUuid(form) {
  const field = form.querySelector("[name=client_uuid]");
  if (field && window.crypto && crypto.randomUUID) field.value = crypto.randomUUID();
}

function post(form, entries) {
  const body = new FormData();
  for (const [k, v] of entries) body.append(k, v);
  return fetch(form.action, {
    method: "POST",
    body,
    redirect: "manual",
    credentials: "same-origin",
    headers: { "X-Requested-With": "fetch" },
  });
}

async function flushQueue(form) {
  const items = readQueue();
  if (!items.length || !navigator.onLine) return;
  const left = [];
  for (const entries of items) {
    try {
      const resp = await post(form, entries);
      if (resp.status !== 201) left.push(entries);   // keep anything not stored
    } catch (e) {
      left.push(entries);
    }
  }
  writeQueue(left);
}

const form = document.getElementById("quick-add");
if (form) {
  newUuid(form);
  showPending();

  const saved = document.getElementById("saved");
  if (saved && sessionStorage.getItem(FLASH_KEY)) {
    saved.hidden = false;
    sessionStorage.removeItem(FLASH_KEY);
  }

  // Phone shortcuts open /add/?type=in or ?type=out.
  const type = new URLSearchParams(location.search).get("type");
  if (type) {
    const radio = form.querySelector(`[name=direction][value=${type}]`);
    if (radio) radio.checked = true;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const entries = [...new FormData(form).entries()];
    let resp;
    try {
      resp = await post(form, entries);
    } catch (e) {
      // No connection: keep it on the phone.
      writeQueue([...readQueue(), entries]);
      alert(window.MSG_QUEUED || "Saved on this phone.");
      form.querySelector("[name=amount]").value = "";
      form.querySelector("[name=description]").value = "";
      newUuid(form);
      return;
    }
    if (resp.status === 201) {
      sessionStorage.setItem(FLASH_KEY, "1");
      location.href = form.action;
    } else if (resp.status === 400) {
      // Form errors: show the server's page with the messages.
      const html = await resp.text();
      document.open(); document.write(html); document.close();
    } else {
      // Probably logged out: keep the entry and go to the login page.
      writeQueue([...readQueue(), entries]);
      location.href = "/login/?next=/add/";
    }
  });

  window.addEventListener("online", () => flushQueue(form));
  flushQueue(form);
}

// ---------------------------------------------------------------- quick add UI
(function () {
  const form = document.getElementById("quick-add");
  if (!form) return;
  const select = form.querySelector("[name=category]");
  const chips = document.querySelectorAll("#cat-chips .chip");

  function mark() {
    chips.forEach((c) => c.classList.toggle("selected", c.dataset.id === select.value));
  }
  chips.forEach((chip) => chip.addEventListener("click", () => {
    select.value = select.value === chip.dataset.id ? "" : chip.dataset.id;
    mark();
  }));
  select.addEventListener("change", mark);
  mark();

  // A shop seen before: its category is filled in, unless one is chosen already.
  const desc = form.querySelector("[name=description]");
  if (desc && form.dataset.suggest) {
    desc.addEventListener("change", async () => {
      if (select.value || desc.value.trim().length < 3) return;
      try {
        const r = await fetch(`${form.dataset.suggest}?q=${encodeURIComponent(desc.value.trim())}`,
                              { credentials: "same-origin" });
        const data = r.ok ? await r.json() : {};
        if (data.category && !select.value &&
            [...select.options].some((o) => o.value === String(data.category))) {
          select.value = String(data.category);
          select.dispatchEvent(new Event("change", { bubbles: true }));
        }
      } catch (e) { /* offline: the user picks it */ }
    });
  }

  // The account comes first and the currency follows it: choosing an account
  // always sets its currency. Paid in another currency? Change it afterwards.
  const data = document.getElementById("account-currencies");
  const currencies = data ? JSON.parse(data.textContent) : {};
  const account = form.querySelector("[name=account]");
  const currency = form.querySelector("[name=currency]");
  const other = document.getElementById("other-currency");
  currency.addEventListener("change", sync);
  form.addEventListener("quickadd:reset", () => { if (other) other.open = false; });
  account.addEventListener("change", () => {
    if (currencies[account.value]) currency.value = currencies[account.value];
    sync();
  });
  // A page just opened (or brought back by the browser) starts with the
  // account's currency, unless the server sent the form back with errors.
  window.addEventListener("pageshow", () => {
    if (!form.querySelector(".errorlist") && currencies[account.value]) {
      currency.value = currencies[account.value];
      sync();
    }
  });

  // "Who spent it": the default (empty) option names the owner of the account.
  const ownersData = document.getElementById("account-owners");
  const owners = ownersData ? JSON.parse(ownersData.textContent) : {};
  const who = form.querySelector("[name=who]");
  const whoBox = document.getElementById("who-spent");
  function showOwner() {
    const first = who && who.querySelector("option[value='']");
    if (first && owners[account.value]) first.textContent = owners[account.value];
  }
  if (who) {
    account.addEventListener("change", showOwner);
    form.addEventListener("quickadd:reset", () => {
      who.value = "";
      if (whoBox) whoBox.open = false;
      showOwner();
    });
    showOwner();
  }
  // "Paid in another currency?" opens by itself when the currencies differ.
  function sync() {
    if (other && currencies[account.value] && currency.value !== currencies[account.value]) {
      other.open = true;
    }
    showTransfer();
  }

  // Transfer: no category; a "To account", and the amount received when that
  // account has another currency than the one sent.
  const toAccount = form.querySelector("[name=to_account]");
  const received = document.getElementById("received-field");
  const receivedCcy = document.getElementById("received-currency");
  const fromLabel = form.querySelector("label[data-label-transfer]");
  function showTransfer() {
    const radio = form.querySelector("[name=direction]:checked");
    const on = !!radio && radio.value === "transfer";
    form.classList.toggle("is-transfer", on);
    if (fromLabel) fromLabel.textContent = on ? fromLabel.dataset.labelTransfer : fromLabel.dataset.label;
    if (toAccount) toAccount.required = on;
    if (received && toAccount) {
      const to = currencies[toAccount.value];
      received.hidden = !to || to === currency.value;
      if (receivedCcy) receivedCcy.textContent = to || "";
    }
  }
  form.querySelectorAll("[name=direction]").forEach((r) => r.addEventListener("change", showTransfer));
  if (toAccount) toAccount.addEventListener("change", showTransfer);
  showTransfer();
})();


// Voice / quick text: "caffè 2 euro" -> fills the form (the user still saves).
(function () {
  const box = document.getElementById("say");
  const form = document.getElementById("quick-add");
  if (!box || !form || !window.SAY) return;
  const input = document.getElementById("say-text");
  const status = document.getElementById("say-status");
  const mic = document.getElementById("say-mic");

  // The form as the page opened it (today, the default account, nothing
  // else): each Fill starts again from there, so nothing of an earlier
  // sentence is left behind. Clear also empties the text box.
  const KEEP = ["csrfmiddlewaretoken", "client_uuid"];
  const initial = [...form.elements]
    .filter((el) => el.name && !KEEP.includes(el.name) && el !== input)
    .map((el) => ({ el, value: el.value, checked: el.checked }));
  function resetForm() {
    initial.forEach(({ el, value, checked }) => {
      if (el.type === "radio" || el.type === "checkbox") el.checked = checked;
      else el.value = value;
    });
    form.dispatchEvent(new Event("quickadd:reset"));
    ["category", "account"].forEach((name) => {
      const el = form.querySelector(`[name=${name}]`);
      if (el) el.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const radio = form.querySelector("[name=direction]:checked");
    if (radio) radio.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function set(name, value) {
    const el = form.querySelector(`[name=${name}]`);
    if (!el || value === null || value === undefined) return;
    if (el.tagName === "SELECT" && ![...el.options].some((o) => o.value === String(value))) return;
    el.value = value;
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // Several movements in one sentence: the first fills the form, the others
  // wait here (also after saving, which reloads the page) until tapped.
  const QUEUE = "say-queue";
  function queue() {
    try { return JSON.parse(sessionStorage.getItem(QUEUE) || "[]"); } catch (e) { return []; }
  }
  function setQueue(items) {
    try {
      if (items.length) sessionStorage.setItem(QUEUE, JSON.stringify(items));
      else sessionStorage.removeItem(QUEUE);
    } catch (e) { /* private mode: the list just does not survive the reload */ }
  }
  function showQueue(items) {
    const old = document.getElementById("say-more");
    if (old) old.remove();
    if (!items.length) return;
    const box = document.createElement("div");
    box.id = "say-more";
    box.className = "say-more";
    const label = document.createElement("span");
    label.textContent = SAY.more;
    box.appendChild(label);
    items.forEach((item, n) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "chip";
      b.textContent = `${item.description || "?"} ${item.amount || ""} ${item.currency || ""}`.trim();
      b.addEventListener("click", () => {
        const rest = queue().filter((_, i) => i !== n);
        setQueue(rest);
        apply(item);
        showQueue(rest);
      });
      box.appendChild(b);
    });
    status.after(box);
  }

  function apply(data) {
    resetForm();
    const radio = form.querySelector(`[name=direction][value=${data.direction}]`);
    if (radio) { radio.checked = true; radio.dispatchEvent(new Event("change", { bubbles: true })); }
    if (data.account) set("account", data.account);
    if (data.amount) set("amount", data.amount);
    if (data.currency) set("currency", data.currency);
    if (data.description) set("description", data.description);
    if (data.category) set("category", data.category.id);
    if (data.date) set("date", data.date);
    status.textContent = data.amount ? SAY.filled : SAY.noAmount;
    if (data.simple) status.textContent += ` ${SAY.simple}`;
    if (!data.amount) form.querySelector("[name=amount]").focus();
  }

  // Problems the page handles itself (a message is shown) still go to the server log.
  function note(message, err) {
    if (window.reportClientError) window.reportClientError(message, "app.js voice", "", "", err && err.stack);
  }

  let busy = false;           // one request at a time (a double tap sent it twice)
  async function fill() {
    const text = input.value.trim();
    if (!text || busy) return;
    busy = true;
    status.textContent = SAY.thinking;
    const body = new FormData();
    body.append("text", text);
    body.append("csrfmiddlewaretoken", form.querySelector("[name=csrfmiddlewaretoken]").value);
    let data;
    try {
      const resp = await fetch(SAY.url, { method: "POST", body, credentials: "same-origin" });
      if (!resp.ok) throw new Error(resp.status);
      data = await resp.json();
    } catch (e) {
      status.textContent = SAY.failed;
      busy = false;
      if (navigator.onLine !== false) note(`Fill failed: ${e.message || e}`, e);
      return;
    }
    busy = false;
    const items = data.items || [data];
    if (data.ai_failed) items.forEach((item) => { item.simple = true; });
    apply(items[0]);
    setQueue(items.slice(1));
    showQueue(items.slice(1));
  }

  showQueue(queue());

  document.getElementById("say-go").addEventListener("click", fill);
  const clear = document.getElementById("say-clear");
  let stopListening = null;              // set below when the browser can listen
  if (clear) clear.addEventListener("click", () => {
    if (stopListening) stopListening();
    input.value = "";
    resetForm();
    setQueue([]);
    showQueue([]);
    status.textContent = "";
    input.focus();
  });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); fill(); } });

  // Speech recognition where the browser has it (Chrome on Android, Safari);
  // elsewhere the microphone of the phone keyboard types into the same box.
  //
  // Tap to start, tap again to finish. Listening also ends by itself after a
  // pause (SILENCE_MS once something was said, NOTHING_MS if nothing was) or
  // after MAX_MS. Browsers stop recognising after a short pause: while the
  // user has not finished, it is started again, so a whole list of the day's
  // expenses can be said with pauses in between.
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) return;
  const SILENCE_MS = 6000, NOTHING_MS = 12000, MAX_MS = 90000, MAX_RESTARTS = 30;
  let rec = null, wanted = false, heard = "", startedAt = 0, lastSpeech = 0;
  let restarts = 0, timer = null, problem = "", quiet = false;
  mic.hidden = false;
  mic.setAttribute("aria-pressed", "false");

  // The language the phone listens for: the profile's, unless another is
  // picked next to the microphone (remembered on this phone).
  const langPick = document.getElementById("say-lang");
  const LANG_KEY = "say-lang";
  function speechLang() { return (langPick && langPick.value) || SAY.lang; }
  if (langPick) {
    langPick.hidden = false;
    let saved = "";
    try { saved = localStorage.getItem(LANG_KEY) || ""; } catch (e) { /* private mode */ }
    langPick.value = [...langPick.options].some((o) => o.value === saved) ? saved : SAY.lang;
    langPick.addEventListener("change", () => {
      try { localStorage.setItem(LANG_KEY, langPick.value); } catch (e) { /* private mode */ }
    });
  }

  // Chrome on Android repeats the earlier words in each new final result:
  // keep the longer text instead of adding the same words twice.
  function merge(before, next) {
    next = (next || "").trim();
    if (!next) return before;
    if (!before) return next;
    const a = before.toLowerCase(), b = next.toLowerCase();
    if (b.startsWith(a)) return next;
    if (a.endsWith(b)) return before;
    return `${before} ${next}`;
  }

  function listen() {
    rec = new Recognition();
    rec.lang = speechLang();
    rec.continuous = true;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    rec.onresult = (e) => {
      let partial = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) heard = merge(heard, r[0].transcript);
        else partial = merge(partial, r[0].transcript);
      }
      lastSpeech = Date.now();
      input.value = merge(heard, partial);
    };
    rec.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed"
          || e.error === "audio-capture") {
        problem = SAY.blocked;
        wanted = false;
      } else if (e.error === "network") {
        problem = SAY.failed;
        wanted = false;
        note("Speech recognition: network error");
      } else if (e.error !== "no-speech" && e.error !== "aborted") {
        note(`Speech recognition error: ${e.error} ${e.message || ""}`);
      }
      // "no-speech" and "aborted": onend decides whether to listen on.
    };
    rec.onend = () => {
      rec = null;
      if (wanted && restarts < MAX_RESTARTS) {
        restarts += 1;
        try { listen(); return; } catch (err) { note("Speech recognition could not restart", err); }
      }
      done();
    };
    rec.start();
  }

  function start() {
    if (busy) return;
    wanted = true;
    heard = "";
    problem = "";
    restarts = 0;
    input.value = "";
    startedAt = Date.now();
    lastSpeech = 0;
    mic.classList.add("listening");
    mic.setAttribute("aria-pressed", "true");
    status.textContent = SAY.listening;
    timer = setInterval(() => {
      const now = Date.now();
      if ((lastSpeech && now - lastSpeech > SILENCE_MS) ||
          (!lastSpeech && now - startedAt > NOTHING_MS) || now - startedAt > MAX_MS) stop();
    }, 500);
    try { listen(); } catch (err) { problem = SAY.failed; wanted = false; note("Speech recognition could not start", err); done(); }
  }

  function stop() {
    wanted = false;
    // stop() still delivers the last words, then onend calls done().
    if (rec) { try { rec.stop(); } catch (err) { rec = null; done(); } } else done();
  }

  function done() {
    if (timer) { clearInterval(timer); timer = null; }
    if (rec) return;                       // still closing: onend comes back here
    mic.classList.remove("listening");
    mic.setAttribute("aria-pressed", "false");
    if (quiet) { quiet = false; return; }
    if (problem) { status.textContent = problem; return; }
    if (input.value.trim()) fill();
    else status.textContent = SAY.nothing;
  }

  mic.addEventListener("click", () => { if (wanted || rec) stop(); else start(); });
  // Clear while listening: stop and throw away what was heard, quietly.
  stopListening = () => {
    if (!(wanted || rec)) return;
    quiet = true;
    wanted = false;
    if (rec) { try { rec.abort(); } catch (e) { rec = null; done(); } } else done();
  };
})();

// Two-row category picker: general categories, then the specific ones,
// plus search and recent choices. It drives the real <select>, which stays
// the form field (and the fallback without JavaScript).
(function () {
  const root = document.querySelector(".cat-picker");
  const dataEl = document.getElementById("picker-categories");
  if (!root || !dataEl) return;
  const select = document.getElementById(root.dataset.select);
  if (!select) return;
  const cats = JSON.parse(dataEl.textContent);
  const recent = JSON.parse(document.getElementById("picker-recent").textContent);
  const byId = new Map(cats.map((c) => [String(c.id), c]));
  const children = (pid) => cats.filter((c) => c.parent === pid);
  const primaries = cats.filter((c) => c.parent === null);
  const $ = (sel) => root.querySelector(sel);
  let openPrimary = null;

  root.hidden = false;
  document.querySelector(".cp-fallback").hidden = true;

  function chip(c, label) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip";
    b.dataset.id = c.id;
    b.textContent = `${c.icon} ${label || c.name}`;
    b.addEventListener("click", () => choose(c));
    return b;
  }

  // A general category only opens its specific ones: the movement always
  // gets a specific category (the general one follows from it).
  function choose(c) {
    if (c.parent === null) {
      openPrimary = openPrimary === c.id ? null : c.id;
      render();
      return;
    }
    select.value = select.value === String(c.id) ? "" : String(c.id);
    select.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function render() {
    const cur = byId.get(select.value);
    if (cur && cur.parent !== null && openPrimary === null) openPrimary = cur.parent;
    // Selected
    const sel = $(".cp-selected");
    sel.textContent = "";
    if (cur) {
      const parent = cur.parent ? byId.get(String(cur.parent)) : null;
      const b = document.createElement("span");
      b.className = "chip selected";
      b.textContent = parent ? `${parent.icon} ${parent.name} › ${cur.name}` : `${cur.icon} ${cur.name}`;
      const x = document.createElement("button");
      x.type = "button";
      x.className = "cp-clear";
      x.setAttribute("aria-label", "×");
      x.textContent = "×";
      x.addEventListener("click", () => { select.value = ""; select.dispatchEvent(new Event("change", { bubbles: true })); });
      b.appendChild(x);
      sel.appendChild(b);
    } else {
      sel.innerHTML = `<span class="muted small">${window.CP_TEXT.none}</span>`;
    }
    // Recent
    const rec = $(".cp-recent");
    rec.textContent = "";
    recent.map((id) => byId.get(String(id))).filter(Boolean).forEach((c) => {
      const parent = c.parent ? byId.get(String(c.parent)) : null;
      const b = chip(c, parent ? `${c.name}` : c.name);
      if (String(c.id) === select.value) b.classList.add("selected");
      rec.appendChild(b);
    });
    $(".cp-recent-block").hidden = !rec.children.length;
    // General
    const prim = $(".cp-primary");
    prim.textContent = "";
    primaries.forEach((c) => {
      const b = chip(c);
      if (c.id === openPrimary) b.classList.add("open");
      if (cur && cur.parent === c.id) b.classList.add("selected");
      prim.appendChild(b);
    });
    // Specific
    const kids = openPrimary ? children(openPrimary) : [];
    const sec = $(".cp-secondary");
    sec.textContent = "";
    kids.forEach((c) => {
      const b = chip(c);
      if (String(c.id) === select.value) b.classList.add("selected");
      sec.appendChild(b);
    });
    $(".cp-sub").hidden = !kids.length;
    // On a phone the rows scroll sideways: keep the chosen ones in view.
    root.querySelectorAll(".chip.selected, .chip.open").forEach((b) => {
      const row = b.parentElement;
      if (row.scrollWidth > row.clientWidth) row.scrollLeft = b.offsetLeft - row.offsetLeft - 16;
    });
  }

  // Search in every language ("pizza", "ristoranti", "ร้านอาหาร")
  const search = $(".cp-search");
  const results = $(".cp-results");
  search.addEventListener("input", () => {
    const q = search.value.trim().toLowerCase();
    results.textContent = "";
    if (!q) { results.hidden = true; return; }
    cats.filter((c) => c.parent !== null && c.search.includes(q)).slice(0, 12).forEach((c) => {
      const parent = c.parent ? byId.get(String(c.parent)) : null;
      const b = chip(c, parent ? `${parent.name} › ${c.name}` : c.name);
      b.addEventListener("click", () => { search.value = ""; results.hidden = true; });
      results.appendChild(b);
    });
    results.hidden = !results.children.length;
  });
  search.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const first = results.querySelector(".chip");
      if (first) first.click();
    }
  });

  select.addEventListener("change", render);
  render();
})();


// On a large screen the filters are always open.
if (window.matchMedia("(min-width: 900px)").matches) {
  document.querySelectorAll("details.more-filters").forEach((d) => { d.open = true; });
}


// Tapping a movement opens its details in a large panel (with Edit); without
// JavaScript, or if loading fails, the link opens the details page.
(function () {
  const panel = document.getElementById("tx-panel");
  if (!panel || !panel.showModal) return;
  const body = panel.querySelector(".tx-panel-body");
  const close = () => panel.close();
  panel.querySelector(".tx-panel-close").addEventListener("click", close);
  panel.addEventListener("click", (e) => { if (e.target === panel) close(); });   // backdrop
  panel.addEventListener("close", () => { body.innerHTML = ""; });
  // Edit opens in the same panel (the edit page in a frame); Save or Delete
  // closes it and refreshes only that row, so the list keeps its place.
  document.addEventListener("click", (e) => {
    const link = e.target.closest("a.tx-edit");
    if (!link || e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    const frame = document.createElement("iframe");
    frame.className = "tx-panel-frame";
    frame.src = link.href + (link.href.includes("?") ? "&" : "?") + "panel=1";
    body.replaceChildren(frame);
    panel.classList.add("editing");
    editing = new URL(link.href, location.href).pathname.split("/")[2];
    if (!panel.open) panel.showModal();
  });
  let editing = null;      // the movement whose edit page the panel shows
  panel.addEventListener("close", () => {
    panel.classList.remove("editing");
    // Closed with ×: something may have changed in it anyway (e.g. linked).
    if (editing) refreshRow(editing);
    editing = null;
  });
  window.addEventListener("message", (e) => {
    if (e.origin !== location.origin || !e.data || !e.data.txDone) return;
    if (e.data.others) {                 // other rows changed too: show the whole list again
      editing = null;
      close();
      location.reload();
      return;
    }
    editing = String(e.data.txDone);
    close();
  });
  async function refreshRow(pk) {
    const rowOf = (root) => {
      const a = [...root.querySelectorAll("a.tx-open, a.tx-edit")]
        .find((x) => new URL(x.href, location.href).pathname.startsWith(`/transactions/${pk}/`));
      return a && a.closest("li, tr");
    };
    const old = rowOf(document);
    if (!old) return;
    try {
      const resp = await fetch(location.href, { credentials: "same-origin" });
      if (!resp.ok) throw new Error(resp.status);
      const doc = new DOMParser().parseFromString(await resp.text(), "text/html");
      const fresh = rowOf(doc);
      if (fresh) old.replaceWith(document.importNode(fresh, true));
      else old.remove();                             // deleted, or no longer in this list
    } catch (err) { /* offline: the row stays as it was */ }
  }

  document.addEventListener("click", async (e) => {
    const link = e.target.closest("a.tx-open");
    if (!link || e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    const url = link.href + (link.href.includes("?") ? "&" : "?") + "panel=1";
    try {
      const resp = await fetch(url, { credentials: "same-origin" });
      if (!resp.ok) throw new Error(resp.status);
      body.innerHTML = await resp.text();
      panel.showModal();
    } catch (err) {
      window.location = link.href;
    }
  });
})();

// Filters with several choices (accounts, categories, categories to leave
// out): choosing in the "+ Add" list adds a chip with its hidden field, ×
// removes it. The form is sent with Apply.
document.querySelectorAll(".multi-pick").forEach((box) => {
  const picked = box.querySelector(".picked");
  const adder = box.querySelector("select.adder");
  const chipClass = box.classList.contains("exclude") ? "chip neg" : "chip selected";
  picked.addEventListener("click", (e) => {
    const x = e.target.closest("button.x");
    if (x) x.closest(".chip").remove();
  });
  adder.addEventListener("change", () => {
    const opt = adder.options[adder.selectedIndex];
    const value = adder.value;
    adder.value = "";
    if (!value || picked.querySelector(`input[value="${CSS.escape(value)}"]`)) return;
    const chip = document.createElement("span");
    chip.className = chipClass;
    chip.textContent = opt.dataset.label || opt.textContent;
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = box.dataset.name;
    input.value = value;
    const x = document.createElement("button");
    x.type = "button";
    x.className = "x";
    x.setAttribute("aria-label", "×");
    x.textContent = "×";
    chip.append(input, x);
    picked.appendChild(chip);
  });
});

// Edit movement: a suggested tag adds its name to the Tags field.
document.querySelectorAll(".tag-suggest [data-tag]").forEach((b) => b.addEventListener("click", () => {
  const input = b.closest(".field").querySelector("input");
  const names = input.value.split(",").map((s) => s.trim()).filter(Boolean);
  if (!names.some((n) => n.toLowerCase() === b.dataset.tag.toLowerCase())) names.push(b.dataset.tag);
  input.value = names.join(", ");
}));

// Edit movement: "Apply to the others" and "Make them all the same" are one
// or the other; Save asks first when the second is ticked (it changes many).
(() => {
  const unify = document.querySelector('input[name="unify_alike"]');
  if (!unify) return;
  const apply = document.querySelector('input[name="apply_alike"]');
  if (apply) {
    apply.addEventListener("change", () => { if (apply.checked) unify.checked = false; });
    unify.addEventListener("change", () => { if (unify.checked) apply.checked = false; });
  }
  unify.form.addEventListener("submit", (e) => {
    if (unify.checked && !confirm(unify.dataset.confirmSubmit)) e.preventDefault();
  });
})();
