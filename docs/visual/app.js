"use strict";
/* The figures of index.html. Each section below draws one figure from a small table of facts typed in from trellis
   0.5.0 (the module map, figure 13, still shows 0.4.0's modules), so a change to a command, a module or the contract means changing its table here. No libraries. */
{
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = t => String(t).replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
const c = t => `<code>${esc(t)}</code>`;
/* `backticks` in a string become code */
const md = t => esc(t).replace(/`([^`]+)`/g, "<code>$1</code>");
const text = (x, y, t, cls = "", a = "start", fill = "") => `<text x="${x}" y="${y}" class="${cls}" text-anchor="${a}"${fill ? ` style="fill:${fill}"` : ""}>${esc(t)}</text>`;
const rect = (x, y, w, h, fill, r = 7, stroke = "", sw = 1.25, extra = "") => `<rect x="${x}" y="${y}" width="${Math.max(0, w)}" height="${h}" rx="${r}" style="fill:${fill};stroke:${stroke || "none"};stroke-width:${sw}" ${extra}/>`;
let mid = 0;
/* a line through points, ending in an arrowhead */
const arrow = (pts, col = "var(--ink2)", w = 1.5, dash = "") => {
  const id = `a${mid++}`, d = pts.map((p, i) => (i ? "L" : "M") + p.join(" ")).join("");
  return `<marker id="${id}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" markerUnits="userSpaceOnUse" orient="auto"><path d="M0 .5L8 4L0 7.5z" style="fill:${col}"/></marker><path d="${d}" style="fill:none;stroke:${col};stroke-width:${w};stroke-dasharray:${dash || "none"};stroke-linejoin:round" marker-end="url(#${id})"/>`;
};
/* a box in one of the four roles: a tint, an edge in the mark colour, and ink for its text */
const role = z => z ? { fill: `var(--${z}-bg)`, edge: `var(--${z})`, ink: `var(--${z}-ink)` } : { fill: "var(--raise)", edge: "var(--line2)", ink: "var(--ink2)" };
const press = (btns, on) => btns.forEach(b => b.setAttribute("aria-pressed", String(b === on)));
const watch = (svg, draw) => { new ResizeObserver(() => draw()).observe(svg.parentElement); draw(); };
/* clicks, and Enter or Space, on the elements of a drawing that carry `attr` */
const pickable = (el, attr, fn) => {
  el.addEventListener("click", e => { const g = e.target.closest(`[${attr}]`); if (g) fn(g.getAttribute(attr)); });
  el.addEventListener("keydown", e => { const g = e.target.closest(`[${attr}]`); if (g && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); fn(g.getAttribute(attr)); } });
};

/* contents: mark the section being read */
const io = new IntersectionObserver(es => es.forEach(e => {
  if (!e.isIntersecting) return;
  $$("#toc a").forEach(a => a.classList.toggle("on", a.hash === "#" + e.target.id));
  const a = $("#toc a.on"), bar = $(".rail");
  if (a && bar.scrollWidth > bar.clientWidth) bar.scrollTo({ left: a.offsetLeft - bar.clientWidth / 2 + a.offsetWidth / 2 });
}), { rootMargin: "-25% 0px -65% 0px" });
$$("main section").forEach(s => io.observe(s));

/* 1. The run. Each step is placed in the lane that executes it: parent process, worker pool, or snapshot. */
const S = {
  validate: { t: ["Validate", "params"], n: "Validate params", z: "io", where: "parent process",
    what: "Reads the params file and checks it against the model's `Params` class. Extra keys and type mismatches fail validation; nothing is ignored or coerced. Assigns the run ID and confirms the snapshot directory is writable.",
    who: "You declare `Params`; trellis validates it.", fail: "Stops before reading any data. Exit code 1.", disk: "Nothing yet." },
  load: { t: ["Load", "data"], n: "Load data", z: "io", where: "parent process, from sources",
    what: "Loads every dataset declared on `Data` and validates every row against its schema and key. Independent datasets load in parallel. Each comes from its configured source unless overridden by a folder or saved run.",
    who: "You declare `Data` and each dataset; trellis executes the queries.", fail: "Stops the run. Exit code 3 if data is not ready, 4 if a source is unavailable, 5 if validation fails.", disk: "Nothing yet." },
  save: { t: ["Save", "inputs"], n: "Save inputs", z: "saved", where: "to snapshot",
    what: "Writes every loaded dataset to the snapshot along with any dropped rows and shadow diffs, then records `loaded` in `run.json`. When deciding runs in worker processes, this runs on a background thread and finishes before results save. Before any in-parent decision (`workers <= 1`, lone group, or lone `series` chain), trellis waits for the input save first so a parent crash never loses inputs.",
    who: "trellis.", fail: "Stops before saving, rendering, or delivering results.", disk: "`inputs/`, `dropped/`, `shadow/`, and `run.json` (`loaded`)." },
  shared: { t: ["Prepare", "shared"], n: "Prepare shared data", z: "pure", where: "your code, in parent",
    what: "Runs `prepare_shared` once in the parent to precompute data every portfolio uses (such as a score index or joined reference table), then ships the result to each worker once. Optional: without it, `shared` is the run's `Data`.",
    who: "You write `prepare_shared`; trellis calls it.", fail: "Fails the run with exit code 1. Inputs are already saved, so you can fix the code and replay.", disk: "No change; `run.json` remains `loaded`." },
  decide: { t: ["Decide", "portfolios"], n: "Decide each portfolio", z: "pure", where: "your code, in workers",
    what: "Workers process portfolios in parallel. For each portfolio, `prepare_portfolio` builds its input from its own rows, `decide` returns tables, metrics, and any rejection reasons, and trellis validates every table row, key, and finite metric.",
    who: "You write `prepare_portfolio` and `decide`; trellis runs the worker pool and validates outputs.", fail: "An exception, `raise trellis.Reject(...)`, validation failure, or reason rejects only that portfolio; the rest continue (exit 7 if any succeed, exit 5 if none do). A worker that crashes twice fails the run with exit code 1.", disk: "No change; `run.json` remains `loaded`." },
  prepare: { t: ["Prepare", "portfolios"], n: "Prepare each portfolio", z: "pure", where: "your code, in workers",
    what: "Workers run `prepare_portfolio` across all portfolios in parallel, building each portfolio from its own rows. Raising `trellis.Reject(...)` cleanly excludes a portfolio without logging a crash traceback. Because preparation is independent per portfolio, this phase stays parallel even when decisions run in turn.",
    who: "You write `prepare_portfolio`; trellis runs the worker pool.", fail: "A portfolio that fails or raises `trellis.Reject` is rejected and excluded from `plan` and later steps; the rest continue.", disk: "No change; `run.json` remains `loaded`." },
  prepare_opt: { t: ["Prepare", "portfolios"], n: "Prepare portfolios (optional)", z: "pure", where: "your code, workers if defined",
    what: "If `prepare_portfolio` is defined, workers run it in parallel and reject any portfolio that fails or raises `trellis.Reject`. If omitted, trellis skips worker preparation and verifies each ID against the `portfolios` dataset in the parent; `Group.data` provides a sliced `Data` object.",
    who: "Optional `prepare_portfolio` hook; otherwise trellis validates the portfolio list in the parent.", fail: "Portfolios that fail preparation, raise `trellis.Reject`, or are absent from `portfolios` are rejected before `plan` or `decide_group` runs.", disk: "No change; `run.json` remains `loaded`." },
  turn: { t: ["Decide", "in turn"], n: "Decide portfolios in turn", z: "pure", where: "your code, in parent",
    what: "After `prepare_portfolio`, `plan(ready, shared, params)` returns `Plan.series(ordered_ids)` (or `Plan.chains(...)` to run independent sleeve queues in parallel workers). Trellis calls `decide(portfolio, shared, params, *, earlier)` one portfolio at a time, appending accepted rows incrementally into `earlier` before the next starts.",
    who: "You write `plan` and `decide`; trellis runs the series and maintains incremental `earlier`.", fail: "An exception, `Reject`, bad table/metric, or reason rejects that portfolio and leaves it out of `earlier`. If `plan` raises or drops an ID, the run fails with exit code 1.", disk: "No change; the plan tree is recorded in `run.json` in the next step." },
  joint: { t: ["Decide", "together"], n: "Decide all portfolios together", z: "pure", where: "your code, in parent",
    what: "After the input save finishes, trellis calls `decide_group(group, shared, params)` once in the parent with every ready portfolio as one group named `all`. Your hook runs a joint solver, pandas pass, or `group.map_portfolios` / `group.decide_each` fan-out and returns `trellis.Decisions` (or `Results.stacked(...)`).",
    who: "You write `decide_group`; trellis waits for the input save, calls it once, and validates the return.", fail: "A return-level error, `Reject`, or group rejection rejects all portfolios (exit 5). A bad row or metric for one portfolio rejects only that portfolio (exit 7 if others pass).", disk: "No change; `run.json` plan and any `GroupMetrics` are written in the next step." },
  group_fn: { t: ["Plan", "the run"], n: "Build the decision plan", z: "pure", where: "your code, in parent",
    what: "Runs `plan(ready, shared, params)` once in the parent to return a `trellis.Plan` tree (`Plan.groups`, `Plan.waves`, `Plan.chains`, `Plan.series`, `Plan.parallel`, `Plan.group`). Every ready portfolio must appear in exactly one step, with unique group IDs. Trellis walks the tree using a single run-scoped worker pool.",
    who: "You write `plan`; trellis validates the tree and dispatches steps across workers.", fail: "If `plan` raises, omits or duplicates a portfolio, uses an empty group, or returns an invalid tree, the run stops with exit code 1 while keeping its saved inputs.", disk: "No change; the normalized tree is written to `run.json` under `plan` in the save step." },
  decide_grp: { t: ["Decide", "each group"], n: "Decide each group in parallel", z: "pure", where: "your code, in workers",
    what: "Workers call `decide_group(group, shared, params)` for parallel groups concurrently (and solo `decide` leaves in mixed plans). Each `group` carries `.id`, `.portfolio_ids`, `.portfolios`, `.data`, and `.earlier`. Lone groups run in the parent after the input save so `group.map_portfolios` and `group.decide_each` can borrow the worker pool.",
    who: "You write `decide_group`; trellis runs the plan across one pool and validates each return in the worker.", fail: "A group error, `Reject`, or infeasible solve rejects only that group while other groups continue (exit 7, or exit 5 if none pass). On a worker crash, in-flight tasks retry once alone (unfusing chains); a second death fails the run with `WorkerDiedError` (exit 1).", disk: "No change; `run.json` remains `loaded`." },
  results: { t: ["Save", "results"], n: "Save results", z: "saved", where: "to snapshot",
    what: "Waits for the background input save if still running, writes validated stacked result tables with `portfolio_id` first, writes portfolio statuses, reasons, and metrics (plus `groups.parquet` and `group_metrics.parquet` when the plan contains any group), and updates `run.json` to `decided`.",
    who: "You declare `Results`, `Metrics`, and optional `GroupMetrics`; trellis writes them.", fail: "The run remains `loaded` and can be replayed.", disk: "`results/`, `portfolios.parquet`, `reasons.parquet`, `metrics.parquet`, plus `groups.parquet` and `group_metrics.parquet` when groups ran, and `run.json` (`decided`)." },
  render: { t: ["Render", "outputs"], n: "Render outputs", z: "pure", where: "your code, to snapshot",
    what: "Calls each output function with the saved run and writes the returned file (table, Excel workbook, message, or JSON) into the snapshot. Nothing leaves the machine yet.",
    who: "You write each output function in `outputs.py`; trellis invokes them and writes the files.", fail: "Marks that output `failed` and continues rendering the rest. Exit code 6.", disk: "`outputs/` and `outputs/status.json`." },
  deliver: { t: ["Deliver", "outputs"], n: "Deliver outputs", z: "io", where: "to destinations",
    what: "Pushes each rendered file to the destination configured by the active environment (database table, file share, or HTTP endpoint). Only `trellis run` delivers; runs started from Python (such as `main.py`) stop after rendering.",
    who: "trellis, using the destinations defined in the environments file.", fail: "Marks that output `failed` (exit 6). Run `trellis publish` later to retry delivery.", disk: "Updates `outputs/status.json` as each output completes." },
};
const FLOW = {
  par: ["validate", "load", "save", "shared", "decide", "results", "render", "deliver"],
  turn: ["validate", "load", "save", "shared", "prepare", "turn", "results", "render", "deliver"],
  joint: ["validate", "load", "save", "shared", "prepare_opt", "joint", "results", "render", "deliver"],
  group: ["validate", "load", "save", "shared", "prepare_opt", "group_fn", "decide_grp", "results", "render", "deliver"],
};
let rmode = "par", cur = "validate", upto = 99, playing = 0;
const steps = () => FLOW[rmode], at = k => steps().indexOf(k);
const runsvg = $("#runfig svg");
const num = (x, y, i) => `<circle cx="${x}" cy="${y}" r="9" style="fill:var(--ink)"/><text x="${x}" y="${y + 3.7}" text-anchor="middle" style="fill:var(--bg);font-size:10.5px;font-weight:600">${i + 1}</text>`;
function drawRun() {
  const W = runsvg.parentElement.clientWidth - 40, op = k => (at(k) <= upto ? 1 : .25);
  let o = "";
  const group = (k, body) => `<g data-k="${k}" role="button" tabindex="0" aria-label="Step ${at(k) + 1}: ${S[k].n}" aria-pressed="${k === cur}" opacity="${op(k)}">${body}</g>`;
  const ring = (k, x, y, w, h) => (k === cur ? rect(x - 4, y - 4, w + 8, h + 8, "none", 10, "var(--ink)", 2) : "");
  const station = (k, x, y, w, h) => {
    const z = role(S[k].z), [a, b] = S[k].t;
    return group(k, ring(k, x, y, w, h) + rect(x, y, w, h, z.fill, 7, z.edge) + text(x + w / 2, y + h / 2 - 2, a, "h", "middle") + text(x + w / 2, y + h / 2 + 14, b, "", "middle", "var(--ink2)") + num(x + 1, y + 1, at(k)));
  };
  if (W >= 740) {
    /* four stations, a gap where the work leaves the parent, three stations */
    const H = 440, pad = W < 880 ? 6 : 10, g = W < 880 ? 8 : 14, M = W < 880 ? 174 : Math.round(W * .24), sw = (W - 2 * pad - M - 7 * g) / 7, sh = 46;
    const ly = 60, py = ly + 38, wl = 180, wy = wl + 12, bh = 118, sl = 342, fy = sl + 12, mx = pad + 4 * (sw + g), named = W >= 880;
    const X = { validate: pad, load: pad + sw + g, save: pad + 2 * (sw + g), shared: pad + 3 * (sw + g), results: mx + M + g, render: mx + M + sw + 2 * g, deliver: mx + M + 2 * sw + 3 * g };
    const cx = k => X[k] + sw / 2;
    runsvg.setAttribute("height", H);
    const lane = (y, h, z, title) => rect(0, y, W, h, `var(--${z}-bg)`, 9).replace("style=\"", "style=\"opacity:.55;") + text(12, y + 21, title, "h", "start", `var(--${z}-ink)`);
    o += lane(ly, 100, "io", "Parent process") + lane(wl, 142, "pure", "Worker processes") + lane(sl, 94, "saved", "Snapshot");
    const wsub = rmode === "group" ? "Prepare each portfolio, decide each group." : rmode === "joint" ? "Prepare if defined. Decide runs in parent." : "Many portfolios at once.";
    o += text(12, wl + 40, wsub, "s") + text(12, wl + 57, "No files, no connections.", "s") + text(12, sl + 40, "snapshots/RUN_ID/", "m", "start", "var(--mute)");
    /* outside the process */
    const ob = (x, w, a, b) => rect(x, 1, w, 42, "var(--raise)", 7, "var(--io)", 1.25, 'stroke-dasharray="4 3"') + text(x + 12, 18, a, "h") + text(x + 12, 34, b, "s");
    const sxw = Math.max(2.5 * sw + g, 216), dxw = Math.max(1.7 * sw + g, 186);
    o += ob(pad, sxw, "Sources", "databases, files, HTTP APIs") + ob(W - pad - dxw, dxw, "Destinations", "tables, files, HTTP");
    if (W > 900) o += text((pad + sxw + W - pad - dxw) / 2, 26, "named by the model, configured per environment", "s", "middle");
    const seg = (k, pts, col, w = 1.5, dash = "") => `<g opacity="${op(k)}">${arrow(pts, col, w, dash)}</g>`;
    const next = (a, b, x1 = X[a] + sw + 2, x2 = X[b] - 3) => seg(b, [[x1, py + sh / 2], [x2, py + sh / 2]]);
    o += seg("load", [[cx("load"), 44], [cx("load"), py - 2]], "var(--io)") + next("validate", "load") + next("load", "save") + next("save", "shared") + next("results", "render") + next("render", "deliver");
    o += seg("save", [[cx("save"), py + sh + 1], [cx("save"), fy - 2]], "var(--saved-ink)");
    /* the workers */
    const mark = (ok, gx, y) => ok ? `<path d="M${gx - 5} ${y}l3.5 4l7 -8.5" style="fill:none;stroke:var(--pure);stroke-width:2"/>` : `<path d="M${gx - 4} ${y - 4}l8 8m0 -8l-8 8" style="stroke:var(--bad);stroke-width:2"/>`;
    const dot = (x, y, bad) => `<circle cx="${x}" cy="${y}" r="5" style="fill:var(--${bad ? "bad" : "pure"});stroke:var(--raise);stroke-width:2"/>`;
    const bx = X.shared, full = X.results + sw * .38 - bx, ty = py - 24, th = sh + 34, cy = py + sh / 2, big = M >= 200;
    const cols = [.36, .58, .79].map(f => bx + full * f);
    if (rmode === "par") {
      const ux = cx("results") - sw * .24;
      let wb = ring("decide", bx, wy, full, bh) + rect(bx, wy, full, bh, "var(--raise)", 8, "var(--pure)");
      o += seg("decide", [[cx("shared"), py + sh + 1], [cx("shared"), wy - 2]], "var(--pure)") + (named ? `<g opacity="${op("decide")}">${text(cx("shared") + 8, wl - 6, "the data, once", "s")}</g>` : "");
      ["prepare", "decide", "check"].forEach((t, i) => { wb += text(cols[i], wy + 21, t, "", "middle", "var(--ink2)"); });
      [["P1", 1], ["P2", 1], ["P3", 0], ["P4", 1]].forEach(([p, ok], r) => {
        const y = wy + 42 + r * 20;
        wb += text(bx + 22, y + 4, p, "m") + `<path d="M${cols[0]} ${y}H${cols[2]}" style="stroke:var(--${ok ? "pure" : "bad"});stroke-width:2"/>` + cols.map((x, k) => dot(x, y, !ok && k === 2)).join("") + mark(ok, bx + full * .93, y);
      });
      o += seg("results", [[ux, wy - 1], [ux, py + sh + 3]], "var(--pure)") + (named ? `<g opacity="${op("results")}">${text(ux - 8, wl - 6, "results", "s", "end")}</g>` : "");
      o += group("decide", wb + num(bx + 1, wy + 1, at("decide")));
    } else if (rmode === "turn") {
      const bw = full * .5, up = (Math.max(mx, cols[0] + 16) + bx + bw) / 2;
      let wb = ring("prepare", bx, wy, bw, bh) + rect(bx, wy, bw, bh, "var(--raise)", 8, "var(--pure)");
      o += seg("prepare", [[cx("shared"), py + sh + 1], [cx("shared"), wy - 2]], "var(--pure)") + (named ? `<g opacity="${op("prepare")}">${text(cx("shared") + 8, wl - 6, "the data, once", "s")}</g>` : "");
      wb += text(cols[0], wy + 21, "prepare", "", "middle", "var(--ink2)");
      ["P1", "P2", "P3", "P4"].forEach((p, r) => { const y = wy + 42 + r * 20; wb += text(bx + 22, y + 4, p, "m") + `<path d="M${bx + 46} ${y}H${cols[0]}" style="stroke:var(--pure);stroke-width:2"/>` + dot(cols[0], y) + mark(1, bx + bw - 22, y); });
      o += seg("turn", [[up, wy - 1], [up, ty + th + 3]], "var(--pure)") + (named ? `<g opacity="${op("turn")}">${text(up + 8, wl - 6, "prepared portfolios", "s")}</g>` : "");
      const ids = [["P2", 1], ["P3", 0], ["P4", 1], ["P1", 1]], cwid = big ? 40 : 28, aw = (M - 16 - 4 * cwid) / 3, x0 = mx + 8;
      let tb = ring("turn", mx, ty, M, th) + rect(mx, ty, M, th, "var(--raise)", 8, "var(--pure)") + text(mx + M / 2, ty + 20, "Decide in turn", "h", "middle");
      ids.forEach(([p, ok], i) => {
        const x = x0 + i * (cwid + aw), y = cy - 2;
        tb += rect(x, y - 11, cwid, 22, ok ? "var(--pure-bg)" : "var(--bad-bg)", 5) + text(x + (big ? 13 : cwid / 2), y + 4, p, "m", "middle") + (big ? mark(ok, x + cwid - 11, y) : "");
        if (i < 3) tb += arrow([[x + cwid + 3, y], [x + cwid + aw - 3, y]], "var(--ink2)", 1.25);
      });
      tb += text(mx + M / 2, ty + th - 8, big ? "one at a time, in the model's order" : "one at a time", "s", "middle");
      o += group("turn", tb + num(mx + 1, ty + 1, at("turn"))) + next("turn", "results", mx + M + 2);
      o += group("prepare", wb + num(bx + 1, wy + 1, at("prepare")));
    } else if (rmode === "joint") {
      const bw = full * .48, px = bx + bw * .56, up = mx + M * .22;
      let wb = ring("prepare_opt", bx, wy, bw, bh) + rect(bx, wy, bw, bh, "var(--raise)", 8, "var(--pure)", 1.25, 'stroke-dasharray="4 3"');
      o += seg("prepare_opt", [[cx("shared"), py + sh + 1], [cx("shared"), wy - 2]], "var(--pure)", 1.5, "4 3");
      wb += text(bx + bw / 2, wy + 20, "prepare (optional)", "s", "middle");
      [["P1", 1], ["P2", 1], ["P3", 1], ["P4", 1]].forEach(([p, ok], r) => { const y = wy + 40 + r * 20; wb += text(bx + 18, y + 4, p, "m") + `<path d="M${bx + 42} ${y}H${px}" style="stroke:var(--pure);stroke-width:2"/>` + dot(px, y) + mark(ok, bx + bw - 18, y); });
      o += seg("joint", [[up, wy - 1], [up, ty + th + 3]], "var(--pure)", 1.5, "4 3") + (named ? `<g opacity="${op("joint")}">${text(up + 8, wl - 6, "ready portfolios", "s")}</g>` : "");
      /* parent box: one coupled solve over all ready portfolios */
      const cwid = big ? 38 : 30, gap4 = (M - 24 - 4 * cwid) / 3, x0 = mx + 12, byi = cy - 17;
      let jb = ring("joint", mx, ty, M, th) + rect(mx, ty, M, th, "var(--raise)", 8, "var(--pure)") + text(mx + M / 2, ty + 18, "Decide together", "h", "middle");
      jb += rect(mx + 7, byi, M - 14, 26, "var(--pure-bg)", 6, "var(--pure)", 1);
      ["P1", "P2", "P3", "P4"].forEach((p, i) => {
        const x = x0 + i * (cwid + gap4);
        jb += rect(x, byi + 3, cwid, 20, "var(--raise)", 4, "var(--pure)", 1) + text(x + cwid / 2, byi + 17, p, "m", "middle");
      });
      jb += text(mx + M / 2, ty + th - 6, big ? "one call, after the data save" : "one call, as one group", "s", "middle");
      o += group("joint", jb + num(mx + 1, ty + 1, at("joint"))) + next("joint", "results", mx + M + 2);
      o += group("prepare_opt", wb + num(bx + 1, wy + 1, at("prepare_opt")));
    } else {
      /* in groups: optional parallel prep in workers -> parent runs `plan` -> parallel per-group `decide_group` in workers */
      const wg = W < 880 ? 10 : 14, bw1 = Math.round(full * .38), rx = bx + bw1 + wg, bw2 = full - bw1 - wg;
      const px = bx + bw1 * .62, up1 = Math.min(bx + bw1 - 16, mx + M * .24), dn = Math.max(rx + 24, mx + M * .62), ux = cx("results") - sw * .24;
      let wb1 = ring("prepare_opt", bx, wy, bw1, bh) + rect(bx, wy, bw1, bh, "var(--raise)", 8, "var(--pure)", 1.25, 'stroke-dasharray="4 3"');
      o += seg("prepare_opt", [[cx("shared"), py + sh + 1], [cx("shared"), wy - 2]], "var(--pure)", 1.5, "4 3");
      wb1 += text(bx + bw1 / 2, wy + 20, bw1 < 120 ? "prepare" : "prepare (optional)", "s", "middle");
      ["P1", "P2", "P3", "P4"].forEach((p, r) => { const y = wy + 40 + r * 20; wb1 += text(bx + 14, y + 4, p, "m") + `<path d="M${bx + 36} ${y}H${px}" style="stroke:var(--pure);stroke-width:2"/>` + dot(px, y) + mark(1, bx + bw1 - 16, y); });
      o += seg("group_fn", [[up1, wy - 1], [up1, ty + th + 3]], "var(--pure)", 1.5, "4 3");
      /* parent middle box: `plan` tree */
      const gw = (M - 24) / 2, gyi = cy - 15;
      let gb = ring("group_fn", mx, ty, M, th) + rect(mx, ty, M, th, "var(--raise)", 8, "var(--pure)") + text(mx + M / 2, ty + 18, "Plan the run", "h", "middle");
      gb += rect(mx + 8, gyi, gw, 24, "var(--pure-bg)", 5, "var(--pure)", 1) + text(mx + 8 + gw / 2, gyi + 16, big ? "S1: P1, P2" : "S1", "m", "middle");
      gb += rect(mx + 16 + gw, gyi, gw, 24, "var(--pure-bg)", 5, "var(--pure)", 1) + text(mx + 16 + gw + gw / 2, gyi + 16, big ? "S2: P3, P4" : "S2", "m", "middle");
      gb += text(mx + M / 2, ty + th - 6, big ? "plan() builds Plan tree" : "plan() tree", "s", "middle");
      o += group("group_fn", gb + num(mx + 1, ty + 1, at("group_fn")));
      o += seg("decide_grp", [[dn, ty + th + 1], [dn, wy - 2]], "var(--pure)") + (named && dn - up1 > 58 ? `<g opacity="${op("decide_grp")}">${text(dn - 8, wl - 6, "groups", "s", "end")}</g>` : "");
      /* right worker box: parallel groups */
      const c1 = rx + bw2 * .48, c2 = rx + bw2 * .74;
      let wb2 = ring("decide_grp", rx, wy, bw2, bh) + rect(rx, wy, bw2, bh, "var(--raise)", 8, "var(--pure)");
      wb2 += text(c1, wy + 20, "decide", "s", "middle") + text(c2, wy + 20, "check", "s", "middle");
      [["S1", "P1, P2", 1], ["S2", "P3, P4", 0]].forEach(([gid, mem, ok], r) => {
        const y = wy + 52 + r * 40;
        wb2 += text(rx + 12, y - 3, gid, "m h") + text(rx + 12, y + 12, bw2 >= 180 ? mem : "", "s")
          + `<path d="M${c1} ${y + 2}H${c2}" style="stroke:var(--${ok ? "pure" : "bad"});stroke-width:2"/>` + dot(c1, y + 2, !ok) + dot(c2, y + 2, !ok) + mark(ok, rx + bw2 - 16, y + 2);
      });
      o += seg("results", [[ux, wy - 1], [ux, py + sh + 3]], "var(--pure)") + (named ? `<g opacity="${op("results")}">${text(ux - 8, wl - 6, "results", "s", "end")}</g>` : "");
      o += group("prepare_opt", wb1 + num(bx + 1, wy + 1, at("prepare_opt"))) + group("decide_grp", wb2 + num(rx + 1, wy + 1, at("decide_grp")));
    }
    const dx = cx("results") + sw * .24, fw = sw + g - (W < 880 ? 2 : 8);
    o += seg("results", [[dx, py + sh + 1], [dx, fy - 2]], "var(--saved-ink)") + seg("render", [[cx("render"), py + sh + 1], [cx("render"), fy - 2]], "var(--saved-ink)");
    o += seg("deliver", [[cx("render") + fw / 2, fy + 35], [cx("deliver"), fy + 35], [cx("deliver"), py + sh + 3]], "var(--io)") + seg("deliver", [[cx("deliver"), py - 1], [cx("deliver"), 46]], "var(--io)");
    const resSub = rmode === "joint" || rmode === "group" ? "+ groups" : "run.json";
    const file = (k, a, b, st) => `<g opacity="${op(k)}">${rect(cx(k) - fw / 2, fy, fw, 70, "var(--raise)", 6, "var(--saved)")}${text(cx(k), fy + 21, a, "m h", "middle")}${text(cx(k), fy + 38, b, "m", "middle", "var(--ink2)")}${text(cx(k), fy + 57, (sw < 92 ? "" : "state: ") + st, "s", "middle", "var(--saved-ink)")}</g>`;
    o += file("save", "inputs/", "run.json", "loaded") + file("results", "results/", resSub, "decided") + file("render", "outputs/", "status.json", "rendered");
    ["validate", "load", "save", "shared", "results", "render", "deliver"].forEach(k => { o += station(k, X[k], py, sw, sh); });
  } else {
    const rh = 58, n = steps().length, sw = 128;
    runsvg.setAttribute("height", n * rh);
    o += `<path d="M${10 + sw / 2} 20V${n * rh - 30}" style="stroke:var(--line2);stroke-width:1.5"/>`;
    steps().forEach((k, i) => { o += station(k, 10, 6 + i * rh, sw, 44) + `<g opacity="${op(k)}">${text(sw + 24, 6 + i * rh + 27, S[k].where, "s")}</g>`; });
  }
  runsvg.innerHTML = o;
}
function detail() {
  const s = S[cur], i = at(cur), n = steps().length;
  $("#runtitle").textContent = `Step ${i + 1} of ${n}: ${s.n}`;
  $("#runcap").innerHTML = `<dl class="steps">${[["What happens", s.what], ["Owner", s.who], ["On failure", s.fail], ["Written to disk", s.disk]].map(([h, p]) => `<div><dt>${h}</dt><dd>${md(p)}</dd></div>`).join("")}</dl>`;
  $("#prev").disabled = i === 0; $("#next").disabled = i === n - 1;
}
const pick = k => { clearTimeout(playing); cur = k; upto = 99; drawRun(); detail(); };
const move = d => pick(steps()[Math.max(0, Math.min(steps().length - 1, at(cur) + d))]);
pickable(runsvg, "data-k", k => { pick(k); const el = runsvg.querySelector(`[data-k="${k}"]`); if (document.activeElement !== document.body && el) el.focus({ preventScroll: true }); });
const RBTNS = { par: "#rp", turn: "#rt", joint: "#rj", group: "#rg" };
const RFOCUS = { par: "decide", turn: "turn", joint: "joint", group: "decide_grp" };
const mode = m => { rmode = m; press(Object.values(RBTNS).map(s => $(s)), $(RBTNS[m])); pick(RFOCUS[m]); };
Object.entries(RBTNS).forEach(([m, s]) => { $(s).onclick = () => mode(m); });
$("#prev").onclick = () => move(-1);
$("#next").onclick = () => move(1);
$("#play").onclick = () => {
  clearTimeout(playing);
  const go = i => { cur = steps()[i]; upto = i; drawRun(); detail(); if (i < steps().length - 1) playing = setTimeout(() => go(i + 1), 1700); else upto = 99; };
  go(0);
};
watch(runsvg, drawRun); detail();

/* 2. the model */
$("#dcode").textContent = `class Params(trellis.Params):
    top: Annotated[int, Field(ge=1)] = 3
    min_score: Annotated[float, Field(ge=0)] = 0.0

