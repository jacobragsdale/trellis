"use strict";
{
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = t => String(t).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const c = t => `<code>${esc(t)}</code>`;
const text = (x, y, t, cls = "", a = "start", fill = "") => `<text x="${x}" y="${y}" class="${cls}" text-anchor="${a}"${fill ? ` style="fill:${fill}"` : ""}>${esc(t)}</text>`;
const rect = (x, y, w, h, fill, r = 8, extra = "") => `<rect x="${x}" y="${y}" width="${Math.max(0, w)}" height="${h}" rx="${r}" style="fill:${fill}" ${extra}/>`;
let mid = 0;
/* a line through points, ending in an arrowhead */
const arrow = (pts, col = "var(--ink)", w = 2, dash = "") => {
  const id = `a${mid++}`, d = pts.map((p, i) => (i ? "L" : "M") + p.join(" ")).join("");
  return `<marker id="${id}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" markerUnits="userSpaceOnUse" orient="auto"><path d="M0 0L8 4L0 8z" style="fill:${col}"/></marker><path d="${d}" style="fill:none;stroke:${col};stroke-width:${w};stroke-dasharray:${dash || "none"};stroke-linejoin:round" marker-end="url(#${id})"/>`;
};
const press = (btns, on) => btns.forEach(b => b.setAttribute("aria-pressed", String(b === on)));
const watch = (svg, draw) => { const ro = new ResizeObserver(() => draw()); ro.observe(svg.parentElement); draw(); };

/* navigation */
const NAV = [["run", "The run"], ["model", "A model"], ["graph", "Loading"], ["layers", "Layers"], ["snapshot", "Snapshot"], ["questions", "Research"], ["turn", "In turn"], ["failures", "Failures"], ["commands", "Commands"], ["tests", "Tests"], ["modules", "Modules"], ["repo", "The repo"]];
$("#nav").innerHTML = NAV.map(([id, t]) => `<a href="#${id}">${t}</a>`).join("");
const io = new IntersectionObserver(es => es.forEach(e => {
  if (!e.isIntersecting) return;
  $$("#nav a").forEach(a => a.classList.toggle("on", a.hash === "#" + e.target.id));
  const a = $("#nav a.on"), box = $("#nav"); if (a) box.scrollTo({ left: a.offsetLeft - box.clientWidth / 2 + a.offsetWidth / 2 });
}), { rootMargin: "-30% 0px -60% 0px" });
NAV.forEach(([id]) => io.observe($("#" + id)));

/* 1. the run */
const ST = [
  { t: ["Validate", "params"], z: "io", s: "Params", what: "Checks the params file against your <code>Params</code> and creates the run's id, a UUIDv7. Unknown keys and coerced types are refused.", who: "You declare <code>Params</code>. <code>runs.py</code> checks it.", fail: "The run stops before anything loads. Exit 70.", disk: "Nothing." },
  { t: ["Load along", "the graph"], z: "io", s: "Load", what: "Reads each dataset as soon as its needs have landed, from the first layer that has it or else its source, and validates every row.", who: "You declare <code>Data</code>. <code>data/loader.py</code> loads it.", fail: "The run stops. Exit 3 not ready, 4 unavailable, 5 invalid data.", disk: "Nothing." },
  { t: ["Save what", "loaded"], z: "honey", s: "Save", what: "Writes every dataset as it loaded, the rows it dropped, and <code>run.json</code> in state <code>loaded</code>.", who: "<code>snapshots.py</code>. No hook has run yet.", fail: "Storage that cannot be written fails the run before it loads, not after it decides.", disk: "<code>inputs/</code>, <code>dropped/</code>, <code>run.json</code>" },
  { t: ["prepare_", "shared"], z: "leaf", s: "Share", what: "Runs once, in the parent, for what every portfolio shares, such as joining reference data. Optional: without it, <code>shared</code> is the whole <code>Data</code>.", who: "You write it. <code>deciding.py</code> calls it.", fail: "The run fails. Its data is saved, so it replays.", disk: "<code>run.json</code> says <code>loaded</code>" },
  { t: ["decide", ""], z: "leaf", s: "Decide", what: "Each portfolio in a worker: <code>prepare_portfolio</code> on its own slice, then <code>decide</code>, then every table checked against its row model and key.", who: "You write both hooks. <code>engine.py</code> runs the pool.", fail: "An error or a reason rejects that portfolio alone. Exit 1 once the rest have finished.", disk: "<code>run.json</code> says <code>loaded</code>" },
  { t: ["Save the", "results"], z: "honey", s: "Save", what: "Stacks every portfolio's tables, with <code>portfolio_id</code> added first, and writes status, reasons and metrics.", who: "You declare <code>Results</code>. <code>snapshots.py</code> saves them.", fail: "The run stays <code>loaded</code>, and replays.", disk: "<code>results/</code>, <code>portfolios</code>, <code>reasons</code>, <code>metrics</code>; state <code>decided</code>" },
  { t: ["Render", "outputs"], z: "honey", s: "Render", what: "Calls each output, a pure function of the saved run, and writes a frame, workbook, message or JSON into the snapshot. Nothing is sent.", who: "You write <code>outputs.py</code>. <code>publish.py</code> renders it.", fail: "That output is <code>failed</code>, the rest still render. Exit 6.", disk: "<code>outputs/</code> and <code>status.json</code>" },
  { t: ["Deliver", ""], z: "io", s: "Deliver", what: "Sends the rendered files to the destinations the environment defines. Only <code>trellis run</code> does this, and never for a what-if.", who: "<code>destinations.py</code>. The environments file says where.", fail: "That output is <code>failed</code>. Exit 6, and <code>trellis publish</code> sends it later.", disk: "<code>status.json</code> after each delivery" },
];
let cur = 4, playing = 0, upto = 7;
const zone = z => ({ fill: `var(--${z === "honey" ? "honeyfill" : z})`, ink: z === "honey" ? "#221800" : "var(--bg)" });
const PF = [["P1", 1], ["P2", 1], ["P3", 0], ["P4", 1]];
const runsvg = $("#runfig svg");
function drawRun() {
  const W = runsvg.parentElement.clientWidth, op = i => (i <= upto ? 1 : .22);
  let o = "";
  const station = (i, x, y, w, h) => {
    const z = zone(ST[i].z), [a, b] = ST[i].t, mono = a.includes("_") || a === "decide";
    return `<g class="st" data-i="${i}" opacity="${op(i)}">${i === cur ? rect(x - 5, y - 5, w + 10, h + 10, "none", 12, `stroke="var(--ink)" stroke-width="3"`) : ""}${rect(x, y, w, h, z.fill)}${b ? text(x + w / 2, y + h / 2 - 4, a, mono ? "m h" : "h", "middle", z.ink) + text(x + w / 2, y + h / 2 + 14, b, mono ? "m h" : "h", "middle", z.ink) : text(x + w / 2, y + h / 2 + 5, a, mono ? "m h" : "h", "middle", z.ink)}</g>`;
  };
  if (W >= 780) {
    const H = 486, cw = W / 8, cx = i => (i + .5) * cw, sw = Math.min(cw - 18, 132), sh = 54, py = 120, wy = 222, sy = 398;
    runsvg.setAttribute("height", H);
    o += rect(0, 86, W, 112, "var(--iobg)", 10) + rect(0, 386, W, 100, "var(--honeybg)", 10);
    o += text(14, 108, "Parent process", "h", "start", "var(--io)");
    o += text(14, wy + 20, "Worker processes", "h", "start", "var(--leaf)") + text(14, wy + 42, "hold no connections.", "s") + text(14, wy + 62, "One portfolio each.", "s");
    o += text(14, 408, "Snapshot", "h", "start", "var(--honey)") + text(14, 430, "snapshots/RUN_ID/", "m", "start", "var(--honey)");
    if (W > 1000) o += text(cx(4), py + 24, "the only place", "s", "middle", "var(--io)") + text(cx(4), py + 43, "sources open", "s", "middle", "var(--io)");
    /* outside */
    o += rect(0, 4, cw * 3 - 10, 52, "var(--bg)", 8, `stroke="var(--io)" stroke-width="2" stroke-dasharray="5 4"`) + text(14, 25, "Sources, named", "h") + text(14, 45, "Oracle, SQL Server, files, HTTP, adapter", "s");
    o += rect(cw * 5.5, 4, cw * 2.5, 52, "var(--bg)", 8, `stroke="var(--io)" stroke-width="2" stroke-dasharray="5 4"`) + text(cw * 5.5 + 14, 25, "Destinations, named", "h") + text(cw * 5.5 + 14, 45, "table, file, HTTP, adapter", "s");
    if (W > 1040) o += text(W / 2 + cw * .25, 36, "defined by the environments file", "s", "middle");
    const seg = (i, pts, col) => `<g opacity="${op(i)}">${arrow(pts, col, 3)}</g>`;
    o += seg(1, [[cx(1), 58], [cx(1), py - 2]], "var(--io)");
    [[0, 1], [1, 2], [2, 3], [5, 6], [6, 7]].forEach(([a, b]) => { o += seg(b, [[cx(a) + sw / 2 + 1, py + sh / 2], [cx(b) - sw / 2 - 1, py + sh / 2]], "var(--io)"); });
    o += seg(2, [[cx(2), py + sh], [cx(2), sy + 6]], "var(--honey)");
    /* worker box */
    const bx = cw * 3 + 4, bw = cw * 2.45, bh = 144, mx = bx + bw * .2, cols = [.36, .57, .77].map(f => bx + bw * f);
    o += seg(4, [[cx(3), py + sh], [cx(3), wy - 2]], "var(--leaf)");
    o += `<g class="st" data-i="4" opacity="${op(4)}">${cur === 4 ? rect(bx - 5, wy - 5, bw + 10, bh + 10, "none", 14, `stroke="var(--ink)" stroke-width="3"`) : ""}${rect(bx, wy, bw, bh, "var(--leafbg)", 10)}`;
    ["prepare", "decide", "check"].forEach((t, i) => { o += text(cols[i], wy + 24, t, "m h", "middle", "var(--leaf)"); });
    PF.forEach(([p, ok], r) => {
      const y = wy + 50 + r * 25, col = ok ? "var(--leaf)" : "var(--red)";
      o += text(bx + 14, y + 5, p, "h") + `<path d="M${cols[0]} ${y}H${cols[2]}" style="stroke:${col};stroke-width:3"/>`;
      cols.forEach((x, k) => { o += `<circle cx="${x}" cy="${y}" r="7" style="fill:${!ok && k === 2 ? "var(--red)" : "var(--leaf)"}"/>`; });
      const gx = bx + bw * .91;
      o += ok ? `<path d="M${gx - 6} ${y}l4 5l8 -10" style="fill:none;stroke:var(--leaf);stroke-width:3"/>` : `<path d="M${gx - 5} ${y - 5}l10 10m0 -10l-10 10" style="stroke:var(--red);stroke-width:3"/>`;
    });
    o += "</g>";
    const ux = cw * 5 + cw * .24, dx = cw * 5 + cw * .72;
    o += seg(5, [[ux, wy], [ux, py + sh + 2]], "var(--leaf)") + seg(5, [[dx, py + sh], [dx, sy + 6]], "var(--honey)");
    o += seg(6, [[cx(6), py + sh], [cx(6), sy + 6]], "var(--honey)");
    o += seg(7, [[cx(6) + sw * .5 + 4, sy + 46], [cx(7), sy + 46], [cx(7), py + sh + 2]], "var(--io)") + seg(7, [[cx(7), py], [cx(7), 59]], "var(--io)");
    const file = (i, x, a, b, st) => `<g opacity="${op(i)}">${rect(x - cw / 2 + 4, sy + 10, cw - 8, 70, "var(--bg)", 6)}${text(x, sy + 31, a, "m h", "middle")}${text(x, sy + 49, b, "m", "middle")}${text(x, sy + 69, st, "s", "middle", "var(--honey)")}</g>`;
    o += file(2, cx(2), "inputs/", "run.json", "state: loaded") + file(5, cx(5), "results/", "run.json", "state: decided") + file(6, cx(6), "outputs/", "status.json", "rendered");
    [0, 1, 2, 3, 5, 6, 7].forEach(i => { o += station(i, cx(i) - sw / 2, py, sw, sh); });
  } else {
    const rh = 60, H = 8 * rh + 4;
    runsvg.setAttribute("height", H);
    const notes = ["Parent process", "Parent, from named sources", "Snapshot: inputs, state loaded", "Parent, your code, once", "Workers, your code, each portfolio", "Snapshot: results, state decided", "Snapshot: outputs", "Parent, to named destinations"];
    o += `<path d="M66 20V${H - 30}" style="stroke:var(--line);stroke-width:6"/>`;
    ST.forEach((s, i) => { o += station(i, 8, 8 + i * rh, 116, 46); o += text(138, 8 + i * rh + 28, notes[i], W < 420 ? "s" : ""); });
  }
  runsvg.innerHTML = o;
}
function detail() {
  const s = ST[cur];
  $("#detail").innerHTML = [["What happens", s.what], ["Whose code", s.who], ["If it fails", s.fail], ["On disk by now", s.disk]].map(([h, p]) => `<div><h3>${h}</h3><p>${p}</p></div>`).join("");
  $$("#rail .b").forEach(b => b.setAttribute("aria-pressed", String(+b.dataset.i === cur)));
}
$("#rail").innerHTML = `<button class="b" id="play">Play the run</button>` + ["Validate", "Load", "Save data", "Share", "Decide", "Save results", "Render", "Deliver"].map((t, i) => `<button class="b" data-i="${i}">${t}</button>`).join("");
const pick = i => { clearTimeout(playing); cur = i; upto = 7; drawRun(); detail(); };
$("#rail").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) pick(+b.dataset.i); });
runsvg.addEventListener("click", e => { const g = e.target.closest("[data-i]"); if (g) pick(+g.dataset.i); });
$("#play").addEventListener("click", () => {
  clearTimeout(playing);
  const step = i => { cur = upto = i; drawRun(); detail(); if (i < 7) playing = setTimeout(() => step(i + 1), 1500); };
  step(0);
});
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
    const why = err ? "KeyError: 'score', at models/income/model.py:84 in decide" : rej ? `no item scores at least ${min.toFixed(1)}` : `items ${chosen.length}, allocated ${budget}`;
    return `<div class="pf${rej ? " rej" : ""}"><header><h3>${id}, budget ${budget}</h3><span class="tag ${rej ? "red" : "leaf"}">${rej ? "rejected" : "accepted"}</span></header>${all.map(x => { const on = chosen.includes(x); return `<div class="it${on ? " in" : ""}"><span>${x.k}</span><span class="bar"><b style="width:${x.s / 5 * 100}%"></b>${min ? `<u style="left:calc(${min / 5 * 100}% - 1px)"></u>` : ""}</span><span>${on ? (budget * x.s / sum).toFixed(1) : "0"}</span></div>`; }).join("")}<p class="why">${esc(why)}</p></div>`;
  }).join("");
  $("#labsum").textContent = `Bars are scores, the red line is min_score, and the right column is each item's amount. ${ok === 2 ? "Both accepted: exit 0." : ok ? "One rejected, and the other is untouched: exit 1." : "Both rejected, each with its reason: exit 1."}`;
}
["top", "min", "brk"].forEach(id => $("#" + id).addEventListener("input", lab)); lab();
const CON = [
  ["Params", 1, "Once, before anything loads", "io", "parent", "The model's parameters. Strict, and they never change what is loaded."],
  ["Data", 1, "Once, loaded", "io", "parent", "The datasets it reads, and what fills each one's needs. A <code>portfolios</code> dataset lists what it manages."],
  ["Results", 1, "Once per decision, checked", "leaf", "worker", "The tables a decision returns, each with a row model and a key. Never a <code>portfolio_id</code>: trellis adds it."],
  ["decide", 1, "Once per portfolio", "leaf", "worker", "Returns tables, metrics, and any reasons to reject. Accepted means no error and no reasons."],
  ["prepare_shared", 0, "Once per run", "leaf", "parent", "What every portfolio shares. Must pickle: it travels to the workers."],
  ["prepare_portfolio", 0, "Once per portfolio, always in parallel", "leaf", "worker", "Builds one portfolio from its slice of the data."],
  ["order", 0, "Once, after preparing", "leaf", "parent", "The ids in the order they decide. Defining it makes portfolios decide in turn."],
  ["Metrics", 0, "With each decision", "leaf", "worker", "The numbers a decision reports, for sweeps to compare."],
  ["Outputs", 0, "After the run is saved", "honey", "parent", "What is sent where: a pure function of the run, and a destination's name."],
];
$("#contract tbody").innerHTML = CON.map(([n, req, runs, z, w, d]) => `<tr><td data-l="Export"><span>${c(n)} ${req ? "" : `<span class="tag no">optional</span>`}</span></td><td data-l="Runs">${runs}</td><td data-l="Where"><span><span class="tag ${z}">${w}</span></span></td><td data-l="For"><span>${d}</span></td></tr>`).join("");

