/* Terms Drift Docket — the page logic. No network, no dependencies.
   Counterparty text (snapshots, analyses, run reports) only ever reaches the DOM as text nodes. */
(() => {
  "use strict";
  const D = JSON.parse(document.getElementById("docket-data").textContent);
  const DAY = 864e5;
  const $ = (s, r = document) => r.querySelector(s);

  const store = {
    get(k, d) {
      try {
        const v = localStorage.getItem("docket:" + k);
        return v === null ? d : JSON.parse(v);
      } catch (e) {
        return d;
      }
    },
    set(k, v) {
      try {
        localStorage.setItem("docket:" + k, JSON.stringify(v));
      } catch (e) {
        /* private window: carry on without it */
      }
    },
  };

  // --- DOM ------------------------------------------------------------------
  const safeHref = (u) => (typeof u === "string" && /^(https:\/\/|#|mailto:|webcal:\/\/)/i.test(u) ? u : null);
  function add(el, kids) {
    for (const k of kids.flat(Infinity)) {
      if (k == null || k === false || k === "") continue;
      el.append(k instanceof Node ? k : document.createTextNode(String(k)));
    }
    return el;
  }
  function h(spec, ...rest) {
    const [tag, ...cls] = spec.split(".");
    const el = document.createElement(tag || "div");
    if (cls.length) el.className = cls.join(" ");
    let kids = rest;
    const a = rest[0];
    if (a && typeof a === "object" && !(a instanceof Node) && !Array.isArray(a)) {
      kids = rest.slice(1);
      for (const [k, v] of Object.entries(a)) {
        if (v == null || v === false) continue;
        if (k === "href") {
          const s = safeHref(v);
          if (!s) continue;
          el.setAttribute("href", s);
          if (/^https:/i.test(s)) {
            el.target = "_blank";
            el.rel = "noopener noreferrer";
          }
        } else if (k === "bookmarklet") el.setAttribute("href", v);
        else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
        else if (k === "class") el.className = (el.className + " " + v).trim();
        else if (k === "css") el.style.cssText = v;
        else if (k === "value") el.value = v;
        else el.setAttribute(k, v === true ? "" : v);
      }
    }
    return add(el, kids);
  }
  const btn = (label, onclick, cls = "") => h("button.btn", { type: "button", class: cls, onclick }, label);
  const link = (label, href, cls = "btn") => (safeHref(href) ? h("a", { class: cls, href }, label) : null);

  // --- dates ----------------------------------------------------------------
  function todayStr() {
    const opt = { year: "numeric", month: "2-digit", day: "2-digit" };
    try {
      return new Intl.DateTimeFormat("en-CA", { ...opt, timeZone: D.tz }).format(new Date());
    } catch (e) {
      return new Intl.DateTimeFormat("en-CA", { ...opt, timeZone: "UTC" }).format(new Date());
    }
  }
  const dnum = (s) => {
    const m = /^(\d{4})-(\d\d)-(\d\d)/.exec(s || "");
    return m ? Date.UTC(+m[1], m[2] - 1, +m[3]) / DAY : null;
  };
  const dstr = (n) => new Date(n * DAY).toISOString().slice(0, 10);
  const TODAY = todayStr();
  const T0 = dnum(TODAY);
  const left = (s) => (dnum(s) == null ? null : dnum(s) - T0);
  const fmt = (s, o = {}) => {
    const n = dnum(s);
    if (n == null) return "—";
    const opt = { day: "numeric", month: "short", timeZone: "UTC" };
    if (o.wk) opt.weekday = "short";
    if (o.year !== false) opt.year = "numeric";
    return new Intl.DateTimeFormat("en-GB", opt).format(new Date(n * DAY));
  };
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const inDays = (n) => (n === 0 ? "today" : n === 1 ? "tomorrow" : n === -1 ? "yesterday" : n > 0 ? `in ${n} days` : `${-n} days ago`);
  function ago(iso) {
    const t = Date.parse(iso || "");
    if (isNaN(t)) return "never";
    const m = Math.round((Date.now() - t) / 6e4);
    if (m < 1) return "just now";
    if (m < 60) return `${m} min ago`;
    if (m < 60 * 36) return `${Math.round(m / 60)} h ago`;
    return `${Math.round(m / 1440)} days ago`;
  }
  const urgency = (n) => (n == null ? "none" : n < 0 ? "over" : n <= 7 ? "crit" : n <= 21 ? "warn" : "calm");

  // --- model ----------------------------------------------------------------
  const TYPE = {
    dpa: "DPA",
    subprocessor_list: "Subprocessors",
    aup: "Acceptable use",
    sla: "SLA",
    security_addendum: "Security",
    ai_terms: "AI terms",
    privacy_policy: "Privacy",
    other: "Other",
  };
  const FORM_TYPE = {
    dpa: "Data processing addendum (dpa)",
    subprocessor_list: "Subprocessor list (subprocessor_list)",
    aup: "Acceptable use policy (aup)",
    sla: "Service level agreement (sla)",
    security_addendum: "Security addendum (security_addendum)",
    ai_terms: "AI or model terms (ai_terms)",
    privacy_policy: "Privacy policy (privacy_policy)",
    other: "Something else (other)",
  };
  const STATE = {
    alert: "Open alert",
    pending: "Awaiting review",
    failing: "Unreadable",
    new: "No baseline yet",
    ok: "Watching",
    paused: "Paused",
    retired: "Retired",
    example: "Example",
  };
  const W = D.watches;
  const byId = new Map(W.map((w) => [w.id, w]));
  const live = W.filter((w) => w.status === "active" || w.status === "paused");
  const active = W.filter((w) => w.status === "active");
  const textOf = (v) => (v && v.text != null ? D.texts[v.text] : null);
  const nice = (s) => String(s || "").replace(/_/g, " ");
  const name = (w) => `${w.counterparty} — ${w.title}`;
  const owners = (w) => [...new Set(w.incorporated_by.map((i) => i.owner).filter(Boolean))];
  const short = (o) => String(o || "").replace(/@.*$/, "");
  const alertOf = (w, v) => (v && v.alert ? w.alerts.find((a) => a.id === v.alert) : null);
  function wstate(w) {
    if (w.status !== "active") return w.status;
    if (w.alerts.some((a) => a.open && !a.health)) return "alert";
    if (w.pending.some((p) => p.reason === "change")) return "pending";
    if (w.state.failures > 0) return "failing";
    if (!w.state.hash) return "new";
    return "ok";
  }
  function buildItems() {
    const items = [];
    for (const w of live) {
      for (const a of w.alerts) {
        if (!a.open || a.health) continue;
        const v = w.versions.find((x) => x.alert === a.id) || null;
        const clocks = v ? v.clocks : [];
        // The later reading of the same right: the one dated from a logged notice has none.
        const fixed = clocks.some((c) => c.conservative_deadline && c.conservative_deadline === a.deadline);
        const latest = fixed ? null : clocks.map((c) => c.latest_deadline).filter((d) => d && a.deadline && d > a.deadline).sort()[0] || null;
        items.push({ kind: "alert", w, a, v, clocks, deadline: a.deadline, latest, severity: a.severity || "unclassified", at: a.raised_at });
      }
      for (const p of w.pending) {
        if (p.reason !== "change") continue;
        const v = w.versions.find((x) => x.ts === p.ts) || null;
        const dated = p.clocks.filter((c) => c.conservative_deadline).sort((x, y) => (x.conservative_deadline < y.conservative_deadline ? -1 : 1));
        const c0 = dated[0] || null;
        items.push({ kind: "pending", w, p, v, clocks: p.clocks, deadline: c0 ? c0.conservative_deadline : null, latest: c0 && c0.latest_deadline > c0.conservative_deadline ? c0.latest_deadline : null, severity: "unclassified", at: v && v.fetched_at });
      }
      const ha = w.alerts.find((a) => a.open && a.health) || null;
      if (w.status === "active" && (w.state.failures > 0 || ha)) items.push({ kind: "health", w, a: ha, v: null, clocks: [], deadline: null, latest: null, severity: "unreadable", at: ha && ha.raised_at });
    }
    const rank = (i) => (i.deadline ? left(i.deadline) : i.kind === "health" ? 7.5 : 1e6);
    return items.sort((x, y) => rank(x) - rank(y));
  }
  const ITEMS = buildItems();
  function renewals(maxDays) {
    const seen = new Map();
    for (const w of live)
      for (const i of w.incorporated_by) {
        const n = left(i.renewal);
        if (n == null || n < 0 || n > maxDays) continue;
        const key = i.agreement + "|" + i.renewal;
        if (!seen.has(key)) seen.set(key, { ...i, counterparty: w.counterparty, days: n, docs: [] });
        seen.get(key).docs.push(w);
      }
    return [...seen.values()].sort((a, b) => a.days - b.days);
  }
  const lastChecked = active.map((w) => w.state.last_checked).filter(Boolean).sort();
  const newest = lastChecked[lastChecked.length - 1] || null;
  const staleHours = newest ? (Date.now() - Date.parse(newest)) / 36e5 : null;
  const prevVisit = store.get("visit", null);
  const isNew = (iso) => !!(prevVisit && iso && Date.parse(iso) > Date.parse(prevVisit));
  setTimeout(() => store.set("visit", new Date().toISOString()), 4000);

  // --- links into the repository ---------------------------------------------
  const repo = D.repo;
  const fileUrl = (rel) => (repo && rel ? `${repo.url}/blob/${repo.branch}/${rel}` : null);
  const formUrl = (template, params) => (repo ? `${repo.url}/issues/new?` + new URLSearchParams({ template, ...params }) : null);
  const noticeUrl = (w) => formUrl("log-notice.yml", { title: `[Notice] ${name(w)}`, watch: w.id, received: TODAY });
  const watchUrl = (p = {}) => formUrl("add-watch.yml", p);

  // --- feedback: toast, copy, export ----------------------------------------
  let toastTimer = 0;
  function toast(msg) {
    document.querySelectorAll(".toast").forEach((t) => t.remove());
    const t = h("div.toast", { role: "status" }, msg);
    document.body.append(t);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.remove(), 2200);
  }
  function copy(text, what = "Copied") {
    const fallback = () => showText("Copy this text", text);
    if (!navigator.clipboard) return fallback();
    navigator.clipboard.writeText(text).then(() => toast(what), fallback);
  }
  function download(filename, mime, text) {
    const url = URL.createObjectURL(new Blob([text], { type: mime }));
    const a = h("a", { download: filename });
    a.href = url;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }
  const dlg = $("#dlg");
  function openDialog(title, body, foot = []) {
    dlg.replaceChildren(
      h("div.dlg", h("div.dlg-h", h("h2", title), btn("Close", () => dlg.close(), "quiet")), h("div.dlg-b", body), foot.length ? h("div.dlg-f", foot) : null)
    );
    if (!dlg.open) dlg.showModal();
  }
  dlg.addEventListener("click", (e) => e.target === dlg && dlg.close());
  function showText(title, text, file) {
    const ta = h("textarea", { rows: 14, readonly: true, id: "export-text" });
    ta.value = text;
    openDialog(title, [ta, h("p.muted", D.footer)], [
      file && !D.embed ? btn(`Download ${file.name}`, () => download(file.name, file.mime, text)) : null,
      btn("Copy", () => {
        ta.select();
        if (navigator.clipboard) navigator.clipboard.writeText(text).then(() => toast("Copied"), () => {});
      }, "primary"),
    ]);
    ta.focus();
    ta.select();
  }

  // --- small text builders ----------------------------------------------------
  const csvCell = (v) => {
    const s = String(v == null ? "" : v);
    const safe = /^[=+\-@\t\r]/.test(s) ? "'" + s : s; // never let a spreadsheet run a cell
    return /[",\n]/.test(safe) ? '"' + safe.replace(/"/g, '""') + '"' : safe;
  };
  const csv = (rows) => rows.map((r) => r.map(csvCell).join(",")).join("\r\n") + "\r\n";
  function registerCsv() {
    const rows = [["watch_id", "status", "state", "counterparty", "document", "type", "url", "agreement", "our_side", "owner", "renewal", "rights", "versions", "last_changed", "last_checked", "open_alerts", "next_deadline"]];
    for (const w of W) {
      const changed = [...w.versions].reverse().find((v) => v.kind !== "baseline");
      const next = ITEMS.find((i) => i.w === w && i.deadline);
      const incs = w.incorporated_by.length ? w.incorporated_by : [{}];
      for (const i of incs)
        rows.push([w.id, w.status, STATE[wstate(w)], w.counterparty, w.title, w.type, w.url, i.agreement, i.our_side, i.owner, i.renewal, w.rights.map((r) => `${nice(r.name)}: ${r.window_days ?? "?"}d from ${r.runs_from}`).join("; "), w.versions.length, changed ? changed.date : "", w.state.last_checked, w.alerts.filter((a) => a.open).length, next ? next.deadline : ""]);
    }
    return csv(rows);
  }
  function deadlinesCsv() {
    const rows = [["conservative_deadline", "days_left", "latest_plausible", "status", "severity", "counterparty", "document", "owners", "issue"]];
    for (const i of ITEMS) rows.push([i.deadline, i.deadline ? left(i.deadline) : "", i.latest, i.kind === "alert" ? "open alert" : i.kind === "pending" ? "awaiting review" : "unreadable", i.severity, i.w.counterparty, i.w.title, owners(i.w).join("; "), i.a ? i.a.issue_url : ""]);
    return csv(rows);
  }
  function memo() {
    const L = [`Terms Drift Monitor — status as of ${fmt(TODAY, { wk: true })}`, ""];
    L.push(`Watching ${plural(active.length, "document")}. Last check: ${ago(newest)}.`, "");
    L.push("NEEDS ATTENTION");
    if (!ITEMS.length) L.push("Nothing open.");
    ITEMS.forEach((i, n) => {
      const due = i.deadline ? `act by ${fmt(i.deadline)} (${inDays(left(i.deadline))}, conservative)${i.latest ? `; latest plausible ${fmt(i.latest)}` : ""}` : i.kind === "health" ? `not being monitored — ${plural(i.w.state.failures, "failed check")}` : "no deadline computed";
      L.push(`${n + 1}. [${i.severity}] ${name(i.w)}: ${due}.`);
      if (owners(i.w).length) L.push(`   Owner: ${owners(i.w).join(", ")}`);
      if (i.a && i.a.issue_url) L.push(`   ${i.a.issue_url}`);
    });
    const ren = renewals(120);
    if (ren.length) {
      L.push("", "RENEWALS (next 120 days)");
      for (const r of ren) L.push(`- ${r.agreement} (${r.counterparty}): ${fmt(r.renewal)}, ${inDays(r.days)}${r.owner ? ` — ${r.owner}` : ""}`);
    }
    L.push("", D.footer);
    return L.join("\n");
  }
  function objection(i) {
    const w = i.w;
    const inc = w.incorporated_by[0] || {};
    const c = i.clocks.find((x) => x.conservative_deadline === i.deadline) || i.clocks[0] || {};
    return [
      "[SKELETON — draft for attorney review. Verify every fact, the notice clause and the delivery method before sending.]",
      "",
      `To: ${w.counterparty}`,
      `Re: ${inc.agreement || "[agreement]"}${inc.executed ? ` dated ${fmt(inc.executed)}` : ""} — ${w.title}`,
      "",
      `We refer to the above agreement and to the ${w.title}, which it incorporates${inc.clause ? ` (${inc.clause})` : ""}.`,
      "",
      `On ${i.v ? fmt(i.v.date) : "[date]"} we became aware that the version of the ${w.title} published at ${w.url || "[URL]"} had been changed. [Identify the change objected to, quoting the old and new wording.]`,
      "",
      `Under ${c.clause || "[clause]"}, we object to that change. [State the grounds the clause requires.]`,
      c.remedy ? `\nThe right recorded for this document reads: “${String(c.remedy).trim()}” [Confirm against the executed agreement and state the remedy sought.]` : "",
      "",
      `This objection is given within the period that clause allows${i.deadline ? ` (our conservative calculation: ${fmt(i.deadline)})` : ""}. Nothing in this letter waives any right or remedy, all of which are reserved.`,
      "",
      "[Signature block]",
    ].join("\n");
  }
  function icsEvent(i) {
    const stamp = new Date().toISOString().replace(/[-:]|\.\d+/g, "");
    const d = i.deadline.replace(/-/g, "");
    const end = dstr(dnum(i.deadline) + 1).replace(/-/g, "");
    const esc = (s) => String(s).replace(/\\/g, "\\\\").replace(/;/g, "\\;").replace(/,/g, "\\,").replace(/\n/g, "\\n");
    return ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Terms Drift Monitor//Docket//EN", "BEGIN:VEVENT", `UID:${i.w.id}-${d}@terms-drift-monitor`, `DTSTAMP:${stamp}`, `DTSTART;VALUE=DATE:${d}`, `DTEND;VALUE=DATE:${end}`, `SUMMARY:${esc(`ACT BY (conservative): ${name(i.w)}`)}`, `DESCRIPTION:${esc(`${i.w.url || ""}\n${i.a && i.a.issue_url ? i.a.issue_url + "\n" : ""}${D.footer}`)}`, "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Deadline in 2 days", "TRIGGER:-P2D", "END:VALARM", "END:VEVENT", "END:VCALENDAR"].join("\r\n") + "\r\n";
  }

  // --- diff -------------------------------------------------------------------
  // Myers O(ND) over arrays of strings; falls back to "all removed, all added" past a size limit.
  function diff(a, b) {
    let s = 0;
    while (s < a.length && s < b.length && a[s] === b[s]) s++;
    let ea = a.length, eb = b.length;
    while (ea > s && eb > s && a[ea - 1] === b[eb - 1]) { ea--; eb--; }
    const ops = [];
    for (let i = 0; i < s; i++) ops.push([0, i, i]);
    const A = a.slice(s, ea), B = b.slice(s, eb);
    const N = A.length, M = B.length, MAX = Math.min(N + M, 1500);
    let found = N === 0 || M === 0 ? -1 : -2;
    const trace = [];
    if (found === -2) {
      const off = MAX + 1;
      let v = new Int32Array(2 * MAX + 3);
      outer: for (let d = 0; d <= MAX; d++) {
        trace.push(v.slice());
        for (let k = -d; k <= d; k += 2) {
          let x = k === -d || (k !== d && v[off + k - 1] < v[off + k + 1]) ? v[off + k + 1] : v[off + k - 1] + 1;
          let y = x - k;
          while (x < N && y < M && A[x] === B[y]) { x++; y++; }
          v[off + k] = x;
          if (x >= N && y >= M) { found = d; break outer; }
        }
      }
    }
    const mid = [];
    if (found >= 0) {
      const off = MAX + 1;
      let x = N, y = M;
      for (let d = found; d > 0; d--) {
        const v = trace[d], k = x - y;
        const pk = k === -d || (k !== d && v[off + k - 1] < v[off + k + 1]) ? k + 1 : k - 1;
        const px = v[off + pk], py = px - pk;
        while (x > px && y > py) { x--; y--; mid.push([0, x, y]); }
        if (x === px) { y--; mid.push([1, -1, y]); } else { x--; mid.push([-1, x, -1]); }
      }
      while (x > 0 && y > 0) { x--; y--; mid.push([0, x, y]); }
      mid.reverse();
    } else {
      for (let i = 0; i < N; i++) mid.push([-1, i, -1]);
      for (let j = 0; j < M; j++) mid.push([1, -1, j]);
    }
    for (const [t, i, j] of mid) ops.push([t, i < 0 ? -1 : i + s, j < 0 ? -1 : j + s]);
    for (let i = ea, j = eb; i < a.length; i++, j++) ops.push([0, i, j]);
    return ops;
  }
  const words = (s) => s.match(/\s+|[\p{L}\p{N}_]+|[^\s\p{L}\p{N}_]/gu) || [];
  const paras = (t) => t.split("\n").map((l) => l.trim()).filter(Boolean);
  function similar(x, y) {
    const A = new Set(words(x).filter((t) => /\S/.test(t))), B = new Set(words(y).filter((t) => /\S/.test(t)));
    if (!A.size || !B.size) return 0;
    let n = 0;
    for (const t of A) if (B.has(t)) n++;
    return n / Math.min(A.size, B.size);
  }
  // Rows of a comparison: {t:"eq"|"del"|"ins"|"mod", a, b}
  function compare(oldText, newText) {
    const a = paras(oldText), b = paras(newText);
    const rows = [];
    const ops = diff(a, b);
    let i = 0;
    while (i < ops.length) {
      if (ops[i][0] === 0) { rows.push({ t: "eq", a: a[ops[i][1]], b: b[ops[i][2]] }); i++; continue; }
      const dels = [], ins = [];
      while (i < ops.length && ops[i][0] !== 0) { (ops[i][0] < 0 ? dels : ins).push(ops[i][0] < 0 ? a[ops[i][1]] : b[ops[i][2]]); i++; }
      let p = 0;
      for (const d of dels) {
        let hit = -1;
        for (let q = p; q < ins.length && q < p + 6; q++) if (similar(d, ins[q]) >= 0.6) { hit = q; break; }
        if (hit < 0) { rows.push({ t: "del", a: d }); continue; }
        while (p < hit) rows.push({ t: "ins", b: ins[p++] });
        rows.push({ t: "mod", a: d, b: ins[p++] });
      }
      while (p < ins.length) rows.push({ t: "ins", b: ins[p++] });
    }
    return rows;
  }
  function lineClass(s) {
    const m = /^(#{1,6})\s+/.exec(s);
    if (m) return { cls: "h" + Math.min(m[1].length, 3), text: s.slice(m[0].length), head: true };
    if (/^[-*•]\s+/.test(s)) return { cls: "li", text: s, head: false };
    return { cls: "", text: s, head: false };
  }
  function inlineDiff(el, x, y, side) {
    const ta = words(x), tb = words(y);
    for (const [t, i, j] of diff(ta, tb)) {
      if (t === 0) el.append(ta[i]);
      else if (t < 0 && side !== "new") el.append(h("del", ta[i]));
      else if (t > 0 && side !== "old") el.append(h("ins", tb[j]));
    }
    el.normalize();
    return el;
  }

  // --- safe Markdown (for the agent's analysis and run reports) ---------------
  function md(src, baseDir) {
    const root = h("div.md");
    const resolve = (u) => {
      if (/^https:\/\//i.test(u)) return u;
      if (/^[a-z][a-z0-9+.-]*:/i.test(u) || u.startsWith("//") || u.startsWith("#")) return null;
      const parts = [];
      for (const seg of ((u.startsWith("/") ? "" : (baseDir || "") + "/") + u).split("/")) {
        if (seg === "..") parts.pop();
        else if (seg && seg !== ".") parts.push(seg);
      }
      return fileUrl(parts.join("/"));
    };
    const inline = (s) => {
      const out = [];
      const re = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\[[^\]]+\]\([^)\s]+\))|((?<![\w*])[_*][^_*\s][^_*]*[_*](?![\w*]))/g;
      let last = 0, m;
      while ((m = re.exec(s))) {
        if (m.index > last) out.push(s.slice(last, m.index));
        const t = m[0];
        if (m[1]) out.push(h("code", t.slice(1, -1)));
        else if (m[2]) out.push(h("strong", inline(t.slice(2, -2))));
        else if (m[3]) {
          const mm = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(t);
          const url = resolve(mm[2]);
          out.push(url ? h("a", { href: url }, mm[1]) : mm[1]);
        } else out.push(h("em", t.slice(1, -1)));
        last = re.lastIndex;
      }
      if (last < s.length) out.push(s.slice(last));
      return out;
    };
    const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
    const lines = String(src || "").replace(/\r/g, "").split("\n");
    let i = 0;
    while (i < lines.length) {
      const l = lines[i];
      let m;
      if (!l.trim()) { i++; continue; }
      if (/^```/.test(l)) {
        const buf = [];
        for (i++; i < lines.length && !/^```/.test(lines[i]); i++) buf.push(lines[i]);
        i++;
        root.append(h("pre", buf.join("\n")));
      } else if ((m = /^(#{1,6})\s+(.*)$/.exec(l))) {
        root.append(h("h" + Math.min(m[1].length, 3), inline(m[2])));
        i++;
      } else if (/^\s*\|/.test(l) && /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1] || "")) {
        const head = cells(l);
        const body = [];
        for (i += 2; i < lines.length && /^\s*\|/.test(lines[i]); i++) body.push(cells(lines[i]));
        root.append(h("div.tw", h("table", h("thead", h("tr", head.map((c) => h("th", inline(c))))), h("tbody", body.map((r) => h("tr", r.map((c) => h("td", inline(c)))))))));
      } else if (/^\s*([-*]|\d+[.)])\s+/.test(l)) {
        const ordered = /^\s*\d/.test(l);
        const list = h(ordered ? "ol" : "ul");
        for (; i < lines.length && /^\s*([-*]|\d+[.)])\s+/.test(lines[i]); i++) {
          const mm = /^(\s*)([-*]|\d+[.)])\s+(.*)$/.exec(lines[i]);
          list.append(h("li", { css: mm[1].length >= 2 ? "margin-left:18px" : null }, inline(mm[3])));
        }
        root.append(list);
      } else {
        const buf = [];
        for (; i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|\s*([-*]|\d+[.)])\s+|\s*\|)/.test(lines[i]); i++) buf.push(lines[i].trim());
        if (!buf.length) buf.push(lines[i++].trim());
        root.append(h("p", inline(buf.join(" "))));
      }
    }
    return root;
  }

  // --- shared view pieces -----------------------------------------------------
  const sevChip = (s) => h("span.chip", { class: s === "material" || s === "substantive" || s === "unclassified" || s === "unreadable" ? s : "" }, s);
  const typeChip = (w) => h("span.chip.plain", TYPE[w.type] || w.type);
  function stamp(i) {
    if (i.kind === "health") return h("div.stamp.fail", h("b", String(i.w.state.failures || "!")), h("span", "failed checks"));
    const n = i.deadline ? left(i.deadline) : null;
    if (n == null) return h("div.stamp.none", h("b", "—"), h("span", "no deadline"));
    if (n < 0) return h("div.stamp.over", h("b", String(-n)), h("span", -n === 1 ? "day past" : "days past"));
    return h("div.stamp", { class: urgency(n) }, h("b", String(n)), h("span", n === 1 ? "day left" : "days left"));
  }
  function goDoc(w, opt = {}) {
    docView = { id: w.id, focus: !!opt.b && !opt.analysis, ...opt };
    if (location.hash === "#doc-" + w.id) route();
    else location.hash = "doc-" + w.id;
  }
  function exposureLine(w) {
    if (!w.incorporated_by.length) return h("li", "No executed agreement recorded: exposure unknown.");
    return w.incorporated_by.map((i) => {
      const n = left(i.renewal);
      return h("li", h("b", i.agreement), i.our_side === "vendor" ? " (we are the vendor)" : "", i.owner ? ` · ${short(i.owner)}` : " · no owner recorded", n != null && n >= 0 ? ` · renews ${inDays(n)}` : "", n != null && n >= 0 && n <= 90 ? [" ", h("span.chip.soon", "leverage")] : null);
    });
  }
  function clockLines(i) {
    return i.clocks.map((c) => {
      const logged = /^notice logged/.test(c.basis || "");
      const bits = [h("b", nice(c.right)), c.clause ? ` · ${c.clause}` : "", ` · ${c.window_days} days from ${c.runs_from}`];
      if (i.kind === "pending") {
        bits.push(c.conservative_deadline ? ` → ${fmt(c.conservative_deadline, { year: false })}` : " → conservative date unknown", c.latest_deadline && c.latest_deadline !== c.conservative_deadline ? ` (latest plausible ${fmt(c.latest_deadline, { year: false })})` : "");
      } else if (logged) bits.push(` → ${fmt(c.conservative_deadline, { year: false })}, counted from the notice received ${fmt(c.earliest_trigger, { year: false })}`);
      else if (c.latest_deadline) bits.push(` · latest plausible ${fmt(c.latest_deadline, { year: false })}`);
      return h("li", bits);
    });
  }
  const needsNotice = (i) => i.clocks.some((c) => c.runs_from === "notice" && !/^notice logged/.test(c.basis || ""));
  function matter(i) {
    const w = i.w;
    const n = i.deadline ? left(i.deadline) : null;
    const nl = i.latest ? left(i.latest) : null;
    const head = i.kind === "health" ? "cannot be read" : i.kind === "pending" ? "changed — not yet reviewed" : "changed";
    let when = null;
    if (i.kind === "health") when = h("p.m-when", h("b", "Not being monitored."), ` ${plural(w.state.failures, "check")} in a row failed; last read ${ago(w.state.confirmed_at)}. A terms page that moves or blocks readers is itself worth a look.`);
    else if (i.deadline) when = h("p.m-when", n < 0 ? "Conservative reading: the window closed " : "Act by ", h("b", fmt(i.deadline, { wk: true })), n < 0 ? ` (${inDays(n)}).` : " on the conservative reading.", i.latest ? ` Latest plausible reading: ${fmt(i.latest, { wk: true })}${nl != null ? ` (${nl < 0 ? inDays(nl) : plural(nl, "day") + " left"})` : ""}.` : "");
    else when = h("p.m-when", "No deadline could be computed", i.clocks.length ? ": establish when the change was posted." : ": no notice or objection right is recorded for this document.");
    const actions = [];
    if (i.v) actions.push(btn("Redline", () => goDoc(w, { b: i.v.ts }), "primary"));
    if (i.v && i.v.analysis) actions.push(btn("Analysis", () => goDoc(w, { b: i.v.ts, analysis: true })));
    if (i.a && i.a.issue_url) actions.push(link("Issue ↗", i.a.issue_url));
    if (i.deadline) actions.push(btn("Add to calendar", () => showText("Calendar entry", icsEvent(i), { name: `${w.id}-deadline.ics`, mime: "text/calendar" })));
    if (i.kind === "alert") actions.push(btn("Objection skeleton", () => showText("Objection skeleton", objection(i))));
    if (i.kind === "health") actions.push(btn("Open the document", () => goDoc(w), "primary"), link("Try the link ↗", w.url));
    return h("article.matter", { id: "m-" + w.id },
      stamp(i),
      h("div.m-body",
        h("div.row", sevChip(i.severity), typeChip(w), h("span.muted", w.counterparty), isNew(i.at) ? h("span.newdot", { title: "New since your last visit" }) : null),
        h("h3.m-title", h("a", { href: "#doc-" + w.id }, w.title), " ", head),
        when,
        i.clocks.length ? h("ul.m-list", clockLines(i)) : null,
        i.kind !== "health" ? h("ul.m-list", exposureLine(w)) : null,
        i.kind !== "health" && needsNotice(i) ? h("div.note", h("span", "A window here runs from notice, and no vendor notice is logged. Seeing the change on a website is not notice: check the contractual channel."), link("Log a notice ↗", noticeUrl(w), "btn")) : null,
        i.kind === "pending" ? h("p.muted", "Unclassified: it may be cosmetic. The review, with severity and next steps, follows as an alert.") : null,
        h("div.row", actions)));
  }
  function horizon(items, rens, days) {
    const from = -7, span = days - from;
    const x = (d) => Math.max(0, Math.min(100, ((d - from) / span) * 100));
    const pct = (d) => `left:${x(d).toFixed(2)}%`;
    const grid = h("div.hz-grid", h("i.today", { css: pct(0) }, h("em", "today")));
    const scale = h("div.hz-scale");
    for (let d = from; d <= days; d++) {
      const dt = new Date((T0 + d) * DAY);
      if (dt.getUTCDate() !== 1) continue;
      grid.append(h("i", { css: pct(d) }));
      if (x(d) < 94 && Math.abs(d) > 5) scale.append(h("span", { css: pct(d) }, new Intl.DateTimeFormat("en-GB", { month: "short", timeZone: "UTC" }).format(dt)));
    }
    const rows = [];
    for (const i of items) {
      if (!i.deadline) continue;
      const a = left(i.deadline), b = i.latest ? left(i.latest) : a;
      const end = Math.max(a, b);
      rows.push(h("div.hz-row", { class: urgency(a) },
        h("a.hz-label", { href: "#doc-" + i.w.id, title: name(i.w) }, i.w.title),
        h("div.hz-track",
          b !== a ? h("span.hz-bar", { css: `${pct(a)};width:${(x(b) - x(a)).toFixed(2)}%` }) : null,
          h("span.hz-mark", { css: pct(a), title: `Conservative: ${fmt(i.deadline)}` }),
          b !== a ? h("span.hz-mark.hollow", { css: pct(b), title: `Latest plausible: ${fmt(i.latest)}` }) : null,
          h("span.hz-date", { class: x(end) > 70 ? "flip" : "", css: `left:${x(x(end) > 70 ? Math.min(a, b) : end).toFixed(2)}%` }, fmt(i.deadline, { year: false }), end > days ? " →" : ""))));
    }
    for (const r of rens) {
      rows.push(h("div.hz-row.ren",
        h("span.hz-label", { title: r.agreement }, "Renewal · " + r.agreement),
        h("div.hz-track", h("span.hz-mark.ren", { css: pct(r.days) }), h("span.hz-date", { class: x(r.days) > 70 ? "flip" : "", css: pct(r.days) }, fmt(r.renewal, { year: false })))));
    }
    if (!rows.length) return h("div.panel.empty", h("b", "Nothing dated ahead"), "No open deadline or renewal falls in this window.");
    return h("div.hz", h("div.hz-axis", h("span"), scale), h("div.hz-body", grid, rows),
      h("div.legend", { css: "margin-top:8px" }, h("span", h("i"), "conservative deadline"), h("span", h("i.hollow"), "latest plausible"), h("span", h("i.ren"), "renewal")));
  }
  function spark(w) {
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("class", "spark");
    svg.setAttribute("viewBox", "0 0 132 22");
    svg.setAttribute("role", "img");
    const n = w.versions.filter((v) => v.kind !== "baseline").length;
    svg.setAttribute("aria-label", `${plural(n, "change")} in the last 12 months`);
    const el = (tag, at) => {
      const e = document.createElementNS(NS, tag);
      for (const [k, v] of Object.entries(at)) e.setAttribute(k, v);
      svg.append(e);
    };
    el("line", { x1: 0, y1: 16.5, x2: 132, y2: 16.5, stroke: "var(--line)", "stroke-width": 1 });
    for (const v of w.versions) {
      const d = left(v.date);
      if (d == null || d < -365) continue;
      const xx = 130 - (Math.min(0, d) / -365) * 128;
      const a = alertOf(w, v);
      const color = v.kind === "baseline" ? "var(--ink-3)" : a && a.severity === "material" ? "var(--crit)" : a && a.severity === "substantive" ? "var(--warn)" : w.pending.some((p) => p.ts === v.ts) ? "var(--accent)" : "var(--ink-2)";
      const tall = v.kind === "baseline" ? 5 : a ? 14 : 9;
      el("rect", { x: xx - 1.5, y: 16.5 - tall, width: 3, height: tall, rx: 1, fill: color });
    }
    return svg;
  }

  // --- views ------------------------------------------------------------------
  let ownerFilter = store.get("owner", "");
  const allOwners = [...new Set(live.flatMap(owners))].sort();
  if (!allOwners.includes(ownerFilter)) ownerFilter = "";
  const mine = (w) => !ownerFilter || owners(w).includes(ownerFilter);
  function ownerSelect() {
    if (!allOwners.length) return null;
    const s = h("select", { id: "owner-filter", "aria-label": "Show matters for", onchange: () => { ownerFilter = s.value; store.set("owner", ownerFilter); route(); } },
      h("option", { value: "" }, "Everyone's matters"), allOwners.map((o) => h("option", { value: o }, short(o) + "’s matters")));
    s.value = ownerFilter;
    return s;
  }
  function banners() {
    const out = [];
    if (D.demo) out.push(h("div.banner.demo", h("div", h("b", "Example data. "), "Every vendor, agreement and person on this page is invented, with dates set relative to today, to show what the docket looks like in use.")));
    if (staleHours != null && staleHours > 36) out.push(h("div.banner.crit", h("div", h("b", `The daily check last ran ${ago(newest)}. `), "Changes posted since then have not been seen. Look at the daily-check workflow.")));
    if (D.lint.errors.length) out.push(h("div.banner.crit", h("div", h("b", `${plural(D.lint.errors.length, "error")} in the register or notice log. `), "Entries with errors are not used for deadlines.", h("ul", { css: "margin:6px 0 0;padding-left:18px" }, D.lint.errors.slice(0, 6).map((e) => h("li.mono", e))))));
    return out;
  }
  function onboarding() {
    return h("div.panel.pad", { css: "display:flex;flex-direction:column;gap:12px" },
      h("h2", { css: "font:600 1.25rem var(--font-doc)" }, "Nothing is being watched yet"),
      h("p", { css: "max-width:68ch;color:var(--ink-2)" }, "Add the first document from an executed agreement: the link the contract points to, who is exposed, and what starts the clock. The first daily check records a baseline; from then on every change lands here with its deadline."),
      h("div.row", link("Watch a document ↗", watchUrl(), "btn primary"), h("a.btn", { href: "#toolkit" }, "Paste a link or get the bookmark button")),
      W.some((w) => w.status === "example") ? h("p.muted", `The register holds ${plural(W.filter((w) => w.status === "example").length, "example entry").replace("entrys", "entries")}; examples are never checked.`) : null,
      h("p.muted", "To see this page with a full example docket, run ", h("code.mono", "python scripts/dashboard.py --demo --open"), "."));
  }
  function viewDocket() {
    const items = ITEMS.filter((i) => mine(i.w));
    const dated = items.filter((i) => i.deadline);
    const next = dated[0];
    const nextN = next ? left(next.deadline) : null;
    const alerts = items.filter((i) => i.kind === "alert").length;
    const pend = items.filter((i) => i.kind === "pending").length;
    const dead = items.filter((i) => i.kind === "health").length;
    const rens = renewals(120).filter((r) => !ownerFilter || r.owner === ownerFilter);
    const recent = live.flatMap((w) => w.versions.filter((v) => v.kind !== "baseline").map((v) => ({ w, v }))).filter((r) => mine(r.w)).sort((a, b) => (a.v.ts < b.v.ts ? 1 : -1)).slice(0, 6);
    if (!live.length) return [banners(), onboarding()];
    return [
      banners(),
      h("div.head", h("div.grow", h("div.eyebrow", fmt(TODAY, { wk: true })), h("h1", items.length ? `${plural(items.length, "matter")} need${items.length === 1 ? "s" : ""} attention` : "Nothing needs attention")),
        ownerSelect(), btn("Copy status memo", () => showText("Status memo", memo())), D.embed ? null : btn("Print", () => window.print())),
      h("div.tally",
        h("div", h("b", { class: next ? (nextN < 0 ? "crit" : urgency(nextN) === "calm" ? "" : urgency(nextN)) : "" }, next ? (nextN < 0 ? `${-nextN}d past` : `${nextN}d`) : "—"), h("span", "to the next deadline"), h("small", next ? name(next.w) : "none open")),
        h("div", h("b", String(alerts)), h("span", `open alert${alerts === 1 ? "" : "s"}`), h("small", "reviewed and classified")),
        h("div", h("b", String(pend)), h("span", "awaiting review"), h("small", "changed, not yet classified")),
        h("div", h("b", { class: dead ? "warn" : "" }, `${active.length - dead}/${active.length}`), h("span", "documents readable"), h("small", dead ? `${dead} not being monitored` : `last check ${ago(newest)}`))),
      h("section.sec", h("div.matters", items.length ? items.map(matter) : h("div.empty", h("b", "All clear"), ownerFilter ? "No open matter names this owner." : "No open alerts, nothing awaiting review, every document readable."))),
      h("section.sec", h("h2", "The next 120 days", h("small", "open deadlines and renewals")), horizon(items, rens, 120)),
      recent.length ? h("section.sec", h("h2", "Latest changes", h("small", "every version is kept; open one to redline it")),
        h("div.list", recent.map(({ w, v }) => {
          const a = alertOf(w, v);
          return h("a.lrow.chg", { href: "#doc-" + w.id, onclick: (e) => { e.preventDefault(); goDoc(w, { b: v.ts }); } },
            h("span.c", fmt(v.date, { year: false })), h("span", h("span.t", w.title), h("span.s", { css: "display:block" }, `${w.counterparty} · ${v.change && v.change.sections.length ? v.change.sections.slice(0, 3).join(" · ") : "sections not identified"}`)),
            h("span.row", v.change ? h("span.delta", h("span.p", "+" + v.change.added), " ", h("span.m", "−" + v.change.removed)) : null, a ? sevChip(a.severity) : w.pending.some((p) => p.ts === v.ts) ? sevChip("unclassified") : h("span.chip", "no alert")));
        }))) : null,
    ];
  }

  const docFilter = { q: "", type: "", state: "", group: store.get("group", true) };
  function viewDocuments() {
    const listEl = h("div");
    const draw = () => {
      const q = docFilter.q.toLowerCase();
      const rows = W.filter((w) => (docFilter.state ? wstate(w) === docFilter.state : w.status !== "example" && w.status !== "retired") && (!docFilter.type || w.type === docFilter.type) && (!q || [w.counterparty, w.title, w.id, w.host, ...w.incorporated_by.map((i) => `${i.agreement} ${i.owner}`)].join(" ").toLowerCase().includes(q)));
      rows.sort((a, b) => String(a.counterparty).localeCompare(String(b.counterparty)) || String(a.title).localeCompare(String(b.title)));
      const out = [h("div.lrow.hd", h("span"), h("span", "Document"), h("span", "12 months"), h("span", "Last changed"), h("span", "Last read"), h("span", "Status"))];
      let group = null;
      for (const w of rows) {
        if (docFilter.group && w.counterparty !== group) { group = w.counterparty; out.push(h("div.group", group)); }
        const st = wstate(w);
        const changed = [...w.versions].reverse().find((v) => v.kind !== "baseline");
        const item = ITEMS.find((i) => i.w === w && i.deadline);
        out.push(h("a.lrow", { href: "#doc-" + w.id },
          h("span.dot", { class: st, title: STATE[st] }),
          h("span", h("span.t", w.title, changed && isNew(changed.fetched_at) ? [" ", h("span.newdot", { title: "Changed since your last visit" })] : null), h("span.s", { css: "display:block" }, `${docFilter.group ? "" : w.counterparty + " · "}${TYPE[w.type] || w.type} · ${w.host}`)),
          spark(w),
          h("span.c.opt", changed ? `${fmt(changed.date)} · v${w.versions.length}` : w.versions.length ? "never, since " + fmt(w.versions[0].date) : "—"),
          h("span.c.opt", w.status === "active" ? ago(w.state.last_checked) : "—"),
          h("span.c.keep", item ? h("span.chip", { class: left(item.deadline) < 0 ? "over" : left(item.deadline) <= 21 ? "soon" : "ok" }, left(item.deadline) < 0 ? `${-left(item.deadline)}d past` : `${left(item.deadline)}d left`) : h("span.chip", { class: st === "ok" ? "ok" : st === "failing" || st === "alert" ? "unreadable" : st === "pending" ? "info" : "" }, STATE[st]))));
      }
      if (!rows.length) out.push(h("div.empty", h("b", "No document matches"), "Clear the filters, or add the document with the Watch a document form."));
      listEl.replaceChildren(h("div.list", out));
    };
    const search = h("input", { type: "search", id: "doc-search", placeholder: "Filter by vendor, document, agreement or owner", value: docFilter.q, oninput: () => { docFilter.q = search.value; draw(); } });
    const typeSel = h("select", { id: "doc-type", "aria-label": "Document type", onchange: () => { docFilter.type = typeSel.value; draw(); } }, h("option", { value: "" }, "All types"), Object.entries(TYPE).filter(([k]) => W.some((w) => w.type === k)).map(([k, v]) => h("option", { value: k }, v)));
    typeSel.value = docFilter.type;
    const stSel = h("select", { id: "doc-state", "aria-label": "Status", onchange: () => { docFilter.state = stSel.value; draw(); } }, h("option", { value: "" }, "Active and paused"), Object.entries(STATE).filter(([k]) => W.some((w) => wstate(w) === k)).map(([k, v]) => h("option", { value: k }, v)));
    stSel.value = docFilter.state;
    const grp = btn("Group by vendor", () => { docFilter.group = !docFilter.group; store.set("group", docFilter.group); grp.setAttribute("aria-pressed", docFilter.group); draw(); });
    grp.setAttribute("aria-pressed", docFilter.group);
    draw();
    return [
      h("div.head", h("div.grow", h("h1", "Documents"), h("p", `${plural(active.length, "document")} read every day. Each keeps every version it has ever served.`)), link("Watch a document ↗", watchUrl(), "btn primary")),
      h("div.filters", search, typeSel, stSel, grp),
      listEl,
    ];
  }

  let docView = { id: null };
  function redline(w) {
    const vs = w.versions;
    const box = h("div.panel");
    if (!vs.length) return h("div.panel.empty", h("b", "No version yet"), "The first daily check records the baseline.");
    const st = { b: docView.b && vs.some((v) => v.ts === docView.b) ? docView.b : vs[vs.length - 1].ts, a: null, mode: store.get("mode", "redline"), only: store.get("only", true), cur: -1 };
    const idx = (ts) => vs.findIndex((v) => v.ts === ts);
    const setPrev = () => { st.a = docView.a && idx(docView.a) >= 0 ? docView.a : idx(st.b) > 0 ? vs[idx(st.b) - 1].ts : null; };
    setPrev();
    const label = (v, n) => `v${n + 1} · ${fmt(v.date)}${v.text == null ? " (text not embedded)" : ""}`;
    let marks = [];
    const jump = (step) => {
      if (!marks.length) return;
      if (marks[st.cur]) marks[st.cur].classList.remove("cur");
      st.cur = (st.cur + step + marks.length) % marks.length;
      marks[st.cur].classList.add("cur");
      marks[st.cur].scrollIntoView({ block: "center" });
      counter.textContent = `${st.cur + 1} of ${marks.length}`;
    };
    box.jump = jump;
    const counter = h("span.muted");
    const draw = () => {
      const vb = vs[idx(st.b)], va = st.a ? vs[idx(st.a)] : null;
      const tb = textOf(vb), ta = va ? textOf(va) : null;
      const selA = h("select", { id: "rl-from", "aria-label": "Compare from", onchange: () => { st.a = selA.value || null; st.cur = -1; draw(); } }, h("option", { value: "" }, "(nothing: read clean)"), vs.map((v, n) => (v.ts < st.b ? h("option", { value: v.ts }, label(v, n)) : null)));
      selA.value = st.a || "";
      const selB = h("select", { id: "rl-to", "aria-label": "Compare to", onchange: () => { st.b = selB.value; docView.a = null; setPrev(); st.cur = -1; draw(); } }, vs.map((v, n) => h("option", { value: v.ts }, label(v, n))));
      selB.value = st.b;
      const mode = (m, text, cls = "") => { const b = btn(text, () => { st.mode = m; store.set("mode", m); draw(); }, cls); b.setAttribute("aria-pressed", st.mode === m); return b; };
      const only = btn("Changes only", () => { st.only = !st.only; store.set("only", st.only); draw(); });
      only.setAttribute("aria-pressed", st.only);
      const paper = h("div.paper");
      const secs = h("div.rl-secs");
      marks = [];
      let copyText = "";
      if (tb == null) {
        paper.append(h("p.muted", "This version's text is not embedded in the page (only the most recent versions are). ", link("Open the snapshot ↗", fileUrl(`snapshots/${w.id}/${vb.ts}.md`), "")));
      } else if (!va || ta == null || st.mode === "clean") {
        for (const s of paras(tb)) { const c = lineClass(s); paper.append(h("p.ln", { class: c.cls }, c.text)); }
        copyText = tb;
        if (va && ta == null) secs.append(h("span.muted", "The earlier version's text is not embedded, so no redline can be drawn here."));
      } else {
        const rows = compare(ta, tb);
        const sbs = st.mode === "sbs";
        if (sbs) paper.classList.add("sbs");
        const sections = new Map();
        let section = "(before the first heading)", run = [];
        const flush = () => {
          if (!run.length) return;
          const hidden = run.splice(0);
          const wrap = h("div", { hidden: true }, hidden);
          paper.append(h("button.gap", { type: "button", onclick: (e) => { wrap.hidden = false; e.target.remove(); } }, `⋯ ${plural(hidden.length, "unchanged paragraph")}`), wrap);
        };
        const line = (cls, kids) => h("p.ln", { class: cls }, kids);
        const emit = (el, changed, keep) => {
          if (changed) {
            el.classList.add("chg");
            marks.push(el);
            if (!sections.has(section)) sections.set(section, { n: 0, el });
            sections.get(section).n++;
          }
          if (st.only && !changed && !keep) return run.push(el);
          flush();
          paper.append(el);
        };
        rows.forEach((r, n) => {
          const cb = r.b != null ? lineClass(r.b) : null, ca = r.a != null ? lineClass(r.a) : null;
          if (cb && cb.head) section = cb.text;
          const near = rows[n - 1] && rows[n - 1].t !== "eq" || rows[n + 1] && rows[n + 1].t !== "eq";
          if (r.t === "eq") {
            const el = sbs ? h("div.pair", line(cb.cls, cb.text), line(cb.cls, cb.text)) : line(cb.cls, cb.text);
            emit(el, false, cb.head || near);
            copyText += r.b + "\n\n";
          } else if (r.t === "mod") {
            const el = sbs ? h("div.pair", inlineDiff(line(ca.cls), ca.text, cb.text, "old"), inlineDiff(line(cb.cls), ca.text, cb.text, "new")) : inlineDiff(line(cb.cls), ca.text, cb.text);
            emit(el, true);
            copyText += diff(words(ca.text), words(cb.text)).map(([t, i, j]) => (t === 0 ? words(ca.text)[i] : t < 0 ? `[-${words(ca.text)[i]}-]` : `{+${words(cb.text)[j]}+}`)).join("") + "\n\n";
          } else if (r.t === "del") {
            const el = sbs ? h("div.pair", line(ca.cls, h("del", ca.text)), h("p.ln")) : line(ca.cls, h("del", ca.text));
            emit(el, true);
            copyText += `[-${r.a}-]\n\n`;
          } else {
            const el = sbs ? h("div.pair", h("p.ln"), line(cb.cls, h("ins", cb.text))) : line(cb.cls, h("ins", cb.text));
            emit(el, true);
            copyText += `{+${r.b}+}\n\n`;
          }
        });
        flush();
        if (!marks.length) secs.append(h("span.muted", "These two versions read the same."));
        else {
          secs.append(h("span.eyebrow", "Changed"));
          for (const [nm, s] of sections) secs.append(h("button.btn.sm", { type: "button", onclick: () => { st.cur = marks.indexOf(s.el) - 1; jump(1); } }, nm, " ", h("span.count", String(s.n))));
        }
      }
      counter.textContent = marks.length ? plural(marks.length, "change") : "";
      const diffing = va && ta != null && tb != null;
      box.replaceChildren(
        h("div.rl-bar", h("label.fld", "From", selA), h("label.fld", "To", selB), h("span.grow"),
          diffing ? h("span.seg", mode("redline", "Redline"), mode("sbs", "Side by side", "sbs-only"), mode("clean", "Clean")) : null,
          diffing && st.mode !== "clean" ? only : null,
          diffing && st.mode !== "clean" && marks.length ? h("span.row", btn("↑", () => jump(-1)), btn("↓", () => jump(1)), counter) : null,
          copyText ? btn("Copy", () => copy(copyText.trim(), diffing && st.mode !== "clean" ? "Redline copied as [-removed-] {+added+}" : "Text copied")) : null),
        secs.childNodes.length ? secs : "",
        paper);
    };
    draw();
    return box;
  }
  function viewDoc(id) {
    const w = byId.get(id);
    if (!w) return [h("div.panel.empty", h("b", "No such document"), h("a", { href: "#documents" }, "Back to all documents"))];
    if (docView.id !== id) docView = { id };
    const st = wstate(w);
    const item = ITEMS.find((i) => i.w === w);
    const vs = w.versions;
    const latest = vs[vs.length - 1];
    const rl = redline(w);
    const analysisBox = h("div");
    const showAnalysis = (v) => {
      analysisBox.replaceChildren(h("section.sec", h("h2", "Analysis", h("small", `of the change detected ${fmt(v.date)} · written by the reviewing agent · a draft for attorney review`)), h("div.panel.pad", md(v.analysis, `alerts/${w.id}/${v.ts}`))));
      analysisBox.scrollIntoView({ block: "start" });
    };
    const history = h("ol.timeline", [...vs].reverse().map((v, k) => {
      const n = vs.length - k;
      const a = alertOf(w, v);
      const pend = w.pending.some((p) => p.ts === v.ts);
      const sev = a ? a.severity : pend ? "unclassified" : "";
      return h("li", h("div.tl-rail", h("i", { class: sev })),
        h("div.tl-body",
          h("div.row", h("span.when", `v${n} · ${fmt(v.date, { wk: true })}`), v.kind === "baseline" ? h("span.chip", "baseline") : a ? [sevChip(a.severity), h("span.chip", { class: a.open ? "" : "ok" }, a.open ? "open" : "closed")] : pend ? sevChip("unclassified") : h("span.chip", v.kind === "pipeline_changed" ? "re-baselined" : "no alert"), isNew(v.fetched_at) ? h("span.newdot") : null,
            v.change ? h("span.delta", h("span.p", `+${v.change.added}`), " ", h("span.m", `−${v.change.removed}`), " words") : h("span.muted", `${v.words.toLocaleString()} words`)),
          v.change && v.change.sections.length ? h("div.muted", { css: "font-size:0.8125rem" }, v.change.sections.slice(0, 5).join(" · ")) : null,
          v.page_date ? h("div.muted", { css: "font-size:0.75rem" }, "The page says: “", v.page_date, "” (the page's own words, unverified)") : null,
          v.moved_to ? h("div.note", h("span", `Served from ${v.moved_to}, not the registered host.`)) : null,
          h("div.row",
            v.kind !== "baseline" ? btn("Redline", () => goDoc(w, { b: v.ts }), "quiet") : btn("Read", () => goDoc(w, { b: v.ts }), "quiet"),
            v.analysis ? btn("Analysis", () => showAnalysis(v), "quiet") : null,
            a && a.issue_url ? link("Issue ↗", a.issue_url, "btn quiet") : null,
            link("Snapshot ↗", fileUrl(`snapshots/${w.id}/${v.ts}.md`), "btn quiet"))));
    }));
    const calc = (r) => {
      const out = h("span.muted", "pick the trigger date");
      const inp = h("input", { type: "date", id: `calc-${w.id}-${r.name}`, "aria-label": "Trigger date", oninput: () => {
        const n = dnum(inp.value);
        if (n == null || r.window_days == null) return (out.textContent = "pick the trigger date");
        const d = dstr(n + r.window_days);
        out.textContent = `→ ${fmt(d, { wk: true })} (${inDays(left(d))})`;
      } });
      return h("div.row", { css: "font-size:0.8125rem" }, h("span.muted", "If it ran from"), inp, out);
    };
    const side = [
      h("section.sec", h("h2", "What starts the clock"),
        h("div.panel", w.rights.length ? w.rights.map((r) => h("div.card", h("h3", nice(r.name).replace(/^./, (c) => c.toUpperCase()), r.clause ? ` · ${r.clause}` : ""),
          h("p", r.window_days != null ? h("b", { css: "color:var(--ink)" }, `${r.window_days} days from ${r.runs_from}`) : "No window recorded", r.method ? ` · told by ${nice(r.method)}` : "", r.required === false ? " · no duty to notify" : ""),
          r.remedy ? h("p.quote", String(r.remedy).trim()) : null,
          r.window_days != null ? calc(r) : null)) : h("div.card", h("p", "No notice or objection right is recorded. A change here would produce no deadline.")))),
      h("section.sec", h("h2", "Incorporated by"),
        h("div.panel", w.incorporated_by.length ? w.incorporated_by.map((i) => {
          const n = left(i.renewal);
          return h("div.card", h("h3", i.agreement), h("p", i.our_side === "vendor" ? "We are the vendor" : "We are the customer", i.executed ? ` · signed ${fmt(i.executed)}` : ""),
            i.clause ? h("p.quote", i.clause) : null,
            h("p", i.owner ? ["Owner: ", h("span", { css: "color:var(--ink);user-select:all" }, i.owner)] : "No owner recorded", n != null ? [" · renews ", fmt(i.renewal), n >= 0 ? ` (${inDays(n)})` : " (date passed)", n >= 0 && n <= 90 ? [" ", h("span.chip.soon", "leverage")] : null] : ""));
        }) : h("div.card", h("p", "No executed agreement is recorded as incorporating this document.")))),
      h("section.sec", h("h2", "Vendor notices", h("small", "the date windows “from notice” are counted from")),
        h("div.panel", w.notices.length ? w.notices.map((n) => h("div.card", h("h3", `Received ${fmt(n.received)} by ${nice(n.channel)}`), n.summary ? h("p", n.summary) : null, n.logged_by ? h("p.muted", `Logged by ${n.logged_by}`) : null)) : h("div.card", h("p", "None logged.")),
          noticeUrl(w) ? h("div.card", link("Log a notice ↗", noticeUrl(w))) : null)),
      h("section.sec", h("h2", "How it is read"),
        h("div.panel.pad", h("dl.facts",
          h("dt", "Link"), h("dd", w.url ? h("a", { href: w.url }, w.host) : w.host),
          h("dt", "Fetched"), h("dd", `${w.fetch === "rendered" ? "in a headless browser" : "plain request"} · ${w.format}`),
          w.selector ? [h("dt", "Reads only"), h("dd.mono", w.selector)] : null,
          h("dt", "Last read"), h("dd", w.status === "active" ? ago(w.state.last_checked) : "not being checked"),
          h("dt", "Unchanged since"), h("dd", latest ? fmt(latest.date) : "—"),
          h("dt", "Last confirmed"), h("dd", ago(w.state.confirmed_at)),
          w.state.hash ? [h("dt", "Fingerprint"), h("dd.mono", { title: w.state.hash }, w.state.hash.slice(0, 16) + "…")] : null,
          h("dt", "Watch id"), h("dd.mono", w.id)),
          w.url ? h("div.row", { css: "margin-top:10px" }, link("Live page ↗", w.url), link("Web archive ↗", "https://web.archive.org/web/*/" + w.url), w.change_log_url ? link("Vendor changelog ↗", w.change_log_url) : null) : null)),
      w.hygiene.length || w.notes ? h("section.sec", h("h2", "Notes on this entry"),
        h("div.panel", w.notes ? h("div.card", h("p", String(w.notes))) : null, w.hygiene.map((x) => h("div.card", h("div.row", h("span.chip", { class: x.level === "warn" ? "soon" : "info" }, x.level === "warn" ? "gap" : "note"), h("p", { css: "flex:1;min-width:180px" }, x.msg)))))) : null,
    ];
    queueMicrotask(() => {
      if (docView.analysis) { const v = vs.find((x) => x.ts === docView.b); if (v && v.analysis) showAnalysis(v); docView.analysis = false; }
    });
    viewDoc.jump = rl.jump;
    return [
      h("div.crumbs", h("a", { href: "#documents" }, "Documents"), " / ", w.counterparty),
      h("div.head.doc-head", h("div.grow", h("div.row", h("span.dot", { class: st }), h("span.eyebrow", STATE[st]), typeChip(w)), h("h1", w.title), h("p", w.counterparty, " · ", plural(vs.length, "version"), latest ? ` · unchanged since ${fmt(latest.date)}` : "")),
        w.url ? link("Live page ↗", w.url) : null),
      item ? h("div.matters", matter(item)) : null,
      h("div.doc-grid",
        h("div.doc-main", analysisBox,
          h("section.sec", { id: "redline" }, h("h2", "Read and compare", h("small", "any two versions · j / k step through changes")), rl),
          h("section.sec", h("h2", "Version history"), vs.length ? history : h("p.muted", "No snapshot yet."))),
        h("aside.doc-side", side)),
    ];
  }

  function viewCalendar() {
    const ev = [];
    for (const i of ITEMS) {
      if (i.deadline) ev.push({ d: i.deadline, w: i.w, what: i.kind === "pending" ? "Act by (unclassified change, conservative)" : "Act by (conservative)", chip: sevChip(i.severity), strong: true });
      if (i.latest) ev.push({ d: i.latest, w: i.w, what: "Latest plausible deadline", chip: null });
    }
    for (const r of renewals(400)) ev.push({ d: r.renewal, title: r.agreement, sub: `${r.counterparty}${r.owner ? " · " + short(r.owner) : ""}`, what: "Renewal", chip: h("span.chip", "renewal"), w: r.docs[0] });
    ev.sort((a, b) => (a.d < b.d ? -1 : a.d > b.d ? 1 : 0));
    const feed = /^https?:$/.test(location.protocol) && !D.embed ? new URL("deadlines.ics", location.href).href : null;
    const out = [];
    let month = null;
    for (const e of ev) {
      const n = left(e.d);
      const m = n < 0 ? "Already passed" : new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" }).format(new Date(dnum(e.d) * DAY));
      if (m !== month) { month = m; out.push(h("div.group", m)); }
      out.push(h("div.ag", { class: n < 0 ? "past" : "" }, h("div.d", fmt(e.d, { wk: true, year: false }), h("small", inDays(n))),
        h("div.x", h("div.row", h("b", e.what), e.chip), h("a", { href: "#doc-" + e.w.id }, e.title || name(e.w)), e.sub ? h("span.muted", e.sub) : null)));
    }
    return [
      h("div.head", h("div.grow", h("h1", "Calendar"), h("p", "Every open deadline on both readings, and each renewal in the next 13 months. Put the conservative date in your own calendar; the feed keeps itself current.")),
        feed ? h("a.btn.primary", { href: feed.replace(/^https?:/, "webcal:") }, "Subscribe") : null,
        feed ? btn("Copy feed link", () => copy(feed, "Feed link copied")) : null,
        btn(feed ? "Calendar file" : "Get the calendar file", () => showText("Calendar file (deadlines.ics)", D.ics, { name: "deadlines.ics", mime: "text/calendar" }))),
      h("section.sec", h("h2", "The next 180 days"), horizon(ITEMS, renewals(180), 180)),
      h("section.sec", h("h2", "Agenda"), ev.length ? h("div.agenda", out) : h("div.panel.empty", h("b", "Nothing dated"), "No open deadline and no renewal on record.")),
    ];
  }

  function viewExposure() {
    const ag = new Map();
    for (const w of live)
      for (const i of w.incorporated_by) {
        const key = `${w.counterparty}|${i.agreement}`;
        if (!ag.has(key)) ag.set(key, { ...i, counterparty: w.counterparty, docs: [] });
        const e = ag.get(key);
        e.docs.push(w);
        if (!e.owner && i.owner) e.owner = i.owner;
        if (!e.renewal && i.renewal) e.renewal = i.renewal;
      }
    const rows = [...ag.values()].filter((a) => !ownerFilter || a.owner === ownerFilter).sort((a, b) => a.counterparty.localeCompare(b.counterparty) || a.agreement.localeCompare(b.agreement));
    const parties = [...new Set(live.map((w) => w.counterparty))].sort();
    const types = Object.keys(TYPE).filter((t) => live.some((w) => w.type === t));
    const unmapped = live.filter((w) => !w.incorporated_by.length);
    const docChip = (w) => h("a.chip.plain", { href: "#doc-" + w.id, css: "text-decoration:none" }, h("span.dot", { class: wstate(w), css: "width:7px;height:7px" }), TYPE[w.type] || w.type);
    return [
      h("div.head", h("div.grow", h("h1", "Exposure"), h("p", "Which executed agreements pull in which online terms, who owns each, and where a renewal gives you leverage.")), ownerSelect()),
      h("section.sec", h("h2", "By agreement", h("small", plural(rows.length, "agreement"))),
        rows.length ? h("div.list", h("div.lrow.hd.agr", h("span"), h("span", "Agreement"), h("span", "Owner"), h("span", "Renewal"), h("span", "Terms it incorporates")),
          rows.map((a) => {
            const n = left(a.renewal);
            const hot = a.docs.some((w) => ["alert", "pending", "failing"].includes(wstate(w)));
            return h("div.lrow.agr",
              h("span.dot", { class: hot ? "alert" : "ok" }),
              h("span", h("span.t", a.agreement), h("span.s", { css: "display:block" }, `${a.counterparty} · ${a.our_side === "vendor" ? "we are the vendor" : "we are the customer"}${a.executed ? " · signed " + fmt(a.executed) : ""}`)),
              h("span.c", a.owner ? short(a.owner) : h("span.chip.soon", "no owner")),
              h("span.c", n == null ? "no renewal date" : ["renews ", fmt(a.renewal), " ", n < 0 ? h("span.chip.over", "date passed") : n <= 90 ? h("span.chip.soon", inDays(n)) : h("span.muted", inDays(n))]),
              h("span.c.row", a.docs.map(docChip)));
          })) : h("div.panel.empty", h("b", "No agreement mapped"), "Record the executed agreement on each watch so an alert can say who is exposed.")),
      h("section.sec", h("h2", "Coverage", h("small", "which kinds of terms are watched for each vendor; an empty cell is a question worth asking")),
        h("div.panel.matrix", h("table", h("thead", h("tr", h("th", "Vendor"), types.map((t) => h("th", TYPE[t])))),
          h("tbody", parties.map((p) => h("tr", h("td", p), types.map((t) => {
            const ws = live.filter((w) => w.counterparty === p && w.type === t);
            return ws.length ? h("td", ws.map((w) => h("a", { href: "#doc-" + w.id, title: `${w.title}: ${STATE[wstate(w)]}` }, h("span.dot", { class: wstate(w) })))) : h("td.gap", "·");
          })))))),
        h("div.legend", h("span", h("span.dot.ok"), "watching"), h("span", h("span.dot.alert"), "open alert or unreadable"), h("span", h("span.dot.pending"), "awaiting review"), h("span", h("span.dot.paused"), "paused or no baseline"))),
      unmapped.length ? h("section.sec", h("h2", "Watched, but mapped to no agreement"), h("div.list", unmapped.map((w) => h("a.lrow.two", { href: "#doc-" + w.id }, h("span.dot", { class: wstate(w) }), h("span", h("span.t", w.title), h("span.s", { css: "display:block" }, w.counterparty)))))) : null,
    ];
  }

  let feedFilter = "";
  function viewActivity() {
    const ev = [];
    for (const w of W) {
      w.versions.forEach((v, n) => {
        const a = alertOf(w, v);
        ev.push({ at: v.fetched_at || v.date, kind: v.kind === "baseline" ? "watch" : "change", w, title: v.kind === "baseline" ? "Baseline recorded" : `Change detected (v${n + 1})`, detail: v.change ? `+${v.change.added} −${v.change.removed} words${v.change.sections.length ? " · " + v.change.sections.slice(0, 3).join(" · ") : ""}` : `${v.words.toLocaleString()} words`, chip: a ? sevChip(a.severity) : null, go: () => goDoc(w, { b: v.ts }) });
      });
      for (const a of w.alerts) {
        if (a.raised_at) ev.push({ at: a.raised_at, kind: "alert", w, title: a.health ? "Alert raised: document unreadable" : "Alert raised", chip: sevChip(a.health ? "unreadable" : a.severity), detail: a.deadline ? `act by ${fmt(a.deadline)}` : "", url: a.issue_url });
        if (a.closed_at) ev.push({ at: a.closed_at, kind: "alert", w, title: "Alert closed", chip: h("span.chip.ok", "closed"), detail: "", url: a.issue_url });
      }
      for (const n of w.notices) ev.push({ at: n.received, kind: "notice", w, title: `Vendor notice received by ${nice(n.channel)}`, detail: n.summary || "", chip: h("span.chip.info", "notice") });
    }
    for (const r of D.runs) ev.push({ at: r.ts.replace(/T(\d\d)(\d\d)Z/, "T$1:$2:00Z"), kind: "review", title: "Review session", detail: "", report: r });
    ev.sort((a, b) => (a.at < b.at ? 1 : -1));
    const listEl = h("div");
    const kinds = [["", "Everything"], ["change", "Changes"], ["alert", "Alerts"], ["notice", "Notices"], ["review", "Reviews"]];
    const bar = h("div.filters");
    const draw = () => {
      bar.replaceChildren(...kinds.map(([k, label]) => { const b = btn(label, () => { feedFilter = k; draw(); }); b.setAttribute("aria-pressed", feedFilter === k); return b; }));
      const rows = ev.filter((e) => !feedFilter || e.kind === feedFilter || (feedFilter === "change" && e.kind === "watch"));
      const out = [];
      let month = null;
      for (const e of rows.slice(0, 300)) {
        const day = e.at.slice(0, 10);
        const m = new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" }).format(new Date(dnum(day) * DAY));
        if (m !== month) { month = m; out.push(h("div.group", m)); }
        out.push(h("div.ag", h("div.d", fmt(day, { year: false }), h("small", inDays(left(day)))),
          h("div.x", h("div.row", h("b", e.title), e.chip, isNew(e.at) ? h("span.newdot") : null),
            e.w ? h("a", { href: "#doc-" + e.w.id, onclick: e.go ? (x) => { x.preventDefault(); e.go(); } : null }, name(e.w)) : null,
            e.detail ? h("span.muted", e.detail) : null,
            e.url ? link("Issue ↗", e.url, "") : null,
            e.report ? h("details", h("summary", { css: "cursor:pointer;color:var(--accent)" }, "Read the run report"), h("div.panel.pad", { css: "margin-top:8px" }, md(e.report.text, "runs"))) : null)));
      }
      listEl.replaceChildren(rows.length ? h("div.agenda", out) : h("div.panel.empty", h("b", "Nothing yet"), "Activity appears here once the first daily check has run."));
    };
    draw();
    return [h("div.head", h("div.grow", h("h1", "Activity"), h("p", "Everything the monitor has recorded, newest first: versions, alerts, notices and review sessions."))), bar, listEl];
  }

  function guessType(u) {
    const s = u.toLowerCase();
    if (/sub-?processor/.test(s)) return "subprocessor_list";
    if (/\bdpa\b|data-?processing/.test(s)) return "dpa";
    if (/acceptable-?use|\baup\b/.test(s)) return "aup";
    if (/\bsla\b|service-?level/.test(s)) return "sla";
    if (/security|trust/.test(s)) return "security_addendum";
    if (/\bai\b|model|machine-?learning/.test(s)) return "ai_terms";
    if (/privacy/.test(s)) return "privacy_policy";
    return "other";
  }
  function viewToolkit() {
    // 1. paste a link
    const res = h("div");
    const urlIn = h("input", { type: "url", id: "quick-url", placeholder: "https://vendor.example/legal/dpa", css: "flex:1 1 240px", oninput: () => quick() });
    const quick = () => {
      let u;
      try { u = new URL(urlIn.value.trim()); } catch (e) { return res.replaceChildren(urlIn.value.trim() ? h("p.muted", "That is not a complete link yet.") : ""); }
      if (u.protocol !== "https:") return res.replaceChildren(h("div.note.crit", h("span", "Only https links can be watched.")));
      const same = W.find((w) => w.url && w.url.replace(/\/$/, "") === u.href.replace(/\/$/, ""));
      if (same) return res.replaceChildren(h("div.note", h("span", "Already watched: ", h("b", name(same))), h("a.btn", { href: "#doc-" + same.id }, "Open it")));
      const type = guessType(u.pathname);
      const host = u.hostname.replace(/^www\./, "");
      const known = W.find((w) => w.host.replace(/^www\./, "") === host);
      const party = known ? known.counterparty : host;
      res.replaceChildren(h("div.result", h("b", `${TYPE[type]} · ${u.pathname.toLowerCase().endsWith(".pdf") ? "PDF" : "web page"}`), known ? `Looks like ${known.counterparty}, a vendor you already watch. ` : `Vendor guessed from the link as ${host}. `, "The form opens with this filled in; check it against the executed agreement.",
        h("div.row", { css: "margin-top:8px" }, link("Open the form, filled in ↗", watchUrl({ title: "[Watch] " + party, counterparty: party, url: u.href, type: FORM_TYPE[type], format: u.pathname.toLowerCase().endsWith(".pdf") ? "PDF" : "Web page" }), "btn primary") || h("span.muted", "The repository link is unknown, so the form cannot be opened from here."))));
    };
    // 2. bookmarklet
    // The same shape repo_info() in dashboard.py accepts, checked again here: a javascript: URL is
    // percent-decoded before it runs, so a % or a quote in the address would break out of the string.
    const bm = repo && /^https:\/\/[A-Za-z0-9.-]+(?::\d+)?(?:\/[A-Za-z0-9._-]+)+$/.test(repo.url) ? `javascript:(()=>{const d=document,l=location;open(${JSON.stringify(repo.url + "/issues/new?template=add-watch.yml")}+'&title='+encodeURIComponent('[Watch] '+d.title)+'&url='+encodeURIComponent(l.href)+'&counterparty='+encodeURIComponent(l.hostname.replace(/^www\\./,'')))})()` : null;
    // 3. calculator
    const calcOut = h("div.result", "Pick a right and the date the clock started.");
    const rights = live.flatMap((w) => w.rights.filter((r) => r.window_days != null).map((r) => ({ w, r })));
    const rSel = h("select", { id: "calc-right", css: "flex:1 1 240px", onchange: () => calc() }, rights.map((x, n) => h("option", { value: n }, `${x.w.counterparty} — ${nice(x.r.name)} (${x.r.window_days} days from ${x.r.runs_from})`)));
    const dIn = h("input", { type: "date", id: "calc-date", value: TODAY, oninput: () => calc() });
    const calc = () => {
      const x = rights[+rSel.value], n = dnum(dIn.value);
      if (!x || n == null) return;
      const d = dstr(n + x.r.window_days);
      calcOut.replaceChildren(h("b", fmt(d, { wk: true })), `${inDays(left(d))} · ${x.r.clause || "no clause recorded"} · ${x.r.window_days} calendar days from ${fmt(dIn.value)}.`, h("div.muted", { css: "margin-top:4px" }, "Trigger date plus the window in calendar days. Contracts differ (business days, day after receipt): check the counting convention."),
        x.r.runs_from === "notice" && noticeUrl(x.w) ? h("div.row", { css: "margin-top:8px" }, link("Log this as a vendor notice ↗", formUrl("log-notice.yml", { title: `[Notice] ${name(x.w)}`, watch: x.w.id, received: dIn.value }))) : "");
    };
    if (rights.length) calc();
    // 4. gaps
    const gaps = live.flatMap((w) => w.hygiene.filter((x) => x.level === "warn").map((x) => ({ w, x })));
    const feed = /^https?:$/.test(location.protocol) && !D.embed ? new URL("deadlines.ics", location.href).href : null;
    return [
      h("div.head", h("div.grow", h("h1", "Toolkit"), h("p", "Shortcuts for the three things you do here: start watching a link, date a deadline, and take the record somewhere else."))),
      h("div.tools",
        h("section.tool.panel.pad", h("h2", "Watch a link"), h("p", "Paste the link the agreement points to. It is checked against what you already watch, the document type is guessed, and the form opens filled in."), h("div.row", urlIn), res),
        h("section.tool.panel.pad", h("h2", "Watch the page you are on"), h("p", "Drag this button to your bookmarks bar. On any vendor's terms page, click it: the Watch a document form opens with the link and page title filled in."),
          bm ? h("div.row", h("a.btn.bm", { bookmarklet: bm, onclick: (e) => { e.preventDefault(); toast("Drag it to the bookmarks bar"); } }, "Watch this page"), btn("Copy the bookmark code", () => copy(bm, "Bookmark code copied"))) : h("p.muted", "Needs the repository link, which this build does not know.")),
        h("section.tool.panel.pad", h("h2", "Date a deadline"), h("p", "The same arithmetic the alerts use, for a what-if: a notice that arrived on a given day, or a posting date you have established."), rights.length ? [h("div.row", rSel, dIn), calcOut] : h("p.muted", "No right with a window in days is recorded yet.")),
        h("section.tool.panel.pad", h("h2", "Take it with you"), h("p", "Plain files built from the register and the monitor's own records."),
          h("div.row", btn("Status memo", () => showText("Status memo", memo(), { name: "amendment-status.txt", mime: "text/plain" })), btn("Deadlines (CSV)", () => showText("Deadlines", deadlinesCsv(), { name: "deadlines.csv", mime: "text/csv" })), btn("Register (CSV)", () => showText("Register", registerCsv(), { name: "watch-register.csv", mime: "text/csv" })), btn("Calendar (.ics)", () => showText("Calendar file", D.ics, { name: "deadlines.ics", mime: "text/calendar" }))),
          feed ? h("p.muted", "Calendar feed: ", h("span.mono", { css: "user-select:all" }, feed)) : null),
        h("section.tool.panel.pad", h("h2", "Gaps in the register"), h("p", "Places where an alert would be less useful than it should be, because the register does not say enough."),
          gaps.length ? h("div", gaps.map(({ w, x }) => h("div.card", { css: "padding:8px 0" }, h("a", { href: "#doc-" + w.id }, name(w)), h("p", x.msg)))) : h("p", h("span.chip.ok", "none"), " Every watched document has an agreement, an owner and a right with a window.")),
        h("section.tool.panel.pad", h("h2", "Keys"), h("dl.facts", h("dt", h("kbd", "/")), h("dd", "Search documents, agreements and actions"), h("dt", h("kbd", "1"), "–", h("kbd", "6")), h("dd", "Switch view"), h("dt", h("kbd", "j"), " ", h("kbd", "k")), h("dd", "Next and previous change in a redline"), h("dt", h("kbd", "Esc")), h("dd", "Close a dialog")),
          h("p.muted", `Page built ${ago(D.generated_at)}. Day counts are worked out when you open it, in ${D.tz}.`))),
    ];
  }

  // --- palette ----------------------------------------------------------------
  const pal = $("#palette");
  function openPalette() {
    const entries = [
      ...VIEWS.map((v) => ({ label: v.label, hint: "view", run: () => (location.hash = v.id) })),
      ...W.filter((w) => w.status !== "example").map((w) => ({ label: name(w), hint: STATE[wstate(w)], run: () => goDoc(w) })),
      ...[...new Set(live.flatMap((w) => w.incorporated_by.map((i) => i.agreement)))].map((a) => ({ label: a, hint: "agreement", run: () => (location.hash = "exposure") })),
      { label: "Copy status memo", hint: "action", run: () => showText("Status memo", memo()) },
      { label: "Get the calendar file", hint: "action", run: () => showText("Calendar file", D.ics, { name: "deadlines.ics", mime: "text/calendar" }) },
      { label: "Watch a link", hint: "action", run: () => (location.hash = "toolkit") },
    ];
    const input = h("input", { type: "text", id: "palette-input", placeholder: "Jump to a document, an agreement or an action", autocomplete: "off" });
    const list = h("div.pal-list", { role: "listbox" });
    let hits = [], sel = 0;
    const draw = () => {
      const q = input.value.toLowerCase().split(/\s+/).filter(Boolean);
      hits = entries.filter((e) => q.every((t) => (e.label + " " + e.hint).toLowerCase().includes(t))).slice(0, 12);
      sel = Math.min(sel, Math.max(0, hits.length - 1));
      list.replaceChildren(...(hits.length ? hits.map((e, n) => h("div.pal-item", { role: "option", "aria-selected": n === sel, onclick: () => pick(n) }, h("span", e.label), h("small", e.hint))) : [h("div.pal-item", h("span.muted", "No match"))]));
    };
    const pick = (n) => { const e = hits[n]; pal.close(); if (e) e.run(); };
    input.addEventListener("input", () => { sel = 0; draw(); });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { sel = Math.min(sel + 1, hits.length - 1); draw(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); draw(); e.preventDefault(); }
      else if (e.key === "Enter") { pick(sel); e.preventDefault(); }
    });
    pal.replaceChildren(input, list);
    draw();
    pal.showModal();
    input.focus();
  }
  pal.addEventListener("click", (e) => e.target === pal && pal.close());
  $("#open-palette").addEventListener("click", openPalette);
  // Sticky offsets below the header follow its real height (text size, touch-sized tabs).
  const topBar = $(".top");
  const setTopH = () => document.documentElement.style.setProperty("--top-h", topBar.offsetHeight + "px");
  if (window.ResizeObserver) new ResizeObserver(setTopH).observe(topBar);
  setTopH();

  // --- shell ------------------------------------------------------------------
  const VIEWS = [
    { id: "docket", label: "Docket", fn: viewDocket, count: () => ITEMS.length, hot: () => ITEMS.some((i) => i.kind === "health" || (i.deadline && left(i.deadline) <= 7)) },
    { id: "documents", label: "Documents", fn: viewDocuments, count: () => live.length },
    { id: "calendar", label: "Calendar", fn: viewCalendar },
    { id: "exposure", label: "Exposure", fn: viewExposure },
    { id: "activity", label: "Activity", fn: viewActivity },
    { id: "toolkit", label: "Toolkit", fn: viewToolkit },
  ];
  function route() {
    const hash = location.hash.replace(/^#/, "") || "docket";
    const doc = hash.startsWith("doc-") ? hash.slice(4) : null;
    const view = VIEWS.find((v) => v.id === hash) || (doc ? null : VIEWS[0]);
    viewDoc.jump = null;
    $("#tabs").replaceChildren(...VIEWS.map((v) => h("a.tab", { href: "#" + v.id, "aria-current": (view ? view.id === v.id : v.id === "documents") ? "page" : null }, v.label, v.count && v.count() ? h("span.count", { class: v.hot && v.hot() ? "hot" : "" }, String(v.count())) : null)));
    const main = $("#view");
    main.replaceChildren();
    add(main, [doc ? viewDoc(doc) : view.fn()]);
    document.title = doc && byId.get(doc) ? `${byId.get(doc).title} · Terms Drift Docket` : "Terms Drift Docket";
    if (doc && docView.focus && $("#redline")) {
      docView.focus = false;
      $("#redline").scrollIntoView();
    } else if (!doc || !docView.analysis) window.scrollTo(0, 0);
  }
  window.addEventListener("hashchange", route);
  document.addEventListener("keydown", (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); }
      return;
    }
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || dlg.open || pal.open) return;
    if (e.key === "/") { e.preventDefault(); openPalette(); }
    else if (/^[1-6]$/.test(e.key)) location.hash = VIEWS[+e.key - 1].id;
    else if ((e.key === "j" || e.key === "k") && viewDoc.jump) viewDoc.jump(e.key === "j" ? 1 : -1);
  });
  $("#theme").addEventListener("click", () => {
    const root = document.documentElement;
    const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark";
    store.set("theme", root.dataset.theme);
  });
  const savedTheme = store.get("theme", null);
  if (!D.embed && (savedTheme === "dark" || savedTheme === "light")) document.documentElement.dataset.theme = savedTheme;
  if (D.embed) $("#theme").hidden = true;
  $("#brand-sub").textContent = D.demo ? "example data" : repo ? repo.url.replace(/^https:\/\/[^/]+\//, "") : "";
  const pulse = $("#pulse");
  if (newest) {
    pulse.hidden = false;
    pulse.classList.toggle("stale", staleHours > 36);
    pulse.lastElementChild.textContent = `Read ${ago(newest)}`;
    pulse.title = "When the daily check last read the watched documents";
  }
  add($("#foot"), [h("span", D.footer), h("span.noprint", `Built ${fmt(D.generated_at.slice(0, 10))} from the repository; no model wrote this page.`), repo ? h("a.noprint", { href: repo.url }, "Repository ↗") : null]);
  route();
})();
