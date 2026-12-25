// Havcon read-only release timeline view. No dependencies, no external requests.
// Every API string is rendered with textContent; nothing is parsed as HTML.
"use strict";
(() => {
  const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const STALE_RE = /^stale: ignored (\S+) event ([0-9a-f-]{36})$/;
  const $ = (id) => document.getElementById(id);
  const view = $("release-content");
  const status = $("status");
  let seq = 0;            // latest request wins; older responses are discarded
  let controller = null;  // aborts the superseded fetch
  let expiryTimer = null;

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v !== undefined && v !== null && !k.startsWith("on")) node.setAttribute(k, String(v));
    }
    for (const c of children) {
      if (c === null || c === undefined || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }

  function setStatus(state, text) {
    status.dataset.state = state;
    status.textContent = text;
    view.setAttribute("aria-busy", state === "loading" ? "true" : "false");
  }

  function clearRelease() {
    if (expiryTimer) clearTimeout(expiryTimer);
    expiryTimer = null;
    view.replaceChildren();
    view.hidden = true;
  }

  const isStr = (v) => typeof v === "string";
  function valid(b) {
    if (!b || typeof b !== "object" || !b.revision || !b.decision || !Array.isArray(b.attempts)) return false;
    const d = b.decision;
    if (![b.release_id, b.project_id, b.repository, b.environment, b.target_id, d.state, d.expires_at].every(isStr)) return false;
    if (!["source_sha", "ops_sha", "artifact_digest", "plan_digest"].every((k) => isStr(b.revision[k]))) return false;
    if (!["HOLD", "REVIEW_READY"].includes(d.state) || !Array.isArray(d.reasons) || !d.reasons.every(isStr)) return false;
    if (!Array.isArray(d.evidence_ids) || !d.evidence_ids.every(isStr) || Number.isNaN(Date.parse(d.expires_at))) return false;
    return b.attempts.every((a) => a && Array.isArray(a.events) && Number.isInteger(a.attempt) &&
      a.events.every((e) => e && [e.evidence_id, e.signal, e.result, e.observed_at, e.identity_id].every(isStr)));
  }

  const anchorId = (eid) => (UUID_RE.test(eid) ? "evidence-" + eid.toLowerCase() : null);

  function evidenceLink(eid, targets, label) {
    const id = anchorId(eid);
    const target = id && targets.get(id);
    if (!target) return el("span", { class: "mono" }, eid, " (not in this timeline)");
    const a = el("a", { href: "#" + id, class: "mono", "aria-label": `Evidence ${eid}: ${label || target.label}` }, eid);
    a.addEventListener("click", (ev) => {
      ev.preventDefault();
      const row = document.getElementById(id);
      if (!row) return;
      history.replaceState(null, "", "#" + id);
      row.scrollIntoView({ block: "center" });
      row.focus();
    });
    return a;
  }

  function facts(pairs) {
    const dl = el("dl", { class: "facts" });
    for (const [k, v, mono] of pairs) dl.append(el("dt", {}, k), el("dd", mono ? { class: "mono" } : {}, v));
    return dl;
  }

  function render(b) {
    const d = b.decision;
    const stale = new Map();
    for (const r of d.reasons) {
      const m = STALE_RE.exec(r);
      if (m) stale.set(m[2].toLowerCase(), r);
    }
    // Anchor targets: first event per evidence ID gets the id attribute.
    const targets = new Map();
    b.attempts.forEach((a) => a.events.forEach((e) => {
      const id = anchorId(e.evidence_id);
      if (id && !targets.has(id)) targets.set(id, { label: `attempt ${a.attempt} ${e.signal} ${e.result}` });
    }));

    const ready = d.state === "REVIEW_READY";
    const head = el("div", { class: "panel" },
      el("div", { class: "head" },
        el("h2", { id: "release-title" }, "Release ", el("span", { class: "mono" }, b.release_id)),
        el("span", { class: "state " + (ready ? "ready" : "hold"), id: "decision-state" },
          ready ? "REVIEW READY — human review required, not an approval" : "HOLD")),
      facts([
        ["Target", `${b.environment} / ${b.target_id}`, false],
        ["Repository", b.repository, true],
        ["Source commit", b.revision.source_sha, true],
        ["Ops commit", b.revision.ops_sha, true],
        ["Artifact", b.revision.artifact_digest, true],
        ["Plan", b.revision.plan_digest, true],
        [ready ? "Readiness expires" : "Hold evaluated at", el("time", { datetime: d.expires_at }, d.expires_at), false],
      ]));

    const fs = b.failed_step;
    let failure;
    if (fs && typeof fs === "object" && isStr(fs.evidence_id)) {
      failure = el("section", { class: "panel failure", "aria-labelledby": "failure-title" },
        el("h2", { id: "failure-title" }, "Failed step"),
        facts([
          ["Step", `attempt ${fs.attempt} · ${fs.signal} → ${fs.result}`, false],
          ["Run", `${fs.source} / ${fs.run_id}`, true],
          ["Observed", el("time", { datetime: fs.observed_at }, fs.observed_at), false],
          ["Identity", fs.identity_id, true],
          ["Evidence", evidenceLink(fs.evidence_id, targets, `failed step ${fs.signal} ${fs.result}`), false],
        ]));
    } else if (!ready) {
      failure = el("p", { class: "panel empty", id: "failure-unattributed" },
        "No single failed step can be attributed; see hold reasons.");
    }

    const reasons = el("section", { class: "panel", "aria-labelledby": "reasons-title" },
      el("h2", { id: "reasons-title" }, ready ? "Decision notes" : "Hold reasons"),
      el("ul", { class: "reasons" }, ...d.reasons.map((r) => el("li", {}, r))),
      el("h3", {}, "Cited evidence"),
      d.evidence_ids.length
        ? el("ul", { class: "cited" }, ...d.evidence_ids.map((eid) => el("li", {}, evidenceLink(eid, targets))))
        : el("p", { class: "empty" }, "No evidence cited."));

    const history_ = el("section", { class: "panel", "aria-labelledby": "attempts-title" },
      el("h2", { id: "attempts-title" }, `Attempts (${b.attempts.length})`));
    if (!b.attempts.length) history_.append(el("p", { class: "empty", id: "no-attempts" }, "No attempts recorded for this release."));
    const used = new Set();
    for (const a of b.attempts) {
      const tbody = el("tbody");
      for (const e of a.events) {
        const id = anchorId(e.evidence_id);
        const own = id && !used.has(id) ? id : null;
        if (own) used.add(own);
        const staleNote = stale.get(e.evidence_id.toLowerCase());
        tbody.append(el("tr", { id: own, tabindex: own ? "-1" : null, class: e.failed ? "failed" : null },
          el("td", { "data-label": "Signal" }, e.signal),
          el("td", { "data-label": "Result" }, el("span", { class: "badge " + (e.failed ? "fail" : "pass") }, e.result),
            staleNote ? el("span", { class: "badge warn", title: staleNote }, " stale — ignored") : null),
          el("td", { "data-label": "Observed" }, el("time", { datetime: e.observed_at }, e.observed_at)),
          el("td", { "data-label": "Identity", class: "mono" }, e.identity_id),
          el("td", { "data-label": "Evidence", class: "mono" }, e.evidence_id)));
      }
      history_.append(el("div", { class: "attempt" },
        el("h3", {}, `Attempt ${a.attempt}`, el("span", { class: "mono" }, `${a.source} / ${a.run_id}`),
          a.revision_matches === false ? el("span", { class: "badge warn" }, "different revision") : null),
        el("table", { class: "events" },
          el("caption", { class: "skip" }, `Attempt ${a.attempt} events`),
          el("thead", {}, el("tr", {}, ...["Signal", "Result", "Observed", "Identity", "Evidence ID"].map((h) => el("th", { scope: "col" }, h)))),
          tbody)));
    }

    view.replaceChildren(head, ...(failure ? [failure] : []), reasons, history_);
    view.hidden = false;
    setStatus(b.attempts.length ? "ready" : "empty",
      b.attempts.length ? `Showing ${d.state} for ${b.release_id}.` : `No attempts recorded for ${b.release_id}.`);

    if (ready) {
      const expire = () => {
        clearRelease();
        setStatus("expired", `Review readiness expired at ${d.expires_at}; the evidence is stale. Reload to re-evaluate.`);
      };
      const ms = Date.parse(d.expires_at) - Date.now();
      if (ms <= 0) expire(); else expiryTimer = setTimeout(expire, Math.min(ms, 2147483647));
    }
  }

  async function load(project, release) {
    const mine = ++seq;
    if (controller) controller.abort();
    controller = new AbortController();
    clearRelease();
    setStatus("loading", `Loading ${release}…`);
    const path = `/projects/${encodeURIComponent(project)}/releases/${encodeURIComponent(release)}/timeline`;
    let res, body;
    try {
      res = await fetch(path, { method: "GET", credentials: "same-origin", cache: "no-store", redirect: "error",
        referrerPolicy: "no-referrer", headers: { Accept: "application/json" }, signal: controller.signal });
      body = res.ok ? await res.json() : null;
    } catch (err) {
      if (mine !== seq) return;
      clearRelease();
      setStatus("error", "Request failed. No release data is shown.");
      return;
    }
    if (mine !== seq) return; // superseded by a later request
    if ([401, 403, 404].includes(res.status)) {
      clearRelease();
      setStatus("denied", "Release not found or you do not have access. No release data is shown.");
    } else if (!res.ok || !valid(body) || body.release_id !== release || body.project_id.toLowerCase() !== project.toLowerCase()) {
      clearRelease();
      setStatus("error", `Request failed${res.ok ? " (unexpected response)" : ` (HTTP ${res.status})`}. No release data is shown.`);
    } else {
      render(body);
    }
  }

  function start() {
    const form = $("lookup");
    const params = new URLSearchParams(location.search);
    $("project").value = params.get("project") || "";
    $("release").value = params.get("release") || "";
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const project = $("project").value.trim();
      const release = $("release").value.trim();
      if (!UUID_RE.test(project) || !release) {
        seq++; if (controller) controller.abort();
        clearRelease();
        setStatus("error", "Enter a valid project UUID and release ID.");
        return;
      }
      history.replaceState(null, "", "?" + new URLSearchParams({ project, release }).toString());
      load(project, release);
    });
    if ($("project").value && $("release").value) form.requestSubmit();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