/* 3. the graph */
const DS = {
  portfolios: { line: "portfolios = PORTFOLIOS", dep: [], d: 2, say: "The listing. It loads first and whole, because every other per-portfolio query needs its ids. A run given no portfolios decides all of these." },
  positions: { line: "positions = POSITIONS", dep: ["portfolios"], d: 6, say: "Declared with per=\"portfolio_id\": read in batches of portfolios, and each portfolio's hooks see only their own rows. Datasets like this from one source share a read-only transaction per batch." },
  members: { line: "members = MEMBERS", dep: [], d: 5, say: "Needs nothing but the as-of date, so it is read whole, alongside the positions." },
  scores: { line: "scores = SCORES.given(\n    item_ids=positions[\"item_id\"])", dep: ["positions"], d: 8, say: "Filled by a column: its distinct values, nulls dropped, sent in batches of the source's size. Only the scores of items actually held are read." },
  prices: { line: "prices = PRICES.given(\n    item_ids=positions[\"item_id\"]\n        | members[\"item_id\"])", dep: ["positions", "members"], d: 7, say: "Filled by a union of columns: distinct values across both. It waits for whichever lands last." },
  ratings: { line: "ratings = RATINGS.given(issuers=\n    trellis.compute(issuers_of,\n        positions, scores))", dep: ["positions", "scores"], d: 4, say: "Filled by a pure function of other datasets' frames. It cannot reach a driver, and is tested like any function." },
};
const names = Object.keys(DS); let gsel = "prices", along = true;
$("#gcode").innerHTML = `class Data(trellis.Datasets):\n` + names.map(n => `<button class="gl" data-n="${n}">    ${esc(DS[n].line.replaceAll("\n", "\n    "))}</button>`).join("");
const dagsvg = $("#dag svg");
function drawDag() {
  const W = dagsvg.parentElement.clientWidth, H = 330; dagsvg.setAttribute("height", H);
  const bw = Math.min(124, W / 3 - 24), P = { portfolios: [0, 0], members: [0, 2], positions: [1, .75], scores: [2, 0], ratings: [2, 1], prices: [2, 2] };
  const xy = n => [P[n][0] * (W - bw - 2) / 2 + 1, 16 + P[n][1] * 128], bh = 46;
  const lab = { "portfolios>positions": "ids", "positions>scores": "column", "positions>prices": "union", "members>prices": "union", "positions>ratings": "compute", "scores>ratings": "compute" };
  let o = "";
  names.forEach(n => DS[n].dep.forEach(d => {
    const [x1, y1] = xy(d), [x2, y2] = xy(n), on = gsel === n || gsel === d, col = on ? "var(--leaf)" : "var(--line)";
    const same = P[d][0] === P[n][0];
    const a = same ? [x1 + bw / 2, y1 + bh] : [x1 + bw, y1 + bh / 2], z = same ? [x2 + bw / 2, y2 - 2] : [x2 - 2, y2 + bh / 2 + (d === "members" ? 8 : 0)];
    o += arrow([a, z], col, on ? 3 : 2);
    const lx = (a[0] + z[0]) / 2, ly = (a[1] + z[1]) / 2;
    if (gsel === n) o += `<g>${rect(lx - 32, ly - 11, 64, 22, "var(--bg)", 4)}${text(lx, ly + 5, lab[d + ">" + n], "s", "middle", "var(--leaf)")}</g>`;
  }));
  names.forEach(n => { const [x, y] = xy(n), on = n === gsel, dep = DS[gsel].dep.includes(n); o += `<g class="st" data-n="${n}">${rect(x, y, bw, bh, on ? "var(--leaf)" : dep ? "var(--leafbg)" : "var(--iobg)")}${text(x + bw / 2, y + 28, n, "m h", "middle", on ? "var(--bg)" : dep ? "var(--leaf)" : "var(--io)")}</g>`; });
  dagsvg.innerHTML = o;
}
function gantt() {
  const end = {}, start = {}; let t = 0;
  names.forEach(n => { start[n] = along ? Math.max(n === "members" ? end.portfolios : 0, ...DS[n].dep.map(d => end[d]), 0) : t; end[n] = start[n] + DS[n].d; t = end[n]; });
  const tot = Math.max(...Object.values(end));
  $("#gantt").innerHTML = names.map(n => `<span>${n}</span><div class="tr${n === gsel ? " on" : ""}"><b style="left:${start[n] / 32 * 100}%;width:${DS[n].d / 32 * 100}%"></b></div>`).join("");
  $("#gsum").textContent = along ? `${tot} seconds for 32 seconds of queries. The load takes as long as its longest chain, not the sum. Times are illustrative.` : "32 seconds, one query at a time. Times are illustrative.";
}
const gpick = n => { gsel = n; $$(".gl").forEach(b => b.classList.toggle("on", b.dataset.n === n)); $("#gsay").textContent = DS[n].say; drawDag(); gantt(); };
$("#gcode").addEventListener("click", e => { const b = e.target.closest("[data-n]"); if (b) gpick(b.dataset.n); });
dagsvg.addEventListener("click", e => { const b = e.target.closest("[data-n]"); if (b) gpick(b.dataset.n); });
$("#g1").onclick = () => { along = true; press([$("#g1"), $("#g0")], $("#g1")); gantt(); };
$("#g0").onclick = () => { along = false; press([$("#g1"), $("#g0")], $("#g0")); gantt(); };
gpick("prices"); watch(dagsvg, drawDag);
$("#limits").innerHTML = [["max_concurrent", "4", "calls open at once"], ["timeout_s", "120", "seconds per call"], ["max_rows", "1,000,000", "more than this fails the call"], ["batch_size", "1,000", "ids sent per call"], ["retries", "2", "for a transient failure only"]].map(([a, b, d]) => `<tr><td>${c(a)}</td><td class="n">${b}</td><td>${d}</td></tr>`).join("");