def decide(portfolio, shared, params) -> Results:
    eligible = portfolio.candidates[
        portfolio.candidates["score"]
        >= params.min_score]
    if eligible.empty:
        return Results(reasons=["no item scores "
            f"at least {params.min_score}"])
    chosen = eligible.sort_values(
        ["score", "item_id"],
        ascending=[False, True]).head(params.top)
    amounts = (portfolio.budget * chosen["score"]
               / chosen["score"].sum())
    targets = pd.DataFrame({
        "item_id": chosen["item_id"],
        "amount": amounts})
    return Results(targets=targets, metrics=Metrics(
        items=len(targets),
        allocated=float(amounts.sum())))`;
const SCORE = { A: 4, B: 3, C: 2, D: 1, E: 1 }, PORT = [["P1", 1000, "ABCD"], ["P2", 500, "BE"]];
function lab() {
  const top = +$("#top").value, min = +$("#min").value, brk = $("#brk").checked;
  $("#topo").textContent = top; $("#mino").textContent = min.toFixed(1);
  let ok = 0;
  $("#lab").innerHTML = PORT.map(([id, budget, items]) => {
    const err = brk && id === "P2", all = [...items].map(k => ({ k, s: SCORE[k] }));
    const chosen = err ? [] : all.filter(x => x.s >= min).sort((a, b) => b.s - a.s || (a.k < b.k ? -1 : 1)).slice(0, top), sum = chosen.reduce((t, x) => t + x.s, 0);
    const rej = !chosen.length; if (!rej) ok++;
    const why = err ? "Reason: KeyError: 'score', at models/income/model.py:89 in decide" : rej ? `Reason: no item scores at least ${min.toFixed(1)}` : `Metrics: items ${chosen.length}.0, allocated ${budget}.0`;
    return `<div class="pf${rej ? " rej" : ""}"><header><h3>${id}<small>budget ${budget.toLocaleString("en")}</small></h3><span class="tag ${rej ? "bad" : "pure"}">${rej ? "rejected" : "accepted"}</span></header>
<div class="it hd"><span>item</span><span></span><span>score</span><span>target</span></div>${all.map(x => { const on = chosen.includes(x); return `<div class="it${on ? " in" : ""}"><span>${x.k}</span><span>${x.s}</span><span class="bar"><b style="width:${x.s / 5 * 100}%"></b>${min ? `<u style="left:calc(${min / 5 * 100}% - 1px)"></u>` : ""}</span><span>${on ? (budget * x.s / sum).toFixed(1) : ""}</span></div>`; }).join("")}<p class="why">${esc(why)}</p></div>`;
  }).join("");
  $("#labsum").innerHTML = `Bars show each item's score${min ? "; the vertical line marks <code>min_score</code>" : ""}. Highlighted bars share the budget and become rows in <code>targets</code>. ${ok === 2 ? "Both portfolios are accepted (exit code 0)." : ok ? "One portfolio is rejected while the other finishes normally (exit code 7)." : "Both portfolios are rejected, each with its own reason. Zero accepted portfolios exits with code 5."}`;
}
["top", "min", "brk"].forEach(id => $("#" + id).addEventListener("input", lab)); lab();
const CON = [
  ["Declarations"],
  ["Params", 1, "Model parameters. Unknown keys and wrong types fail validation. Params never control which datasets load.", "Once, before loading", "parent"],
  ["Data", 1, "Datasets the model reads and how column dependencies flow between them. A `portfolios` dataset lists the portfolios the model manages.", "Once, during load", "parent"],
  ["Results", 1, "Tables a decision returns, each with a row schema and primary key. Row schemas omit `portfolio_id`: trellis adds it when stacking per-portfolio tables, or validates it on `Results.stacked(...)` frames.", "Per decision", "worker or parent"],
  ["Metrics", 0, "Per-portfolio scalar numbers reported by a decision and compared across sweeps.", "Per decision", "worker or parent"],
  ["GroupMetrics", 0, "Per-group scalar numbers on `decide_group` models. Fields may be `float | None`, omitting `None` when a solve is infeasible.", "Per group", "worker or parent"],
  ["Outputs", 0, "Pure render functions paired with named delivery destinations.", "After snapshot save", "parent"],
  ["Meta", 0, "Operational metadata (owner, SLA, schedules, compute profile) exported by `trellis manifest`.", "Build / deploy", "parent"],
  ["Hooks (in execution order)"],
  ["prepare_shared", 0, "Precomputes data shared across portfolios. Return value must be picklable so it can be sent to workers.", "Once per run", "parent"],
  ["prepare_portfolio", 0, "Builds one portfolio's input from its own rows, always in parallel when defined. May `raise trellis.Reject(...)` to exclude a portfolio cleanly without a traceback. Omit it on a `decide_group` model to read `group.data` directly.", "Once per portfolio", "worker"],
  ["plan", 0, "Returns a `trellis.Plan` tree (`series`, `parallel`, `group`, `groups`, `waves`, `chains`) from `ready: Group[Data, Portfolio]`. Required when exporting both `decide` and `decide_group`.", "Once, after prepare", "parent"],
  ["decide", 0, "Returns one portfolio's `Results`. Accepts optional keyword-only `*, earlier: trellis.Tables` when ordered by `plan`. Required unless `decide_group` is defined.", "Once per solo portfolio", "worker (or parent in series)"],
  ["decide_group", 0, "Decides a group via `decide_group(group: Group[Data, Portfolio], shared, params) -> Decisions`. Reads `group.portfolios`, `group.data`, and `group.earlier`, and may call `group.map_portfolios` / `group.decide_each`.", "Once per group", "worker per group, or parent"],
];
$("#contract tbody").innerHTML = CON.map(r => r.length === 1 ? `<tr class="grp"><td colspan="4">${r[0]}</td></tr>` : `<tr><td data-l="Name"><span>${c(r[0])}${r[1] ? "" : ` <span class="tag">optional</span>`}</span></td><td data-l="Purpose"><span>${md(r[2])}</span></td><td data-l="When called"><span>${r[3]}</span></td><td data-l="Process"><span>${r[4]}</span></td></tr>`).join("");

/* 3. the loading graph. Two `Data` classes: the skeleton's, with its fixture's ids as the values a warehouse run would
   bind, and a larger made-up one that shows batches, a union and a function. `at` is a node's [column, row]. */
