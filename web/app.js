(() => {
  "use strict";

  const state = {
    data: null,
    tier: "all",
    domain: "",
    pattern: "",
    search: "",
    lastFocus: null,
  };

  // Only absolute https: URLs from data may become links.
  function safeHref(value) {
    if (typeof value !== "string" || value === "") return null;
    try {
      const url = new URL(value);
      return url.protocol === "https:" ? url.href : null;
    } catch (_err) {
      return null;
    }
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined) continue;
      if (k === "class") {
        node.className = v;
      } else if (k === "text") {
        node.textContent = v;
      } else if (k === "href") {
        const safe = safeHref(v);
        if (safe) node.setAttribute("href", safe);
      } else {
        node.setAttribute(k, v);
      }
    }
    for (const child of children) {
      if (typeof child === "string") {
        node.appendChild(document.createTextNode(child));
      } else if (child) {
        node.appendChild(child);
      }
    }
    return node;
  }

  // An external link, or plain text when the URL is not an https: URL.
  function externalLink(url, text, className) {
    if (!safeHref(url)) return el("span", { class: className, text });
    return el("a", { href: url, target: "_blank", rel: "noopener noreferrer", class: className, text });
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function setText(id, text) {
    const node = document.getElementById(id);
    if (node) node.textContent = text;
  }

  function fmtInt(n) {
    return typeof n === "number" ? n.toLocaleString("en-US") : "—";
  }

  function fmtRate(x) {
    return typeof x === "number" ? x.toFixed(3) : "n/a";
  }

  function renderBarChart(containerId, items) {
    const root = document.getElementById(containerId);
    if (!root) return;
    clear(root);
    const maxVal = Math.max(...items.map((x) => x.count), 1);
    for (const item of items) {
      const pct = Math.max(2, Math.round((item.count / maxVal) * 100));
      const fill = el("div", { class: "bar-fill" });
      fill.style.width = `${pct}%`;
      root.appendChild(
        el("div", { class: "bar-row" }, [
          el("span", { class: "bar-label", title: item.name, text: item.name }),
          el("div", { class: "bar-track" }, [fill]),
          el("span", { class: "bar-val", text: fmtInt(item.count) }),
        ])
      );
    }
  }

  function renderDemo(demo) {
    const out = document.getElementById("demo-output");
    if (!out) return;
    clear(out);
    if (!demo) {
      out.textContent = "No example query in this build.";
      return;
    }
    const line = (cls, text) => {
      out.appendChild(el("span", { class: cls, text }));
      out.appendChild(document.createTextNode("\n"));
    };
    line("c-muted", `$ ${demo.command}`);
    line(
      demo.no_confident_match ? "c-amber" : "c-green",
      `no_confident_match: ${demo.no_confident_match}  (threshold ${demo.confidence_threshold})`
    );
    if (!demo.results.length) line("c-muted", "results: []");
    demo.results.forEach((hit, idx) => {
      line("c-accent", `${idx + 1}. ${hit.id}`);
      line(
        "",
        `   tier=${hit.tier}  score=${hit.score}  confident=${hit.confident}`
      );
      if (hit.matched_terms.length) line("c-muted", `   matched: ${hit.matched_terms.join(", ")}`);
      if (hit.common_exceptions.length) line("", `   exception: ${hit.common_exceptions[0]}`);
      if (hit.lean_symbols.length) line("", `   lean: ${hit.lean_symbols[0]}`);
    });
  }

  function renderOverview(data) {
    const s = data.summary;
    const lean = data.lean || {};

    setText("kpi-predicates", fmtInt(s.mined_predicates));
    setText("kpi-repos", `from ${fmtInt(s.repos)} repositories, ${fmtInt(s.languages_count)} languages`);
    setText("kpi-concepts", fmtInt(s.queryable_concepts));
    setText(
      "kpi-concepts-sub",
      `${fmtInt(s.canonical_invariants)} canonical + ${fmtInt(s.unmapped_signal_clusters)} open Tier 2 clusters`
    );
    setText("kpi-bindings", fmtInt(s.lean_bindings));
    setText(
      "kpi-bindings-sub",
      `${fmtInt(s.lean_bindings_verified_in_ci)} marked verified in CI · ${fmtInt(lean.sorry_count)} uses of sorry in ${fmtInt(lean.source_files)} Lean files`
    );
    const bench = data.benchmark;
    setText("kpi-fixtures", bench ? fmtInt(bench.num_fixtures ?? bench.num_tasks) : "n/a");
    const longSplit = bench && bench.splits && bench.splits.negative_long;
    if (longSplit && typeof longSplit.windows === "number") {
      setText(
        "kpi-fixtures-sub",
        `Results by split (+${fmtInt(longSplit.windows)} long-query windows)`
      );
    }

    setText("svg-preds", fmtInt(s.mined_predicates));
    setText("svg-repos", `${fmtInt(s.repos)} repos · ${fmtInt(s.languages_count)} languages`);
    setText("svg-clusters", fmtInt(s.total_clusters));
    setText(
      "svg-cluster-split",
      `${fmtInt(s.linked_clusters + s.unmapped_signal_clusters)} kept · ${fmtInt(s.noise_clusters)} set aside as noise`
    );
    setText("svg-unmapped", fmtInt(s.unmapped_signal_clusters));
    setText("svg-linked", fmtInt(s.linked_clusters));
    setText("svg-canon", fmtInt(s.canonical_invariants));
    setText("svg-bindings", `${fmtInt(s.lean_bindings)} Lean bindings`);
    if (lean.toolchain) setText("footer-toolchain", ` · ${lean.toolchain}`);

    renderBarChart("chart-source-kind", data.breakdowns.by_source_kind);
    renderBarChart("chart-language", data.breakdowns.by_language);
  }

  function renderRoadmap(data) {
    const grid = document.getElementById("milestones-grid");
    clear(grid);
    for (const m of data.milestones || []) {
      grid.appendChild(
        el("div", { class: "milestone-card" }, [
          el("strong", { text: m.title }),
          el("p", { class: "milestone-summary", text: m.summary }),
          externalLink(m.url, "Status on GitHub →", "milestone-link"),
        ])
      );
    }
    const list = document.getElementById("top-unmapped");
    clear(list);
    const top = data.top_unmapped_clusters || [];
    if (!top.length) list.appendChild(el("li", { text: "No unmapped clusters in this build." }));
    for (const c of top) {
      list.appendChild(
        el("li", {}, [
          el("strong", { text: c.name }),
          document.createTextNode(` (${fmtInt(c.count)} predicates)`),
        ])
      );
    }
  }

  function methodTable(bench, methods, caption) {
    const head = el("tr", {}, [
      el("th", { scope: "col", text: "Method" }),
      el("th", { scope: "col", class: "num", text: "Recall@1 (95% CI)" }),
      el("th", { scope: "col", class: "num", text: "Recall@3" }),
      el("th", { scope: "col", class: "num", text: "Recall@5" }),
      el("th", { scope: "col", class: "num", text: "MRR" }),
    ]);
    const body = el("tbody");
    for (const [key, label] of Object.entries(bench.methods || {})) {
      const m = methods[key];
      if (!m) continue;
      const ci = m["recall@1_ci95"] || [null, null];
      body.appendChild(
        el("tr", {}, [
          el("th", { scope: "row", text: label.replace(/`/g, "") }),
          el("td", { class: "num", text: `${fmtRate(m["recall@1"])} (${fmtRate(ci[0])}–${fmtRate(ci[1])})` }),
          el("td", { class: "num", text: fmtRate(m["recall@3"]) }),
          el("td", { class: "num", text: fmtRate(m["recall@5"]) }),
          el("td", { class: "num", text: fmtRate(m.mrr) }),
        ])
      );
    }
    return el("div", {}, [
      el("p", { class: "bench-caption", text: caption }),
      el("div", { class: "table-wrap" }, [
        el("table", { class: "bench-table", "aria-label": caption }, [el("thead", {}, [head]), body]),
      ]),
    ]);
  }

  function fmtFpCell(entry) {
    if (!entry || typeof entry.false_positives !== "number") return "n/a";
    return `${fmtInt(entry.false_positives)} / ${fmtInt(entry.num_tasks)} (${fmtRate(entry.false_positive_rate)})`;
  }

  function longNegativeTable(bench, negLong) {
    const lengths = Object.keys(negLong.by_length || {}).sort((a, b) => Number(a) - Number(b));
    const head = el("tr", {}, [
      el("th", { scope: "col", class: "num", text: "Lines / query" }),
      el("th", { scope: "col", class: "num", text: "Queries" }),
      el("th", { scope: "col", class: "num", text: "Median tokens" }),
      el("th", { scope: "col", class: "num", text: "Canonical" }),
      el("th", { scope: "col", class: "num", text: "With Tier 2" }),
      el("th", { scope: "col", class: "num", text: "Single threshold" }),
      el("th", { scope: "col", class: "num", text: "No length norm" }),
    ]);
    const body = el("tbody");
    for (const len of lengths) {
      const row = negLong.by_length[len];
      if (!row) continue;
      const methods = row.methods || {};
      const unnorm = row.unnormalised || {};
      body.appendChild(
        el("tr", {}, [
          el("th", { scope: "row", class: "num", text: fmtInt(Number(len)) }),
          el("td", { class: "num", text: fmtInt(row.windows) }),
          el("td", { class: "num", text: fmtInt(Math.round(row.median_tokens)) }),
          el("td", { class: "num", text: fmtFpCell(methods.hybrid) }),
          el("td", { class: "num", text: fmtFpCell(methods.hybrid_with_clusters) }),
          el("td", { class: "num", text: fmtFpCell(row.single_threshold) }),
          el("td", { class: "num", text: fmtFpCell(unnorm.hybrid) }),
        ])
      );
    }
    const langCount = (negLong.languages || []).length;
    const caption =
      `${fmtInt(negLong.num_tasks)} files across ${fmtInt(langCount)} languages ` +
      `(${fmtInt(negLong.windows)} windowed queries), scored at ` +
      `${bench.confidence_threshold} (canonical) and ${bench.cluster_confidence_threshold} (Tier 2).`;
    return el("div", { class: "bench-long-wrap" }, [
      el("h4", { class: "bench-subhead", text: "Query-length check (negative_long): false positives by window size" }),
      el("p", { class: "bench-caption", text: caption }),
      el("div", { class: "table-wrap" }, [
        el("table", { class: "bench-table", "aria-label": caption }, [el("thead", {}, [head]), body]),
      ]),
    ]);
  }

  function renderBenchmark(bench) {
    const root = document.getElementById("bench-splits");
    clear(root);
    if (!bench || !bench.splits) {
      root.appendChild(el("p", { class: "empty-state", text: "The benchmark was not run for this build." }));
      return;
    }
    const titles = {
      paraphrase: "Paraphrase split: ordinary vocabulary, avoids the cards' trigger words",
      lexical: "Lexical split: shares vocabulary with the cards",
    };
    for (const name of ["paraphrase", "lexical"]) {
      const split = bench.splits[name];
      if (!split) continue;
      const share = split.token_share ? Math.round(split.token_share.mean * 100) : null;
      const caption =
        `${fmtInt(split.num_tasks)} fixtures` +
        (share === null ? "" : `; on average ${share}% of a query's tokens occur in its expected card`);
      const card = el("div", { class: "info-card bench-block" }, [
        el("h3", { text: titles[name] }),
        methodTable(bench, split.methods, caption),
      ]);
      const sources = Object.entries(split.by_source || {});
      if (sources.length > 1) {
        const parts = sources.map(([src, entry]) => {
          const m = entry.methods.hybrid;
          return `${src} (${fmtInt(entry.num_tasks)}): Recall@1 ${fmtRate(m["recall@1"])}, Recall@3 ${fmtRate(m["recall@3"])}`;
        });
        card.appendChild(
          el("p", {
            class: "bench-note",
            text: `Hybrid ranker by fixture source: ${parts.join("; ")}. Only the “independent” fixtures were unseen while the synonym lexicon was written.`,
          })
        );
      }
      root.appendChild(card);
    }

    const neg = bench.splits.negative;
    const negLong = bench.splits.negative_long;
    const box = document.getElementById("bench-abstention");
    clear(box);
    if (!neg && !negLong) return;
    box.classList.remove("hidden");
    if (neg) {
      const canon = neg.methods.hybrid;
      const withClusters = neg.methods.hybrid_with_clusters;
      box.appendChild(el("h3", { text: "Negative split: code where no invariant applies" }));
      const items = [
        `A canonical hit counts as confident at score ≥ ${bench.confidence_threshold}, a Tier 2 cluster hit at score ≥ ${bench.cluster_confidence_threshold}. Both thresholds were chosen on this same negative split, so the rates below are optimistic.`,
        `Confident hit on a negative (false positive): ${fmtInt(canon.false_positives)} of ${fmtInt(canon.num_tasks)} with canonical invariants only, ${fmtInt(withClusters.false_positives)} of ${fmtInt(withClusters.num_tasks)} with Tier 2 clusters included (the CLI default).`,
      ];
      const para = bench.splits.paraphrase;
      if (para && para.methods.hybrid) {
        const m = para.methods.hybrid;
        items.push(
          `The same threshold leaves ${fmtRate(m.answered)} of paraphrase fixtures with a confident answer; ${fmtRate(m["answered_correct@1"])} of them are answered with an expected invariant at rank 1.`
        );
      }
      box.appendChild(el("ul", { class: "bullet-list" }, items.map((t) => el("li", { text: t }))));
    }
    if (negLong) {
      box.appendChild(longNegativeTable(bench, negLong));
    }
  }

  function populateFilters(data) {
    const allItems = [...data.canonical_invariants, ...data.unmapped_clusters];
    const domains = [...new Set(allItems.flatMap((x) => x.domains || []))].sort();
    const patterns = [...new Set(allItems.map((x) => x.structural_pattern).filter(Boolean))].sort();

    const domSel = document.getElementById("filter-domain");
    for (const d of domains) domSel.appendChild(el("option", { value: d, text: d }));
    const patSel = document.getElementById("filter-pattern");
    for (const p of patterns) patSel.appendChild(el("option", { value: p, text: p }));

    setText("cnt-all", fmtInt(allItems.length));
    setText("cnt-t1", fmtInt(data.canonical_invariants.length));
    setText("cnt-t2", fmtInt(data.unmapped_clusters.length));
  }

  function evidenceList(items) {
    const list = el("ul", { class: "bullet-list" });
    for (const ev of items) {
      const parts = [el("strong", { text: `${ev.language} (${ev.source_kind}, ${ev.license}): ` })];
      if (ev.reproduced && ev.expression) {
        parts.push(el("code", { text: ev.expression }));
      } else {
        parts.push(el("em", { class: "not-reproduced", text: "source not reproduced (licence not on the permissive list)" }));
      }
      if (safeHref(ev.permalink)) {
        parts.push(document.createTextNode(" "));
        parts.push(externalLink(ev.permalink, "[source]"));
      }
      list.appendChild(el("li", {}, parts));
    }
    return list;
  }

  function closeDetail() {
    const modal = document.getElementById("detail-modal");
    if (modal.classList.contains("hidden")) return;
    modal.classList.add("hidden");
    document.body.classList.remove("modal-open");
    const back = state.lastFocus;
    state.lastFocus = null;
    if (back && document.contains(back) && typeof back.focus === "function") back.focus();
  }

  function openDetail(item, opener) {
    const body = document.getElementById("modal-body");
    clear(body);

    const isT1 = item.tier === "canonical";
    body.appendChild(
      el("div", { class: "inv-card-top modal-pills" }, [
        el("span", {
          class: `tier-pill ${isT1 ? "t1" : "t2"}`,
          text: isT1 ? "Tier 1 · canonical invariant" : "Tier 2 · open empirical cluster",
        }),
        el("span", { class: "pattern-pill", text: item.structural_pattern || "General" }),
      ])
    );
    body.appendChild(el("h2", { id: "modal-title", class: "modal-title", text: item.name }));
    body.appendChild(el("div", { class: "inv-id", text: item.id }));
    body.appendChild(el("p", { class: "modal-summary", text: item.summary }));

    const section = (title, child) =>
      body.appendChild(el("div", { class: "modal-section" }, [el("h3", { text: title }), child]));

    if (isT1) {
      if (item.formal_sketch) {
        section("Formal sketch", el("pre", { class: "lean-snippet" }, [el("code", { text: item.formal_sketch })]));
      }
      if ((item.when_to_use || []).length) {
        section(
          "When to use (trigger signals)",
          el("div", { class: "tag-row" }, item.when_to_use.map((w) => el("span", { class: "tag", text: w })))
        );
      }
      if ((item.common_exceptions || []).length) {
        section(
          "Common exceptions",
          el("ul", { class: "bullet-list" }, item.common_exceptions.map((e) => el("li", { text: e })))
        );
      }
      if ((item.inductive_helpers || []).length) {
        section(
          "Inductive helpers",
          el("ul", { class: "bullet-list" }, item.inductive_helpers.map((h) => el("li", { text: h })))
        );
      }
      if ((item.lean_templates || []).length) {
        const wrap = el("div");
        for (const tpl of item.lean_templates) {
          wrap.appendChild(
            el("div", { class: "lean-binding" }, [
              el("strong", { text: `${tpl.lean_module}.${tpl.lean_symbol}` }),
              el("span", { class: "lean-binding-meta", text: ` (${tpl.kind}) · ${tpl.import_stmt}` }),
            ])
          );
          if (tpl.snippet) {
            wrap.appendChild(el("pre", { class: "lean-snippet" }, [el("code", { text: tpl.snippet })]));
          }
        }
        section(`Lean 4 bindings (${item.lean_templates.length})`, wrap);
      }
    }

    const evItems = isT1 ? item.evidence || [] : item.samples || [];
    if (evItems.length) {
      section(
        `Mined evidence: ${evItems.length} of ${fmtInt(item.empirical_predicate_count)} linked predicates`,
        evidenceList(evItems)
      );
    }

    state.lastFocus = opener || document.activeElement;
    document.getElementById("detail-modal").classList.remove("hidden");
    document.body.classList.add("modal-open");
    const panel = document.getElementById("modal-panel");
    panel.scrollTop = 0;
    document.getElementById("modal-close").focus();
  }

  // Keep Tab inside the open dialog.
  function trapFocus(e) {
    const modal = document.getElementById("detail-modal");
    if (e.key !== "Tab" || modal.classList.contains("hidden")) return;
    const focusable = [...modal.querySelectorAll("a[href], button:not([disabled]), [tabindex]:not([tabindex='-1'])")];
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (!modal.contains(document.activeElement)) {
      e.preventDefault();
      first.focus();
    } else if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  function renderExplorer() {
    if (!state.data) return;
    const allItems = [...state.data.canonical_invariants, ...state.data.unmapped_clusters];
    const q = state.search.trim().toLowerCase();

    const filtered = allItems.filter((item) => {
      if (state.tier !== "all" && item.tier !== state.tier) return false;
      if (state.domain && !(item.domains || []).includes(state.domain)) return false;
      if (state.pattern && item.structural_pattern !== state.pattern) return false;
      if (q) {
        const hay = [
          item.id,
          item.name,
          item.summary,
          item.structural_pattern || "",
          ...(item.domains || []),
          ...(item.when_to_use || []),
          ...(item.common_exceptions || []),
          ...(item.lean_symbols || []),
        ]
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    setText("explorer-meta", `Showing ${fmtInt(filtered.length)} of ${fmtInt(allItems.length)} entries.`);
    document.getElementById("explorer-empty").classList.toggle("hidden", filtered.length > 0);

    const grid = document.getElementById("explorer-grid");
    clear(grid);
    for (const item of filtered) {
      const isT1 = item.tier === "canonical";
      const card = el("button", { type: "button", class: "inv-card" }, [
        el("div", { class: "inv-card-top" }, [
          el("span", {
            class: `tier-pill ${isT1 ? "t1" : "t2"}`,
            text: isT1 ? "Tier 1 · Lean 4" : "Tier 2 · empirical",
          }),
          el("span", { class: "pattern-pill", text: item.structural_pattern || "General" }),
        ]),
        el("div", { class: "inv-title", text: item.name }),
        el("div", { class: "inv-id", text: item.id }),
        el("div", { class: "inv-summary", text: item.summary }),
        el(
          "div",
          { class: "tag-row" },
          (item.domains || []).slice(0, 4).map((d) => el("span", { class: "tag", text: d }))
        ),
        el("div", { class: "inv-foot" }, [
          el("span", { text: `${fmtInt(item.empirical_predicate_count)} predicates` }),
          el("span", {
            text: isT1 ? `${fmtInt((item.lean_symbols || []).length)} Lean symbols` : "Not formalized",
          }),
        ]),
      ]);
      card.addEventListener("click", () => openDetail(item, card));
      grid.appendChild(card);
    }
  }

  function wireEvents() {
    for (const btn of document.querySelectorAll(".tab-btn")) {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => {
          b.classList.remove("active");
          b.setAttribute("aria-pressed", "false");
        });
        btn.classList.add("active");
        btn.setAttribute("aria-pressed", "true");
        state.tier = btn.dataset.tier;
        renderExplorer();
      });
    }
    document.getElementById("filter-domain").addEventListener("change", (e) => {
      state.domain = e.target.value;
      renderExplorer();
    });
    document.getElementById("filter-pattern").addEventListener("change", (e) => {
      state.pattern = e.target.value;
      renderExplorer();
    });
    document.getElementById("filter-search").addEventListener("input", (e) => {
      state.search = e.target.value;
      renderExplorer();
    });

    document.getElementById("modal-close").addEventListener("click", closeDetail);
    document.getElementById("modal-backdrop").addEventListener("click", closeDetail);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeDetail();
      trapFocus(e);
    });
  }

  function showLoadError(err) {
    const box = document.getElementById("load-error");
    box.textContent =
      "The catalog data (data.json) could not be loaded, so the figures and the explorer on this page are empty. " +
      `Reload the page, or check that data.json was published next to index.html. (${err && err.message ? err.message : err})`;
    box.classList.remove("hidden");
    setText("demo-output", "data.json could not be loaded.");
  }

  async function init() {
    wireEvents();
    const resp = await fetch("./data.json", { cache: "no-cache" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    state.data = data;
    renderOverview(data);
    renderDemo(data.demo);
    renderRoadmap(data);
    populateFilters(data);
    renderExplorer();
    renderBenchmark(data.benchmark);
  }

  init().catch((err) => {
    console.error("Failed to load invariant-db data.json:", err);
    showLoadError(err);
  });
})();
