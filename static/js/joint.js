// Joint bills (templates/joint.html, app/routes/joint.py): whether what you each put into
// the joint account per paycheck covers its bills and cushion in a typical month. The page
// is drawn here from #jb-data, the sums are redone as you type, and the whole page is saved
// on every change (debounced), as Plan does. Loaded on every page, since nav links are
// boosted: it sets itself up whenever #jb arrives, on load or after a boosted swap.
(() => {
  const MAX_CENTS = 999999999; // app/money.py MAX_CENTS
  const SAVE_MS = 400;
  const RETRY_MS = 5000;
  // How often each person is paid: paychecks in a typical month, and in a year.
  const SCHED = {
    semimonthly: { label: "Twice a month", typical: 2, year: 24 },
    biweekly: { label: "Every 2 weeks", typical: 2, year: 26 },
    weekly: { label: "Every week", typical: 4, year: 52 },
    monthly: { label: "Once a month", typical: 1, year: 12 },
  };
  const EVERY = { 1: "Monthly", 2: "Every 2 months", 3: "Every 3 months", 6: "Twice a year", 12: "Once a year" };
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const EXTRA = { biweekly: "Three", weekly: "Five" };

  const money = (c) => {
    const sign = c < 0 ? "−" : "";
    c = Math.abs(Math.round(c));
    return `${sign}$${Math.floor(c / 100).toLocaleString("en-US")}.${String(c % 100).padStart(2, "0")}`;
  };
  const dollars = (c) => `$${Math.round(Math.abs(c) / 100).toLocaleString("en-US")}`;
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  const svg = (name) => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const perMonth = (b) => Math.round(b.cents / b.every);
  const datedPay = (p) => (p.schedule === "biweekly" || p.schedule === "weekly");

  // Paychecks someone gets in a month (m is 0-based). Pay every 2 weeks or every week
  // counts real paydays from the one known payday; without it, a typical month.
  function paysIn(p, y, m) {
    const step = { biweekly: 14, weekly: 7 }[p.schedule];
    if (!step || !p.payday) return SCHED[p.schedule].typical;
    const anchor = new Date(`${p.payday}T12:00:00`);
    const first = new Date(y, m, 1, 12);
    const last = new Date(y, m + 1, 0, 12);
    const d = new Date(anchor);
    d.setDate(d.getDate() + Math.ceil(Math.round((first - anchor) / 864e5) / step) * step);
    let n = 0;
    for (; d <= last; d.setDate(d.getDate() + step)) n++;
    return n;
  }

  let page = null; // the page on screen, for sending unsaved changes on the way out

  function setup(root) {
    const $ = (id) => document.getElementById(id);
    const data = JSON.parse($("jb-data").textContent);
    let state = { deposits: data.deposits, bills: data.bills, cushion: data.cushion };
    const start = new Date(`${data.today}T12:00:00`);
    const months = Array.from({ length: 12 }, (_, i) => {
      const d = new Date(start.getFullYear(), start.getMonth() + i, 1);
      return [d.getFullYear(), d.getMonth()];
    });
    // A saved copy shown offline (see app.js) can be read but not changed.
    const readOnly = Boolean(document.documentElement.dataset.offline);
    const peopleBox = $("jb-people");
    const billBox = $("jb-bills");

    // --- Drawing ---

    function lock() {
      if (!readOnly) return;
      root.querySelectorAll("input, select, button").forEach((el) => {
        if (el.id !== "jb-verdict-btn") el.disabled = true;
      });
    }

    function renderPeople(focus) {
      peopleBox.innerHTML = state.deposits.map((p, i) => {
        const name = esc(p.name) || "this person";
        const options = Object.entries(SCHED)
          .map(([k, s]) => `<option value="${k}"${k === p.schedule ? " selected" : ""}>${s.label}</option>`).join("");
        return `<div class="jb-person line" data-i="${i}">
          <div class="jb-row jb-person-main">
            <input class="jb-cell jb-name" data-f="name" value="${esc(p.name)}" maxlength="60" placeholder="Name" aria-label="Who" autocomplete="off">
            <input class="jb-cell jb-money" data-f="cents" inputmode="numeric" autocomplete="off" value="${money(p.cents)}" aria-label="${name}: deposit per paycheck">
            <span class="jb-amt-col"><span class="jb-num" data-out="month"></span></span>
            <button class="jb-del" type="button" aria-label="Remove ${name}">${svg("close")}</button>
          </div>
          <div class="jb-hint">
            <label class="jb-paid">Paid <select class="jb-select" data-f="schedule" aria-label="How often ${name} is paid">${options}</select></label>
            <span data-out="hint"></span>
            ${datedPay(p) ? `<label class="jb-payday">A recent payday <input class="jb-date" type="date" data-f="payday" value="${esc(p.payday || "")}"></label>` : ""}
          </div>
        </div>`;
      }).join("");
      if (focus != null) peopleBox.children[focus]?.querySelector('[data-f="name"]')?.focus();
      lock();
    }

    function renderBills(focus, field = "name") {
      billBox.innerHTML = state.bills.map((b, i) => {
        const name = esc(b.name) || "this bill";
        const options = Object.entries(EVERY)
          .map(([k, l]) => `<option value="${k}"${Number(k) === b.every ? " selected" : ""}>${l}</option>`).join("");
        return `<div class="jb-bill line${b.note ? " has-note" : ""}${b.every === 1 ? " is-monthly" : ""}" data-i="${i}">
          <div class="jb-row jb-bill-main">
            <button class="jb-grip" type="button" draggable="true" aria-label="Move ${name} (Alt+Up or Alt+Down)">${svg("grip")}</button>
            <span class="jb-name-cell">
              <input class="jb-cell jb-name" data-f="name" value="${esc(b.name)}" maxlength="100" placeholder="Bill" aria-label="Bill" autocomplete="off">
              <span class="jb-ctl">
                <button class="jb-est" type="button" aria-pressed="${Boolean(b.estimate)}" title="The amount is a guess">estimate</button>
                <button class="jb-note-btn" type="button"></button>
              </span>
            </span>
            <input class="jb-cell jb-money jb-billed" data-f="cents" inputmode="numeric" autocomplete="off" value="${money(b.cents)}" aria-label="${name}: amount on each bill">
            <select class="jb-cell jb-select jb-every" data-f="every" aria-label="How often ${name} is billed">${options}</select>
            <span class="jb-amt-col"><span class="jb-num" data-out="month"></span></span>
            <button class="jb-del" type="button" aria-label="Remove ${name}">${svg("close")}</button>
          </div>
          <div class="jb-note-row"><input class="jb-cell jb-note" data-f="note" value="${esc(b.note)}" maxlength="200" placeholder="Add a note" aria-label="Note for ${name}" autocomplete="off"></div>
        </div>`;
      }).join("");
      [...billBox.children].forEach(setNoteBtn);
      if (focus != null) billBox.children[focus]?.querySelector(`[data-f="${field}"]`)?.focus();
      lock();
    }

    // A bill's note stays out of the list until asked for. A bill with one shows a note icon
    // (the note is its tooltip) that opens and closes it; one without shows a pencil on hover
    // or focus that opens an empty note to type in.
    function setNoteBtn(row) {
      const b = state.bills[row.dataset.i];
      const btn = row.querySelector(".jb-note-btn");
      const name = b.name || "this bill";
      const note = (b.note || "").trim();
      const open = row.classList.contains("is-noting");
      row.classList.toggle("has-note", Boolean(note));
      btn.innerHTML = svg(note ? "doc" : "pencil");
      btn.title = note || "Add a note";
      btn.setAttribute("aria-label", note ? `${open ? "Hide" : "Show"} the note for ${name}` : `Add a note to ${name}`);
      btn.setAttribute("aria-expanded", open);
    }

    function totals() {
      const extraMonths = (p) => months.filter(([y, m]) => paysIn(p, y, m) > SCHED[p.schedule].typical);

      // Coming in
      let typical = 0;
      let year = 0;
      let checks = 0;
      state.deposits.forEach((p, i) => {
        const s = SCHED[p.schedule];
        typical += p.cents * s.typical;
        year += (p.cents * s.year) / 12;
        checks += s.typical;
        const row = peopleBox.children[i];
        row.querySelector('[data-out="month"]').textContent = money(p.cents * s.typical);
        const extra = extraMonths(p).map(([, m]) => MON[m]);
        let hint = p.schedule === "semimonthly" || p.schedule === "monthly"
          ? `${s.typical} ${s.typical === 1 ? "paycheck" : "paychecks"} a month, ${s.year} a year`
          : `${s.typical} paychecks most months, ${s.year} a year`;
        if (datedPay(p) && !p.payday) hint += ". Add a payday to see which months get an extra one";
        row.querySelector('[data-out="hint"]').innerHTML = esc(hint) +
          (extra.length ? `. <b>${EXTRA[p.schedule]} in ${extra.join(", ").replace(/, ([^,]*)$/, " and $1")}</b>` : "");
      });
      $("jb-in-typical").textContent = money(typical);
      $("jb-in-year").textContent = money(year);

      // Going out
      const bills = state.bills.reduce((sum, b) => sum + perMonth(b), 0);
      const need = bills + state.cushion;
      state.bills.forEach((b, i) => {
        const row = billBox.children[i];
        row.querySelector('[data-out="month"]').textContent = money(perMonth(b));
        row.classList.toggle("is-monthly", b.every === 1);
      });
      const n = state.bills.length;
      const est = state.bills.filter((b) => b.estimate).length;
      $("jb-bill-count").textContent = `Bills, ${n}${est ? ` (${est} estimated)` : ""}`;
      $("jb-out-bills").textContent = money(bills);
      $("jb-out-need").textContent = money(need);
      const cushion = $("jb-cushion");
      if (document.activeElement !== cushion) cushion.value = money(state.cushion);

      // Tiles and the verdict
      const diff = typical - need;
      const people = state.deposits.length;
      const each = checks ? Math.ceil(need / checks / 100) * 100 : 0; // whole dollars, rounded up
      // When you put in different amounts, the fix raises everyone by the same amount, so
      // whoever puts in more still does: the shortfall over the month's paychecks, rounded up.
      const add = checks && diff < 0 ? Math.ceil(-diff / checks / 100) * 100 : 0;
      const same = people > 0 && state.deposits.every((p) => p.cents === state.deposits[0].cents);
      const now = same ? state.deposits[0].cents : null;

      $("jb-t-in").textContent = dollars(typical);
      $("jb-t-in-cap").textContent = people ? `${checks} ${checks === 1 ? "paycheck" : "paychecks"}` : "Add who pays in";
      $("jb-t-need").textContent = dollars(need);
      $("jb-t-need-cap").textContent = `${n} ${n === 1 ? "bill" : "bills"}` +
        (state.cushion ? ` and a ${dollars(state.cushion)} cushion` : ", no cushion");
      $("jb-t-diff").textContent = `${diff < 0 ? "−" : "+"}${dollars(diff)}`;
      $("jb-t-diff").className = `jb-t-num ${diff < 0 ? "jb-out-ink" : "jb-in-ink"}`;
      $("jb-t-diff-cap").textContent = diff < 0 ? "short in a typical month" : "to spare in a typical month";
      // When you put in different amounts, each person's, so the tile still says what goes in.
      const pp = $("jb-t-pp");
      pp.classList.toggle("is-split", people > 0 && !same);
      if (!people) pp.textContent = "—";
      else if (same) pp.textContent = dollars(now);
      else pp.innerHTML = state.deposits.map((p, i) =>
        `<span class="jb-split"><span>${esc(p.name) || `Person ${i + 1}`}</span><b>${dollars(p.cents)}</b></span>`).join("");
      $("jb-t-pp-cap").textContent = !people ? ""
        : diff >= 0 ? "covers a typical month"
        : same ? `${dollars(each)} would cover it` : `${dollars(add)} more each would cover it`;

      $("jb-p-in").textContent = money(typical);
      $("jb-p-need").textContent = `−${money(need)}`;
      $("jb-p-label").textContent = diff < 0 ? "Short" : "To spare";
      $("jb-p-diff").textContent = `${diff < 0 ? "−" : "+"}${money(Math.abs(diff))}`;
      $("jb-p-diff").className = `jb-num jb-calc-total ${diff < 0 ? "jb-out-ink" : "jb-in-ink"}`;

      const head = $("jb-v-head");
      const fix = $("jb-v-fix");
      const apply = $("jb-apply");
      apply.hidden = !people || diff >= 0;
      if (!people) {
        head.textContent = "Who pays in?";
        fix.textContent = "Add each of you under Coming in to see whether the deposits cover the bills.";
      } else if (diff < 0) {
        head.innerHTML = `<span class="jb-out-ink">Short ${dollars(diff)}</span> in a typical month.`;
        if (same) {
          fix.innerHTML = `To cover it, deposit <strong>${dollars(each)} each</strong> per paycheck, ${dollars(each - now)} more than now.`;
          apply.textContent = `Use ${dollars(each)} each`;
          Object.assign(apply.dataset, { mode: "set", cents: each });
        } else {
          fix.innerHTML = `To cover it, add <strong>${dollars(add)}</strong> to each of your deposits per paycheck, so whoever puts in more still does.`;
          apply.textContent = `Add ${dollars(add)} to each`;
          Object.assign(apply.dataset, { mode: "add", cents: add });
        }
      } else {
        head.innerHTML = diff === 0
          ? `<span class="jb-in-ink">Covered</span>, to the cent, in a typical month.`
          : `<span class="jb-in-ink">Covered</span>, with ${dollars(diff)} to spare in a typical month.`;
        fix.innerHTML = same && each === now
          ? "Your deposits are set right."
          : `The least that covers it is <strong>${dollars(each)} each</strong> per paycheck.`;
      }
      const yearDiff = year - need;
      const bonus = state.deposits.flatMap((p) => extraMonths(p).map(([, m]) => ({ p, m })));
      const whose = [...new Set(bonus.map((b) => b.p.name || "someone"))].join(" and ");
      $("jb-v-year").innerHTML = !people ? "" :
        `Averaged over a year you're ${yearDiff >= 0
          ? `<span class="jb-in-ink">${dollars(yearDiff)} a month ahead</span>`
          : `<span class="jb-out-ink">${dollars(yearDiff)} a month behind</span>`}` +
        (bonus.length
          ? `, because ${esc(whose)}'s extra paychecks (${bonus.map((b) => MON[b.m]).join(", ")}) come on top.`
          : ".");

      // The next 12 months: what goes in each month against bills + cushion.
      const ins = months.map(([y, m]) => state.deposits.reduce((sum, p) => sum + p.cents * paysIn(p, y, m), 0));
      const top = Math.max(need, ...ins, 1) * 1.08;
      const pct = (c) => `${((c / top) * 100).toFixed(2)}%`;
      $("jb-strip").innerHTML = months.map(([y, m], i) => {
        const d = ins[i] - need;
        const extra = state.deposits.some((p) => paysIn(p, y, m) > SCHED[p.schedule].typical);
        const label = ins[i] || need ? `${d < 0 ? "−" : "+"}${dollars(d).slice(1)}` : "";
        return `<div class="jb-mo${d < 0 ? " is-short" : ""}${extra ? " is-extra" : ""}" title="${MON[m]} ${y}: in ${money(ins[i])}, bills + cushion ${money(need)}">
          <span class="jb-diff ${d < 0 ? "jb-out-ink" : "jb-in-ink"}" style="bottom: calc(${pct(Math.max(ins[i], need))} + 0.375rem)">${label}</span>
          <div class="jb-bar" style="height: ${pct(ins[i])}"></div></div>`;
      }).join("") + `<div class="jb-need-line" style="bottom: ${pct(need)}"></div>`;
      $("jb-strip").setAttribute("role", "img");
      $("jb-strip").setAttribute("aria-label", months.map(([y, m], i) =>
        `${MON[m]} ${y}: ${ins[i] - need < 0 ? "short" : "over"} by ${dollars(ins[i] - need)}`).join("; "));
      $("jb-months").innerHTML = months.map(([y, m]) => {
        const extra = state.deposits.some((p) => paysIn(p, y, m) > SCHED[p.schedule].typical);
        return `<span${extra ? ' class="is-extra"' : ""}>${MON[m]}${m === 0 ? `<b>${y}</b>` : ""}</span>`;
      }).join("");
      $("jb-need-legend").textContent = `Bills + cushion, ${dollars(need)}`;
    }

    // --- Saving ---

    let dirty = false;
    let inFlight = false;
    let timer;
    let doneTimer;

    function status(s) {
      const el = $("jb-saved");
      clearTimeout(doneTimer);
      el.className = `jb-saved${s ? ` is-${s}` : ""}`;
      if (s === "saving") el.textContent = "Saving…";
      else if (s === "error") el.textContent = "Couldn't save, trying again";
      else if (s === "done") {
        el.innerHTML = `${svg("check")}Saved`;
        doneTimer = setTimeout(() => status(null), 1800);
      } else el.textContent = "";
    }

    const body = () => JSON.stringify({
      deposits: state.deposits.map((p) => ({ name: p.name, cents: p.cents, schedule: p.schedule, payday: p.payday || null })),
      bills: state.bills.map((b) => ({ name: b.name, cents: b.cents, every: b.every, estimate: Boolean(b.estimate), note: b.note || "" })),
      cushion: state.cushion,
    });
    const post = (extra = {}) => fetch("/joint", { method: "POST", headers: { "Content-Type": "application/json" }, body: body(), ...extra });

    function changed() {
      if (readOnly) return;
      dirty = true;
      status("saving");
      clearTimeout(timer);
      timer = setTimeout(save, SAVE_MS);
    }

    async function save() {
      clearTimeout(timer);
      if (!dirty || inFlight) return;
      dirty = false;
      inFlight = true;
      let ok = false;
      try {
        ok = (await post()).ok;
      } catch { /* offline or the server is down: retry below */ }
      inFlight = false;
      if (!ok) {
        dirty = true;
        status("error");
        timer = setTimeout(save, RETRY_MS);
      } else if (dirty) {
        timer = setTimeout(save, SAVE_MS); // changed while saving
      } else {
        status("done");
      }
    }

    // Leaving the page (closing it, or a boosted link swapping it out) sends what's unsaved.
    function flush() {
      if (!dirty && !inFlight) return;
      clearTimeout(timer);
      dirty = false;
      post({ keepalive: true })
        .then((res) => { if (!res.ok) throw new Error(res.status); if (root.isConnected && !dirty) status("done"); })
        .catch(() => {
          if (!root.isConnected) return; // the page has gone: nothing left to retry from
          dirty = true;
          status("error");
          timer = setTimeout(save, RETRY_MS);
        });
    }

    // --- Editing ---

    function holder(el) {
      if (el.id === "jb-cushion") return [state, "cushion"];
      const person = el.closest(".jb-person");
      if (person) return [state.deposits[person.dataset.i], "cents"];
      return [state.bills[el.closest(".jb-bill").dataset.i], "cents"];
    }

    function setCents(input, cents) {
      const [obj, key] = holder(input);
      obj[key] = cents;
      input.value = money(cents);
      totals();
      changed();
    }

    root.addEventListener("input", (e) => {
      const f = e.target.dataset.f;
      if (f !== "name" && f !== "note") return;
      const person = e.target.closest(".jb-person");
      const item = person ? state.deposits[person.dataset.i] : state.bills[e.target.closest(".jb-bill").dataset.i];
      item[f] = e.target.value;
      if (e.target.closest(".jb-bill")) setNoteBtn(e.target.closest(".jb-bill"));
      changed();
    });

    root.addEventListener("change", (e) => {
      const f = e.target.dataset.f;
      if (f === "schedule" || f === "payday") {
        const i = Number(e.target.closest(".jb-person").dataset.i);
        state.deposits[i][f] = e.target.value || null;
        if (f === "schedule") {
          renderPeople();
          peopleBox.children[i].querySelector('[data-f="schedule"]').focus();
        }
      } else if (f === "every") {
        state.bills[e.target.closest(".jb-bill").dataset.i].every = Number(e.target.value);
      } else return;
      totals();
      changed();
    });

    root.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && e.target.closest(".jb-confirm")) {
        e.stopPropagation(); // nothing else for app.js's Esc to close
        cancelRemove(true);
        return;
      }
      const f = e.target.dataset.f;
      const bill = e.target.closest(".jb-bill");

      // Alt+Up / Alt+Down moves a bill.
      if (bill && e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
        const i = Number(bill.dataset.i);
        const j = i + (e.key === "ArrowUp" ? -1 : 1);
        if (j < 0 || j >= state.bills.length) return;
        e.preventDefault();
        [state.bills[i], state.bills[j]] = [state.bills[j], state.bills[i]];
        renderBills(j, f || "name");
        if (!f) billBox.children[j].querySelector(".jb-grip").focus();
        totals();
        changed();
        return;
      }
      // Enter goes down to the same field on the next bill; past the last one it adds a bill.
      if (bill && e.key === "Enter" && (f === "name" || f === "cents" || f === "note")) {
        e.preventDefault();
        const i = Number(bill.dataset.i);
        if (i === state.bills.length - 1) addBill();
        else {
          const next = billBox.children[i + 1];
          if (f === "note") { next.classList.add("is-noting"); setNoteBtn(next); }
          next.querySelector(`[data-f="${f}"]`).focus();
        }
        return;
      }
      if (e.key === "Enter" && f === "cents") { e.preventDefault(); e.target.blur(); return; }
      if (f !== "cents" || e.ctrlKey || e.metaKey || e.altKey) return;
      // Cash-register entry, as in the app's amount fields: digits fill from the right and
      // Backspace takes the last one off. Delete clears it.
      const [obj, key] = holder(e.target);
      const cents = obj[key];
      if (/^\d$/.test(e.key)) {
        e.preventDefault();
        const next = cents * 10 + Number(e.key);
        if (next <= MAX_CENTS) setCents(e.target, next);
      } else if (e.key === "Backspace") {
        e.preventDefault();
        setCents(e.target, Math.floor(cents / 10));
      } else if (e.key === "Delete") {
        e.preventDefault();
        setCents(e.target, 0);
      }
    });

    // Pasting an amount ("$1,450.00", "55") into an amount field.
    root.addEventListener("paste", (e) => {
      if (e.target.dataset.f !== "cents") return;
      e.preventDefault();
      const text = e.clipboardData.getData("text").replace(/[$,\s]/g, "");
      if (!/^\d*(\.\d{0,2})?$/.test(text) || !/\d/.test(text)) return;
      const [whole, frac = ""] = text.split(".");
      const cents = Number(whole || 0) * 100 + Number(frac.padEnd(2, "0"));
      if (cents <= MAX_CENTS) setCents(e.target, cents);
    });

    // An amount field only ever holds what setCents put there (typing is handled above).
    root.addEventListener("beforeinput", (e) => {
      if (e.target.dataset.f === "cents" && e.inputType !== "insertFromPaste") e.preventDefault();
    });

    // A note opened with the pencil folds away again if it's left empty (unless focus went to
    // its own button, whose click closes it anyway). One with text stays open until its icon
    // closes it.
    root.addEventListener("focusout", (e) => {
      if (e.target.dataset.f !== "note" || e.target.value.trim()) return;
      const row = e.target.closest(".jb-bill");
      if (row.contains(e.relatedTarget) && e.relatedTarget.matches(".jb-note-btn")) return;
      row.classList.remove("is-noting");
      setNoteBtn(row);
    });

    // --- Adding, removing, undo ---

    let undoState = null;
    let toastTimer;
    let toastEl = null;

    function toast(text) {
      if (!toastEl?.isConnected) {
        // Outside main, which is a containing block for fixed elements on desktop.
        toastEl = document.createElement("div");
        toastEl.className = "toast glass-strong is-popover jb-toast";
        toastEl.setAttribute("role", "status");
        toastEl.innerHTML = '<span></span><button type="button">Undo</button>';
        toastEl.lastChild.addEventListener("click", undo);
        document.body.append(toastEl);
      }
      toastEl.hidden = false;
      toastEl.firstChild.textContent = text;
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => { toastEl.hidden = true; }, 5000);
    }

    function undo() {
      if (!undoState) return;
      state = undoState;
      undoState = null;
      toastEl.hidden = true;
      renderPeople();
      renderBills();
      totals();
      changed();
    }

    // Removing asks first: × opens a small card pointing at it, "Remove Hulu? $22.00 a month
    // comes off the bills. Cancel / Remove", and tints the row. Cancel, Esc, pressing × again,
    // or a click or Tab anywhere else leaves it be. The Undo toast still follows a removal.
    let asking = null;
    let againDel = null; // the × pressed to close its own question, so its click doesn't reopen it

    function askRemove(del) {
      cancelRemove();
      const line = del.closest(".line");
      const isPerson = line.classList.contains("jb-person");
      const item = (isPerson ? state.deposits : state.bills)[Number(line.dataset.i)];
      const label = item.name || (isPerson ? "this person" : "this bill");
      const stake = isPerson
        ? `Their ${money(item.cents * SCHED[item.schedule].typical)} a month comes out of the deposits.`
        : `${money(perMonth(item))} a month comes off the bills.`;
      asking = document.createElement("div");
      asking.className = "jb-confirm";
      asking.setAttribute("role", "group");
      asking.setAttribute("aria-label", `Remove ${label}?`);
      asking.innerHTML = `<strong class="jb-confirm-q">Remove ${esc(label)}?</strong><span class="jb-confirm-sub">${esc(stake)}</span>` +
        '<span class="jb-confirm-acts"><button class="jb-confirm-no" type="button">Cancel</button><button class="jb-confirm-yes" type="button">Remove</button></span>';
      line.classList.add("is-asking");
      del.closest(".jb-row").append(asking);
      // Below the row, or above it when there's no room below.
      const box = asking.getBoundingClientRect();
      if (box.bottom > innerHeight - 8 && box.height + 16 < del.getBoundingClientRect().top) asking.classList.add("is-above");
      asking.querySelector(".jb-confirm-yes").focus();
    }

    function cancelRemove(refocus) {
      if (!asking) return;
      const line = asking.closest(".line");
      line?.classList.remove("is-asking");
      asking.remove();
      asking = null;
      if (refocus) line?.querySelector(".jb-del")?.focus();
    }

    function remove(line) {
      asking = null;
      undoState = structuredClone(state);
      const i = Number(line.dataset.i);
      if (line.classList.contains("jb-person")) {
        const [gone] = state.deposits.splice(i, 1);
        renderPeople();
        (peopleBox.children[Math.min(i, state.deposits.length - 1)]?.querySelector('[data-f="name"]') || $("jb-add-person")).focus();
        toast(`Removed ${gone.name || "a person"}`);
      } else {
        const [gone] = state.bills.splice(i, 1);
        renderBills(state.bills.length ? Math.min(i, state.bills.length - 1) : null);
        if (!state.bills.length) $("jb-add-bill").focus();
        toast(`Removed ${gone.name || "a bill"}`);
      }
      totals();
      changed();
    }

    // A press outside the question, or Tab away from it, cancels. Not on focusout alone:
    // Safari doesn't focus a button on click, so Remove would lose focus before its click.
    document.addEventListener("pointerdown", (e) => {
      if (!asking || asking.contains(e.target)) return;
      const del = e.target.closest?.(".jb-del");
      againDel = del && del.closest(".line") === asking.closest(".line") ? del : null;
      cancelRemove();
    }, true);
    root.addEventListener("focusout", (e) => {
      if (asking?.contains(e.target) && e.relatedTarget && !asking.contains(e.relatedTarget)) cancelRemove();
    });

    function addBill() {
      state.bills.push({ name: "", cents: 0, every: 1, estimate: false, note: "" });
      renderBills(state.bills.length - 1);
      totals();
      changed();
    }

    function addPerson() {
      state.deposits.push({ name: "", cents: 0, schedule: "semimonthly", payday: null });
      renderPeople(state.deposits.length - 1);
      totals();
      changed();
    }

    $("jb-add-bill").addEventListener("click", addBill);
    $("jb-add-person").addEventListener("click", addPerson);

    root.addEventListener("click", (e) => {
      if (e.target.closest(".jb-cushion-edit")) {
        $("jb-cushion").focus();
        return;
      }
      const est = e.target.closest(".jb-est");
      if (est) {
        const b = state.bills[est.closest(".jb-bill").dataset.i];
        b.estimate = !b.estimate;
        est.setAttribute("aria-pressed", b.estimate);
        totals();
        changed();
        return;
      }
      const noteBtn = e.target.closest(".jb-note-btn");
      if (noteBtn) {
        const row = noteBtn.closest(".jb-bill");
        const open = row.classList.toggle("is-noting");
        setNoteBtn(row);
        // A new note takes the cursor; an existing one is just shown, with focus left on the icon.
        if (open && !row.classList.contains("has-note")) row.querySelector('[data-f="note"]').focus();
        return;
      }
      if (e.target.closest(".jb-confirm-yes")) {
        remove(e.target.closest(".line"));
        return;
      }
      if (e.target.closest(".jb-confirm-no")) {
        cancelRemove(true);
        return;
      }
      const del = e.target.closest(".jb-del");
      if (del) {
        if (del === againDel) del.focus();
        else askRemove(del);
        againDel = null;
        return;
      }
      if (e.target.closest("#jb-apply")) {
        const { mode, cents } = $("jb-apply").dataset;
        const amount = Number(cents);
        undoState = structuredClone(state);
        state.deposits.forEach((p) => { p.cents = Math.min(MAX_CENTS, mode === "add" ? p.cents + amount : amount); });
        renderPeople();
        totals();
        changed();
        toast(mode === "add" ? `Added ${dollars(amount)} to each deposit` : `Set each deposit to ${dollars(amount)}`);
        return;
      }
      if (e.target.closest("#jb-verdict-btn")) setPop($("jb-pop").hidden);
    });

    // --- Drag to reorder bills, by the grip ---

    let dragFrom = null;
    const clearDrop = () => billBox.querySelectorAll(".drop-before, .drop-after").forEach((r) => r.classList.remove("drop-before", "drop-after"));

    billBox.addEventListener("dragstart", (e) => {
      const row = e.target.closest(".jb-bill");
      if (!row) return;
      dragFrom = Number(row.dataset.i);
      row.classList.add("is-dragging");
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setDragImage(row, 20, 20);
    });
    billBox.addEventListener("dragover", (e) => {
      if (dragFrom == null) return;
      e.preventDefault();
      clearDrop();
      const row = e.target.closest(".jb-bill");
      if (!row) return;
      const r = row.getBoundingClientRect();
      row.classList.add(e.clientY < r.top + r.height / 2 ? "drop-before" : "drop-after");
    });
    billBox.addEventListener("drop", (e) => {
      e.preventDefault();
      const row = e.target.closest(".jb-bill");
      if (!row || dragFrom == null) return;
      let to = Number(row.dataset.i) + (row.classList.contains("drop-after") ? 1 : 0);
      const [moved] = state.bills.splice(dragFrom, 1);
      if (to > dragFrom) to--;
      state.bills.splice(to, 0, moved);
      dragFrom = null;
      renderBills();
      totals();
      changed();
    });
    billBox.addEventListener("dragend", () => {
      if (dragFrom == null) return; // dropped: already drawn
      dragFrom = null;
      clearDrop();
      billBox.querySelectorAll(".is-dragging").forEach((r) => r.classList.remove("is-dragging"));
    });

    renderPeople();
    renderBills();
    totals();
    lock();
    return { flush };
  }

  // The verdict panel under the Per paycheck tile. It stays open while you use it (so Use
  // shows the change), and closes from the tile, Esc or a click outside it.
  function setPop(open) {
    const pop = document.getElementById("jb-pop");
    const btn = document.getElementById("jb-verdict-btn");
    if (!pop) return;
    pop.hidden = !open;
    btn.setAttribute("aria-expanded", open);
    // While it's open the rest of the page doesn't react to the mouse (see .jb-pop-open in
    // app.css). On body, whose class a boosted page swap replaces, so it can't outlive the page.
    document.body.classList.toggle("jb-pop-open", open);
    if (open) pop.focus();
  }
  document.addEventListener("keydown", (e) => {
    const pop = document.getElementById("jb-pop");
    if (e.key !== "Escape" || !pop || pop.hidden) return;
    e.stopImmediatePropagation(); // app.js's Esc has nothing else to close here
    setPop(false);
    document.getElementById("jb-verdict-btn").focus();
  }, true);
  // A click outside only closes the panel: it's swallowed, so it can't also press a button,
  // focus a field or start a drag underneath. Captured on window to get in before anything.
  let swallowing = false;
  let swallowTimer;
  window.addEventListener("pointerdown", (e) => {
    const pop = document.getElementById("jb-pop");
    // The toast's Undo is left alone too, so Use can be undone with the panel still open.
    if (!pop || pop.hidden || e.target.closest(".jb-tile-wrap, .jb-toast")) return;
    setPop(false);
    swallowing = true;
    clearTimeout(swallowTimer);
    swallowTimer = setTimeout(() => { swallowing = false; }, 1000); // a press that never became a click
    e.preventDefault();
    e.stopPropagation();
  }, true);
  for (const type of ["mousedown", "mouseup", "dragstart", "click"]) {
    window.addEventListener(type, (e) => {
      if (!swallowing) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      if (type === "click") swallowing = false;
    }, true);
  }

  function init() {
    const root = document.getElementById("jb");
    if (!root) { page = null; return; }
    if (root.dataset.ready) return;
    root.dataset.ready = "1";
    page = setup(root);
  }
  document.addEventListener("DOMContentLoaded", init);
  document.addEventListener("htmx:afterSettle", (e) => {
    if (e.detail.boosted && e.target === document.body) init();
  });
  document.addEventListener("htmx:beforeRequest", (e) => {
    if (e.detail.requestConfig?.boosted) page?.flush();
  });
  window.addEventListener("pagehide", () => page?.flush());
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") page?.flush();
  });
})();