const D = "2026-10-16";
const GM = {
  skel: { rows: 1, cols: 3, order: ["portfolios", "positions", "scores"], ds: {
    portfolios: { at: [0, 0], line: "portfolios = PORTFOLIOS", calls: "1 call", got: "2 rows", edges: [],
      decl: ["datasets/portfolios.py", 'PORTFOLIOS = Dataset("portfolios", Managed,\n    source="warehouse",\n    query=SQL / "portfolios.sql",\n    key=("portfolio_id",))'],
      sql: ["datasets/sql/portfolios.sql", "SELECT p.portfolio_id, p.budget\nFROM   contoso.portfolios p\nWHERE  p.open_date <= [[%(as_of_date)s]]\n  AND  (p.close_date IS NULL\n        OR p.close_date > [[%(as_of_date)s]])"],
      what: "`portfolios` lists every portfolio the model manages along with its budget. Because no explicit portfolio IDs were passed to this run, `portfolios` loads first and every other dataset waits for it. When explicit IDs are passed, `portfolios` loads in parallel with the others and filters to those IDs.",
      binds: [["as_of_date", D]], fail: "Zero rows means upstream data has not landed yet. The run exits with code 3 so a scheduler can wait and retry.", rec: "2 rows (`P1` and `P2`). Both enter the run." },
    positions: { at: [1, 0], line: "positions = POSITIONS", calls: "1 call", got: "6 rows", edges: [["portfolios", "portfolios", 1]],
      decl: ["datasets/positions.py", 'POSITIONS = Dataset("positions", Position,\n    source="warehouse",\n    query=SQL / "positions.sql",\n    key=("portfolio_id", "item_id"),\n    [[per="portfolio_id"]])'],
      sql: ["datasets/sql/positions.sql", "SELECT p.portfolio_id, p.item_id, p.amount\nFROM   contoso.positions p\nWHERE  p.portfolio_id IN (SELECT id FROM\n         OPENJSON([[%(portfolios)s]])\n         WITH (id VARCHAR(64) '$'))\n  AND  p.as_of_date = %(as_of_date)s"],
      what: "`positions` sets `per=\"portfolio_id\"`, so its query receives portfolio IDs in batches sized to the source's `batch_size`. Each batch runs in one read-only transaction shared across all per-portfolio datasets on that source, giving each portfolio a consistent snapshot. Hooks later see only their own portfolio's rows.",
      binds: [["portfolios", '["P1", "P2"]'], ["as_of_date", D]], fail: "Duplicate keys across batches fail the load and prompt you to check whether the query filters on the batch IDs.", rec: "6 rows: 4 for `P1`, 2 for `P2`." },
    scores: { at: [2, 0], line: 'scores = SCORES.given(\n    [[item_ids]]=positions["item_id"])', calls: "1 call", got: "5 rows", edges: [["positions", "item_ids"]],
      decl: ["datasets/scores.py", 'SCORES = Dataset("scores", Score,\n    source="warehouse",\n    query=SQL / "scores.sql",\n    key=("item_id",),\n    needs={"[[item_ids]]": list[str]})'],
      sql: ["datasets/sql/scores.sql", "SELECT s.item_id, s.score\nFROM   contoso.item_scores s\nWHERE  s.item_id IN (SELECT id FROM\n         OPENJSON(%([[item_ids]])s)\n         WITH (id VARCHAR(64) '$'))\n  AND  s.as_of_date = %(as_of_date)s"],
      what: "`scores` declares `item_ids`, and `Data` feeds it from `positions[\"item_id\"]` (distinct non-null values in order of first appearance). The query starts once `positions` lands, fetching scores only for held items. A contract test fails if the SQL binds any parameter name not declared on the dataset.",
      binds: [["item_ids", '["A", "B", "C", "D", "E"]'], ["as_of_date", D]], fail: "An empty ID list skips the query and returns an empty frame. Rows violating the schema (such as a non-positive score) fail the load with exit code 5 and list the offending rows.", rec: "5 rows, one per held item." },
  } },
  big: { rows: 3, cols: 4, order: ["portfolios", "positions", "members", "scores", "prices", "ratings"], ds: {
    portfolios: { at: [0, 1], line: "portfolios = PORTFOLIOS", calls: "1 call", got: "2,500 rows", edges: [],
      decl: ["datasets/portfolios.py", 'PORTFOLIOS = Dataset("portfolios", Managed,\n    source="warehouse",\n    query=SQL / "portfolios.sql",\n    key=("portfolio_id",))'],
      sql: ["datasets/sql/portfolios.sql", "SELECT p.portfolio_id, p.budget\nFROM   contoso.portfolios p\nWHERE  p.open_date <= [[%(as_of_date)s]]\n  AND  (p.close_date IS NULL\n        OR p.close_date > [[%(as_of_date)s]])"],
      what: "`portfolios` lists every portfolio the model manages. Because no explicit IDs were passed, it loads first in one query and every other dataset (including `members`) waits for it.",
      binds: [["as_of_date", D]], fail: "Zero rows means upstream data has not landed. Exits with code 3.", rec: "2,500 rows; all enter the run." },
    positions: { at: [1, 1], line: "positions = POSITIONS", calls: "3 calls", got: "61,200 rows", edges: [["portfolios", "portfolios", 1]],
      decl: ["datasets/positions.py", 'POSITIONS = Dataset("positions", Position,\n    source="warehouse",\n    query=SQL / "positions.sql",\n    key=("portfolio_id", "item_id"),\n    [[per="portfolio_id"]])'],
      sql: ["datasets/sql/positions.sql", "SELECT p.portfolio_id, p.item_id, p.amount\nFROM   contoso.positions p\nWHERE  p.portfolio_id IN (SELECT id FROM\n         OPENJSON([[%(portfolios)s]])\n         WITH (id VARCHAR(64) '$'))\n  AND  p.as_of_date = %(as_of_date)s"],
      what: "With `batch_size = 1,000`, 2,500 portfolios split into three concurrent batches. Each batch uses one read-only transaction and one open slot on `warehouse`. ID lists bind as a single JSON array, avoiding string-interpolated SQL and giant `IN` clauses.",
      binds: [["portfolios", '["P0001", ... 1,000 ids]'], ["portfolios", '["P1001", ... 1,000 ids]'], ["portfolios", '["P2001", ... 500 ids]']], fail: "Connection errors and timeouts retry after 1s and 2s. SQL syntax and schema errors fail immediately.", rec: "61,200 rows concatenated from three calls." },
    members: { at: [1, 2], line: "members = MEMBERS", calls: "1 call", got: "500 rows", edges: [],
      decl: ["datasets/members.py", 'MEMBERS = Dataset("members", Member,\n    source="warehouse",\n    query=SQL / "members.sql",\n    key=("item_id",))'],
      sql: ["datasets/sql/members.sql", "SELECT m.item_id, m.weight\nFROM   contoso.index_members m\nWHERE  m.as_of_date = [[%(as_of_date)s]]"],
      what: "`members` holds index constituents. Its query needs only `as_of_date`, so it loads in one call alongside the three `positions` batches, saturating `warehouse`'s four concurrent slots.",
      binds: [["as_of_date", D]], fail: "Queries exceeding the source's `max_rows` abort immediately, catching missing `WHERE` filters before they exhaust memory.", rec: "500 rows." },
    scores: { at: [2, 0], line: 'scores = SCORES.given(\n    [[item_ids]]=positions["item_id"])', calls: "2 calls", got: "1,840 rows", edges: [["positions", "item_ids"]],
      decl: ["datasets/scores.py", 'SCORES = Dataset("scores", Score,\n    source="warehouse",\n    query=SQL / "scores.sql",\n    key=("item_id",),\n    needs={"[[item_ids]]": list[str]})'],
      sql: ["datasets/sql/scores.sql", "SELECT s.item_id, s.score\nFROM   contoso.item_scores s\nWHERE  s.item_id IN (SELECT id FROM\n         OPENJSON(%([[item_ids]])s)\n         WITH (id VARCHAR(64) '$'))\n  AND  s.as_of_date = %(as_of_date)s"],
      what: "`scores` pulls distinct `item_id` values from `positions`: 1,840 items across two batches. It starts as soon as `positions` finishes without waiting for `members`.",
      binds: [["item_ids", '["A0001", ... 1,000 ids]'], ["item_ids", '["A1001", ... 840 ids]']], fail: "An empty list skips the query and returns an empty frame. Schema violations fail the load with exit code 5 and list the bad rows.", rec: "1,840 rows, one per held item." },
    prices: { at: [2, 2], line: 'prices = PRICES.given(\n    [[item_ids]]=positions["item_id"]\n        | members["item_id"])', calls: "3 calls", got: "2,105 rows", edges: [["positions", "item_ids"], ["members", "item_ids"]],
      decl: ["datasets/prices.py", 'PRICES = Dataset("prices", Price,\n    source="market",\n    query=SQL / "prices.sql",\n    key=("item_id",),\n    needs={"[[item_ids]]": list[str]})'],
      sql: ["datasets/sql/prices.sql", "SELECT p.item_id, p.price\nFROM   contoso.prices p\nWHERE  p.item_id IN (SELECT id FROM\n         OPENJSON(%([[item_ids]])s)\n         WITH (id VARCHAR(64) '$'))\n  AND  p.as_of_date = %(as_of_date)s"],
      what: "`prices` needs every held item plus every index constituent. Joining the two columns with `|` takes their union. It starts once both `positions` and `members` finish, querying `market` under its own concurrency limit.",
      binds: [["item_ids", '["A0001", ... 1,000 ids]'], ["item_ids", '["A1001", ... 1,000 ids]'], ["item_ids", '["A2001", ... 105 ids]']], fail: "If `market` fails after retries, the run exits with code 4 and cancels remaining loads.", rec: "2,105 rows." },
    ratings: { at: [3, 1], line: "ratings = RATINGS.given([[issuers]]=\n    trellis.compute(issuers_of,\n        positions, scores))", calls: "1 call", got: "312 rows", edges: [["positions", "issuers"], ["scores", "issuers"]],
      decl: ["datasets/ratings.py", 'RATINGS = Dataset("ratings", Rating,\n    source="warehouse",\n    query=SQL / "ratings.sql",\n    key=("issuer_id",),\n    needs={"[[issuers]]": list[str]})'],
      sql: ["datasets/sql/ratings.sql", "SELECT r.issuer_id, r.rating\nFROM   contoso.issuer_ratings r\nWHERE  r.issuer_id IN (SELECT id FROM\n         OPENJSON(%([[issuers]])s)\n         WITH (id VARCHAR(64) '$'))\n  AND  r.as_of_date = %(as_of_date)s"],
      what: "When no single column holds the required keys, `trellis.compute` runs a pure Python function (`issuers_of`) in the parent once its upstream datasets land. Because it takes plain frames and returns values, it unit-tests like any other helper.",
      binds: [["issuers", '["K001", ... 312 ids]']], fail: "If the function raises or returns the wrong type, the load fails and names the unsatisfied need.", rec: "312 rows." },
  } },
};
const GX = {
  def: { n: "Class definition", what: "Importing `model.py` validates the `Data` class immediately: every declared need must be filled by a dataset on this class with a matching column type, and the dependency graph must be acyclic. No database connections are opened.", binds: "No queries have run.", fail: "Raises at import time, naming the dataset and showing the fix. The next figure shows six examples.", rec: "Nothing written yet. `trellis describe` prints the resolved needs and topological load order." },
  end: { n: "All datasets loaded", what: "Every dataset has been validated against its row schema and primary key. No model hooks have run yet. Next, the frames are persisted to the snapshot unchanged, guaranteeing every portfolio sees identical inputs regardless of query completion order.", binds: "All queries finished.", fail: "A run never proceeds with a missing dataset. Deciding without a restricted-items list is worse than failing cleanly.", rec: "`run.json` records each dataset's source or layer, row count, dropped count, duration, and retry count." },
};
let gmod = "skel", gsel = "scores";
const gsteps = () => ["def", ...GM[gmod].order, "end"];
const marks = t => esc(t).replace(/\[\[(.+?)\]\]/g, "<mark>$1</mark>");
const srcbox = ([file, code], cls = "") => `<div class="src ${cls}"><b>${file}</b><pre>${marks(code)}</pre></div>`;
const dagsvg = $("#dag svg");
function drawDag() {
  const m = GM[gmod], W = dagsvg.parentElement.clientWidth, i = gsteps().indexOf(gsel), nh = 46, nw = Math.max(74, Math.min(150, (W - 2) / m.cols - (W < 560 ? 14 : 70))), gx = Math.min(150, (W - 2 - nw * m.cols) / (m.cols - 1)), rh = 78, H = (m.rows - 1) * rh + nh + 12;
  dagsvg.setAttribute("height", H);
  const x0 = (W - (m.cols * nw + (m.cols - 1) * gx)) / 2, xy = n => [x0 + m.ds[n].at[0] * (nw + gx), 6 + m.ds[n].at[1] * rh];
  /* a dataset is waiting, loading or landed; the ones that load at the same time as the selected one are loading too */
  const wave = n => 1 + Math.max(n === "portfolios" ? -1 : 0, ...m.ds[n].edges.map(e => wave(e[0])));
  const st = n => (gsel === "def" ? "wait" : gsel === "end" || wave(n) < wave(gsel) ? "done" : wave(n) === wave(gsel) ? "load" : "wait");
  let lines = "", labels = "", boxes = "";
  m.order.forEach(n => m.ds[n].edges.forEach(([d, need, bind]) => {
    const [x1, y1] = xy(d), [x2, y2] = xy(n), on = gsel === n, dy = Math.sign(y2 - y1) * (m.ds[n].edges.length > 1 && x2 - x1 < nw + gx + 1 ? 9 : 0);
    const a = [x1 + nw, y1 + nh / 2], z = [x2 - 3, y2 + nh / 2 - dy];
    lines += arrow([a, z], on ? "var(--io)" : "var(--line2)", on ? 2 : 1.5, bind ? "4 3" : "");
    if (on || gsel === "def") { const lx = (a[0] + z[0]) / 2, ly = (a[1] + z[1]) / 2, w = need.length * 6.6 + 12; labels += rect(lx - w / 2, ly - 10, w, 20, "var(--panel)", 4) + text(lx, ly + 4, need, "m", "middle", on ? "var(--io-ink)" : "var(--mute)"); }
  }));
  m.order.forEach(n => {
    const [x, y] = xy(n), on = n === gsel, s = st(n), d = m.ds[n];
    boxes += `<g data-n="${n}" role="button" tabindex="0" aria-pressed="${on}" aria-label="${n}, ${s === "done" ? "landed with " + d.got : s === "load" ? "loading, " + d.calls : "waiting"}" opacity="${s === "wait" && gsel !== "def" ? .45 : 1}">${on ? rect(x - 4, y - 4, nw + 8, nh + 8, "none", 10, "var(--ink)", 2) : ""}${rect(x, y, nw, nh, s === "load" ? "var(--io-bg)" : "var(--raise)", 7, s === "load" ? "var(--io)" : "var(--line2)")}${text(x + nw / 2, y + 19, n, "m h", "middle")}${text(x + nw / 2, y + 36, s === "done" ? d.got : d.calls, "s", "middle", s === "load" ? "var(--io-ink)" : "")}</g>`;
  });
  dagsvg.innerHTML = lines + labels + boxes;
}
function gpick(n) {
  gsel = n; const m = GM[gmod], i = gsteps().indexOf(n), d = m.ds[n], x = d || GX[n], real = gmod === "skel";
  $("#gtitle").innerHTML = `Step ${i + 1} of ${gsteps().length}: ${d ? c(n) : x.n}`;
  $("#gprev").disabled = i === 0; $("#gnext").disabled = i === gsteps().length - 1;
  const cls = `<div class="src"><b>model.py</b><pre>class Data(trellis.Datasets):\n${m.order.map(k => `<button class="gl${k === n ? " on" : ""}" data-n="${k}">    ${(k === n ? marks : t => marks(t).replace(/<\/?mark>/g, ""))(m.ds[k].line.replaceAll("\n", "\n    "))}</button>`).join("")}</pre></div>`;
  const extra = d ? srcbox(d.sql)
    : n === "def" ? srcbox(["uv run trellis describe MODEL", real ? '"scores": {\n  "needs": {"item_ids": "list[str]"},\n  "filled_by": {"item_ids": "positions[\\"item_id\\"]"},\n  "batch_on": "item_ids",\n  "loads_after": ["positions"], ...},\n"load_order": ["portfolios", "positions", "scores"]' : '"prices": {\n  "needs": {"item_ids": "list[str]"},\n  "loads_after": ["positions", "members"], ...},\n"load_order": ["portfolios", "positions", "members",\n               "scores", "prices", "ratings"]'], "w2")
    : srcbox(["snapshots/RUN_ID/run.json", `"datasets": {\n  "scores": {"source": "warehouse", "layer": "source", "rows": ${real ? "5" : "1840"},\n    "dropped": 0, "seconds": ${real ? "0.8" : "4.1"}, "retries": 0,\n    "fetched_at": "${D}T11:02:07Z"},\n  ...}`], "w2");
  $("#gsrc").innerHTML = (d ? srcbox(d.decl) : "") + cls + extra;
  const binds = d ? `<div class="binds">${d.binds.map(([k, v]) => `<code>${esc(k)}</code><code>${esc(v)}</code>`).join("")}</div>${d.binds.length > 1 && d.binds[0][0] === d.binds[1][0] ? "One call per batch, each binding one JSON array." : d.binds.some(b => b[1][0] === "[") ? "Bound as one JSON array." : "Single value, single call."}` : md(x.binds);
  $("#gcap").innerHTML = `<dl class="steps">${[["What happens", md(x.what)], ["Bound parameters", binds], ["On failure", md(x.fail)], ["Recorded", md(x.rec)]].map(([h, p]) => `<div><dt>${h}</dt><dd>${p}</dd></div>`).join("")}</dl>`;
  drawDag();
}
$("#gsrc").addEventListener("click", e => { const b = e.target.closest("[data-n]"); if (b) gpick(b.dataset.n); });
pickable(dagsvg, "data-n", n => { gpick(n); const g = dagsvg.querySelector(`[data-n="${n}"]`); if (document.activeElement !== document.body && g) g.focus({ preventScroll: true }); });
const gmove = d => gpick(gsteps()[Math.max(0, Math.min(gsteps().length - 1, gsteps().indexOf(gsel) + d))]);
$("#gprev").onclick = () => gmove(-1); $("#gnext").onclick = () => gmove(1);
const gmodel = k => { gmod = k; press([$("#gm0"), $("#gm1")], $(k === "skel" ? "#gm0" : "#gm1")); $("#gnote").textContent = k === "skel" ? "The skeleton's real Data class, datasets, and SQL, using its fixture IDs to illustrate what a warehouse run binds (a fixture run reads CSVs directly)." : "A larger synthetic model illustrating batching, multi-dataset unions, and trellis.compute(). Row counts are illustrative."; gpick(k === "skel" ? "scores" : "prices"); gantt(); };
$("#gm0").onclick = () => gmodel("skel"); $("#gm1").onclick = () => gmodel("big");
new ResizeObserver(drawDag).observe(dagsvg.parentElement);

