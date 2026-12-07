(() => {
  "use strict";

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

  function fmtFpCell(entry) {
    if (!entry || typeof entry.false_positives !== "number") return "n/a";
    return `${fmtInt(entry.false_positives)} / ${fmtInt(entry.num_tasks)} (${fmtRate(entry.false_positive_rate)})`;
  }

  function renderCorpusTables(data) {
    const s = data.summary || {};
    const lean = data.lean || {};
    const bench = data.benchmark || {};

    setText("paper-repos", fmtInt(s.repos));
    setText("paper-preds", fmtInt(s.mined_predicates));
    setText("paper-t2", fmtInt(s.unmapped_signal_clusters));
    setText("paper-t1", fmtInt(s.canonical_invariants));
    setText("paper-bindings", fmtInt(s.lean_bindings));
    setText("paper-sorries", fmtInt(lean.sorry_count));
    setText("paper-toolchain", lean.toolchain || "lean4");
    setText(
      "paper-t1-thresh",
      typeof bench.confidence_threshold === "number" ? String(bench.confidence_threshold) : "0.5"
    );
    setText(
      "paper-t2-thresh",
      typeof bench.cluster_confidence_threshold === "number"
        ? String(bench.cluster_confidence_threshold)
        : "0.59"
    );

    const corpusTbl = document.getElementById("paper-tbl-corpus");
    if (corpusTbl) {
      const tbody = corpusTbl.querySelector("tbody");
      clear(tbody);
      const rows = [
        ["Permissive & non-permissive repositories", fmtInt(s.repos), "Manifest repositories mined into repos.parquet"],
        ["Mined predicates", fmtInt(s.mined_predicates), `Extracted across ${fmtInt(s.languages_count)} languages`],
        ["Empirical clusters (total)", fmtInt(s.total_clusters), "HDBSCAN clusters discovered from predicate embeddings"],
        ["Noise-tagged clusters", fmtInt(s.noise_clusters), "Set aside during review; excluded from agent queries"],
        ["Linked clusters", fmtInt(s.linked_clusters), "Promoted into Tier 1 canonical invariants"],
        ["Tier 2 unmapped clusters", fmtInt(s.unmapped_signal_clusters), "Open empirical evidence searchable by CLI/MCP"],
        ["Tier 1 canonical invariants", fmtInt(s.canonical_invariants), "Curated cards with exceptions, helpers & sketches"],
        [
          "Lean 4 checked bindings",
          fmtInt(s.lean_bindings),
          `${fmtInt(lean.source_files)} Lean files, ${fmtInt(lean.domain_modules)} domain modules, ${fmtInt(lean.sorry_count)} sorry`,
        ],
      ];
      for (const [label, count, role] of rows) {
        tbody.appendChild(
          el("tr", {}, [
            el("th", { scope: "row", text: label }),
            el("td", { class: "num", text: count }),
            el("td", { text: role }),
          ])
        );
      }
    }

    const srcTbl = document.getElementById("paper-tbl-sources");
    if (srcTbl) {
      const tbody = srcTbl.querySelector("tbody");
      clear(tbody);
      for (const item of (data.breakdowns && data.breakdowns.by_source_kind) || []) {
        tbody.appendChild(
          el("tr", {}, [
            el("th", { scope: "row", text: item.name }),
            el("td", { class: "num", text: fmtInt(item.count) }),
          ])
        );
      }
    }

    const langTbl = document.getElementById("paper-tbl-langs");
    if (langTbl) {
      const tbody = langTbl.querySelector("tbody");
      clear(tbody);
      for (const item of ((data.breakdowns && data.breakdowns.by_language) || []).slice(0, 10)) {
        tbody.appendChild(
          el("tr", {}, [
            el("th", { scope: "row", text: item.name }),
            el("td", { class: "num", text: fmtInt(item.count) }),
          ])
        );
      }
    }
  }

  function renderBenchmarkTables(bench) {
    const tbl = document.getElementById("paper-tbl-bench");
    if (tbl) {
      const tbody = tbl.querySelector("tbody");
      clear(tbody);
      if (!bench || !bench.splits) {
        tbody.appendChild(el("tr", {}, [el("td", { colspan: "5", text: "No benchmark data in this build." })]));
      } else {
        const methodLabels = {
          keyword_baseline: "Keyword overlap",
          bm25: "BM25 only",
          hybrid: "Hybrid (canonical only)",
          hybrid_with_clusters: "Hybrid + Tier 2 (CLI default)",
          hybrid_lsa: "Hybrid + card-fitted LSA (Python)",
        };
        for (const splitName of ["paraphrase", "lexical"]) {
          const split = bench.splits[splitName];
          if (!split) continue;
          for (const [mKey, mLabel] of Object.entries(methodLabels)) {
            const m = split.methods && split.methods[mKey];
            if (!m) continue;
            const ci = m["recall@1_ci95"] || [null, null];
            tbody.appendChild(
              el("tr", {}, [
                el("th", { scope: "row", text: `${splitName} (${fmtInt(split.num_tasks)}) · ${mLabel}` }),
                el("td", { class: "num", text: `${fmtRate(m["recall@1"])} (${fmtRate(ci[0])}–${fmtRate(ci[1])})` }),
                el("td", { class: "num", text: fmtRate(m["recall@3"]) }),
                el("td", { class: "num", text: fmtRate(m["recall@5"]) }),
                el("td", { class: "num", text: fmtRate(m.mrr) }),
              ])
            );
          }
        }
      }
    }

    const negTbl = document.getElementById("paper-tbl-neg");
    if (negTbl) {
      const tbody = negTbl.querySelector("tbody");
      clear(tbody);
      const neg = bench && bench.splits && bench.splits.negative;
      if (!neg || !neg.methods) {
        tbody.appendChild(
          el("tr", {}, [el("td", { colspan: "5", text: "No negative-split data in this build." })])
        );
      } else {
        const negRows = [
          {
            entry: neg.methods.hybrid,
            label: `negative (${fmtInt(neg.num_tasks)}) · Canonical only (hybrid)`,
            threshold: String(bench.confidence_threshold),
          },
          {
            entry: neg.methods.hybrid_with_clusters,
            label: `negative (${fmtInt(neg.num_tasks)}) · With Tier 2 (CLI default)`,
            threshold: `${bench.confidence_threshold} / ${bench.cluster_confidence_threshold}`,
          },
          {
            entry: neg.single_threshold,
            label: `negative (${fmtInt(neg.num_tasks)}) · With Tier 2 (single-threshold ablation)`,
            threshold: `${bench.confidence_threshold} (both)`,
          },
        ];
        for (const { entry, label, threshold } of negRows) {
          if (!entry) continue;
          const ci = entry.false_positive_rate_ci95 || [null, null];
          const maxScore = typeof entry.max_top_score === "number" ? fmtRate(entry.max_top_score) : "—";
          tbody.appendChild(
            el("tr", {}, [
              el("th", { scope: "row", text: label }),
              el("td", { class: "num", text: threshold }),
              el("td", { class: "num", text: `${fmtRate(entry.false_positive_rate)} (${fmtRate(ci[0])}–${fmtRate(ci[1])})` }),
              el("td", { class: "num", text: `${fmtInt(entry.false_positives)} / ${fmtInt(entry.num_tasks)}` }),
              el("td", { class: "num", text: maxScore }),
            ])
          );
        }
      }
    }

    const longTbl = document.getElementById("paper-tbl-long-neg");
    if (longTbl) {
      const tbody = longTbl.querySelector("tbody");
      clear(tbody);
      const negLong = bench && bench.splits && bench.splits.negative_long;
      if (!negLong || !negLong.by_length) {
        tbody.appendChild(el("tr", {}, [el("td", { colspan: "7", text: "No long-negative data in this build." })]));
      } else {
        const lengths = Object.keys(negLong.by_length).sort((a, b) => Number(a) - Number(b));
        for (const len of lengths) {
          const row = negLong.by_length[len];
          const methods = row.methods || {};
          const unnorm = row.unnormalised || {};
          tbody.appendChild(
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
      }
    }

    const cpTbl = document.getElementById("paper-tbl-cluster-pos");
    if (cpTbl) {
      const tbody = cpTbl.querySelector("tbody");
      clear(tbody);
      const cp = bench && bench.splits && bench.splits.cluster_positive;
      const bySource = cp && cp.by_source;
      if (!bySource) {
        tbody.appendChild(
          el("tr", {}, [el("td", { colspan: "6", text: "No cluster-positive data in this build." })])
        );
      } else {
        for (const srcName of ["from_labels", "mined"]) {
          const src = bySource[srcName];
          if (!src) continue;
          const ci = src["recall@1_ci95"] || [null, null];
          const st = src.single_threshold || {};
          tbody.appendChild(
            el("tr", {}, [
              el("th", { scope: "row", text: srcName }),
              el("td", { class: "num", text: `${fmtInt(src.num_tasks)} (${fmtInt(src.clusters_covered)})` }),
              el("td", { class: "num", text: `${fmtRate(src["recall@1"])} (${fmtRate(ci[0])}–${fmtRate(ci[1])})` }),
              el("td", { class: "num", text: `${fmtRate(src["recall@3"])} / ${fmtRate(src["recall@5"])}` }),
              el("td", { class: "num", text: fmtRate(src.expected_confident) }),
              el("td", { class: "num", text: fmtRate(st.expected_confident) }),
            ])
          );
        }
      }
    }
  }

  function renderSampleRows(data) {
    const tbl = document.getElementById("paper-tbl-samples");
    if (!tbl) return;
    const tbody = tbl.querySelector("tbody");
    clear(tbody);
    const t1 = (data.canonical_invariants || []).slice(0, 3);
    const t2 = (data.unmapped_clusters || []).slice(0, 3);
    for (const item of t1) {
      const note = (item.common_exceptions && item.common_exceptions[0]) || (item.domains || []).join(", ") || "—";
      tbody.appendChild(
        el("tr", {}, [
          el("th", { scope: "row", text: "Tier 1" }),
          el("td", { text: item.structural_pattern || "—" }),
          el("td", { text: item.name }),
          el("td", { class: "num", text: fmtInt(item.empirical_predicate_count) }),
          el("td", { text: note }),
        ])
      );
    }
    for (const item of t2) {
      tbody.appendChild(
        el("tr", {}, [
          el("th", { scope: "row", text: "Tier 2" }),
          el("td", { text: item.structural_pattern || "—" }),
          el("td", { text: item.name }),
          el("td", { class: "num", text: fmtInt(item.empirical_predicate_count) }),
          el("td", { text: (item.domains || []).join(", ") || "general" }),
        ])
      );
    }
  }

  function showLoadError(err) {
    const box = document.getElementById("load-error");
    if (!box) return;
    clear(box);
    box.classList.remove("hidden");
    box.appendChild(el("strong", { text: "Could not load catalog data.json. " }));
    box.appendChild(
      document.createTextNode(
        `Serve this directory over HTTP rather than opening file:// directly (${err.message}).`
      )
    );
  }

  async function init() {
    try {
      const resp = await fetch("./data.json", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      renderCorpusTables(data);
      renderBenchmarkTables(data.benchmark);
      renderSampleRows(data);
    } catch (err) {
      showLoadError(err);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