/* 4. layers */
const LY = [["Patches", "upsert or delete rows by key"], ["--data entries", "a folder or a saved run"], ["The environment's data", "folders for a laptop"], ["The dataset's source", "the only layer that opens a connection"]];
const LP = [
  { n: "Production run", cmd: "trellis run income --params models/income/params/default.json", on: [0, 0, 0, 1], a: [[3, "warehouse"], [3, "warehouse"], [3, "warehouse"]], f: ["Delivers to the environment's destinations", "Can be <code>latest</code>", "<code>regress</code> replays it"] },
  { n: "Fixture", cmd: 'run(model, data="tests/fixture")', on: [0, 1, 0, 0], a: [[1, "portfolios.csv"], [1, "positions.csv"], [1, "scores.csv"]], f: ["Renders only: a run from Python never delivers", "Takes its date from <code>fixture.json</code>", "Opens no connection, so needs no settings file"] },
  { n: "Laptop's dev environment", cmd: 'run(model, env=".env")     # [environments.dev] data = ["mock/warehouse"]', on: [0, 0, 1, 1], a: [[3, "warehouse"], [2, "positions.csv"], [2, "scores.csv"]], f: ["Renders only: a run from Python never delivers", "The datasets do not change: their query stays the SQL file", "<code>run.json</code> records which layer answered each"] },
  { n: "Replay after gaining a dataset", cmd: 'replay(model, "0193f2...")     # the model has gained scores since', on: [0, 1, 0, 1], a: [[1, "saved run"], [1, "saved run"], [3, "warehouse"]], f: ["Renders only: a replay never delivers", "Never <code>latest</code>, and <code>regress</code> skips it", "The new dataset's needs come from the saved positions"] },
  { n: "What-if on the latest run", cmd: "trellis run income --params FILE --data latest --patches whatif/", on: [1, 1, 0, 0], a: [[1, "saved run", "budget changed"], [1, "saved run"], [1, "saved run"]], f: ["Renders only, until someone runs <code>trellis publish</code>", "Never <code>latest</code>, so the next what-if builds on real data", "<code>regress</code> skips it"] },
];
$("#lbtn").innerHTML = LP.map((p, i) => `<button class="b" data-i="${i}">${p.n}</button>`).join("");
function layers(i) {
  const p = LP[i]; press($$("#lbtn .b"), $$("#lbtn .b")[i]);
  $("#lcmd").textContent = p.cmd;
  let o = `<div class="hd"></div>` + ["portfolios", "positions", "scores"].map(n => `<div class="hd"><code>${n}</code></div>`).join("");
  LY.forEach(([n, d], r) => {
    o += `<div class="nm${p.on[r] ? "" : " off"}"><b>${n}</b><small>${d}</small></div>`;
    p.a.forEach(([at, who, patch]) => {
      if (r === 0 && patch) o += `<div class="got pt">${patch}</div>`;
      else if (r === at) o += `<div class="got${at < 3 && who === "saved run" ? " sv" : ""}">${who}</div>`;
      else o += r && r < at ? (p.on[r] ? `<div class="pass">not here</div>` : `<div class="drop"></div>`) : `<div style="background:none"></div>`;
    });
  });
  $("#lay").innerHTML = o;
  $("#lfacts").innerHTML = p.f.map(t => `<p>${t}</p>`).join("");
}
$("#lbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) layers(+b.dataset.i); });
layers(3);

/* 5. the snapshot */
$("#tree").innerHTML = [
  ["inputs/NAME.parquet", "Each dataset as loaded", 0], ["dropped/NAME.parquet", "Rows a dataset dropped, with reasons", 0], ["run.json", "State loaded: ids, params, code, environment, how each dataset was read", 0],
  ["portfolios.parquet", "Status and seconds per portfolio", 1], ["reasons.parquet", "Why each rejected portfolio was", 1], ["metrics.parquet", "A row per portfolio and metric", 1], ["results/NAME.parquet", "Every decided portfolio's rows", 1], ["run.json", "State decided: written again, last", 1],
  ["outputs/NAME.EXT", "Each output, rendered", 2], ["outputs/status.json", "Each output's state", 2]]
  .map(([f, d, p], i, all) => (i && all[i - 1][2] === p ? "" : `<li class="gh">${["Once the data has loaded", "Once every portfolio has decided", "Then, for each output"][p]}</li>`) + `<li><code>${f}</code><span>${d}</span></li>`).join("");
const node = (x, y, w, t, z) => { const k = zone(z === "none" ? "io" : z); return z === "none" ? rect(x, y, w, 46, "var(--tint)", 8, `stroke="var(--line)" stroke-width="2"`) + text(x + w / 2, y + 28, t, "h", "middle") : z === "red" ? rect(x, y, w, 46, "var(--red)") + text(x + w / 2, y + 28, t, "h", "middle", "var(--bg)") : rect(x, y, w, 46, k.fill) + text(x + w / 2, y + 28, t, "h", "middle", k.ink); };
const s1 = $("#sm1 svg"), s2 = $("#sm2 svg");
watch(s1, () => {
  const W = s1.parentElement.clientWidth, w = Math.min(112, W * .25), x2 = W / 2 - w / 2, x3 = W - w; s1.setAttribute("height", 138);
  s1.innerHTML = node(0, 34, w, "running", "none") + node(x2, 34, w, "loaded", "honey") + node(x3, 34, w, "decided", "honey") + arrow([[w, 57], [x2 - 2, 57]]) + arrow([[x2 + w, 57], [x3 - 2, 57]])
    + text((w + x2) / 2, 24, "data saved", "s", "middle") + text((x2 + w + x3) / 2, 24, "results saved", "s", "middle")
    + `<path d="M${x2 + 4} 96v8H${W - 4}v-8" style="fill:none;stroke:var(--mute);stroke-width:2"/>` + text((x2 + W) / 2, 126, W < 420 ? "replay takes either" : "replay takes either; the rest only decided", "s", "middle");
});
watch(s2, () => {
  const W = s2.parentElement.clientWidth, w = Math.min(112, W * .27), x = W - w; s2.setAttribute("height", 224);
  s2.innerHTML = node(0, 80, w, "rendered", "honey") + node(x, 6, w, "delivered", "io") + node(x, 80, w, "skipped", "none") + node(x, 154, w, "failed", "red")
    + arrow([[w, 94], [w + (x - w) * .28, 94], [w + (x - w) * .28, 29], [x - 2, 29]]) + arrow([[w, 103], [x - 2, 103]]) + arrow([[w, 112], [w + (x - w) * .28, 112], [w + (x - w) * .28, 177], [x - 2, 177]])
    + text(x - 10, 22, "sent", "s", "end") + text(x - 10, 96, W < 420 ? "no destination" : "environment has no destination", "s", "end") + text(x - 10, 170, "error", "s", "end")
    + arrow([[x, 193], [w * .5, 193], [w * .5, 129]], "var(--leaf)", 2, "5 4") + text(w * .5, 215, "trellis publish tries again", "s", "start", "var(--leaf)");
});

/* 6. research */
const F = t => `<span class="tag honey">${t}</span>`, N = t => `<span class="tag leaf">${t}</span>`, M = t => `<span class="tag no">${t}</span>`;
$("#qs tbody").innerHTML = [
  ["replay", "Does today's code decide the same? Why was P1 rejected?", F("saved"), F("its own") + " " + M("or given"), N("today's"), F("all") + " " + M("or some"), "a new run"],
  ["sweep", "Which params work best?", F("saved"), N("one file each"), N("today's"), F("all"), "nothing"],
  ["regress", "Did my change move any recent run?", F("last 20 runs"), F("each run's"), N("today's"), F("all"), "nothing"],
  ["run --patches", "What if P1 had more budget?", F("saved") + " " + N("patched"), M("given"), N("today's"), F("all") + " " + M("or some"), "a what-if"],
  ["trial", "What exactly did one portfolio see?", F("saved"), F("its own") + " " + M("or given"), N("today's"), N("one"), "nothing"],
].map(r => `<tr><td data-l="Ask with">${c(r[0])}</td>${r.slice(1).map((v, i) => `<td data-l="${["Question", "Data", "Params", "Code", "Portfolios", "Saves"][i]}"><span>${v}</span></td>`).join("")}</tr>`).join("");
$("#sw").innerHTML = `<thead><tr><th>variant</th><th>params</th><th>P1</th><th>P2</th></tr></thead><tbody>` +
  [["base", "top 3, min_score 0", "3 items, 1000", "2 items, 500"], ["top1", "top 1, min_score 0", "1 item, 1000", "1 item, 500"], ["strict", "top 3, min_score 5", "", ""]].map(r => `<tr><td>${c(r[0])}</td><td>${r[1]}</td>${r.slice(2).map(v => `<td><span class="tag ${v ? "leaf" : "red"}">${v || "rejected"}</span></td>`).join("")}</tr>`).join("") + "</tbody>";

/* 7. in turn */
let inturn = true; const tsvg = $("#turnfig svg"), WANT = [["P3", 50], ["P1", 40], ["P2", 30]];
function drawTurn() {
  const W = tsvg.parentElement.clientWidth, rej = $("#trej").checked, lw = 54, rw = W < 560 ? 76 : 150, bw = W - lw - rw, u = bw / 120, rh = 66;
  tsvg.setAttribute("height", rh * 4 + 40);
  let o = "", left = 100, got = 0;
  WANT.forEach(([p, want], i) => {
    const y = 8 + i * rh, r = rej && p === "P1", take = inturn ? Math.min(want, left) : want, x0 = inturn ? lw + (100 - left) * u : lw;
    o += text(0, y + 28, p, "h");
    o += rect(lw, y, 100 * u, 42, "var(--tint)", 6);
    if (inturn && left < 100) o += rect(lw, y, (100 - left) * u, 42, "var(--leafbg)", 6) + ((100 - left) * u > 90 ? text(lw + 10, y + 27, "earlier", "m", "start", "var(--leaf)") : "");
    o += r ? rect(x0, y, take * u, 42, "none", 6, `stroke="var(--red)" stroke-width="2" stroke-dasharray="5 4"`) : rect(x0, y, take * u, 42, "var(--leaf)", 6);
    o += take * u > 34 ? text(x0 + take * u / 2, y + 27, String(take), "h", "middle", r ? "var(--red)" : "var(--bg)") : "";
    o += text(lw + 100 * u + 12, y + 27, r ? "rejected" : take < want ? `wanted ${want}` : "accepted", "s", "start", r ? "var(--red)" : "var(--leaf)");
    if (!r) { got += take; if (inturn) left -= take; }
    if (inturn && i < 2) o += arrow([[lw + (100 - left) * u, y + 44], [lw + (100 - left) * u, y + rh - 3]], "var(--leaf)", 2);
  });
  const xs = lw + 100 * u, over = got > 100, ty = 8 + rh * 3; let at = lw;
  o += text(0, ty + 28, "Total", "h");
  WANT.forEach(([p, want], i) => { if (rej && p === "P1") return; const take = inturn ? Math.min(want, 100 - (at - lw) / u) : want; o += rect(at, ty, take * u - 2, 42, over ? "var(--red)" : "var(--honeyfill)", 4) + (take * u > 30 ? text(at + take * u / 2, ty + 27, p, "h", "middle", over ? "var(--bg)" : "#221800") : ""); at += take * u; });
  o += text(at + 12, ty + 27, String(got), "h", "start", over ? "var(--red)" : "var(--honey)");
  o += `<path d="M${xs} 0V${rh * 4}" style="stroke:${over ? "var(--red)" : "var(--ink)"};stroke-width:2;stroke-dasharray:4 4"/>` + text(xs, rh * 4 + 22, "supply, 100", "h", "end");
  tsvg.innerHTML = o;
  $("#turnsay").textContent = inturn
    ? (rej ? "P1 is rejected, so its results are not in P2's earlier, and P2 gets all 30 it wants. run.json records the order." : "P2 sees that 90 is gone and takes the last 10. run.json records the order, so P2 replays alone against exactly what it saw.")
    : (over ? `Each portfolio sees the full 100, so together they take ${got}. That is what order is for.` : `Each portfolio sees the full 100. Together they take ${got}, which fits only because P1 was rejected.`);
}
$("#t1").onclick = () => { inturn = true; press([$("#t1"), $("#t0")], $("#t1")); drawTurn(); };
$("#t0").onclick = () => { inturn = false; press([$("#t1"), $("#t0")], $("#t0")); drawTurn(); };
$("#trej").addEventListener("input", drawTurn); watch(tsvg, drawTurn);

/* 8. failures */
const sq = (k) => `<span class="sq">${[0, 1, 2, 3, 4, 5].map(i => `<i class="${k === "all" ? "x" : k === "one" && i === 2 ? "x" : ""}"></i>`).join("")}</span>`;
$("#fail tbody").innerHTML = [
  ["A param is misspelt or the wrong type", "all", "70", "Nothing", "Fix the params file"],
  ["A dataset is empty, or its file has not landed", "all", "3", "Nothing", "Wait, and run again"],
  ["A source is down after its retries, or the load passed its deadline", "all", "4", "Nothing", "Alert"],
  ["A row breaks its rules, or two rows share a key", "all", "5", "Nothing. Every bad row is listed", "Alert, and fix the data"],
  ["<code>prepare_shared</code> or <code>order</code> raises", "all", "70", "The data, state <code>loaded</code>", "Fix the code, then replay"],
  ["<code>prepare_portfolio</code> or <code>decide</code> raises", "one", "1", "The whole run", "Replay that portfolio. The reason names the line"],
  ["A result table breaks its row model or key", "one", "1", "The whole run", "Read the reason: it names the table and column"],
  ["<code>decide</code> returns reasons", "one", "1", "The whole run", "Read the reason: infeasible portfolios are ordinary"],
  ["An output cannot render or deliver", "none", "6", "The whole run", "<code>publish</code> a failed delivery; replay a failed render"],
].map(r => `<tr><td data-l="What"><span>${r[0]}</span></td><td data-l="Spread">${sq(r[1])}</td><td data-l="Exit"><span><span class="tag ${r[2] === "3" ? "honey" : "red"}">${r[2]}</span></span></td><td data-l="On disk"><span>${r[3]}</span></td><td data-l="Do"><span>${r[4]}</span></td></tr>`).join("");

/* 9. commands */
const CH = ["Sources", "Reads saved", "Decides", "Writes saved", "Delivers", "Repo files"], CC = ["io", "honeyfill", "leaf", "honeyfill", "io", "leaf"];
const CMD = [
  ["Run a model"],
  ["run", [2, 1, 2, 2, 1, 0], "Decide portfolios, save the run, and deliver its outputs.", "trellis run MODEL --params FILE\n  [--as-of DATE] [--portfolios ID ...]\n  [--data ENTRY ...] [--patches FOLDER ...]\n  [--label KEY=VALUE] [--workers N]", "The one command that delivers as it runs. With <code>--patches</code> it is a what-if and delivers nothing.", "trellis.run(model)", "0, 1, 3, 4, 5, 6, 70"],
  ["load", [2, 1, 0, 2, 0, 0], "Load a model's data and save it, and decide nothing.", "trellis load MODEL [--as-of DATE]\n  [--portfolios ID ...] [--data ENTRY ...]\n  [--patches FOLDER ...] [--params FILE]\n  [--label KEY=VALUE]", "A check of the data, or data to replay later. From Python, <code>load</code> returns the data and saves nothing.", "trellis.load(model)", "0, 3, 4, 5, 70"],
  ["replay", [1, 2, 2, 2, 0, 0], "Decide a saved run again with today's code.", "trellis replay RUN [--params FILE]\n  [--portfolios ID ...] [--data ENTRY ...]\n  [--patches FOLDER ...]\n  [--label KEY=VALUE] [--workers N]", "Opens a source only for a dataset the saved run lacks. <code>RUN</code> is an id, <code>latest</code>, a path or a URL.", "trellis.replay(model, run)", "As run"],
  ["publish", [0, 2, 0, 2, 2, 0], "Deliver what a saved run has not delivered yet.", "trellis publish RUN\n  [--only NAME ...] [--again NAME ...]", "Sends outputs that are <code>rendered</code> or <code>failed</code>. Never sends one twice unless <code>--again</code> names it.", "", "0, 2, 6"],
  ["Research"],
  ["runs", [0, 2, 0, 0, 0, 0], "List the runs that decided, newest first.", "trellis runs [MODEL]\n  [--snapshots ROOT] [--last N] [--out FILE]", "Up to 50 by default, as CSV.", "", "0"],
  ["sweep", [0, 2, 2, 0, 0, 0], "Decide one saved run once per params file.", "trellis sweep RUN VARIANTS\n  [--out FILE] [--workers N]", "Every file is validated before any decides. From Python it takes a <code>grid</code> too.", "trellis.sweep(model, run)", "0"],
  ["regress", [0, 2, 2, 0, 0, 0], "Replay recent runs, and list every result that changed.", "trellis regress MODEL\n  [--snapshots ROOT] [--last N]\n  [--label KEY=VALUE] [--tolerance X]\n  [--out FILE] [--workers N]", "Compares tables by key, metrics and status over the last 20 runs. Skips replays and what-ifs.", "", "0 same, 1 changed"],
  ["describe", [0, 0, 0, 0, 0, 0], "Print what a model is, as JSON.", "trellis describe MODEL", "Params schema, datasets and their graph, load order, result tables, metrics and outputs. An agent can drive research from this alone.", "", "0"],
  ["Make and keep a repo"],
  ["new repo", [0, 0, 0, 0, 0, 2], "Make a model repo with one model.", "trellis new repo NAME MODEL\n  (--index URL | --trellis-path PATH)\n  [--template TEMPLATE] [--dir DIR]\n  [--no-sync]", "From the skeleton, or a template repo at a path or git URL. Runs <code>git init</code> and <code>uv sync</code>.", "", "0"],
  ["new model", [0, 0, 0, 0, 0, 2], "Add a model to this repo.", "trellis new model NAME\n  [--template TEMPLATE] [--no-sync]", "Adds its entry point and README row, and <code>models/shared/</code> with the second model.", "", "0"],
  ["sync", [0, 0, 0, 0, 0, 2], "Bring the agent files up to the installed trellis.", "trellis sync", "Rewrites the contract block in <code>AGENTS.md</code> and the <code>trellis-*</code> skills.", "", "0"],
  ["docs", [0, 0, 0, 0, 0, 0], "Print trellis's docs, or list them.", "trellis docs [PAGE]", "The docs ship with the package, so they match the version installed: a tutorial, 11 how-to guides, the reference and the explanation.", "", "0"],
];
const dots = (v, cols) => v.map((k, i) => `<td>${k ? `<span class="dot ${k === 2 ? "f" : "h"}" style="--c:var(--${cols[i]})" role="img" aria-label="${k === 2 ? "always" : "sometimes"}"></span>` : ""}</td>`).join("");
$("#cmx").innerHTML = `<thead><tr><th>Command</th>${CH.map(h => `<th><span>${h}</span></th>`).join("")}</tr></thead><tbody>` + CMD.map((r, i) => r.length === 1 ? `<tr class="grp"><td colspan="7">${r[0]}</td></tr>` : `<tr class="pick" data-i="${i}"><td><button id="cmd-${r[0].replace(" ", "-")}"><code>${r[0]}</code></button></td>${dots(r[1], CC)}</tr>`).join("") + "</tbody>";
function showCmd(i) {
  const r = CMD[i]; $$("#cmx tr").forEach(t => t.classList.toggle("sel", t.dataset.i === String(i)));
  $("#cmd").innerHTML = `<h3><code>trellis ${r[0]}</code></h3><p style="margin:0 0 12px">${r[2]}</p><pre>${esc(r[3])}</pre><p>${r[4]}</p>${r[5] ? `<p>From Python: ${c(r[5])}</p>` : ""}<p>Exit codes: ${r[6]}</p>`;
}
$("#cmx").addEventListener("click", e => { const t = e.target.closest("tr.pick"); if (t) showCmd(+t.dataset.i); });
showCmd(1);

/* 10. tests */
const TH = ["Agent files", "Imports", "SQL files", "Hooks", "The loop", "Saved prod data", "QA sources", "Deployed image"], TC = ["leaf", "leaf", "leaf", "leaf", "io", "honeyfill", "io", "io"];
$("#tmx").innerHTML = `<thead><tr><th>Check</th>${TH.map(h => `<th><span>${h}</span></th>`).join("")}</tr></thead><tbody>` + [
  ["Agent files", "every pytest", [2, 0, 0, 0, 0, 0, 0, 0]], ["Behaviour", "every pytest", [0, 0, 0, 2, 0, 0, 0, 0]], ["Contract", "every pytest", [0, 2, 2, 2, 2, 0, 0, 0]], ["Regress", "when the code changes", [0, 0, 0, 2, 2, 2, 0, 0]], ["QA smoke", "after the image builds", [0, 0, 2, 2, 2, 0, 2, 2]],
].map(r => `<tr><td style="height:58px"><b>${r[0]}</b><br><span class="cap">${r[1]}</span></td>${dots(r[2], TC)}</tr>`).join("") + "</tbody>";
const IM = [["Clean", ["models.income.model", "models.shared.curves"], ""], ["Direct", ["models.income.model", "requests"], "bad"], ["Hidden", ["models.income.model", "models.shared.curves", "httpx"], "bad"]];
$("#ibtn").innerHTML = IM.map((m, i) => `<button class="b" data-i="${i}">${m[0]}</button>`).join("");
function imp(i) {
  const [, ch, bad] = IM[i]; press($$("#ibtn .b"), $$("#ibtn .b")[i]);
  $("#ichain").innerHTML = ch.map((m, k) => `<span class="${bad && k === ch.length - 1 ? "bad" : ""}">${m}</span>`).join("imports");
  const s = $("#isay"); s.className = "say " + bad;
  s.textContent = bad ? `income can reach I/O through its imports, which model code must not do: data arrives in its Data.\n${ch.join(" -> ")}` : "passed";
}
$("#ibtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) imp(+b.dataset.i); });
imp(2);
function gate() {
  const e = $("#ee").value, r = $("#er").value, p = [];
  if (e !== "qa") p.push(`TRELLIS_ENVIRONMENT (${e || "not set"}) is not qa, which trellis_e2e_environment names`);
  if (r !== "//share/qa") p.push(`TRELLIS_SNAPSHOT_ROOT (${r || "not set"}) is not in trellis_e2e_writes ['//share/qa']`);
  const s = $("#esay"); s.className = "say" + (p.length ? " bad" : "");
  s.textContent = p.length ? "refusing to run the e2e suite outside QA:\n" + p.join("\n") : "Safe: both gates pass, and the suite runs.";
}
$("#ee").value = "prod"; ["ee", "er"].forEach(id => $("#" + id).addEventListener("input", gate)); gate();
const sm = $("#smoke svg");
watch(sm, () => {
  const W = sm.parentElement.clientWidth, g = W < 420 ? 10 : 22, w = (W - 2 * g) / 3; sm.setAttribute("height", 214);
  const box = (x, y, t, d, f, k) => rect(x, y, w, 64, f) + text(x + w / 2, y + 28, t, "h", "middle", k) + text(x + w / 2, y + 48, d, "s", "middle", k);
  const z = zone("io"), h = zone("honey"), l = zone("leaf"), x2 = w + g, x3 = 2 * (w + g);
  sm.innerHTML = box(0, 10, "pick", "3 portfolios", z.fill, z.ink) + box(x2, 10, "run", "the image", l.fill, l.ink) + box(x3, 10, "replay", "the image", l.fill, l.ink)
    + arrow([[w, 42], [x2 - 2, 42]]) + arrow([[x2 + w, 42], [x3 - 2, 42]])
    + rect(x2, 134, 2 * w + g, 64, h.fill) + text(x2 + w + g / 2, 162, "status and tables must match", "h", "middle", h.ink) + text(x2 + w + g / 2, 182, "and no silent rejection", "s", "middle", h.ink)
    + arrow([[x2 + w / 2, 75], [x2 + w / 2, 131]]) + arrow([[x3 + w / 2, 75], [x3 + w / 2, 131]]) + text(0, 160, "read-only", "s") + text(0, 180, "query in QA", "s");
});
const TT = [["graph", 24], ["datasets", 23], ["contract", 21], ["runs", 20], ["sources", 20], ["docs", 17], ["loader", 15], ["in_turn", 13], ["api", 11], ["new", 11], ["layers", 10], ["plugin", 8], ["research", 8], ["testing", 8], ["the skeleton", 8], ["outputs", 7], ["sync", 4], ["examples", 3], ["logs", 2]];
$("#tc").innerHTML = TT.map(([n, k]) => `<div><span>${n}</span><span><b style="width:${k / 24 * 100}%"></b></span><span>${k}</span></div>`).join("");

/* 11. modules: lines and imports as grimp reads them, type-checking imports left out */
const MOD = {
  trellis: [58, "api contract data.dataset data.graph errors outputs schema", "The contract's names. Loads the Python API on first use, so importing trellis reaches no source.", 0], cli: [413, "context data.layers errors logs models new publish research runs settings storage sync", "Every command, one handler each, and the exit codes.", 0], api: [373, "context contract data.layers deciding logs models research runs settings snapshots storage", "load, decide, run, replay and sweep, as main.py and notebooks call them.", 0], testing: [188, "trellis contract data.dataset data.frames models runs sync", "ContractTests, the import check and the builders a model's tests use.", 0], pytest_plugin: [136, "context contract models runs settings snapshots sources storage", "The trellis_qa fixture and its safeguards.", 0], new: [262, "sync", "trellis new: a repo or a model, from the skeleton or a template.", 0], sync: [69, "trellis", "The agent files trellis sync writes.", 0],
  runs: [404, "trellis contract data.layers data.loader deciding logs models publish snapshots sources.file storage", "run_model, replay_run and Run: what the command line and the API share.", 1], research: [181, "trellis contract deciding models runs snapshots storage", "sweep, regress, describe and trial.", 1], publish: [170, "destinations logs outputs schema sources.environments storage", "Renders outputs into the snapshot, and delivers them.", 1], context: [57, "data.layers data.loader settings sources.environments storage", "The only place sources open, from the environment the settings name.", 1], settings: [71, "storage", "The TRELLIS_* environment variables.", 1],
  "data.loader": [434, "contract data.dataset data.frames data.graph data.layers errors logs schema sources", "Loads datasets in the graph's order, in batches and read-only transactions.", 2], snapshots: [276, "contract data.dataset data.frames data.layers data.loader deciding schema storage", "The snapshot, saved in two phases.", 2], destinations: [243, "outputs schema sources.environments sources.mssql storage", "The mssql-table, file and http destinations, and adapters.", 2], "data.layers": [216, "data.dataset data.frames errors schema sources sources.file storage", "Folders and saved runs that answer datasets, and patches.", 2], "sources.environments": [227, "sources sources.file sources.mssql sources.oracle sources.rest", "Reads the environments file, and opens each source on first use.", 2], "sources.sql": [173, "logs sources", "What the two SQL kinds share: bounded fetches.", 2], "sources.rest": [104, "logs sources", "JSON over HTTP.", 2], storage: [104, "", "The snapshot root, a path or URL, with atomic writes.", 2], "sources.oracle": [66, "sources sources.sql", "Oracle, thin or thick.", 2], "sources.file": [56, "data.frames errors sources storage", "CSV and Parquet, by path or URL.", 2], "sources.mssql": [46, "sources sources.sql", "SQL Server, in snapshot isolation.", 2],
  contract: [267, "data.dataset data.frames data.graph schema", "Params, Datasets, Results, Table and Metrics: what a model subclasses.", 3], deciding: [247, "contract engine errors logs models", "Calls the hooks for every portfolio, and checks each one's Results.", 3], "data.frames": [235, "errors schema sources", "Validates rows, column by column.", 3], "data.graph": [198, "", "The fills of needs, trellis.compute among them.", 3], "data.dataset": [196, "data.frames data.graph errors schema sources", "Declares a dataset, its needs and its rules.", 3], models: [125, "contract outputs", "Finds a model, and reads its hooks.", 3], outputs: [88, "", "Output, Excel and Message.", 3], engine: [82, "logs", "One piece of work per portfolio, here or in a spawn pool. Moving to a cluster changes only this.", 3], errors: [34, "", "NotReady, Unavailable and InvalidData, with their exit codes.", 3], schema: [23, "", "Row, Id and RunId.", 3],
  logs: [212, "", "JSON lines with the run, model and portfolio ids on every record.", 4], sources: [78, "schema", "The Source protocol and Transient: the interface, no driver.", 4],
};
const GR = [["Front doors", "var(--io)", "var(--iobg)"], ["Orchestration", "var(--io)", "var(--iobg)"], ["I/O, parent only", "var(--honey)", "var(--honeybg)"], ["Pure, enforced", "var(--leaf)", "var(--leafbg)"], ["Used by both", "var(--mute)", "var(--tint)"]];
const imps = n => MOD[n][1] ? MOD[n][1].split(" ") : [], keys = Object.keys(MOD);
const grp = k => `<h3${k === 4 ? ' style="margin-top:18px"' : ""}>${GR[k][0]}</h3>` + keys.filter(n => MOD[n][3] === k).map(n => `<button class="mod" id="m-${n.replace(".", "-")}" data-m="${n}" style="--mc:${GR[k][1]};--mb:${GR[k][2]}">${n}<small>${MOD[n][0]}</small></button>`).join("");
$("#map").innerHTML = `<svg aria-hidden="true"></svg><div class="g">${grp(0)}</div><div class="g">${grp(1)}</div><div class="g">${grp(2)}</div><div class="g">${grp(3)}${grp(4)}</div>`;
let msel = "deciding";
function drawMap() {
  const box = $("#map").getBoundingClientRect(), up = keys.filter(n => imps(n).includes(msel)), down = imps(msel);
  $$(".mod").forEach(b => { const n = b.dataset.m; b.classList.toggle("sel", n === msel); b.classList.toggle("up", up.includes(n)); b.classList.toggle("dim", n !== msel && !up.includes(n) && !down.includes(n)); });
  const at = n => { const r = $("#m-" + n.replace(".", "-")).getBoundingClientRect(); return { l: r.left - box.left, r: r.right - box.left, y: r.top - box.top + r.height / 2 }; };
  const a = at(msel), col = GR[MOD[msel][3]][1];
  $("#map svg").innerHTML = down.map(n => {
    const z = at(n); let d;
    if (Math.abs(z.l - a.l) < 4) d = `M${a.l} ${a.y}C${a.l - 36} ${a.y} ${a.l - 36} ${z.y} ${z.l} ${z.y}`;
    else { const R = z.l > a.l, x1 = R ? a.r : a.l, x2 = R ? z.l : z.r, k = R ? 40 : -40; d = `M${x1} ${a.y}C${x1 + k} ${a.y} ${x2 - k} ${z.y} ${x2} ${z.y}`; }
    const e = Math.abs(z.l - a.l) < 4 ? z.l : z.l > a.l ? z.l : z.r;
    return `<path d="${d}" style="fill:none;stroke:${col};stroke-width:2"/><circle cx="${e}" cy="${z.y}" r="4" style="fill:${col}"/>`;
  }).join("");
  $("#msay").innerHTML = `${c(msel === "trellis" ? "trellis/__init__" : msel)} ${esc(MOD[msel][2])} Imports ${down.length}, imported by ${up.length}.`;
}
$("#map").addEventListener("click", e => { const b = e.target.closest("[data-m]"); if (b) { msel = b.dataset.m; drawMap(); } });
const mro = new ResizeObserver(drawMap); mro.observe($("#map"));
const cross = keys.filter(n => MOD[n][3] === 3).flatMap(n => imps(n).filter(m => MOD[m][3] < 3)).length;
$("#wall").textContent = `Imports from the pure column into any column left of it: ${cross}.`;

/* 12. the repo */
const FT = ["sma-optimizer/", "  README.md", "  AGENTS.md", "  .agents/skills/trellis-*/", "  pyproject.toml", "  .env, .env.qa, .env.prod", "  environments.example.toml", "  snapshots/", "  tests/test_agent_files.py", "  tests/e2e/test_smoke.py", "  models/income/", "    main.py", "    model.py", "    outputs.py", "    datasets/", "    datasets/sql/", "    params/default.json", "    tests/test_contract.py", "    tests/test_model.py", "    tests/fixture/", "  models/shared/"];
$("#ft").innerHTML = FT.map((f, i) => `<li data-i="${i}">${f}</li>`).join("");
const RB = [["Run the model", [11], "Press Run on main.py. It is one trellis.run(...) call with everything it uses written out."], ["Change a param", [16, 12], "Edit default.json. A new param is a field of Params in model.py."], ["Add a dataset", [14, 15, 12, 19], "A module in datasets/, its SQL, an attribute of Data in model.py, and a CSV in the fixture."], ["Change what is decided", [12, 18], "decide and the hooks before it, in model.py, and a behaviour test."], ["Return another table", [12], "A row model and a Table on Results."], ["Send results somewhere", [13, 12, 6], "A function in outputs.py, an Output on Outputs, and a destination in the environments file."], ["Run on QA or production data", [11, 5], "env=\".env.qa\" or env=\".env.prod\" in main.py."], ["See why a portfolio was rejected", [11, 7], "Call replay(...) in main.py, as its docstring shows, on a run in snapshots/."], ["Compare params", [11, 16], "Call sweep(...) in main.py, on a saved run."], ["Add a second model", [4, 10, 20], "trellis new model NAME adds its folder, its entry point and models/shared/."], ["Upgrade trellis", [4, 2, 3], "Move the version range, then trellis sync rewrites the agent files."]];
$("#rbtn").innerHTML = RB.map((r, i) => `<button class="b" data-i="${i}">${r[0]}</button>`).join("");
function repo(i) { press($$("#rbtn .b"), $$("#rbtn .b")[i]); $$("#ft li").forEach(l => l.classList.toggle("on", RB[i][1].includes(+l.dataset.i))); $("#rsay").textContent = RB[i][2]; }
$("#rbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) repo(+b.dataset.i); });
repo(2);
}