/* what the class refuses: each message is what trellis 0.4.0 raises for that line, as 0.5.0 still does */
const BADS = [
  ["Unfilled need", "scores = SCORES", "TypeError: Data.scores: dataset scores needs ['item_ids']: fill each with scores = SCORES.given(item_ids=...)"],
  ["Wrong column type", 'scores = SCORES.given(item_ids=positions["amount"])', 'TypeError: dataset scores: need item_ids is list[str], which positions["amount"] cannot fill: a column fills a list of its values\' type'],
  ["Unknown column", 'scores = SCORES.given(item_ids=positions["item"])', "KeyError: \"dataset positions has no column 'item': its columns are ['portfolio_id', 'item_id', 'amount']\""],
  ["Unknown need", 'scores = SCORES.given(items=positions["item_id"])', "TypeError: dataset scores: it has no need named ['items']; its needs are ['item_ids']"],
  ["Unlisted dataset", 'scores = SCORES.given(item_ids=POSITIONS["item_id"])', "TypeError: Data.scores: need item_ids is filled from dataset positions, which Data does not read: add it", 1],
  ["Dependency cycle", "issuers = ISSUERS.given(ids=RATINGS[\"issuer_id\"])\n    ratings = RATINGS.given(ids=issuers[\"issuer_id\"])", "TypeError: Data: its datasets' needs form a cycle, issuers -> ratings -> issuers: no dataset can load first", 2],
];
$("#bbtn").innerHTML = BADS.map((b, i) => `<button class="chip" data-i="${i}">${b[0]}</button>`).join("");
function bad(i) {
  const [, line, msg, k] = BADS[i]; press($$("#bbtn .chip"), $$("#bbtn .chip")[i]);
  $("#bcode").innerHTML = `class Data(trellis.Datasets):\n    portfolios = PORTFOLIOS\n${k ? "" : "    positions = POSITIONS\n"}<span class="del">    ${esc(line)}</span>`;
  $("#bsay").textContent = msg;
  $("#bnote").textContent = k === 2 ? "Illustrative pair (the skeleton has no mutually dependent datasets)." : "";
}
$("#bbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) bad(+b.dataset.i); });
bad(1);

/* when each call runs: a small simulation of the larger model. Each call is [dataset, source, seconds]; a dataset's
   calls are ready when the datasets it waits for have landed, and start when their source has a slot. */
const CALLS = { portfolios: ["warehouse", [2]], positions: ["warehouse", [6, 6, 6]], members: ["warehouse", [5]], scores: ["warehouse", [4, 4]], prices: ["market", [3, 3, 3]], ratings: ["warehouse", [4]] };
let slots = 4;
function gantt() {
  const m = GM.big, waits = n => [...new Set([...(n === "portfolios" ? [] : ["portfolios"]), ...m.ds[n].edges.map(e => e[0])])];
  const calls = m.order.flatMap(n => CALLS[n][1].map(s => ({ n, src: CALLS[n][0], s, ready: null, start: null, end: null }))), landed = {};
  let t = 0;
  for (let guard = 0; guard < 200 && calls.some(k => k.end === null || k.end > t); guard++) {
    m.order.forEach(n => { if (!(n in landed) && calls.filter(k => k.n === n).every(k => k.end !== null && k.end <= t)) landed[n] = t; });
    calls.forEach(k => {
      if (k.start !== null) return;
      if (k.ready === null && waits(k.n).every(d => d in landed)) k.ready = t;
      const open = calls.filter(o => o.src === k.src && o.start !== null && o.end > t).length;
      if (k.ready !== null && open < (k.src === "warehouse" ? slots : 4)) { k.start = t; k.end = t + k.s; }
    });
    const ends = calls.filter(k => k.end !== null && k.end > t).map(k => k.end);
    if (!ends.length) break;
    t = Math.min(...ends);
  }
  const tot = Math.max(...calls.map(k => k.end)), sum = calls.reduce((a, k) => a + k.s, 0), ax = 40, pc = v => v / ax * 100;
  $("#gantt").innerHTML = m.order.map(n => { const cs = calls.filter(k => k.n === n); return `<span class="m${gmod === "big" && n === gsel ? " on" : ""}">${n}<small>${CALLS[n][0]}</small></span><div class="tr" style="height:${cs.length * 13 + 5}px">${cs.map((k, j) => `${k.start > k.ready ? `<i style="top:${3 + j * 13}px;left:${pc(k.ready)}%;width:${pc(k.start - k.ready)}%" title="waiting for a slot from ${k.ready} to ${k.start} seconds"></i>` : ""}<b style="top:${3 + j * 13}px;left:${pc(k.start)}%;width:${pc(k.s)}%" title="${n}, call ${j + 1} of ${cs.length}: ${k.start} to ${k.end} seconds"></b>`).join("")}</div>`; }).join("")
    + `<span></span><div class="ax">${[0, 10, 20, 30, 40].map(s => `<span>${s}${s === 40 ? " s" : ""}</span>`).join("")}</div>`;
  $("#gsum").innerHTML = `Each solid bar is one query in the larger model above${slots < 4 ? "; hatched bars show calls queued for a free warehouse slot" : ""}. At ${slots === 1 ? "1 concurrent call" : slots + " concurrent calls"} on <code>warehouse</code>, ${sum} seconds of query work completes in ${tot} seconds (illustrative timings).`;
}
$$("#gslots button").forEach(b => { b.onclick = () => { slots = +b.dataset.s; press($$("#gslots button"), b); gantt(); }; });
gmodel("skel");
$("#limits").innerHTML = [["max_concurrent", "4", "Concurrent open calls per source (a batched transaction counts as one)."], ["batch_size", "1,000", "Maximum IDs bound per query call."], ["max_rows", "1,000,000", "Calls exceeding this row count fail immediately."], ["timeout_s", "120", "Per-call timeout in seconds."], ["retries", "2", "Connection and timeout retries only (1s, then 2s backoff)."]].map(([a, b, d]) => `<tr><td>${c(a)}</td><td class="n">${b}</td><td>${d}</td></tr>`).join("");

/* 4. layers: `a` gives, per dataset, the layer that answers it (0 run layers, 1 environment folders,
   2 source), what it reads there, the `layer` value in run.json, and an optional patch */
const LY = [["Run layers", "`--data` folders and any replayed snapshot"], ["Environment folders", "Fallback folders configured on the active environment (e.g., `dev`)"], ["Dataset source", "Live source query (the only layer that opens a connection)"]];
const SRC = [2, "warehouse", "source"], RUN = [0, "saved run", "run:RUN_ID"];
const LP = [
  { n: "Scheduled run", cmd: "trellis run income --publish --params models/income/params/default.json --as-of 2026-10-16", a: [SRC, SRC, SRC],
    f: ["Saves under `TRELLIS_SNAPSHOT_ROOT` (required by `--publish`).", "Delivers non-reviewed outputs to their environment destinations (`trellis run` without `--publish` is a dry run).", "Eligible as `latest` for downstream what-ifs and included in `regress`."] },
  { n: "Desktop on QA / prod data", cmd: 'run(model, params="params/default.json", env_file=".env.qa")     # or env_file=".env.prod"', a: [SRC, SRC, SRC],
    f: ["The `.env.*` file holds non-secret selectors (`FI_ENVIRONMENT`, optional `FI_ENVIRONMENTS`); secrets resolve lazily via `ficore auth login`.", "Always saves into the repo's local `snapshots/` folder, regardless of the settings file.", "Renders outputs to disk and stops without delivering, like every Python run."] },
  { n: "Desktop dev with mock folders", cmd: 'run(model, env_file=".env")     # .env selects dev, with data = ["mock/warehouse"]', a: [[1, "portfolios.csv", "folder:mock/warehouse"], [1, "positions.csv", "folder:mock/warehouse"], SRC],
    f: ["Any dataset with a matching file in `dev`'s `data` folders loads from disk.", "Dataset definitions stay unchanged: one source and one query each.", "Remaining datasets query the dev source, binding IDs from the local files."] },
  { n: "Test fixture", cmd: 'run(model, data="tests/fixture")', a: ["portfolios.csv", "positions.csv", "scores.csv"].map(f => [0, f, "folder:tests/fixture"]),
    f: ["Opens no connections and needs no `.env` file.", "Reads `as_of_date` from `fixture.json`.", "Saves to `snapshots/` and renders outputs without delivering."] },
  { n: "Single dataset override", cmd: 'run(model, data="mock", env_file=".env.qa")     # mock/ contains only positions.csv', a: [SRC, [0, "positions.csv", "folder:mock"], SRC],
    f: ["A folder with one CSV replaces only that dataset.", "`scores` still queries QA, using item IDs from the mock positions file.", "To tweak specific rows of live data instead of replacing a whole table, use `--patches`."] },
  { n: "Replay", cmd: 'replay(model, "RUN_ID")     # or: trellis replay RUN_ID', a: [RUN, RUN, RUN],
    f: ["Re-runs current model code across all portfolios on the snapshot's saved inputs and writes a new snapshot.", "Any dataset added since the original run queries its live source using dependencies from the saved frames.", "Renders without delivering; excluded from `latest` and skipped by `regress`."] },
  { n: "What-if", cmd: "trellis run income --params FILE --data latest --patches models/income/whatif", a: [[0, "latest run", "run:RUN_ID", "budget changed"], [0, "latest run", "run:RUN_ID"], [0, "latest run", "run:RUN_ID"]],
    f: ["Any CLI run using `--data RUN_ID`, `--data latest`, or `--patches` renders without delivering until explicitly sent with `trellis publish`.", "Patched runs are excluded from `latest` (so later what-ifs still branch from production data) and skipped by `regress`.", "Datasets served from a layer are never re-queried, so patching in a new position does not fetch its score."] },
];
$("#lbtn").innerHTML = LP.map((p, i) => `<button class="chip" data-i="${i}">${p.n}</button>`).join("");
function layers(i) {
  const p = LP[i], used = r => p.a.some(a => a[0] === r); press($$("#lbtn .chip"), $$("#lbtn .chip")[i]);
  $("#lcmd").textContent = p.cmd;
  let o = `<div class="hd"></div>` + ["portfolios", "positions", "scores"].map(n => `<div class="hd">${n}</div>`).join("");
  LY.forEach(([n, d], r) => {
    const on = used(r) || r === 2 && p.a.some(a => a[0] === 2);
    o += `<div class="nm${on ? "" : " off"}"><b>${n}</b><small>${md(d)}${on ? "" : " (unused)"}</small></div>`;
    p.a.forEach(([at, who, rec]) => {
      if (r === at) o += `<div class="cell"><span class="box ${rec.startsWith("run:") ? "sv" : at === 2 ? "src" : ""}">${who}<small>${rec}</small></span></div>`;
      else if (r < at) o += used(r) ? `<div class="cell"><span class="box none">not here</span></div>` : `<div class="cell fall"></div>`;
      else o += `<div class="cell"></div>`;
    });
  });
  const patched = p.a.some(a => a[3]);
  o += `<div class="nm${patched ? "" : " off"}"><b>Patches</b><small>Row overrides applied by key via <code>--patches</code>${patched ? "" : " (unused)"}</small></div>` + p.a.map(a => `<div class="cell">${a[3] ? `<span class="box pt">${a[3]}</span>` : ""}</div>`).join("");
  $("#lay").innerHTML = o;
  $("#lfacts").innerHTML = p.f.map(t => `<li>${md(t)}</li>`).join("");
}
$("#lbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) layers(+b.dataset.i); });
layers(1);

/* 5. the snapshot */
const TREE = [
  ["After inputs load", [["inputs/NAME.parquet", "Each input dataset, exactly as loaded"], ["dropped/NAME.parquet", "Dropped rows with per-row reasons (written only when rows were dropped)"], ["shadow/NAME.parquet", "Key-aligned diffs (written only when a shadow provider differed)"], ["run.json", "Run ID, params, code version, environment, dataset provenance, and `state: \"loaded\"`"]], "If the run exits before `run.json` lands, the folder has no manifest and listings ignore it."],
  ["After decisions complete", [["portfolios.parquet", "Per-portfolio status and wall time (prep plus an equal share of its group's call for `decide_group`)"], ["reasons.parquet", "Rejection reasons for every rejected portfolio"], ["metrics.parquet", "Long-form per-portfolio metrics"], ["groups.parquet", "Group IDs and wall times (written only when the plan contains a `Plan.group` leaf)"], ["group_metrics.parquet", "Per-group `GroupMetrics` (written only when the plan contains a `Plan.group` leaf)"], ["results/NAME.parquet", "Stacked result tables for every decided portfolio"], ["run.json", "Rewritten last with `state: \"decided\"` and the normalized `plan` tree (null for plain independent runs)"]], "If the run fails before this write, `run.json` stays `loaded` and can be replayed once the code is fixed."],
  ["After outputs render and deliver", [["outputs/NAME.EXT", "Each rendered output file"], ["outputs/status.json", "Per-output delivery state: `delivering`, then `delivered`, `skipped`, or `failed`"]], "Decisions are already saved; `status.json` tracks exactly which outputs still need `trellis publish`."],
];
$("#tree").innerHTML = TREE.map(([h, files, stop], i) => `<li class="ph"><span class="num">${i + 1}</span><h3>${h}</h3><ul>${files.map(([f, d]) => `<li><code>${f}</code><span>${md(d)}</span></li>`).join("")}</ul><p class="stop">${md(stop)}</p></li>`).join("");
const node = (x, y, w, t, z) => { const k = role(z); return rect(x, y, w, 36, k.fill, 7, k.edge) + text(x + w / 2, y + 22, t, "h", "middle"); };
const s1 = $("#sm1 svg"), s2 = $("#sm2 svg");
watch(s1, () => {
  const W = s1.parentElement.clientWidth - 40, w = Math.min(104, W * .26), x2 = W / 2 - w / 2, x3 = W - w - 1; s1.setAttribute("height", 62);
  s1.innerHTML = node(1, 24, w, "no manifest", "") + node(x2, 24, w, "loaded", "saved") + node(x3, 24, w, "decided", "saved") + arrow([[w + 2, 42], [x2 - 3, 42]]) + arrow([[x2 + w + 1, 42], [x3 - 3, 42]])
    + text((w + x2) / 2, 14, "inputs saved", "s", "middle") + text((x2 + w + x3) / 2, 14, "results saved", "s", "middle");
});
watch(s2, () => {
  const W = s2.parentElement.clientWidth - 40, w = Math.min(100, W * .27), x = W - w - 24, m = w + (x - w) * .2, wide = W >= 380; s2.setAttribute("height", 236);
  s2.innerHTML = text(1, 12, wide ? "render function returned" : "render returned", "s") + node(1, 20, w, "rendered", "saved")
    + node(x, 20, w, "delivered", "io") + node(x, 76, w, "skipped", "") + node(x, 132, w, "failed", "bad")
    + arrow([[w + 2, 38], [x - 3, 38]]) + arrow([[m, 38], [m, 94], [x - 3, 94]]) + arrow([[m, 94], [m, 150], [x - 3, 150]])
    + text(x - 10, 32, "delivered", "s", "end") + text(x - 10, 88, wide ? "no destination configured" : "no destination", "s", "end") + text(x - 10, 144, wide ? "delivery failed" : "not sent", "s", "end")
    + arrow([[x + w + 1, 150], [x + w + 16, 150], [x + w + 16, 38], [x + w + 3, 38]], "var(--mute)", 1.5, "4 3") + text(x + w + 16, 180, wide ? "trellis publish retries delivery" : "publish retries", "s", "end")
    + text(1, 188, wide ? "render function raised" : "render raised", "s") + node(1, 196, w, "failed", "bad") + text(w + 12, 218, wide ? "replay to re-render" : "replay to retry", "s");
});

/* 6. saved runs */
const SV = `<span class="tag saved">saved</span>`;
$("#qs tbody").innerHTML = [
  ["replay", "trellis replay RUN_ID [--params FILE]", "Re-run current code across the entire saved run (re-plans afresh)", SV, SV + ", or override file", "All portfolios", "New snapshot"],
  ["sweep", "trellis sweep RUN_ID VARIANTS", "Compare parameter variants against the same saved inputs", SV, "One file per variant", "All (adds `group_id` and `group.NAME` when groups run)", "Nothing"],
  ["regress", "trellis regress income", "Find every result changed by a code edit across recent runs", SV + " (last 20 runs)", SV + " (each run's own)", "All", "Nothing"],
  ["run --data RUN_ID [--patches]", "trellis run income --params FILE --data latest [--patches FOLDER]", "Run a what-if scenario or debug specific portfolios locally (never delivers)", SV + " (+ optional patches)", "Params file you pass", "All, or named `--portfolios`", "New snapshot"],
].map(r => `<tr><td data-l="Tool"><span>${c(r[0])}<small class="call">${esc(r[1])}</small></span></td>${r.slice(2).map((v, i) => `<td data-l="${["Use case", "Data", "Params", "Scope", "Saves"][i]}"><span>${md(v)}</span></td>`).join("")}</tr>`).join("");
$("#sw").innerHTML = `<thead><tr><th>variant</th><th>portfolio_id</th><th>accepted</th><th class="n">items</th><th class="n">allocated</th><th>reasons</th></tr></thead><tbody>` +
  [["base", "P1", 1, "3.0", "1000.0", ""], ["base", "P2", 1, "2.0", "500.0", ""], ["strict", "P1", 0, "", "", "no item scores at least 5.0"], ["strict", "P2", 0, "", "", "no item scores at least 5.0"], ["top1", "P1", 1, "1.0", "1000.0", ""], ["top1", "P2", 1, "1.0", "500.0", ""]]
    .map(r => `<tr><td>${c(r[0])}</td><td>${r[1]}</td><td>${r[2] ? "True" : `<span class="tag bad">False</span>`}</td><td class="n">${r[3]}</td><td class="n">${r[4]}</td><td>${r[5]}</td></tr>`).join("") + "</tbody>";

/* 7. deciding in turn */
let inturn = true; const tsvg = $("#turnfig svg"), WANT = [["P3", 50], ["P1", 40], ["P2", 30]];
function drawTurn() {
  const W = tsvg.parentElement.clientWidth - 40, rej = $("#trej").checked, lw = 46, rw = W < 560 ? 84 : 150, u = (W - lw - rw) / 120, rh = 46, bh = 26;
  tsvg.setAttribute("height", rh * 4 + 34);
  let o = "", left = 100, got = 0; const taken = [];
  WANT.forEach(([p, want], i) => {
    const y = 6 + i * rh, r = rej && p === "P1", take = inturn ? Math.min(want, left) : want, x0 = inturn ? lw + (100 - left) * u : lw;
    o += text(0, y + 17, p, "m h") + rect(lw, y, 100 * u, bh, "var(--pick)", 5);
    if (inturn && left < 100) o += rect(lw, y, (100 - left) * u - 2, bh, "var(--pure-bg)", 5) + ((100 - left) * u > 80 ? text(lw + 9, y + 17, "earlier", "s", "start", "var(--pure-ink)") : "");
    o += r ? rect(x0 + 1, y + 1, take * u - 2, bh - 2, "var(--bad-bg)", 5, "var(--bad)", 1.5, 'stroke-dasharray="4 3"') : rect(x0, y, take * u, bh, "var(--pure)", 5);
    if (take * u > 30) o += text(x0 + take * u / 2, y + 17, take, "h", "middle", r ? "var(--bad-ink)" : "#fff");
    o += text(lw + Math.max(100, inturn ? 0 : take) * u + 12, y + 17, r ? "rejected" : take < want ? `accepted, ${take} of ${want}` : "accepted", "s", "start", r ? "var(--bad-ink)" : "");
    if (!r) { got += take; taken.push([p, take]); if (inturn) left -= take; }
    if (inturn && i < 2 && !r) o += `<path d="M${lw + (100 - left) * u - 1} ${y + bh}V${y + rh}" style="stroke:var(--pure);stroke-width:1.5;stroke-dasharray:2 2"/>`;
  });
  const xs = lw + 100 * u, over = got > 100, ty = 6 + rh * 3; let at = lw;
  o += text(0, ty + 17, "Total", "h");
  taken.forEach(([p, take]) => { o += rect(at, ty, take * u - 2, bh, over ? "var(--bad)" : "var(--pure)", 4) + (take * u > 30 ? text(at + take * u / 2 - 1, ty + 17, p, "m h", "middle", "#fff") : ""); at += take * u; });
  o += text(at + 10, ty + 17, `${got} taken`, "h", "start", over ? "var(--bad-ink)" : "");
  o += `<path d="M${xs} 0V${rh * 4 - 8}" style="stroke:var(--ink);stroke-width:1.5;stroke-dasharray:3 3"/>` + text(xs, rh * 4 + 12, "supply: 100", "s", "end");
  tsvg.innerHTML = o;
  $("#turnwho").innerHTML = (inturn ? [["pure", "Workers", "prepare P1, P2, and P3 in parallel."], ["pure", "Parent", "calls `plan`, returning `Plan.series([P3, P1, P2])`."], ["pure", "Parent", "calls `decide(..., *, earlier)` sequentially, appending accepted rows incrementally."]] : [["pure", "Workers", "prepare and decide P1, P2, and P3 concurrently."], ["", "Isolation", "no portfolio sees what another decided."]]).map(([z, a, t]) => `<li class="${z}"><span><b>${a}</b> ${md(t)}</span></li>`).join("");
  $("#turnsay").innerHTML = md(inturn
    ? (rej ? "P1 is rejected, so its results stay out of `earlier` and its 40 units remain available. P2 receives all 30 it requested." : "P3 goes first and takes 50. P1 sees 50 left and takes 40. P2 requests 30 and receives the remaining 10. `run.json` records `{\"series\": [\"P3\", \"P1\", \"P2\"]}`, and `Plan.chains(...)` lets independent sleeve queues run concurrently across workers.")
    : (over ? `Without \`plan\`, every portfolio sees the full supply of 100 and they oversubscribe it at ${got} total.` : `Every portfolio sees the full supply of 100. Total allocation is ${got}, which fits only because P1 happened to be rejected.`));
}
$("#t1").onclick = () => { inturn = true; press([$("#t1"), $("#t0")], $("#t1")); drawTurn(); };
$("#t0").onclick = () => { inturn = false; press([$("#t1"), $("#t0")], $("#t0")); drawTurn(); };
$("#trej").addEventListener("input", drawTurn); watch(tsvg, drawTurn);

/* 7b. deciding in groups: the two real toy models in tests/toys/grouped.py and tests/toys/pooled.py */
const TOG_SCEN = {
  grp: [
    { n: "Normal run", title: "Normal run: two sleeves, each with 100,000 of supply",
      who: [["pure", "Workers", "prepare P1, P2, P3, and P4 in parallel."], ["pure", "Parent", "calls `plan`, returning `Plan.groups({S1: [P1, P2], S2: [P3, P4]})`."], ["pure", "Workers", "run `decide_group` for `S1` and `S2` concurrently."]],
      groups: [
        { id: "S1", sub: "supply 100,000, cash 150,000", metrics: [["objective", "-100,000.0"], ["utilization", "1.00"]],
          rows: [["P1", "60,000", 40, "40,000", 1], ["P2", "90,000", 60, "60,000", 1]], note: "Scaled pro rata (two-thirds each) to fit S1's 100,000 supply." },
        { id: "S2", sub: "supply 100,000, cash 80,000", metrics: [["objective", "-80,000.0"], ["utilization", "0.80"]],
          rows: [["P3", "50,000", 50, "50,000", 1], ["P4", "30,000", 30, "30,000", 1]], note: "Fits within S2's 100,000 supply with no scaling." },
      ],
      say: "Both groups solve in parallel workers inside one run-scoped pool. `run.json` records `plan` (`{\"parallel\": [{\"group\": \"S1\", ...}, {\"group\": \"S2\", ...}]}`), `groups.parquet` logs each group's wall time, and `group_metrics.parquet` saves `objective` and `utilization`. Exit code 0." },
    { n: "P1 fails prep", title: "P1 fails to prepare (or raises `trellis.Reject`)",
      who: [["bad", "Workers", "P1 raises in `prepare_portfolio` and is rejected alone."], ["pure", "Parent", "calls `plan` on the 3 ready portfolios: `S1: [P2]` and `S2: [P3, P4]`."], ["pure", "Workers", "run `decide_group` for `S1` (P2 alone) and `S2` concurrently."]],
      groups: [
        { id: "S1", sub: "supply 100,000, P1 excluded", metrics: [["objective", "-90,000.0"], ["utilization", "0.90"]],
          rows: [["P1", "60,000", 0, "", 0, "rejected"], ["P2", "90,000", 90, "90,000", 1]], note: "P1 was excluded before `plan` ran, so P2 solves S1 alone and takes all 90,000." },
        { id: "S2", sub: "supply 100,000, cash 80,000", metrics: [["objective", "-80,000.0"], ["utilization", "0.80"]],
          rows: [["P3", "50,000", 50, "50,000", 1], ["P4", "30,000", 30, "30,000", 1]], note: "S2 is unaffected." },
      ],
      say: "As in every other mode, a `prepare_portfolio` failure (or `raise trellis.Reject(...)` for clean business rejection with no traceback) rejects only that portfolio. P1 is excluded from `ready` before `plan` runs, and the remaining three portfolios are accepted (exit code 7)." },
    { n: "S1 infeasible", title: "S1 solver infeasible",
      who: [["pure", "Workers", "prepare all four portfolios."], ["bad", "Worker (S1)", "returns `Decisions(reasons=[\"group S1: solver infeasible\"], metrics=GroupMetrics(objective=None, utilization=0.0))`."], ["pure", "Worker (S2)", "solves and accepts P3 and P4."]],
      groups: [
        { id: "S1", sub: "rejected whole", bad: true, metrics: [["objective", "omitted (None)"], ["utilization", "0.00"]],
          rows: [["P1", "60,000", 0, "", 0, "rejected"], ["P2", "90,000", 0, "", 0, "rejected"]], note: "Both P1 and P2 record `group S1: solver infeasible`.", badNote: true },
        { id: "S2", sub: "supply 100,000, cash 80,000", metrics: [["objective", "-80,000.0"], ["utilization", "0.80"]],
          rows: [["P3", "50,000", 50, "50,000", 1], ["P4", "30,000", 30, "30,000", 1]], note: "S2's portfolios are accepted." },
      ],
      say: "Returning `trellis.Decisions(reasons=[...], metrics=...)` without per-portfolio results (or raising `trellis.Reject`) rejects every portfolio in `S1`, saves `utilization = 0.0`, and omits `objective` because it is `None`. `S2` finishes unaffected (exit code 7)." },
    { n: "P2 bad row", title: "P2 returns a bad row",
      who: [["pure", "Workers", "`S1` and `S2` both return `Decisions`."], ["bad", "Validation (S1)", "P2's `buys` table has `quantity = -1.0`, violating `Buy`."], ["pure", "Validation", "P1, P3, and P4 pass and stay accepted."]],
      groups: [
        { id: "S1", sub: "supply 100,000, P2 bad row", metrics: [["objective", "-100,000.0"], ["utilization", "1.00"]],
          rows: [["P1", "60,000", 40, "40,000", 1], ["P2", "90,000", 0, "", 0, "rejected"]], note: "P2 reason: `table buys.quantity at item_id 'NEW': Input should be greater than or equal to 0 (got -1.0)`. P1 stays accepted.", badNote: true },
        { id: "S2", sub: "supply 100,000, cash 80,000", metrics: [["objective", "-80,000.0"], ["utilization", "0.80"]],
          rows: [["P3", "50,000", 50, "50,000", 1], ["P4", "30,000", 30, "30,000", 1]], note: "S2 is unaffected." },
      ],
      say: "Row and metric validation errors reject only the offending portfolio, even inside a group. P1 keeps its 40,000 allocation while P2 is rejected with the failing table and column (exit code 7)." },
  ],
  pool: [
    { n: "Normal run", title: "Normal run: four portfolios sharing `pool_cap = 100` per item",
      who: [["saved", "Parent", "waits for the input save to finish before deciding."], ["pure", "Parent", "builds `group = Group[Data]` over `[P1, P2, P3, P4]` (no `prepare_portfolio`, no `plan`)."], ["pure", "Parent", "calls `decide_group(group, shared, params)` once and validates `Results.stacked(...)`."]],
      groups: [
        { id: "all", sub: "one group, pool_cap = 100.0", pool: true,
          rows: [
            ["P1", "A: 80, B: 10", "A 66.67, B 10.00", "76.67", 1],
            ["P2", "A: 40, C: 5", "A 33.33, C 5.00", "38.33", 1],
            ["P3", "A: 0", "none", "0.00", 1],
            ["P4", "D: 5 (no score)", "", "", 0],
          ], note: "Item A sums to 120 across P1 and P2, scaling down to 100 (66.67 and 33.33). P3 needs no rows and stays accepted; P4 carries `no scored positions`." },
      ],
      say: "A pandas-based `decide_group` model needs neither `prepare_portfolio` nor `plan`: just read `group.data` and return `Results.stacked(...)`. A ready portfolio with zero target rows (`P3`) stays accepted unless given a reason (`P4`). Exit code 7." },
    { n: "P2 bad target", title: "P2 returns a bad target in a stacked frame",
      who: [["pure", "Parent", "`decide_group` returns `Results.stacked(targets=..., metrics=..., reasons=...)`."], ["bad", "Validation", "P2's target rows have `amount = -1.0`; trellis drops P2's rows and rejects P2 alone."], ["pure", "Validation", "P1 and P3 pass and stay accepted."]],
      groups: [
        { id: "all", sub: "one group, P2 bad target", pool: true,
          rows: [
            ["P1", "A: 80, B: 10", "A 66.67, B 10.00", "76.67", 1],
            ["P2", "A: 40, C: 5", "", "", 0],
            ["P3", "A: 0", "none", "0.00", 1],
            ["P4", "D: 5 (no score)", "", "", 0],
          ], note: "P2's targets (`A -1.0, C -1.0`) violate `Target` (`>= 0`). P2 is rejected and dropped; P1 and P3 stay accepted.", badNote: true },
      ],
      say: "Even inside a single stacked DataFrame, trellis attributes row errors and duplicate keys back to the offending portfolio, leaving P1 and P3 accepted (exit code 7)." },
    { n: "Unknown portfolio_id", title: "A target row names an unknown portfolio",
      who: [["pure", "Parent", "`decide_group` includes a row for `STRANGER`, which is not in this group."], ["bad", "Validation", "An unknown `portfolio_id` is a return-level error and rejects the whole `all` group."]],
      groups: [
        { id: "all", sub: "rejected whole", bad: true, pool: true,
          rows: [
            ["P1", "A: 80, B: 10", "", "", 0],
            ["P2", "A: 40, C: 5", "", "", 0],
            ["P3", "A: 0", "", "", 0],
            ["P4", "D: 5 (no score)", "", "", 0],
          ], note: "Reason on all four: `ValueError: table targets has rows of portfolios ['STRANGER'], which are not this group's ready portfolios`.", badNote: true },
      ],
      say: "A missing `portfolio_id` column, extra column, unknown portfolio ID, or unhandled exception is a return-level error that rejects every portfolio in the group. Zero accepted portfolios exits with code 5." },
  ],
};
let togMode = "grp", togIdx = 0;
function buildTogChips() {
  const list = TOG_SCEN[togMode];
  $("#togbtn").innerHTML = list.map((x, i) => `<button class="chip" data-i="${i}" aria-pressed="${i === togIdx}">${x.n}</button>`).join("");
}
function drawTogether() {
  const list = TOG_SCEN[togMode], s = list[togIdx];
  $("#togtitle").innerHTML = md(s.title);
  press($$("#togbtn .chip"), $$("#togbtn .chip")[togIdx]);
  $("#togwho").innerHTML = s.who.map(([z, a, t]) => `<li class="${z}"><span><b>${a}</b> ${md(t)}</span></li>`).join("");
  const grid = $("#togfig");
  grid.className = "tog-grid" + (s.groups.length === 1 ? " one" : "");
  grid.innerHTML = s.groups.map(gr => {
    const hd = gr.pool
      ? `<div class="trow pool hd"><span>id</span><span>positions</span><span>targets</span><span>allocated</span><span>status</span></div>`
      : `<div class="trow hd"><span>id</span><span>cash</span><span>share of supply</span><span>target</span><span>status</span></div>`;
    const rows = gr.rows.map(r => {
      if (gr.pool) {
        const [pid, pos, tgt, alloc, ok] = r;
        return `<div class="trow pool${ok ? " in" : " rej"}"><code>${pid}</code><span>${esc(pos)}</span><span>${esc(tgt)}</span><span>${esc(alloc)}</span><span class="tag ${ok ? "pure" : "bad"}">${ok ? "accepted" : "rejected"}</span></div>`;
      }
      const [pid, left, pct, val, ok] = r;
      return `<div class="trow${ok ? " in" : " rej"}"><code>${pid}</code><span>${esc(left)}</span><span class="bar"><b style="width:${pct}%"></b></span><span>${esc(val)}</span><span class="tag ${ok ? "pure" : "bad"}">${ok ? "accepted" : "rejected"}</span></div>`;
    }).join("");
    const meta = gr.metrics ? `<div class="grp-meta">${gr.metrics.map(([k, v]) => `<span>${esc(k)}: <b>${esc(v)}</b></span>`).join("")}</div>` : "";
    return `<div class="grp-card${gr.bad ? " bad" : ""}"><header><h3>group <code>${esc(gr.id)}</code><small>${esc(gr.sub)}</small></h3><span class="tag ${gr.bad ? "bad" : "pure"}">${gr.bad ? "group rejected" : "group decided"}</span></header>${meta}${hd}${rows}<p class="grp-why${gr.badNote ? " bad" : ""}">${md(gr.note)}</p></div>`;
  }).join("");
  $("#togsay").innerHTML = md(s.say);
}
$("#tgrp").onclick = () => { togMode = "grp"; togIdx = 0; press([$("#tgrp"), $("#tpool")], $("#tgrp")); buildTogChips(); drawTogether(); };
$("#tpool").onclick = () => { togMode = "pool"; togIdx = 0; press([$("#tgrp"), $("#tpool")], $("#tpool")); buildTogChips(); drawTogether(); };
$("#togbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) { togIdx = +b.dataset.i; drawTogether(); } });
$("#togcode1").textContent = `def plan(
    ready: trellis.Group[Data, Portfolio], shared, params
) -> trellis.Plan:
    by_sleeve: dict[str, list[str]] = {}
    for pid, p in ready.portfolios.items():
        by_sleeve.setdefault(p.sleeve, []).append(pid)
    return trellis.Plan.groups(by_sleeve)

def decide_group(
    group: trellis.Group[Data, Portfolio], shared, params
) -> trellis.Decisions:
    if group.id in params.infeasible:
        return trellis.Decisions(
            reasons=[f"group {group.id}: solver infeasible"],
            metrics=GroupMetrics(objective=None, utilization=0.0))
    cash = sum(p.cash for p in group.portfolios.values())
    scale = min(1.0, shared.total / cash) if cash else 0.0
    alloc = {pid: p.cash * scale // 1000 * 1000
             for pid, p in group.portfolios.items()}
    results = {
        pid: Results(
            buys=pd.DataFrame({"item_id": ["NEW"],
                               "quantity": [qty]}),
            metrics=Metrics(allocated=qty))
        for pid, qty in alloc.items()}
    total = sum(alloc.values())
    return trellis.Decisions(
        results,
        metrics=GroupMetrics(objective=-total,
                             utilization=total / shared.total))`;
$("#togcode2").textContent = `# No prepare_portfolio and no plan: reads group.data directly.
def decide_group(
    group: trellis.Group[Data], shared: Data, params: Params
) -> trellis.Decisions:
    ids = list(group.portfolio_ids)
    df = group.data.positions.merge(
        group.data.scores, on="item_id", how="inner")
    eligible = set(df["portfolio_id"])
    reasons = {p: ["no scored positions"]
               for p in ids if p not in eligible}

    total = df.groupby("item_id")["amount"].transform("sum")
    scale = (params.pool_cap / total).clip(upper=1.0).fillna(0.0)
    targets = df[["portfolio_id", "item_id"]].assign(
        amount=df["amount"] * scale)
    targets = targets[targets["amount"] > 0]
    alloc = targets.groupby("portfolio_id")["amount"].sum()
    metrics = pd.DataFrame({
        "portfolio_id": ids,
        "allocated": [float(alloc.get(p, 0.0)) for p in ids]})
    return Results.stacked(
        targets=targets, metrics=metrics, reasons=reasons)`;
buildTogChips(); drawTogether();

/* 8. failures: [stage, failure, blast radius, exit code, saved on disk, recovery] */
const sq = k => `<span class="sq" aria-hidden="true">${[0, 1, 2, 3, 4, 5].map(i => `<i class="${k === "all" ? "x" : k === "group" && i < 3 ? "x" : k === "one" && i === 2 ? "x" : ""}"></i>`).join("")}</span><small>${k}</small>`;
$("#fail tbody").innerHTML = [
  ["Aborts the run before deciding"],
  ["Validate", "Misspelled param key or wrong value type", "all", "1", "Nothing", "Fix the params file."],
  ["Load", "Undefined source or destination in environment, or missing credential", "all", "1", "Nothing", "Configure it, or set the missing environment variable; `trellis doctor MODEL` checks all three."],
  ["Load", "Dataset returns zero rows, or dated input file has not arrived", "all", "3", "Nothing", "Wait and retry (schedulers can auto-retry on code 3)."],
  ["Load", "Source fails after retries, or load exceeds deadline", "all", "4", "Nothing", "Page on-call / check source availability."],
  ["Load", "Row fails schema validation or duplicates a primary key, or a dataset with `empty=\"error\"` is empty", "all", "5", "Nothing (error prints the first 20 bad rows and total count)", "Alert and fix upstream data."],
  ["Shared / plan", "`prepare_shared` or `plan` raises, or `plan` returns an invalid partition", "all", "1", "Saved inputs (`state: loaded`)", "Fix the hook, check with `trellis plan`, then replay the run."],
  ["Workers", "Worker crashes twice (e.g., OOM killer or native segfault)", "all", "1", "Saved inputs (`state: loaded`)", "In-flight tasks retry once alone in a fresh 1-worker process (unfusing chains). If any unit still dies alone, `WorkerDiedError` names the exact culprit; increase memory or fix the solver."],
  ["Rejects one portfolio"],
  ["Prepare / decide", "`prepare_portfolio` or `decide` raises (or raises `trellis.Reject`)", "one", "7 / 5", "Full snapshot", "Debug locally with `trellis.run` (`data=RUN_ID`, `portfolios=[ID]`). `Reject` logs at `INFO`; exceptions name the file and line."],
  ["Validate", "Result table fails row/key validation or metric is non-finite", "one", "7 / 5", "Full snapshot", "Check the rejection reason for the table, column, or metric name."],
  ["Decide", "`decide` returns reasons, or `decide_group` attaches reasons to one portfolio", "one", "7 / 5", "Full snapshot", "Inspect the reasons. An infeasible portfolio is expected, not a crash."],
  ["Prepare", "Requested portfolio ID is absent from the `portfolios` dataset", "one", "7 / 5", "Full snapshot", "Verify the ID; the reason confirms it was not managed on that date."],
  ["Rejects one group (`decide_group`)"],
  ["Decide group", "Raises, returns a non-`Decisions` type, omits/adds a portfolio ID, or returns a non-finite group metric", "group", "7 / 5", "Full snapshot", "Other groups finish normally. Debug locally with `trellis.run` (`data=RUN_ID`) or run a full `trellis replay RUN_ID`."],
  ["Decide group", "Returns `Decisions(reasons=[...])` or raises `trellis.Reject` (e.g., solver infeasible)", "group", "7 / 5", "Full snapshot", "All portfolios in the group record those reasons; any `GroupMetrics` are still saved."],
  ["Fails one output"],
  ["Render", "Output render function raises", "none", "6", "Full snapshot", "Fix the output function and replay the run."],
  ["Deliver", "Destination rejects or cannot receive the output, or the process dies mid-send (`delivering`)", "none", "6", "Full snapshot", "Run `trellis publish` once the destination recovers; check the destination before `--again` for one left `delivering`."],
].map(r => r.length === 1 ? `<tr class="grp"><td colspan="6">${md(r[0])}</td></tr>` : `<tr><td data-l="Stage"><span><span class="stpl">${esc(r[0])}</span></span></td><td data-l="Failure"><span>${md(r[1])}</span></td><td data-l="Blast radius"><span>${sq(r[2])}</span></td><td data-l="Exit code"><span><span class="tag${r[3] === "3" ? "" : " bad"}">${r[3]}</span></span></td><td data-l="Saved on disk"><span>${md(r[4])}</span></td><td data-l="Recovery"><span>${md(r[5])}</span></td></tr>`).join("");

/* 9. from a spec to production. `l` is lane (0 analyst, 1 coding agent, 2 CI/CD & scheduler),
   `k` is artifact type (git, out, saved). */
const CS = [
  { t: ["Describe", "the change"], n: "Describe the change", l: 0, k: "git", left: ["README.md", "in git"],
    what: "Changes begin in plain business terms. Each model's `README.md` documents what it decides, what it reads, what it delivers, and its known limits. `trellis describe` prints the model's exact code contract as JSON so an agent can orient itself before opening source files.",
    who: "Analyst writes the spec; agent reads it alongside `trellis describe` and `AGENTS.md`.", proves: "Nothing automated yet; reviewers check that the README and diff agree.", leaves: "Updated `README.md` in git (`describe` prints to stdout).",
    ex: ["models/income/README.md, then uv run trellis describe income", "## What it decides\nFor each portfolio, a target amount for each of the `top` items it holds that score best, among\nthose scoring at least `min_score`. The amounts split the portfolio's budget in proportion to score, so they\nadd up to the budget.\n\n\"results\": {\"targets\": {\"key\": [\"item_id\"], \"columns\": {\"item_id\": {...}, \"amount\": {...}}}},\n\"metrics\": {\"properties\": {\"items\": {...}, \"allocated\": {...}}, \"required\": [\"items\", \"allocated\"]},\n\"outputs\": {\"targets\": {\"to\": \"targets_file\", \"render\": \"targets\"}}"] },
  { t: ["Scaffold", "model"], n: "Scaffold from the skeleton", l: 1, k: "git", left: ["models/NAME/", "in git"], opt: 1,
    what: "New models start from the skeleton, which ships with a fixture, default params, and passing tests. `trellis new model` creates the directory, registers its entry point in `pyproject.toml`, and adds a row to the root README. Existing models skip this step.",
    who: "Agent, following `trellis docs agent-guide`.", proves: "Baseline passes every check before any domain code is written.", leaves: "New `models/NAME/` folder in git.",
    ex: ["uv run trellis new model ladder", "created /home/you/sma-optimizer/models/ladder\n\nwhat it wrote:\nmodels/ladder/\n  main.py  model.py  outputs.py  README.md\n  datasets/  params/default.json\n  tests/  builders.py  test_contract.py  test_model.py  fixture/"] },
  { t: ["Edit", "the model"], n: "Implement the change", l: 1, k: "git", left: ["git diff", "in git"],
    what: "The agent updates `model.py`, keeps the fixture, default params, and README in sync, and adds unit tests using `tests/builders.py` so each test spells out only the rows it cares about. Here `decide` rounds targets to cents, and the README updates accordingly.",
    who: "Agent, following `trellis docs agent-guide`.", proves: "Nothing yet.", leaves: "Working tree diff.",
    ex: ["models/income/model.py", " def decide(portfolio: Portfolio, shared: Shared, params: Params) -> Results:\n     ...\n     chosen = eligible.sort_values([\"score\", \"item_id\"], ascending=[False, True]).head(params.top)\n-    amounts = portfolio.budget * chosen[\"score\"] / chosen[\"score\"].sum()\n+    amounts = (portfolio.budget * chosen[\"score\"] / chosen[\"score\"].sum()).round(2)"] },
  { t: ["Run", "checks"], n: "Run local checks", l: 1, k: "out", left: ["exit code 0", "stdout only"],
    what: "`pytest`, `ruff`, and `ty` must all pass. Six contract tests catch invalid default params, rejected fixture portfolios, invalid plans, unpicklable prepared portfolios, unbound SQL parameters, and accidental I/O imports. Because the suite runs in milliseconds, the agent runs it after every edit.",
    who: "Agent locally, then the first CI stage on Linux and Windows.", proves: "Hooks pass unit tests, the contract holds, and `Meta` and the manifest are valid.", leaves: "Exit code and console output.",
    ex: ["uv run pytest", "models/income/tests/test_contract.py ........                            [ 66%]\nmodels/income/tests/test_model.py ....                                   [100%]\n\n======================= 12 passed, 1 deselected in 0.19s ======================="] },
  { t: ["Run on", "fixture"], n: "Run on the fixture", l: 1, k: "saved", left: ["snapshot", "in snapshots/"],
    what: "Executes the full loop on fixture CSVs (load, prepare, decide, validate, save, render) with no database or `.env` file. Prints a summary per portfolio and writes a snapshot whose `run.json` records the git SHA and `dirty: true` for uncommitted work.",
    who: "Agent (the agent guide's checks finish with this run).", proves: "End-to-end execution succeeds and all outputs render.", leaves: "Snapshot in `snapshots/` with inputs, results, outputs, and `run.json`.",
    ex: ["uv run python models/income/main.py     # with data=\"tests/fixture\"", "run 01a23f3a-0f3e-74cb-b796-415b6cf9f4d9\nportfolio_id   status  seconds  items  allocated\n          P1 accepted 0.004753    3.0     999.99\n          P2 accepted 0.003361    2.0     500.00\n\nsnapshots/01a23f3a-0f3e-74cb-b796-415b6cf9f4d9/run.json\n  \"code\": {\"git_sha\": \"d6682a11c4a4...\", \"image\": null, \"dirty\": true},"] },
  { t: ["Regress", "saved runs"], n: "Regress against saved runs", l: 1, k: "out", left: ["diff CSV", "exit code 5"],
    what: "Replays recent saved runs under the new code using each run's original params, reporting every changed row, metric, and status. Even when all unit tests pass, `regress` flags that P1 now allocates 999.99 instead of 1,000, leaving the sign-off decision to the analyst.",
    who: "Analyst or agent on demand (not a CI gate).", proves: "Exact behavioral diff against historical snapshots. Point at production's snapshot root to regress against live history.", leaves: "CSV diff printed to stdout (or `--out`). Exits 5 if anything changed.",
    ex: ["uv run trellis regress income     # the run id is shortened here", "run_id,portfolio_id,status_before,status_after,table,key,column,before,after\n01a23f39,P1,accepted,accepted,targets,\"{\"\"item_id\"\": \"\"A\"\"}\",amount,444.44444444444446,444.44\n01a23f39,P1,accepted,accepted,targets,\"{\"\"item_id\"\": \"\"B\"\"}\",amount,333.3333333333333,333.33\n01a23f39,P1,accepted,accepted,targets,\"{\"\"item_id\"\": \"\"C\"\"}\",amount,222.22222222222223,222.22\n01a23f39,P1,accepted,accepted,,,allocated,1000.0,999.99\n\nexit code 1"] },
  { t: ["Run", "in QA"], n: "Run the QA suite", l: 2, k: "saved", left: ["2 snapshots", "labeled e2e"],
    what: "On `main`, CI builds the container image with the commit SHA baked in and runs the QA suite against QA sources. The suite aborts immediately unless configured for QA, runs each model on its first three QA portfolios, replays from the snapshot, and verifies identical statuses and result tables.",
    who: "CI pipeline (repos ship with a stub `azure-pipelines.yml` ready for firm templates).", proves: "Real SQL queries execute, live rows validate, runs complete, and replays are deterministic.", leaves: "One passing e2e test per model and two `purpose=e2e` snapshots under QA's snapshot root.",
    ex: ["uv run --env-file .env.qa pytest -m e2e", "the suite runs, for each model:\n  trellis run income --params models/income/params/default.json\n      --portfolios ID1 ID2 ID3 --label purpose=e2e\n  trellis replay RUN_ID --label purpose=e2e\n\noutside QA it stops before any query:\n  refusing to run the e2e suite outside QA:\n  FI_ENVIRONMENT (prod) is not qa, which trellis_e2e_environment names"] },
  { t: ["Run in", "production"], n: "Run in production and audit later", l: 2, k: "saved", left: ["snapshot", "& JSON logs"],
    what: "The scheduler runs the built image. `run.json` captures the trellis version, baked commit SHA, image name (via `TRELLIS_IMAGE`), params hash, labels, and dataset provenance; every JSON log line carries the run ID. Any run can be reproduced later via `trellis replay RUN_ID` or stepped through locally with `trellis.run(model, data=RUN_ID, portfolios=[\"P1\"], workers=1)`.",
    who: "Scheduler runs it; analysts or agents audit snapshots read-only from desktops.", proves: "Full provenance: exact code, params, and data behind every decision.", leaves: "Production snapshot, scheduler exit code, and structured JSON logs.",
    ex: ["TRELLIS_SNAPSHOT_ROOT/RUN_ID/run.json", "\"trellis_version\": \"0.5.0\",\n\"params_file\": {\"path\": \"models/income/params/default.json\",\n                \"sha256\": \"f2a0a6a67b1c...\", \"git_commit\": null},\n\"labels\": {\"purpose\": \"production\"},\n\"code\": {\"git_sha\": \"d6682a11c4a4...\", \"image\": \"IMAGE\", \"dirty\": null},\n\"datasets\": {\"scores\": {\"source\": \"warehouse\", \"layer\": \"source\", \"rows\": 1840, ...}, ...},"] },
];
const LANES = ["Analyst", "Coding agent", "CI/CD & scheduler"];
let ccur = 5; const csvg = $("#chfig svg");
function drawChange() {
  const W = csvg.parentElement.clientWidth - 40; let o = "";
  const g = (i, body) => `<g data-c="${i}" role="button" tabindex="0" aria-label="Step ${i + 1}: ${CS[i].n}" aria-pressed="${i === ccur}">${body}</g>`;
  const box = (i, x, y, w, h) => { const s = CS[i], z = role(""); return (i === ccur ? rect(x - 4, y - 4, w + 8, h + 8, "none", 10, "var(--ink)", 2) : "") + rect(x, y, w, h, z.fill, 7, z.edge, 1.25, s.opt ? 'stroke-dasharray="4 3"' : "") + text(x + w / 2, y + h / 2 - 2, s.t[0], "h", "middle") + text(x + w / 2, y + h / 2 + 14, s.t[1], "", "middle", "var(--ink2)") + num(x + 1, y + 1, i); };
  if (W >= 760) {
    const pad = 10, lh = 84, gap = 8, sh = 46, cw = (W - 2 * pad) / 8, sw = Math.min(cw - 16, 124), by = 3 * (lh + gap), bh = 78, H = by + bh;
    csvg.setAttribute("height", H);
    const cx = i => pad + cw * i + cw / 2, sy = i => CS[i].l * (lh + gap) + 30;
    LANES.forEach((t, l) => { o += rect(0, l * (lh + gap), W, lh, "var(--pick)", 9).replace("style=\"", "style=\"opacity:.6;") + text(12, l * (lh + gap) + 20, t, "h", "start", "var(--ink2)"); });
    o += rect(0, by, W, bh, "var(--saved-bg)", 9).replace("style=\"", "style=\"opacity:.55;") + text(12, by + 20, "Artifacts produced", "h", "start", "var(--saved-ink)");
    CS.forEach((s, i) => {
      o += `<path d="M${cx(i)} ${sy(i) + sh + 1}V${by + 30}" style="stroke:var(--line2);stroke-width:1.25;stroke-dasharray:2 3"/>`;
      if (i) { const a = [cx(i - 1) + sw / 2 + 2, sy(i - 1) + sh / 2], z = [cx(i) - sw / 2 - 3, sy(i) + sh / 2], mx = (a[0] + z[0]) / 2; o += arrow(a[1] === z[1] ? [a, z] : [a, [mx, a[1]], [mx, z[1]], z]); }
    });
    CS.forEach((s, i) => {
      const x = cx(i) - sw / 2, on = i === ccur, k = s.k;
      o += rect(x, by + 30, sw, 40, k === "saved" ? "var(--saved-bg)" : "var(--raise)", 6, k === "saved" ? "var(--saved)" : on ? "var(--ink2)" : "var(--line2)", on ? 1.75 : 1.25, k === "out" ? 'stroke-dasharray="3 3"' : "") + text(cx(i), by + 47, s.left[0], "s h", "middle", k === "saved" ? "var(--saved-ink)" : "var(--ink)") + text(cx(i), by + 62, s.left[1], "s", "middle", k === "saved" ? "var(--saved-ink)" : "");
      o += g(i, box(i, x, sy(i), sw, sh));
    });
  } else {
    const rh = 58, sw = 128; csvg.setAttribute("height", CS.length * rh);
    o += `<path d="M${10 + sw / 2} 20V${CS.length * rh - 30}" style="stroke:var(--line2);stroke-width:1.5"/>`;
    CS.forEach((s, i) => { o += g(i, box(i, 10, 6 + i * rh, sw, 44)) + text(sw + 24, 6 + i * rh + 20, LANES[s.l], "s") + text(sw + 24, 6 + i * rh + 36, "produces " + s.left[0], "s"); });
  }
  csvg.innerHTML = o;
}
function cpick(i) {
  ccur = Math.max(0, Math.min(CS.length - 1, i)); const s = CS[ccur];
  $("#chtitle").textContent = `Step ${ccur + 1} of ${CS.length}: ${s.n}`;
  $("#chprev").disabled = ccur === 0; $("#chnext").disabled = ccur === CS.length - 1;
  $("#chex").innerHTML = `<b>${esc(s.ex[0])}</b><pre>${esc(s.ex[1]).replace(/^([-+]) .*$/gm, m => `<span class="${m[0] === "-" ? "del" : "add"}">${m}</span>`)}</pre>`;
  $("#chcap").innerHTML = `<dl class="steps">${[["What happens", s.what], ["Owner", s.who], ["Verifies", s.proves], ["Artifacts", s.leaves]].map(([h, p]) => `<div><dt>${h}</dt><dd>${md(p)}</dd></div>`).join("")}</dl>`;
  drawChange();
}
pickable(csvg, "data-c", i => { cpick(+i); const el = csvg.querySelector(`[data-c="${i}"]`); if (document.activeElement !== document.body && el) el.focus({ preventScroll: true }); });
$("#chprev").onclick = () => cpick(ccur - 1); $("#chnext").onclick = () => cpick(ccur + 1);
new ResizeObserver(drawChange).observe(csvg.parentElement); cpick(5);

/* 10. the repo: each entry is [path, purpose, provenance label, 1 if generated by `trellis new repo`] */
const FT = [["sma-optimizer/", ""], ["  README.md", "Repo overview and where each change belongs"], ["  AGENTS.md", "Points coding agents at `trellis docs agent-guide`"], ["  .gitignore", "Ignores .env files, snapshots/ and deliveries/"], ["  pyproject.toml", "Trellis version constraint and model entry points"], ["  .env.example", "Template for local environment files"], ["  .env, .env.qa, .env.prod", "Environment settings and credentials (gitignored)", "copied locally"], ["  environments.example.toml", "Sources and destinations per environment"], ["  Dockerfile, azure-pipelines.yml", "Container image and CI pipeline stub"], ["  snapshots/", "Local snapshots from Python runs (gitignored)", "created on first run"], ["  deliveries/", "Where dev's parquet-table destination writes (gitignored)", "created on first delivery"], ["  tests/e2e/test_smoke.py", "QA end-to-end test suite"], ["  models/income/", "Model package"], ["    README.md", "Business spec and known limits"], ["    main.py", "Desktop entry point"], ["    model.py", "Declarations and hooks"], ["    outputs.py", "Output render functions"], ["    datasets/", "One module per dataset"], ["    datasets/sql/", "SQL files per dataset"], ["    params/default.json", "Default parameters"], ["    tests/builders.py", "Minimal row builders for unit tests"], ["    tests/test_contract.py", "Eight contract tests"], ["    tests/test_model.py", "Behavior tests"], ["    tests/fixture/", "Dataset CSVs plus fixture.json"], ["  models/shared/", "Shared utilities across models", "added with 2nd model"]];
$("#ft").innerHTML = FT.map(([f, d, from, made], i) => `<li data-i="${i}"${from && !made ? ' class="late"' : ""}><code>${f}</code>${d ? `<span>${d}</span>` : ""}${from ? `<em>${from}</em>` : ""}</li>`).join("");
const RB = [
  ["Run the model", [14, 6, 9], "Execute `main.py`, which contains a single `trellis.run(...)` call naming the params file, `.env` file, and optional portfolios. Results save into local `snapshots/`."],
  ["Run on QA or prod data", [14, 6], "Set `env_file=\".env.qa\"` or `env_file=\".env.prod\"` in `main.py`. Each `.env.*` file holds non-secret environment selectors, while `ficore auth login` fetches secrets from Key Vault in memory. See the figure below."],
  ["Run on local mock data", [14, 23], "Pass `data=\"tests/fixture\"` in `main.py` to run offline, or `data=\"mock\"` with CSVs for whichever datasets you want to override."],
  ["Change a parameter", [19, 15], "Edit `params/default.json` to change a default value, or add a field to `Params` in `model.py`."],
  ["Add a dataset", [17, 18, 15, 23], "Add a dataset module in `datasets/` and its SQL in `datasets/sql/`, wire it onto `Data` in `model.py`, and add a matching CSV in `tests/fixture/`."],
  ["Change decision logic", [15, 22, 20], "Update `decide`, `decide_group`, or `plan` (and upstream hooks) in `model.py`, and add a behavior test using `tests/builders.py` or `trellis.testing.group(...)`."],
  ["Add a result table", [15], "Define a row model in `model.py` and add a `Table` attribute to `Results`."],
  ["Add an output", [16, 15, 7], "Add a render function in `outputs.py`, register an `Output` on `Outputs` in `model.py`, and configure its destination in the environments file."],
  ["Run a what-if", [14], "Pass `patches=\"whatif\"` in `main.py` pointing to row-patch files keyed by primary key. What-if runs never deliver."],
  ["Debug a rejection", [14, 9], "Call `run(model, data=\"RUN_ID\", portfolios=[\"P1\"], workers=1)` (or full `replay(model, \"RUN_ID\")`) in `main.py`. Trellis searches local `snapshots/` first, then the snapshot root named in the active `.env`, saving locally without delivering."],
  ["Compare parameter sets", [14, 19], "Call `sweep(...)` in `main.py` against a saved run, passing one params file per variant."],
  ["Use a coding agent", [2, 1], "`AGENTS.md` points the agent at `uv run trellis docs agent-guide`, the guide shipped with the installed trellis, so nothing in the repo can drift from it."],
  ["Add a second model", [4, 1, 24], "`trellis new model NAME` scaffolds `models/NAME/`, registers its entry point in `pyproject.toml`, updates the README, and creates `models/shared/` when adding the second model."],
  ["Upgrade trellis", [4], "Bump the version range in `pyproject.toml` and run `uv sync`; the agent guide and docs come with the package."],
];
$("#rbtn").innerHTML = RB.map((r, i) => `<button class="chip" data-i="${i}">${r[0]}</button>`).join("");
function repo(i) { press($$("#rbtn .chip"), $$("#rbtn .chip")[i]); $$("#ft li").forEach(l => l.classList.toggle("on", RB[i][1].includes(+l.dataset.i))); $("#rsay").innerHTML = md(RB[i][2]); }
$("#rbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) repo(+b.dataset.i); });
repo(1);

/* settings resolution: `.env` picks an environments.toml section; Python vs CLI determines snapshot root and delivery. */
const ENVS = {
  ".env": { e: "dev", root: "snapshots", rootsay: "`snapshots/` in the repo (`dev`'s `snapshot_root`)", reads: "The `dev` warehouse, falling back to local files for any dataset present in `dev`'s configured `data` folders.", dest: ['kind = "parquet-table"', 'root = "deliveries"'], to: "a Parquet table under `deliveries/`" },
  ".env.qa": { e: "qa", root: "//qa-share/trellis/snapshots", rootsay: "`//qa-share/trellis/snapshots` (QA's `snapshot_root`)", reads: "QA's warehouse using read-only credentials in `.env.qa`.", dest: ['kind = "noop"'], to: "nowhere: QA's `noop` skips it" },
  ".env.prod": { e: "prod", root: "//prod-share/trellis/snapshots", rootsay: "`//prod-share/trellis/snapshots` (prod's `snapshot_root`)", reads: "Production's warehouse using read-only credentials in `.env.prod`.", dest: ['kind = "mssql"', 'table = "staging.targets"', 'mode = "replace_as_of"'], to: "the `staging.targets` table" },
};
let efile = ".env.qa", epy = true;
function settings() {
  const v = ENVS[efile];
  $("#setfig").innerHTML = [
    ["Invocation", epy ? "models/income/main.py" : "terminal or scheduler", epy ? `run(model,\n    params="params/default.json",\n    env_file="[[${efile}]]")` : `uv run trellis run income --publish \\\n  --env-file [[${efile}]] --params \\\n  models/income/params/default.json`],
    ["Settings file", efile + " at repo root", `FI_ENVIRONMENTS=environments.example.toml\nFI_ENVIRONMENT=[[${v.e}]]\n# secrets resolved lazily via ficore auth login`],
    ["Environments file", "one section per environment", ["dev", "qa", "prod"].map(e => e === v.e ? `[[[environments.${e}]]]\nsnapshot_root = "${v.root}"\n[[[environments.${e}]].sources.warehouse]\nkind = "mssql"\n[[[environments.${e}]].destinations.targets_file]\n${v.dest.join("\n")}` : `[environments.${e}. ...]`).join("\n")],
  ].map(([h, f, code]) => `<li><b>${h}</b><small>${f}</small><pre>${marks(code)}</pre></li>`).join("")
    + `<li class="out"><dl><div><dt>Reads from</dt><dd>${md(v.reads)}</dd></div><div><dt>Saves to</dt><dd>${md(epy ? "Local `snapshots/` in the repo, regardless of which `.env` file is active." : v.rootsay + ".")}</dd></div><div><dt>Delivers to</dt><dd>${md(epy ? "Nowhere. Python runs render outputs to the snapshot and stop." : "Configured destination: " + v.to + ".")}</dd></div></dl></li>`;
}
$$("#sfile button").forEach(b => { b.onclick = () => { efile = b.dataset.f; press($$("#sfile button"), b); settings(); }; });
$$("#sfrom button").forEach(b => { b.onclick = () => { epy = b.dataset.p === "1"; press($$("#sfrom button"), b); settings(); }; });
settings();

/* 11. commands: per column, 2 always, 1 only with some options */
const CH = ["Opens sources", "Reads snapshot", "Decides", "Saves snapshot", "Delivers", "Writes repo files"], CC = ["io", "saved", "pure", "saved", "io", "mute"];
const CMD = [
  ["Run a model"],
  ["run", [2, 1, 2, 2, 1, 0], "Decides portfolios, saves a snapshot, and delivers with `--publish`.", "trellis run MODEL [--publish] [--fixture]\n  [--params FILE] [--param PATH=VALUE]...\n  [--as-of DATE] [--portfolios ID ...]\n  [--data ENTRY]... [--patches FOLDER]...\n  [--label KEY=VALUE] [--workers N]", "Dry-run by default: renders outputs into the snapshot without delivering. Pass `--publish` to deliver non-`reviewed` outputs to their configured destinations (combining `--publish` with `--fixture`, `--data` or `--patches` fails fast). `trellis.run` in Python saves to local `snapshots/` and never delivers.", "trellis.run(model)", "0, 1, 3, 4, 5, 6, 7"],
  ["load", [2, 1, 0, 2, 0, 0], "Loads and validates datasets, saving inputs without deciding.", "trellis load MODEL [--as-of DATE]\n  [--portfolios ID ...] [--data ENTRY]...\n  [--patches FOLDER]... [--params FILE]\n  [--label KEY=VALUE]", "Useful for pre-flight data checks or capturing inputs for later replay. From Python, `trellis.load` returns the frames in memory without writing a snapshot.", "trellis.load(model)", "0, 1, 3, 4, 5"],
  ["replay", [1, 2, 2, 2, 0, 0], "Re-decides an entire saved run using current model code.", "trellis replay RUN [--params FILE]\n  [--param PATH=VALUE]... [--data ENTRY]... [--patches FOLDER]...\n  [--label KEY=VALUE] [--workers N]", "`RUN` accepts a run ID, `latest`, `prev`, a path, or a URL. Always replays every portfolio and re-runs `plan` afresh. Opens live sources only for newly added datasets; renders without delivering.", "trellis.replay(model, run)", "same as run"],
  ["plan", [2, 1, 0, 0, 0, 0], "Loads data, prepares portfolios, and prints the model's plan without deciding.", "trellis plan MODEL [--fixture] [--params FILE]\n  [--param PATH=VALUE]... [--as-of DATE] [--portfolios ID ...]\n  [--data ENTRY]... [--patches FOLDER]...\n  [--workers N]", "Validates `plan(ready, shared, params)` and prints a compact summary of the resulting Series-Parallel tree (waves, groups, chains, solo steps). Saves nothing and delivers nothing.", "trellis.runs.plan_run", "0, 1, 3, 4, 5"],
  ["publish", [0, 2, 0, 0, 2, 0], "Delivers pending or failed outputs from a saved run.", "trellis publish RUN\n  [--only NAME ...] [--again NAME ...]", "Sends outputs currently in `rendered` or `failed` state; already-delivered outputs, and ones a dead process left `delivering`, resend only if named by `--again`. Updates `outputs/status.json` in place without creating a new snapshot.", "", "0, 1, 2, 6"],
  ["Research"],
  ["runs", [0, 2, 0, 0, 0, 0], "Lists decided runs, newest first.", "trellis runs [MODEL]\n  [--snapshot-root ROOT] [--last N] [--out FILE]", "Outputs CSV (default: last 50 runs).", "", "0, or 1 on error"],
  ["show", [0, 2, 0, 0, 0, 0], "Prints a saved run in brief.", "trellis show RUN|latest|prev\n  [--model MODEL] [--json]", "Its state, portfolios accepted and rejected with reasons, result tables' rows, and each output's state and destination.", "", "0, or 1 on error"],
  ["diff", [0, 2, 0, 0, 0, 0], "Compares two saved runs' results.", "trellis diff BEFORE AFTER [--model MODEL]\n  [--atol X] [--rtol X] [--samples N]", "Statuses, metrics, group metrics and each result table, by key, through `fi_core.diff`.", "", "0 if the same, 5 if they differ, 1 on error"],
  ["sweep", [0, 2, 2, 0, 0, 0], "Evaluates multiple params files against one saved run.", "trellis sweep RUN VARIANTS\n  [--out FILE] [--workers N]", "Validates every params file up front and re-runs `plan` per variant. When groups run, includes `group_id` and `group.NAME` columns. In Python, `sweep` also accepts a parameter `grid`.", "trellis.sweep(model, run, params=[...])", "0, or 1 on error"],
  ["regress", [0, 2, 2, 0, 0, 0], "Replays recent runs and reports every changed result.", "trellis regress MODEL\n  [--snapshot-root ROOT] [--last N]\n  [--label KEY=VALUE] [--atol X] [--rtol X]\n  [--samples N] [--out FILE] [--workers N]", "Diffs result tables row by row alongside metrics, group metrics and statuses across the last 20 runs by default, skipping replays and what-ifs.", "trellis.research.regress", "0 if unchanged, 5 if changed, 1 on error"],
  ["describe", [0, 0, 0, 0, 0, 0], "Exports a model's contract as JSON.", "trellis describe MODEL", "Prints the params schema, dataset graph, load order, decision hooks (`decide`, `decide_group`, `takes_earlier`), result tables, `metrics`, `group_metrics`, outputs, and `meta`. Opens no sources, making it a fast entry point for coding agents.", "trellis.research.describe", "0, or 1 on error"],
  ["manifest", [0, 0, 0, 0, 0, 0], "Exports flat v3 `manifest.json` for scheduled jobs.", "trellis manifest [MODEL ...]\n  [--environments FILE] [--environment NAME]\n  [--image IMG] [--repo NAME] [--output FILE]", "Emits one job entry per model (or per `Meta.schedules` entry) with `--publish`, `schedule_timezone`, normalized Asset `consumes`, and static `${VAR}` secret extraction, without opening any source.", "trellis.manifest.export_manifest", "0, or 1 on error"],
  ["Repo scaffolding & maintenance"],
  ["new repo", [0, 0, 0, 0, 0, 2], "Scaffolds a new model repository with one starter model.", "trellis new repo NAME MODEL\n  (--index URL | --trellis-path PATH)\n  [--template TEMPLATE] [--dir DIR]\n  [--no-sync]", "Copies the built-in skeleton (or a custom template path/URL), runs `git init` and `uv sync`, and leaves the initial commit to you.", "", "0, or 1 on error"],
  ["new model", [0, 0, 0, 0, 0, 2], "Adds a model to the current repository.", "trellis new model NAME\n  [--template TEMPLATE] [--no-sync]", "Creates `models/NAME/`, registers its entry point in `pyproject.toml`, updates the README, and adds `models/shared/` when scaffolding the second model.", "", "0, or 1 on error"],
  ["doctor", [1, 0, 0, 0, 0, 0], "Checks what a live run of a model needs, loading no data.", "trellis doctor MODEL", "Params, `Meta`, the environment, every source and destination it uses defined, every `${VAR}` set, the snapshot root writable, and a fixture.", "", "0, or 1 if a check failed"],
  ["docs", [0, 0, 0, 0, 0, 0], "Lists or prints bundled documentation pages.", "trellis docs [PAGE]", "Docs ship inside the package so they always match the installed version: a tutorial, 12 how-to guides, reference, architecture notes, and `agent-guide`, which a repo's `AGENTS.md` points at.", "", "0, or 1 if page not found"],
];
const dots = (v, cols) => v.map((k, i) => `<td>${k ? `<span class="dot${k === 2 ? " f" : ""}" style="--c:var(--${cols[i]})" role="img" aria-label="${k === 2 ? "always" : "with options"}"></span>` : ""}</td>`).join("");
$("#cmx").innerHTML = `<thead><tr><th>Command</th>${CH.map(h => `<th><span>${h}</span></th>`).join("")}</tr></thead><tbody>` + CMD.map((r, i) => r.length === 1 ? `<tr class="grp"><td colspan="7">${r[0]}</td></tr>` : `<tr class="pick" data-i="${i}"><td><button aria-pressed="false"><code>${r[0]}</code></button></td>${dots(r[1], CC)}</tr>`).join("") + "</tbody>";
function showCmd(i) {
  const r = CMD[i];
  $$("#cmx tr.pick").forEach(t => { const on = t.dataset.i === String(i); t.classList.toggle("sel", on); $("button", t).setAttribute("aria-pressed", String(on)); });
  $("#cmd").innerHTML = `<h3>trellis ${r[0]}</h3><p style="margin-top:4px">${r[2]}</p><pre>${esc(r[3])}</pre><p>${md(r[4])}</p><dl>${r[5] ? `<dt>Python API</dt><dd>${c(r[5])}</dd>` : ""}<dt>Exit codes</dt><dd>${r[6]}</dd></dl>`;
}
$("#cmx").addEventListener("click", e => { const t = e.target.closest("tr.pick"); if (t) showCmd(+t.dataset.i); });
showCmd(1);

/* 12. tests. What each verification layer checks and what it misses. */
$("#ladder tbody").innerHTML = [
  ["Behavior tests", "tests/test_model.py", "pure", "Small synthetic inputs built with `tests/builders.py`.", "Hook logic matches expected outputs for those inputs.", "Real-world data edge cases, loading, and SQL.", "Every `pytest`"],
  ["Contract tests", "tests/test_contract.py", "pure", "Fixture CSVs, default params, `plan` validity, prepared portfolio pickling, SQL parameter bindings, and module imports.", "Default params validate; all fixture portfolios pass with declared metrics; `plan` partitions ready portfolios cleanly; prepared portfolios pickle; SQL bindings match needs; model code cannot import I/O.", "Whether SQL actually executes or returns valid live rows; output rendering.", "Every `pytest`"],
  ["Fixture run", "main.py (data=\"tests/fixture\")", "saved", "Full pipeline over fixture CSVs.", "Load, decide, validate, snapshot write, and output rendering all succeed end to end.", "Live SQL queries and delivery destinations (Python runs never deliver).", "Manually, or `trellis run MODEL --fixture`"],
  ["Regress", "trellis regress MODEL", "saved", "Last 20 saved runs with their original params (offline).", "Exact rows, metrics, and statuses changed by a code edit.", "Whether those differences are desirable (analyst sign-off); live SQL.", "Manually (not a CI gate)"],
  ["QA e2e suite", "pytest -m e2e", "io", "Live QA sources for three portfolios per model.", "Real queries execute, live rows validate, runs complete, and replays match statuses and result tables.", "Business correctness of numbers; metrics, reasons, outputs, and portfolios beyond the first three.", "CI after image build, or locally with `.env.qa`"],
].map(([n, f, z, on, yes, no, when]) => `<tr><td><b class="lad${z ? " " + z : ""}">${n}</b><span class="call">${esc(f)}</span></td><td data-l="Scope"><span>${md(on)}</span></td><td data-l="Catches"><span>${md(yes)}</span></td><td data-l="Blind spots"><span>${md(no)}</span></td><td data-l="When run"><span>${md(when)}</span></td></tr>`).join("");

/* the fixture, followed through the contract test. `stop` is the column the test fails in; messages are verbatim. */
const FXF = { portfolios: [["portfolio_id", "budget"], ["P1", "1000"], ["P2", "500"]], scores: [["item_id", "score"], ["A", "4"], ["B", "3"], ["C", "2"], ["D", "1"], ["E", "1"]], positions: [["portfolio_id", "item_id", "amount"], ["P1", "A", "10"], ["P1", "B", "20"], ["P1", "C", "5"], ["P1", "D", "1"], ["P2", "B", "4"], ["P2", "E", "7"]] };
const FXS = [
  { n: "Default fixture", params: '{"top": 3, "min_score": 0.0}', stop: 9, say: "6 passed",
    hooks: [["P1", "holds A, B, C, and D (scores 4, 3, 2, 1). Top three split its 1,000 budget by score."], ["P2", "holds B and E (scores 3, 1). Both split its 500 budget."]],
    res: [["P1", "accepted", ["A 444.44", "B 333.33", "C 222.22"], "items 3.0, allocated 1000.0"], ["P2", "accepted", ["B 375.00", "E 125.00"], "items 2.0, allocated 500.0"]],
    cap: "Loads the fixture with `trellis.load(model, data=fixture, env_file=None)` and runs `trellis.decide` in memory. Passes when every portfolio is accepted and reports the declared metrics; writes nothing to disk." },
  { n: "min_score = 3.5", params: '{"top": 3, "[[min_score": 3.5]]}', stop: 3, say: "income rejects portfolios of its fixture /home/you/sma-optimizer/models/income/tests/fixture:\nP2: no item scores at least 3.5",
    hooks: [["P1", "holds only A above 3.5, so A receives the full 1,000."], ["P2", "holds B (3) and E (1); neither reaches 3.5, so `decide` returns a rejection reason."]],
    res: [["P1", "accepted", ["A 1000.00"], "items 1.0, allocated 1000.0"], ["P2", "rejected", [], "no item scores at least 3.5"]],
    cap: "If a param or hook edit causes a fixture portfolio to be rejected, the test fails with the rejection reason. Either the change is unintended or the fixture needs updating." },
  { n: "Invalid cell type", params: '{"top": 3, "min_score": 0.0}', stop: 1, bad: ["scores", 2, 1, "high"], say: "scores: 1 of 5 rows fail validation\nscores.score at item_id 'B': Input should be a valid number, unable to parse string as a number (got 'high')",
    cap: "CSV cells arrive as strings and are parsed by the dataset's row model. Invalid values fail the load and report the dataset, column, and row key, matching production query validation." },
  { n: "Missing CSV", params: '{"top": 3, "min_score": 0.0}', stop: 1, gone: "scores", say: "income's fixture /home/you/sma-optimizer/models/income/tests/fixture has no file for ['scores']: add NAME.csv or NAME.parquet for each",
    cap: "Every declared dataset must have a matching fixture file, so adding a dataset to `Data` fails this test until offline fixture data is added too." },
];
$("#fxbtn").innerHTML = FXS.map((s, i) => `<button class="chip" data-i="${i}">${s.n}</button>`).join("");
function fixture(i) {
  const s = FXS[i]; press($$("#fxbtn .chip"), $$("#fxbtn .chip")[i]);
  const tbl = k => s.gone === k ? `<div class="gone">${k}.csv<br>missing</div>` : `<table class="mini"><caption>${k}.csv</caption>${FXF[k].map((r, y) => `<tr>${r.map((v, x) => { const b = s.bad && s.bad[0] === k && s.bad[1] === y && s.bad[2] === x; return y ? `<td${b ? ' class="x"' : ""}>${b ? s.bad[3] : v}</td>` : `<th>${v}</th>`; }).join("")}</tr>`).join("")}</table>`;
  const off = k => s.stop < k ? ' class="off"' : "", at = k => s.stop === k ? " bad" : "";
  $("#fx").innerHTML = `<li><b>Fixture files</b><small>models/income/tests/fixture/</small><div class="files">${tbl("portfolios")}${tbl("scores")}${tbl("positions")}</div><span class="r">fixture.json  {"as_of_date": "2026-10-16"}</span></li>`
    + `<li class="io${at(1)}"><b>Trellis loads</b><small>no .env, no database</small><p>Each CSV fulfills its dataset directly: no SQL runs and no needs are computed.</p><p>Every row still goes through schema and key validation.</p>${s.stop === 1 ? '<span class="r x">load fails here</span>' : '<span class="r">portfolios  2 rows\npositions   6 rows\nscores      5 rows</span>'}</li>`
    + `<li${s.stop < 2 ? ' class="pure off"' : ' class="pure"'}><b>Hooks decide</b><small>params/default.json</small><span class="r">${marks(s.params)}</span>${(s.hooks || []).map(([p, t]) => `<p><b class="in">${p}</b> ${md(t)}</p>`).join("") || "<p>not reached</p>"}</li>`
    + `<li class="${s.stop === 3 ? "bad" : "saved"}${s.stop < 3 ? " off" : ""}"><b>Contract asserts</b><small>accepted + declared metrics</small>${(s.res || []).map(([p, st, rows, m]) => `<div class="res"><b class="in">${p}</b> <span class="${st === "rejected" ? "x" : "ok"}">${st}</span>${rows.length ? `<span class="r">${rows.join("\n")}</span>` : ""}<span class="m">${m}</span></div>`).join("") || "<p>not reached</p>"}</li>`;
  const say = $("#fxsay"); say.className = "say" + (s.stop < 9 ? " bad" : ""); say.textContent = s.say; $("#fxcap").innerHTML = md(s.cap);
}
$("#fxbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) fixture(+b.dataset.i); });
fixture(0);

/* the contract test for imports */
const IM = [["Clean", ["models.income.model", "models.shared.curves"], ""], ["Direct import", ["models.income.model", "requests"], "bad"], ["Transitive import", ["models.income.model", "models.shared.curves", "httpx"], "bad"]];
$("#ibtn").innerHTML = IM.map((m, i) => `<button data-i="${i}">${m[0]}</button>`).join("");
function imp(i) {
  const [, ch, bad] = IM[i]; press($$("#ibtn button"), $$("#ibtn button")[i]);
  $("#ichain").innerHTML = ch.map((m, k) => `<span class="${bad && k === ch.length - 1 ? "bad" : ""}">${m}</span>`).join("imports");
  const s = $("#isay"); s.className = "say " + bad;
  s.textContent = bad ? `income can reach I/O through its imports, which model code must not do: data arrives in its Data.\n${ch.join(" -> ")}` : "passed";
}
$("#ibtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) imp(+b.dataset.i); });
imp(2);

/* QA e2e walkthrough per model. `z` is io for steps touching QA sources/destinations. */
const QS = [
  { t: ["Verify", "QA guard"], n: "Verify QA environment guard", z: "",
    what: "Before any test runs, the `trellis_qa` fixture checks the pytest environment against two `pyproject.toml` settings: `FI_ENVIRONMENT` must equal `trellis_e2e_environment`, and the snapshot root (`TRELLIS_SNAPSHOT_ROOT`, or the environment's `snapshot_root`) must appear verbatim in `trellis_e2e_writes`.",
    runs: "uv run --env-file .env.qa pytest -m e2e", fail: "refusing to run the e2e suite outside QA:\nFI_ENVIRONMENT (prod) is not qa, which trellis_e2e_environment names", todo: "Fix your `.env` file rather than relaxing the guard. New repos leave `trellis_e2e_writes` empty until QA's root is explicitly configured." },
  { t: ["Pick 3", "portfolios"], n: "Sample three live portfolios", z: "io",
    what: "`trellis_qa.listed(model)` runs the model's `portfolios` query against QA in a read-only transaction and takes the first three IDs, preventing hardcoded test IDs from going stale.",
    runs: "model's portfolios query as of today", fail: "income does not list its portfolios in a `portfolios` dataset: pick them with QA.portfolios and a SELECT", todo: "Models without a `portfolios` dataset pass a custom `SELECT`/`WITH` SQL file to `trellis_qa.portfolios` returning `portfolio_id`." },
  { t: ["Run", "in QA"], n: "Run the model in QA", z: "io",
    what: "Invokes the CLI just as the scheduler does, using default params and the three sampled IDs. Runs the deployed image when `trellis_e2e_command` is set, or the local checkout otherwise. Reads QA sources, writes to QA's snapshot root, and delivers to QA destinations, which QA defines as `noop`.",
    runs: "trellis run income\n  --params models/income/params/default.json\n  --portfolios ID1 ID2 ID3 --label purpose=e2e", fail: "trellis run did not complete (exit 4):\n...the run's last log lines", todo: "Use the exit code to triage: 3 = data not ready, 4 = source unavailable (retry when QA recovers), 5 = schema drift in QA data or nothing accepted, 1 = check the `error` log line." },
  { t: ["Check", "snapshot"], n: "Validate snapshot outcomes", z: "saved",
    what: "Reads the saved snapshot and verifies that all three portfolios were decided and each is either accepted or rejected with explicit reasons. Rejections with reasons pass because infeasibility is valid domain behavior.",
    runs: "reads RUN_ID/ under QA snapshot root", fail: "the run decided ['ID1', 'ID2'], not ['ID1', 'ID2', 'ID3']\nrejected without reasons: ['ID3']", todo: "A rejection without reasons is a bug: file it with the run ID. To inspect a normal rejection, replay that portfolio locally with `env_file=\".env.qa\"`." },
  { t: ["Replay", "snapshot"], n: "Replay from snapshot", z: "saved",
    what: "Replays the run by ID offline against its saved inputs using the same code, writing a second snapshot.",
    runs: "trellis replay RUN_ID --label purpose=e2e", fail: "trellis replay did not complete (exit 1):\n...the replay's last log lines", todo: "A run that cannot replay cannot be audited later; inspect the `error` log line to fix." },
  { t: ["Compare", "results"], n: "Assert determinism", z: "saved",
    what: "Verifies identical portfolio statuses and sorted result tables between the original run and its replay (floats checked with pandas' default tolerance). Metrics, reasons, rendered outputs, and exit codes are excluded.",
    runs: "pandas assert_frame_equal on statuses and each result table", fail: "status, run then replayed\nresult table targets, run then replayed", todo: "Look for hidden nondeterminism: system clock reads, unseeded RNG, or wall-time solver cutoffs. Use `as_of_date`, a param seed, or deterministic iteration limits instead." },
];
let qcur = 2; const qsvg = $("#qafig svg");
function drawQa() {
  const W = qsvg.parentElement.clientWidth - 40, wide = W >= 700; let o = "";
  const box = (i, x, y, w, h) => { const s = QS[i], z = role(s.z); return `<g data-q="${i}" role="button" tabindex="0" aria-label="Step ${i + 1}: ${s.n}" aria-pressed="${i === qcur}">${i === qcur ? rect(x - 4, y - 4, w + 8, h + 8, "none", 10, "var(--ink)", 2) : ""}${rect(x, y, w, h, z.fill, 7, z.edge)}${text(x + w / 2, y + h / 2 - 2, s.t[0], "h", "middle")}${text(x + w / 2, y + h / 2 + 14, s.t[1], "", "middle", "var(--ink2)")}${num(x + 1, y + 1, i)}</g>`; };
  if (wide) {
    const g = W < 860 ? 14 : 26, w = (W - 10 - 5 * g) / 6, h = 50; qsvg.setAttribute("height", 96);
    o += text(5 + w + g, 86, "touches QA sources", "s", "start", "var(--io-ink)") + `<path d="M${5 + w + g} 70H${5 + 3 * w + 2 * g}" style="stroke:var(--io);stroke-width:2"/>`;
    o += text(5 + 3 * (w + g), 86, "offline snapshot checks", "s", "start", "var(--saved-ink)") + `<path d="M${5 + 3 * (w + g)} 70H${5 + 6 * w + 5 * g}" style="stroke:var(--saved);stroke-width:2"/>`;
    QS.forEach((s, i) => { const x = 5 + i * (w + g); if (i) o += arrow([[x - g + 2, 31], [x - 3, 31]]); o += box(i, x, 6, w, h); });
  } else {
    const rh = 58; qsvg.setAttribute("height", QS.length * rh);
    QS.forEach((s, i) => { o += box(i, 10, 6 + i * rh, 140, 44) + text(164, 6 + i * rh + 27, ["checks QA guard", "reads QA", "runs & writes QA", "reads snapshot", "replays snapshot", "diffs snapshots"][i], "s"); });
  }
  qsvg.innerHTML = o;
}
function qpick(i) {
  qcur = Math.max(0, Math.min(QS.length - 1, i)); const s = QS[qcur];
  $("#qtitle").textContent = `Step ${qcur + 1} of ${QS.length}: ${s.n}`;
  $("#qprev").disabled = qcur === 0; $("#qnext").disabled = qcur === QS.length - 1;
  $("#qcap").innerHTML = `<dl class="steps"><div><dt>What happens</dt><dd>${md(s.what)}</dd></div><div><dt>Command / check</dt><dd><span class="mono">${esc(s.runs)}</span></dd></div><div><dt>Failure message</dt><dd><span class="mono x">${esc(s.fail)}</span></dd></div><div><dt>Next step</dt><dd>${md(s.todo)}</dd></div></dl>`;
  drawQa();
}
pickable(qsvg, "data-q", i => { qpick(+i); const el = qsvg.querySelector(`[data-q="${i}"]`); if (document.activeElement !== document.body && el) el.focus({ preventScroll: true }); });
$("#qprev").onclick = () => qpick(qcur - 1); $("#qnext").onclick = () => qpick(qcur + 1);
new ResizeObserver(drawQa).observe(qsvg.parentElement); qpick(2);

/* the safeguard, with the real messages */
function gate() {
  const e = $("#ee").value, r = $("#er").value, w = $("#ew").value ? [$("#ew").value] : [], p = [];
  if (e !== "qa") p.push(`FI_ENVIRONMENT (${e || "not set"}) is not qa, which trellis_e2e_environment names`);
  if (!w.includes(r)) p.push(`the snapshot root, TRELLIS_SNAPSHOT_ROOT or the environment's snapshot_root (${r || "not set"}), is not in trellis_e2e_writes [${w.map(v => `'${v}'`).join(", ")}]`);
  const s = $("#esay"); s.className = "say" + (p.length ? " bad" : "");
  s.textContent = p.length ? "refusing to run the e2e suite outside QA:\n" + p.join("\n") : "Guard passed: environment is qa and snapshot root is allowlisted.";
}
$("#ee").value = "prod"; ["ee", "er", "ew"].forEach(id => $("#" + id).addEventListener("input", gate)); gate();

/* 13. modules: line counts and imports from grimp (excluding TYPE_CHECKING).
   Each entry is [lines, imports, summary, group]. */
const MOD = {
  trellis: [83, "api contract data.dataset data.graph data.shadow errors labels meta outputs plan runs schema", "re-exports the public model API (including Plan, Group, and Reject) and lazily loads runtime helpers so importing trellis stays I/O-free.", 0],
  api: [498, "context contract data.dataset data.frames data.layers data.loader data.shadow deciding logs models research runs settings snapshots storage", "provides load, load_arrow, decide, run, replay, and sweep for main.py and notebooks.", 0],
  cli: [526, "context data.layers errors logs manifest models new publish research runs settings storage sync", "implements all 14 CLI commands (including plan), unified fi-core exit codes, and termination status.", 0],
  new: [267, "sync", "scaffolds repositories and models from the built-in skeleton or a custom template.", 0],
  testing: [313, "contract data.dataset data.frames deciding models plan runs sync trellis", "provides all six ContractTests, import isolation checks, and model test builders (including testing.group).", 0],
  pytest_plugin: [136, "context contract models runs settings snapshots sources storage", "registers the trellis_qa fixture and its environment safeguards.", 0],
  sync: [69, "trellis", "generates and updates AGENTS.md and trellis-* skills.", 0],
  runs: [481, "contract data.layers data.loader deciding logs models plan publish snapshots sources.file storage trellis", "implements run_model, replay_run, plan_run, and Run shared by the CLI and Python API.", 1],
  research: [168, "contract deciding models runs snapshots storage trellis", "implements sweep, regress, and describe.", 1],
  manifest: [211, "contract labels meta models sources.environments storage trellis", "exports flat v2 manifest.json and resolves scheduled params.", 1],
  publish: [172, "destinations logs outputs schema sources.environments storage", "renders outputs into snapshots and delivers them to configured destinations.", 1],
  settings: [116, "storage", "parses TRELLIS_* and FI_* environment variables.", 1],
  context: [69, "data.layers data.loader settings sources.environments storage", "is the sole entry point for opening configured data sources.", 1],
  "data.loader": [676, "contract data.dataset data.frames data.graph data.layers data.shadow errors logs schema sources", "executes the dataset DAG in topological order, resolves providers and shadow routes, and batches read-only transactions.", 2],
  snapshots: [384, "contract data.dataset data.frames data.layers data.loader data.shadow deciding labels plan schema storage", "reads and writes snapshot folders, including RunInfo.plan, groups.parquet, and group_metrics.parquet.", 2],
  "sources.environments": [248, "data.shadow sources sources.file sources.mssql sources.oracle sources.rest", "loads environments.toml and lazily opens each configured source.", 2],
  destinations: [271, "outputs schema sources.environments sources.mssql storage", "implements mssql-table, file, and http delivery adapters.", 2],
  "data.layers": [216, "data.dataset data.frames errors schema sources sources.file storage", "resolves dataset layers from local folders and saved snapshots, and applies row patches.", 2],
  "sources.sql": [230, "logs sources", "provides shared bounded-fetch logic for SQL sources.", 2],
  storage: [163, "", "handles atomic local/URL snapshot I/O and zstd-compressed Parquet files.", 2],
  "sources.rest": [104, "logs sources", "fetches JSON datasets over HTTP.", 2],
  "sources.mssql": [122, "sources sources.sql", "queries SQL Server under snapshot isolation.", 2],
  "sources.oracle": [110, "sources sources.sql", "queries Oracle in thin or thick mode.", 2],
  "sources.file": [80, "data.frames errors sources storage", "reads CSV and Parquet files from local paths or URLs.", 2],
  deciding: [974, "contract data.frames engine errors logs models plan", "walks Series-Parallel Plan trees, runs decide and decide_group (with incremental earlier and solo worker retry), and validates results and metrics.", 3],
  contract: [606, "data.dataset data.frames data.graph schema", "defines Params, Datasets, Results, Group, Reject, Decisions, Table, Tables, and Metrics.", 3],
  "data.frames": [380, "errors schema sources", "validates DataFrames column by column, including stacked multi-portfolio tables and metrics frames.", 3],
  "data.dataset": [363, "data.frames data.graph errors schema sources", "defines Dataset declarations, providers, needs, and validation rules.", 3],
  plan: [283, "", "defines the frozen Series-Parallel Plan tree (series, parallel, group, groups, waves, chains), normalization, validation, and JSON serialization.", 3],
  "data.graph": [201, "", "implements dataset dependency wiring and trellis.compute.", 3],
  models: [200, "contract meta outputs", "discovers models, inspects hooks (prepare_shared, prepare_portfolio, plan, decide, decide_group), and enforces load-time contract rules.", 3],
  meta: [176, "outputs schema", "defines Meta, Owner, Sla, Runbook, and Schedule.", 3],
  "data.shadow": [159, "", "defines ShadowRoute, ShadowReport, and key-aligned diff_frames.", 3],
  engine: [107, "logs", "manages the single run-scoped spawn pool (Workers) with single-worker solo retry and BLAS=1 isolation.", 3],
  outputs: [88, "", "defines Output, Excel, and Message types.", 3],
  errors: [59, "", "defines NotReady, Unavailable, InvalidData, and WorkerDiedError with their exit codes.", 3],
  schema: [23, "", "defines Row, Id, and RunId.", 3],
  labels: [21, "", "defines standard run label keys and RunKind.", 3],
  logs: [214, "", "emits structured JSON logs with process-wide bind and ContextVar fields tagged with run, model, group, and portfolio IDs.", 4],
  sources: [78, "schema", "defines the Source protocol and Transient error without importing any drivers.", 4],
};
const GR = [["Entry points", ""], ["Orchestration", ""], ["I/O (parent process only)", "io"], ["Pure (enforced by import-linter)", "pure"], ["Shared utilities", ""]];
const gvars = z => z ? `--mf:var(--${z}-bg);--mb:color-mix(in srgb,var(--${z}) 50%,var(--${z}-bg));--mi:var(--${z}-ink);--ms:var(--${z}-ink);--mt:var(--bg)` : "--mf:var(--raise);--mb:var(--line2);--mi:var(--ink2);--ms:var(--ink);--mt:var(--bg)";
const imps = n => MOD[n][1] ? MOD[n][1].split(" ") : [], keys = Object.keys(MOD);
const grp = k => `<h3${k === 4 ? ' style="margin-top:18px"' : ""}>${GR[k][1] ? `<span class="sw" style="--c:var(--${GR[k][1]})"></span>` : ""}${GR[k][0]}</h3>` + keys.filter(n => MOD[n][3] === k).map(n => `<button class="mod" id="m-${n.replace(".", "-")}" data-m="${n}" aria-pressed="false" style="${gvars(GR[k][1])}">${n}<small>${MOD[n][0]}</small></button>`).join("");
$("#map").innerHTML = `<svg aria-hidden="true"></svg><div class="g">${grp(0)}</div><div class="g">${grp(1)}</div><div class="g">${grp(2)}</div><div class="g">${grp(3)}${grp(4)}</div>`;
let msel = "deciding";
function drawMap() {
  const box = $("#map").getBoundingClientRect(), up = keys.filter(n => imps(n).includes(msel)), down = imps(msel);
  $$(".mod").forEach(b => { const n = b.dataset.m; b.classList.toggle("sel", n === msel); b.setAttribute("aria-pressed", String(n === msel)); b.classList.toggle("up", up.includes(n)); b.classList.toggle("dim", n !== msel && !up.includes(n) && !down.includes(n)); });
  const at = n => { const r = $("#m-" + n.replace(".", "-")).getBoundingClientRect(); return { l: r.left - box.left, r: r.right - box.left, y: r.top - box.top + r.height / 2 }; };
  const a = at(msel);
  $("#map svg").innerHTML = down.map(n => {
    const z = at(n), same = Math.abs(z.l - a.l) < 4; let d;
    if (same) d = `M${a.l} ${a.y}C${a.l - 30} ${a.y} ${a.l - 30} ${z.y} ${z.l} ${z.y}`;
    else { const R = z.l > a.l, x1 = R ? a.r : a.l, x2 = R ? z.l : z.r, k = R ? 36 : -36; d = `M${x1} ${a.y}C${x1 + k} ${a.y} ${x2 - k} ${z.y} ${x2} ${z.y}`; }
    return `<path d="${d}" style="fill:none;stroke:var(--ink2);stroke-width:1.25"/><circle cx="${same || z.l > a.l ? z.l : z.r}" cy="${z.y}" r="3" style="fill:var(--ink2)"/>`;
  }).join("");
  const list = a => a.length ? a.map(c).join(", ") : "none";
  $("#msay").innerHTML = `${c(msel === "trellis" ? "trellis/__init__" : msel)} ${esc(MOD[msel][2])}<br>Imports: ${list(down)}. Imported by: ${list(up)}.`;
}
$("#map").addEventListener("click", e => { const b = e.target.closest("[data-m]"); if (b) { msel = b.dataset.m; drawMap(); } });
new ResizeObserver(drawMap).observe($("#map"));
const cross = keys.filter(n => MOD[n][3] === 3).flatMap(n => imps(n).filter(m => MOD[m][3] < 3)).length;
$("#wall").textContent = cross ? `Found ${cross} imports from the pure column into the columns on its left.` : "Zero imports cross from the pure column into any column on its left.";
}
