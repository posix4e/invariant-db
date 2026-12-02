(() => {
  const state = {
    data: null,
    tier: "all",
    domain: "",
    pattern: "",
    search: "",
  };

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") {
        node.className = v;
      } else if (k === "text") {
        node.textContent = v;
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

  function renderBarChart(containerId, items, valueKey = "count", labelKey = "name", maxValOverride = null) {
    const root = document.getElementById(containerId);
    if (!root) return;
    root.innerHTML = "";
    const maxVal = maxValOverride ?? Math.max(...items.map((x) => x[valueKey]), 1);
    for (const item of items) {
      const val = item[valueKey];
      const pct = Math.max(2, Math.round((val / maxVal) * 100));
      const row = el("div", { class: "bar-row" }, [
        el("span", { class: "bar-label", title: item[labelKey], text: item[labelKey] }),
        el("div", { class: "bar-track" }, [
          el("div", { class: "bar-fill", style: `width: ${pct}%` }),
        ]),
        el("span", {
          class: "bar-val",
          text: typeof val === "number" && val <= 1 && maxVal === 1 ? val.toFixed(4) : val.toLocaleString(),
        }),
      ]);
      root.appendChild(row);
    }
  }

  function renderOverview(data) {
    const s = data.summary;
    const bench = data.benchmark;
    const full = bench.methods.full_hybrid;
    const base = bench.methods.keyword_baseline;

    document.getElementById("kpi-predicates").textContent = s.mined_predicates.toLocaleString();
    document.getElementById("kpi-repos").textContent = `Across ${s.repos} repos & ${s.languages_count} languages`;
    document.getElementById("kpi-concepts").textContent = s.queryable_concepts.toLocaleString();
    document.getElementById("kpi-concepts-sub").textContent = `${s.canonical_invariants} formalized + ${s.unmapped_signal_clusters} open Tier 2`;
    document.getElementById("kpi-bindings").textContent = s.lean_bindings.toLocaleString();
    document.getElementById("kpi-recall").textContent = `${Math.round(full["recall@1"] * 100)}%`;
    document.getElementById("kpi-recall-sub").textContent = `vs. ${Math.round(base["recall@1"] * 100)}% keyword baseline (${bench.num_tasks} tasks)`;

    document.getElementById("svg-preds").textContent = s.mined_predicates.toLocaleString();
    document.getElementById("svg-repos").textContent = `${s.repos} repos · ${s.languages_count} languages`;
    document.getElementById("svg-clusters").textContent = s.total_clusters.toLocaleString();
    document.getElementById("svg-cluster-split").textContent = `${s.linked_clusters + s.unmapped_signal_clusters} signal · ${s.noise_clusters} noise`;
    document.getElementById("svg-unmapped").textContent = s.unmapped_signal_clusters.toLocaleString();
    document.getElementById("svg-linked").textContent = s.linked_clusters.toLocaleString();
    document.getElementById("svg-canon").textContent = s.canonical_invariants.toLocaleString();
    document.getElementById("svg-bindings").textContent = `${s.lean_bindings} CI-verified syms`;

    renderBarChart("chart-source-kind", data.breakdowns.by_source_kind);
    renderBarChart("chart-language", data.breakdowns.by_language);

    const benchRows = [
      { name: "Keyword Baseline · Recall@1", count: base["recall@1"] },
      { name: "Keyword Baseline · MRR", count: base.mrr },
      { name: "Offline Hybrid (BM25+Auto) · R@1", count: bench.methods.offline_hybrid["recall@1"] },
      { name: "Full Hybrid (+LSA-128) · R@1", count: full["recall@1"] },
      { name: "Full Hybrid · Exception Hit@3", count: bench["full_hybrid_exception_hit@3"] },
      { name: "Full Hybrid · Helper Hit@3", count: bench["full_hybrid_helper_hit@3"] },
    ];
    renderBarChart("chart-benchmark", benchRows, "count", "name", 1);
    document.getElementById("bench-subtitle").textContent =
      `Evaluated on ${bench.num_tasks} held-out multi-domain tasks strictly disjoint from data/mined/.`;
  }

  function renderMilestones(milestones) {
    const grid = document.getElementById("milestones-grid");
    grid.innerHTML = "";
    for (const m of milestones) {
      const pct = Math.round((m.closed / Math.max(m.total, 1)) * 100);
      const card = el("div", { class: "milestone-card" }, [
        el("div", { class: "milestone-head" }, [
          el("strong", { text: m.title }),
          el("span", { class: "milestone-badge", text: `${m.closed}/${m.total} Done` }),
        ]),
        el("div", { class: "progress-track" }, [
          el("div", { class: "progress-fill", style: `width: ${pct}%` }),
        ]),
        el("p", { style: "margin:0; font-size:0.85rem; color: var(--muted);", text: m.summary }),
        el("a", {
          href: m.url,
          target: "_blank",
          rel: "noopener noreferrer",
          style: "font-size:0.82rem; margin-top:auto;",
          text: "View GitHub Milestone →",
        }),
      ]);
      grid.appendChild(card);
    }
  }

  function populateFilters(data) {
    const allItems = [...data.canonical_invariants, ...data.unmapped_clusters];
    const domains = [...new Set(allItems.flatMap((x) => x.domains || []))].sort();
    const patterns = [...new Set(allItems.map((x) => x.structural_pattern).filter(Boolean))].sort();

    const domSel = document.getElementById("filter-domain");
    for (const d of domains) {
      domSel.appendChild(el("option", { value: d, text: d }));
    }
    const patSel = document.getElementById("filter-pattern");
    for (const p of patterns) {
      patSel.appendChild(el("option", { value: p, text: p }));
    }

    document.getElementById("cnt-all").textContent = allItems.length;
    document.getElementById("cnt-t1").textContent = data.canonical_invariants.length;
    document.getElementById("cnt-t2").textContent = data.unmapped_clusters.length;
  }

  function openDetail(item) {
    const body = document.getElementById("modal-body");
    body.innerHTML = "";

    const isT1 = item.tier === "canonical";
    body.appendChild(
      el("div", { class: "inv-card-top", style: "margin-bottom:0.4rem;" }, [
        el("span", {
          class: `tier-pill ${isT1 ? "t1" : "t2"}`,
          text: isT1 ? "Tier 1 · Formalized in Lean 4" : "Tier 2 · Open Empirical Cluster",
        }),
        el("span", { class: "pattern-pill", text: item.structural_pattern || "General" }),
      ])
    );
    body.appendChild(el("h2", { id: "modal-title", style: "margin:0.2rem 0;", text: item.name }));
    body.appendChild(el("div", { class: "inv-id", text: item.id }));
    body.appendChild(el("p", { style: "color: var(--muted);", text: item.summary }));

    if (isT1) {
      if (item.formal_sketch) {
        body.appendChild(
          el("div", { class: "modal-section" }, [
            el("h4", { text: "Formal Sketch" }),
            el("pre", { class: "lean-snippet" }, [el("code", { text: item.formal_sketch })]),
          ])
        );
      }

      if ((item.when_to_use || []).length) {
        body.appendChild(
          el("div", { class: "modal-section" }, [
            el("h4", { text: "When to Use (Trigger Signals)" }),
            el(
              "div",
              { class: "tag-row" },
              item.when_to_use.map((w) => el("span", { class: "tag", text: w }))
            ),
          ])
        );
      }

      if ((item.common_exceptions || []).length) {
        body.appendChild(
          el("div", { class: "modal-section" }, [
            el("h4", { text: "Common Exceptions" }),
            el(
              "ul",
              { class: "bullet-list" },
              item.common_exceptions.map((e) => el("li", { text: e }))
            ),
          ])
        );
      }

      if ((item.inductive_helpers || []).length) {
        body.appendChild(
          el("div", { class: "modal-section" }, [
            el("h4", { text: "Inductive Helpers" }),
            el(
              "ul",
              { class: "bullet-list" },
              item.inductive_helpers.map((h) => el("li", { text: h }))
            ),
          ])
        );
      }

      if ((item.lean_templates || []).length) {
        const sec = el("div", { class: "modal-section" }, [
          el("h4", { text: `Verified Lean 4 Bindings (${item.lean_templates.length})` }),
        ]);
        for (const tpl of item.lean_templates) {
          sec.appendChild(
            el("div", { style: "font-size:0.86rem; margin-top:0.5rem;" }, [
              el("strong", { text: `${tpl.lean_module}.${tpl.lean_symbol}` }),
              el("span", { style: "color: var(--subtle);", text: ` (${tpl.kind}) — ${tpl.import_stmt}` }),
            ])
          );
          if (tpl.snippet) {
            sec.appendChild(el("pre", { class: "lean-snippet" }, [el("code", { text: tpl.snippet })]));
          }
        }
        body.appendChild(sec);
      }
    }

    const evItems = isT1 ? item.evidence || [] : item.samples || [];
    if (evItems.length) {
      const sec = el("div", { class: "modal-section" }, [
        el("h4", { text: `Empirical GitHub Evidence (${item.empirical_predicate_count} predicates)` }),
      ]);
      const list = el("ul", { class: "bullet-list" });
      for (const ev of evItems) {
        list.appendChild(
          el("li", {}, [
            el("strong", { text: `${ev.language} (${ev.source_kind}, ${ev.license}): ` }),
            el("code", { text: ev.expression }),
            document.createTextNode(" "),
            el("a", {
              href: ev.permalink,
              target: "_blank",
              rel: "noopener noreferrer",
              text: "[source]",
            }),
          ])
        );
      }
      sec.appendChild(list);
      body.appendChild(sec);
    }

    document.getElementById("detail-modal").classList.remove("hidden");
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

    document.getElementById("explorer-meta").textContent =
      `Showing ${filtered.length} of ${allItems.length} invariant concepts (click any card for details).`;

    const grid = document.getElementById("explorer-grid");
    grid.innerHTML = "";
    for (const item of filtered) {
      const isT1 = item.tier === "canonical";
      const card = el("button", { type: "button", class: "inv-card" }, [
        el("div", { class: "inv-card-top" }, [
          el("span", {
            class: `tier-pill ${isT1 ? "t1" : "t2"}`,
            text: isT1 ? "Tier 1 · Lean 4" : "Tier 2 · Empirical",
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
          el("span", { text: `${item.empirical_predicate_count} predicates` }),
          el("span", {
            text: isT1 ? `${(item.lean_symbols || []).length} Lean syms` : "Candidate for M5+",
          }),
        ]),
      ]);
      card.addEventListener("click", () => openDetail(item));
      grid.appendChild(card);
    }
  }

  function wireEvents() {
    for (const btn of document.querySelectorAll(".tab-btn")) {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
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

    const closeModal = () => document.getElementById("detail-modal").classList.add("hidden");
    document.getElementById("modal-close").addEventListener("click", closeModal);
    document.getElementById("modal-backdrop").addEventListener("click", closeModal);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeModal();
    });
  }

  async function init() {
    wireEvents();
    const resp = await fetch("./data.json");
    const data = await resp.json();
    state.data = data;
    renderOverview(data);
    renderMilestones(data.milestones);
    populateFilters(data);
    renderExplorer();
  }

  init().catch((err) => {
    console.error("Failed to load invariant-db data.json:", err);
  });
})();
