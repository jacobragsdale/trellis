"use strict";
/* The figures of index.html. Each section below draws one figure from a small table of facts typed in from trellis
   0.3.1, so a change to a command, a module or the contract means changing its table here. No libraries. */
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

/* 1. the run. A step is drawn where it runs: the parent lane, the worker lane, or both for the hand-offs between
   them. A model that defines `order` has one more step, since its portfolios are prepared in the workers and then
   decided back in the parent. */
const S = {
  validate: { t: ["Validate", "the params"], n: "Validate the params", z: "io", where: "in the parent",
    what: "trellis reads the params file and checks it against the model's `Params` class. A key the class does not have, or a value of the wrong type, is an error. Nothing is ignored and nothing is converted. The run also gets its id here, and trellis makes sure the snapshot folder can be written to.",
    who: "You declare `Params`. trellis does the checking.", fail: "The run stops before any data is read. Exit code 70.", disk: "Nothing yet." },
  load: { t: ["Load", "the data"], n: "Load the data", z: "io", where: "in the parent, from sources",
    what: "trellis reads every dataset the model's `Data` class declares, and checks every row against that dataset's rules. Datasets that do not depend on each other are read at the same time. Each one comes from its source, unless the run was given a folder or a saved run that already has it.",
    who: "You declare `Data` and each dataset. trellis runs the queries.", fail: "The run stops. The exit code says why: 3 if the data is not ready yet, 4 if a source cannot be reached, 5 if the data is invalid.", disk: "Nothing yet." },
  save: { t: ["Save", "the data"], n: "Save the data", z: "saved", where: "to the snapshot",
    what: "trellis writes every dataset to the snapshot exactly as it loaded, with any rows a dataset dropped, and marks the run `loaded` in `run.json`. None of your code has run yet. Whatever happens from here on, the run can be replayed from what is on disk.",
    who: "trellis.", fail: "The run stops before any portfolio is decided.", disk: "`inputs/`, `dropped/`, and `run.json` with the state `loaded`." },
  shared: { t: ["Prepare", "shared data"], n: "Prepare what the portfolios share", z: "pure", where: "your code, in the parent",
    what: "Your `prepare_shared` hook runs once, in the parent process, and builds whatever every portfolio needs, such as an index of scores or a join of reference data. trellis then sends the data and what the hook returned to every worker, once. The hook is optional. Without it, the workers are sent the data alone.",
    who: "You write `prepare_shared`. trellis calls it.", fail: "The run fails with exit code 70. Its data is already saved, so you can fix the code and replay it.", disk: "No change. `run.json` still says `loaded`." },
  decide: { t: ["Decide", "each portfolio"], n: "Decide each portfolio", z: "pure", where: "your code, in many workers",
    what: "The workers go through the portfolios, many at once. For each one, your `prepare_portfolio` builds the portfolio from its own rows of the data. Your `decide` then returns its tables, its metrics and any reasons to reject it. Last, trellis checks each table against the row model and key the model declared for it.",
    who: "You write `prepare_portfolio` and `decide`. trellis runs the pool of workers and does the checking.", fail: "An error, a table that fails its check, or a reason rejects that one portfolio. The others carry on, and the run exits with code 1 when they finish.", disk: "No change. `run.json` still says `loaded`." },
  prepare: { t: ["Prepare", "each portfolio"], n: "Prepare each portfolio", z: "pure", where: "your code, in many workers",
    what: "The workers run your `prepare_portfolio` for every portfolio, many at once. It builds each portfolio from its own rows of the data. Preparing one portfolio does not depend on any other, so this part still runs in parallel.",
    who: "You write `prepare_portfolio`. trellis runs the pool of workers.", fail: "A portfolio that fails to prepare is rejected. The others carry on.", disk: "No change. `run.json` still says `loaded`." },
  turn: { t: ["Decide", "in turn"], n: "Decide the portfolios in turn", z: "pure", where: "your code, in the parent",
    what: "The prepared portfolios come back to the parent process. Your `order` hook returns their ids in the order they should decide. trellis then calls your `decide` for one portfolio at a time, and checks its tables before the next one starts. Each call is given `earlier`, the accepted results of the portfolios before it, so that it can work out what is left.",
    who: "You write `order` and `decide`. trellis calls them in the parent process, one portfolio after another.", fail: "An error, a table that fails its check, or a reason rejects that one portfolio. Its results are left out of `earlier`, so what it would have taken stays available. If `order` itself raises, the whole run fails with exit code 70.", disk: "No change. The order is written to `run.json` in the next step." },
  results: { t: ["Save", "the results"], n: "Save the results", z: "saved", where: "to the snapshot",
    what: "trellis stacks the portfolios' tables into one file for each table, adding a `portfolio_id` column, and writes each portfolio's status, reasons and metrics. It then marks the run `decided` in `run.json`.",
    who: "You declare the tables, in `Results`. trellis saves them.", fail: "The run stays `loaded`, and can be replayed.", disk: "`results/`, `portfolios.parquet`, `reasons.parquet`, `metrics.parquet`, and `run.json` with the state `decided`." },
  render: { t: ["Render", "the outputs"], n: "Render the outputs", z: "pure", where: "your code, to the snapshot",
    what: "trellis calls each of the model's output functions with the saved run, and writes what the function returns into the snapshot as a file: a table, a workbook, a message or JSON. Nothing has been sent yet.",
    who: "You write a function for each output, in `outputs.py`. trellis calls them and writes the files.", fail: "That output is marked `failed`, and the others still render. Exit code 6.", disk: "`outputs/`, and `outputs/status.json` with the state of each output." },
  deliver: { t: ["Deliver", "the outputs"], n: "Deliver the outputs", z: "io", where: "to destinations",
    what: "trellis sends each rendered file to its destination, which is a database table, a file location or an HTTP endpoint that the environment defines. Only the `trellis run` command delivers. A run started from Python, such as one from a model's `main.py`, stops after rendering.",
    who: "trellis. The environments file says where each destination is.", fail: "That output is marked `failed`. Exit code 6. `trellis publish` can send it later.", disk: "`status.json` is updated as each output is delivered." },
};
const FLOW = { par: ["validate", "load", "save", "shared", "decide", "results", "render", "deliver"], turn: ["validate", "load", "save", "shared", "prepare", "turn", "results", "render", "deliver"] };
let turns = false, cur = "validate", upto = 99, playing = 0;
const steps = () => FLOW[turns ? "turn" : "par"], at = k => steps().indexOf(k);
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
    const H = 440, pad = W < 880 ? 6 : 10, g = W < 880 ? 8 : 14, M = W < 880 ? 170 : Math.round(W * .235), sw = (W - 2 * pad - M - 7 * g) / 7, sh = 46;
    const ly = 60, py = ly + 38, wl = 180, wy = wl + 12, bh = 118, sl = 342, fy = sl + 12, mx = pad + 4 * (sw + g), named = W >= 880;
    const X = { validate: pad, load: pad + sw + g, save: pad + 2 * (sw + g), shared: pad + 3 * (sw + g), results: mx + M + g, render: mx + M + sw + 2 * g, deliver: mx + M + 2 * sw + 3 * g };
    const cx = k => X[k] + sw / 2;
    runsvg.setAttribute("height", H);
    const lane = (y, h, z, title) => rect(0, y, W, h, `var(--${z}-bg)`, 9).replace("style=\"", "style=\"opacity:.55;") + text(12, y + 21, title, "h", "start", `var(--${z}-ink)`);
    o += lane(ly, 100, "io", "Parent process") + lane(wl, 142, "pure", "Worker processes") + lane(sl, 94, "saved", "Snapshot");
    o += text(12, wl + 40, "Many portfolios at once.", "s") + text(12, wl + 57, "No files, no connections.", "s") + text(12, sl + 40, "snapshots/RUN_ID/", "m", "start", "var(--mute)");
    /* outside the process */
    const ob = (x, w, a, b) => rect(x, 1, w, 42, "var(--raise)", 7, "var(--io)", 1.25, 'stroke-dasharray="4 3"') + text(x + 12, 18, a, "h") + text(x + 12, 34, b, "s");
    const sxw = Math.max(2.5 * sw + g, 216), dxw = Math.max(1.7 * sw + g, 186);
    o += ob(pad, sxw, "Sources", "databases, files, HTTP APIs") + ob(W - pad - dxw, dxw, "Destinations", "tables, files, HTTP");
    if (W > 900) o += text((pad + sxw + W - pad - dxw) / 2, 26, "named by the model, defined by the environments file", "s", "middle");
    const seg = (k, pts, col, w = 1.5) => `<g opacity="${op(k)}">${arrow(pts, col, w)}</g>`;
    const next = (a, b, x1 = X[a] + sw + 2, x2 = X[b] - 3) => seg(b, [[x1, py + sh / 2], [x2, py + sh / 2]]);
    o += seg("load", [[cx("load"), 44], [cx("load"), py - 2]], "var(--io)") + next("validate", "load") + next("load", "save") + next("save", "shared") + next("results", "render") + next("render", "deliver");
    o += seg("save", [[cx("save"), py + sh + 1], [cx("save"), fy - 2]], "var(--saved-ink)");
    /* the workers */
    const mark = (ok, gx, y) => ok ? `<path d="M${gx - 5} ${y}l3.5 4l7 -8.5" style="fill:none;stroke:var(--pure);stroke-width:2"/>` : `<path d="M${gx - 4} ${y - 4}l8 8m0 -8l-8 8" style="stroke:var(--bad);stroke-width:2"/>`;
    const dot = (x, y, bad) => `<circle cx="${x}" cy="${y}" r="5" style="fill:var(--${bad ? "bad" : "pure"});stroke:var(--raise);stroke-width:2"/>`;
    const bx = X.shared, wk = turns ? "prepare" : "decide", full = X.results + sw * .38 - bx, bw = turns ? full * .5 : full, cols = [.36, .58, .79].map(f => bx + full * f);
    let wb = ring(wk, bx, wy, bw, bh) + rect(bx, wy, bw, bh, "var(--raise)", 8, "var(--pure)");
    o += seg(wk, [[cx("shared"), py + sh + 1], [cx("shared"), wy - 2]], "var(--pure)") + (named ? `<g opacity="${op(wk)}">${text(cx("shared") + 8, wl - 6, "the data, once", "s")}</g>` : "");
    if (!turns) {
      /* in parallel: every portfolio goes through the three stages at the same time, and the results go back up */
      const ux = cx("results") - sw * .24;
      ["prepare", "decide", "check"].forEach((t, i) => { wb += text(cols[i], wy + 21, t, "", "middle", "var(--ink2)"); });
      [["P1", 1], ["P2", 1], ["P3", 0], ["P4", 1]].forEach(([p, ok], r) => {
        const y = wy + 42 + r * 20;
        wb += text(bx + 22, y + 4, p, "m") + `<path d="M${cols[0]} ${y}H${cols[2]}" style="stroke:var(--${ok ? "pure" : "bad"});stroke-width:2"/>` + cols.map((x, k) => dot(x, y, !ok && k === 2)).join("") + mark(ok, bx + bw * .93, y);
      });
      o += seg("results", [[ux, wy - 1], [ux, py + sh + 3]], "var(--pure)") + (named ? `<g opacity="${op("results")}">${text(ux - 8, wl - 6, "results", "s", "end")}</g>` : "");
    } else {
      /* in turn: the workers only prepare, and the parent decides one portfolio after another */
      const up = (Math.max(mx, cols[0] + 16) + bx + bw) / 2, ty = py - 22, th = sh + 30, cy = py + sh / 2, big = M >= 200;
      wb += text(cols[0], wy + 21, "prepare", "", "middle", "var(--ink2)");
      ["P1", "P2", "P3", "P4"].forEach((p, r) => { const y = wy + 42 + r * 20; wb += text(bx + 22, y + 4, p, "m") + `<path d="M${bx + 46} ${y}H${cols[0]}" style="stroke:var(--pure);stroke-width:2"/>` + dot(cols[0], y) + mark(1, bx + bw - 22, y); });
      o += seg("turn", [[up, wy - 1], [up, ty + th + 3]], "var(--pure)") + (named ? `<g opacity="${op("turn")}">${text(up + 8, wl - 6, "prepared portfolios", "s")}</g>` : "");
      /* the parent's box: the model's order, left to right, one portfolio at a time */
      const ids = [["P2", 1], ["P3", 0], ["P4", 1], ["P1", 1]], cwid = big ? 40 : 28, aw = (M - 16 - 4 * cwid) / 3, x0 = mx + 8;
      let tb = ring("turn", mx, ty, M, th) + rect(mx, ty, M, th, "var(--raise)", 8, "var(--pure)") + text(mx + M / 2, ty + 20, "Decide in turn", "h", "middle");
      ids.forEach(([p, ok], i) => {
        const x = x0 + i * (cwid + aw), y = cy - 2;
        tb += rect(x, y - 11, cwid, 22, ok ? "var(--pure-bg)" : "var(--bad-bg)", 5) + text(x + (big ? 13 : cwid / 2), y + 4, p, "m", "middle") + (big ? mark(ok, x + cwid - 11, y) : "");
        if (i < 3) tb += arrow([[x + cwid + 3, y], [x + cwid + aw - 3, y]], "var(--ink2)", 1.25);
      });
      tb += text(mx + M / 2, ty + th - 8, big ? "one at a time, in the model's order" : "one at a time", "s", "middle");
      o += group("turn", tb + num(mx + 1, ty + 1, at("turn"))) + next("turn", "results", mx + M + 2);
    }
    o += group(wk, wb + num(bx + 1, wy + 1, at(wk)));
    const dx = cx("results") + sw * .24, fw = sw + g - (W < 880 ? 2 : 8);
    o += seg("results", [[dx, py + sh + 1], [dx, fy - 2]], "var(--saved-ink)") + seg("render", [[cx("render"), py + sh + 1], [cx("render"), fy - 2]], "var(--saved-ink)");
    o += seg("deliver", [[cx("render") + fw / 2, fy + 35], [cx("deliver"), fy + 35], [cx("deliver"), py + sh + 3]], "var(--io)") + seg("deliver", [[cx("deliver"), py - 1], [cx("deliver"), 46]], "var(--io)");
    const file = (k, a, b, st) => `<g opacity="${op(k)}">${rect(cx(k) - fw / 2, fy, fw, 70, "var(--raise)", 6, "var(--saved)")}${text(cx(k), fy + 21, a, "m h", "middle")}${text(cx(k), fy + 38, b, "m", "middle", "var(--ink2)")}${text(cx(k), fy + 57, (sw < 92 ? "" : "state: ") + st, "s", "middle", "var(--saved-ink)")}</g>`;
    o += file("save", "inputs/", "run.json", "loaded") + file("results", "results/", "run.json", "decided") + file("render", "outputs/", "status.json", "rendered");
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
  $("#runcap").innerHTML = `<dl class="steps">${[["What happens", s.what], ["Whose code", s.who], ["If it fails", s.fail], ["On disk afterwards", s.disk]].map(([h, p]) => `<div><dt>${h}</dt><dd>${md(p)}</dd></div>`).join("")}</dl>`;
  $("#prev").disabled = i === 0; $("#next").disabled = i === n - 1;
}
const pick = k => { clearTimeout(playing); cur = k; upto = 99; drawRun(); detail(); };
const move = d => pick(steps()[Math.max(0, Math.min(steps().length - 1, at(cur) + d))]);
pickable(runsvg, "data-k", k => { pick(k); const el = runsvg.querySelector(`[data-k="${k}"]`); if (document.activeElement !== document.body && el) el.focus({ preventScroll: true }); });
const mode = on => { turns = on; press([$("#rp"), $("#rt")], $(on ? "#rt" : "#rp")); pick(on ? "turn" : "decide"); };
$("#rp").onclick = () => mode(false);
$("#rt").onclick = () => mode(true);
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
  $("#labsum").innerHTML = `Each bar is an item's score${min ? ", and the line across the bars is <code>min_score</code>" : ""}. A filled bar is an item that shares the budget, and its amount is a row of the <code>targets</code> table. ${ok === 2 ? "Both portfolios are accepted, so the run exits with code 0." : ok ? "One portfolio is rejected and the other is unaffected. The run exits with code 1." : "Both portfolios are rejected, each with its own reason. The run exits with code 1."}`;
}
["top", "min", "brk"].forEach(id => $("#" + id).addEventListener("input", lab)); lab();
const CON = [
  ["Declarations"],
  ["Params", 1, "The model's parameters. An unknown key or a value of the wrong type is refused. Params never change what data is loaded.", "Once, before anything loads", "parent"],
  ["Data", 1, "The datasets the model reads, and which dataset supplies each value another one needs. A `portfolios` dataset lists the portfolios the model manages.", "Once, to load", "parent"],
  ["Results", 1, "The tables a decision returns, each with a row model and a key. A row never has a `portfolio_id`: trellis adds the column when it stacks the tables.", "To check each decision", "worker, or the parent in turn"],
  ["Metrics", 0, "The numbers each decision reports, which a sweep compares.", "With each decision", "worker"],
  ["Outputs", 0, "What a run sends where. Each output is a pure function of the saved run, and the name of a destination.", "After the run is saved", "parent"],
  ["Hooks, in the order they run"],
  ["prepare_shared", 0, "Builds what every portfolio shares. What it returns must pickle, because it is sent to the workers.", "Once per run", "parent"],
  ["prepare_portfolio", 0, "Builds one portfolio from its own rows of the data. What it returns must pickle too.", "Once per portfolio, always in parallel", "worker"],
  ["order", 0, "Returns the portfolio ids in the order they decide. Defining it makes the portfolios decide in turn.", "Once, after preparing", "parent"],
  ["decide", 1, "Returns one portfolio's tables, its metrics and any reasons to reject it. A portfolio is accepted when no hook raised and it gave no reasons.", "Once per portfolio", "worker, or the parent in turn"],
];
$("#contract tbody").innerHTML = CON.map(r => r.length === 1 ? `<tr class="grp"><td colspan="4">${r[0]}</td></tr>` : `<tr><td data-l="Name"><span>${c(r[0])}${r[1] ? "" : ` <span class="tag">optional</span>`}</span></td><td data-l="What it is"><span>${md(r[2])}</span></td><td data-l="Used"><span>${r[3]}</span></td><td data-l="Runs in"><span>${r[4]}</span></td></tr>`).join("");

/* 3. the loading graph. Two `Data` classes: the skeleton's, with its fixture's ids as the values a warehouse run would
   bind, and a larger made-up one that shows batches, a union and a function. `at` is a node's [column, row]. */
const D = "2026-10-16";
const GM = {
  skel: { rows: 1, cols: 3, order: ["portfolios", "positions", "scores"], ds: {
    portfolios: { at: [0, 0], line: "portfolios = PORTFOLIOS", calls: "1 call", got: "2 rows", edges: [],
      decl: ["datasets/portfolios.py", 'PORTFOLIOS = Dataset("portfolios", Managed,\n    source="warehouse",\n    query=SQL / "portfolios.sql",\n    key=("portfolio_id",))'],
      sql: ["datasets/sql/portfolios.sql", "SELECT p.portfolio_id, p.budget\nFROM   contoso.portfolios p\nWHERE  p.open_date <= [[%(as_of_date)s]]\n  AND  (p.close_date IS NULL\n        OR p.close_date > [[%(as_of_date)s]])"],
      what: "`portfolios` lists the portfolios the model manages, with each one's budget. This run was given no portfolios, so the list loads first and every other dataset waits for it. Its query takes only the as-of date, so it is one call. A run that is given portfolios loads the list beside the others and keeps only their rows.",
      binds: [["as_of_date", D]], fail: "No rows means the data has not landed. The run stops as not ready, with exit code 3, and a scheduler can wait and try again.", rec: "2 rows, P1 and P2. The run decides both." },
    positions: { at: [1, 0], line: "positions = POSITIONS", calls: "1 call", got: "6 rows", edges: [["portfolios", "portfolios", 1]],
      decl: ["datasets/positions.py", 'POSITIONS = Dataset("positions", Position,\n    source="warehouse",\n    query=SQL / "positions.sql",\n    key=("portfolio_id", "item_id"),\n    [[per="portfolio_id"]])'],
      sql: ["datasets/sql/positions.sql", "SELECT p.portfolio_id, p.item_id, p.amount\nFROM   contoso.positions p\nWHERE  p.portfolio_id IN (SELECT id FROM\n         OPENJSON([[%(portfolios)s]])\n         WITH (id VARCHAR(64) '$'))\n  AND  p.as_of_date = %(as_of_date)s"],
      what: "`positions` is declared with `per=\"portfolio_id\"`, so its query is given the run's portfolio ids, in batches of the source's `batch_size`. Each batch is one read-only transaction, shared with any other per-portfolio dataset of the same source, so a portfolio's rows all come from one moment. Later, each portfolio's hooks see only its own rows.",
      binds: [["portfolios", '["P1", "P2"]'], ["as_of_date", D]], fail: "A key that two batches both return fails the load, and the message asks whether the query filters on its batch's ids.", rec: "6 rows, 4 for P1 and 2 for P2." },
    scores: { at: [2, 0], line: 'scores = SCORES.given(\n    [[item_ids]]=positions["item_id"])', calls: "1 call", got: "5 rows", edges: [["positions", "item_ids"]],
      decl: ["datasets/scores.py", 'SCORES = Dataset("scores", Score,\n    source="warehouse",\n    query=SQL / "scores.sql",\n    key=("item_id",),\n    needs={"[[item_ids]]": list[str]})'],
      sql: ["datasets/sql/scores.sql", "SELECT s.item_id, s.score\nFROM   contoso.item_scores s\nWHERE  s.item_id IN (SELECT id FROM\n         OPENJSON(%([[item_ids]])s)\n         WITH (id VARCHAR(64) '$'))\n  AND  s.as_of_date = %(as_of_date)s"],
      what: "`scores` declares a need, `item_ids`, and `Data` fills it from the `item_id` column of `positions`. The value is that column's distinct values, without nulls, in the order first seen. The query starts when `positions` has landed, and only the scores of items that are held get read. The same name appears in the dataset, in `Data` and in the SQL, and a contract test fails a query that binds anything else.",
      binds: [["item_ids", '["A", "B", "C", "D", "E"]'], ["as_of_date", D]], fail: "An empty list makes no call and gives an empty frame. A row that breaks its row model, such as a score that is not above zero, fails the load, and the error lists the bad rows. Exit code 5.", rec: "5 rows, one for each item held." },
  } },
  big: { rows: 3, cols: 4, order: ["portfolios", "positions", "members", "scores", "prices", "ratings"], ds: {
    portfolios: { at: [0, 1], line: "portfolios = PORTFOLIOS", calls: "1 call", got: "2,500 rows", edges: [],
      decl: ["datasets/portfolios.py", 'PORTFOLIOS = Dataset("portfolios", Managed,\n    source="warehouse",\n    query=SQL / "portfolios.sql",\n    key=("portfolio_id",))'],
      sql: ["datasets/sql/portfolios.sql", "SELECT p.portfolio_id, p.budget\nFROM   contoso.portfolios p\nWHERE  p.open_date <= [[%(as_of_date)s]]\n  AND  (p.close_date IS NULL\n        OR p.close_date > [[%(as_of_date)s]])"],
      what: "`portfolios` lists the portfolios the model manages. This run was given none, so the list loads first and every other dataset waits for it, `members` included. It is one call.",
      binds: [["as_of_date", D]], fail: "No rows means the data has not landed. The run stops as not ready, with exit code 3.", rec: "2,500 rows. The run decides all of them." },
    positions: { at: [1, 1], line: "positions = POSITIONS", calls: "3 calls", got: "61,200 rows", edges: [["portfolios", "portfolios", 1]],
      decl: ["datasets/positions.py", 'POSITIONS = Dataset("positions", Position,\n    source="warehouse",\n    query=SQL / "positions.sql",\n    key=("portfolio_id", "item_id"),\n    [[per="portfolio_id"]])'],
      sql: ["datasets/sql/positions.sql", "SELECT p.portfolio_id, p.item_id, p.amount\nFROM   contoso.positions p\nWHERE  p.portfolio_id IN (SELECT id FROM\n         OPENJSON([[%(portfolios)s]])\n         WITH (id VARCHAR(64) '$'))\n  AND  p.as_of_date = %(as_of_date)s"],
      what: "The warehouse takes 1,000 ids in one call, so 2,500 portfolios are three batches, and the three run at the same time. Each batch is one read-only transaction and holds one of the source's open calls. A list of ids is bound as one JSON array, so no SQL is built from strings and no `IN` list grows too long.",
      binds: [["portfolios", '["P0001", ... 1,000 ids]'], ["portfolios", '["P1001", ... 1,000 ids]'], ["portfolios", '["P2001", ... 500 ids]']], fail: "A failed connection or a timeout is tried again after 1 second, then after 2. Nothing else is retried, because a query that is wrong is wrong every time.", rec: "61,200 rows from three calls, joined into one frame." },
    members: { at: [1, 2], line: "members = MEMBERS", calls: "1 call", got: "500 rows", edges: [],
      decl: ["datasets/members.py", 'MEMBERS = Dataset("members", Member,\n    source="warehouse",\n    query=SQL / "members.sql",\n    key=("item_id",))'],
      sql: ["datasets/sql/members.sql", "SELECT m.item_id, m.weight\nFROM   contoso.index_members m\nWHERE  m.as_of_date = [[%(as_of_date)s]]"],
      what: "`members` is the list of items in an index. Its query takes only the as-of date, so it is read whole, in one call, at the same time as the three batches of `positions`. Those four calls are all the warehouse allows at once.",
      binds: [["as_of_date", D]], fail: "A query that returns more than the source's `max_rows` fails as soon as it passes the limit, so a query that has lost its filter cannot fill the run's memory.", rec: "500 rows." },
    scores: { at: [2, 0], line: 'scores = SCORES.given(\n    [[item_ids]]=positions["item_id"])', calls: "2 calls", got: "1,840 rows", edges: [["positions", "item_ids"]],
      decl: ["datasets/scores.py", 'SCORES = Dataset("scores", Score,\n    source="warehouse",\n    query=SQL / "scores.sql",\n    key=("item_id",),\n    needs={"[[item_ids]]": list[str]})'],
      sql: ["datasets/sql/scores.sql", "SELECT s.item_id, s.score\nFROM   contoso.item_scores s\nWHERE  s.item_id IN (SELECT id FROM\n         OPENJSON(%([[item_ids]])s)\n         WITH (id VARCHAR(64) '$'))\n  AND  s.as_of_date = %(as_of_date)s"],
      what: "`scores` needs `item_ids`, which `Data` fills from a column of `positions`. The 61,200 positions hold 1,840 distinct items, which is two batches. The query starts as soon as `positions` has landed, and does not wait for `members`.",
      binds: [["item_ids", '["A0001", ... 1,000 ids]'], ["item_ids", '["A1001", ... 840 ids]']], fail: "An empty list makes no call and gives an empty frame. A row that breaks its row model fails the load, and the error lists the bad rows. Exit code 5.", rec: "1,840 rows, one for each item held." },
    prices: { at: [2, 2], line: 'prices = PRICES.given(\n    [[item_ids]]=positions["item_id"]\n        | members["item_id"])', calls: "3 calls", got: "2,105 rows", edges: [["positions", "item_ids"], ["members", "item_ids"]],
      decl: ["datasets/prices.py", 'PRICES = Dataset("prices", Price,\n    source="market",\n    query=SQL / "prices.sql",\n    key=("item_id",),\n    needs={"[[item_ids]]": list[str]})'],
      sql: ["datasets/sql/prices.sql", "SELECT p.item_id, p.price\nFROM   contoso.prices p\nWHERE  p.item_id IN (SELECT id FROM\n         OPENJSON(%([[item_ids]])s)\n         WITH (id VARCHAR(64) '$'))\n  AND  p.as_of_date = %(as_of_date)s"],
      what: "`prices` needs the ids of everything held and everything in the index. `Data` joins the two columns with `|`, and the value is the distinct ids across both. The query starts when the later of the two datasets has landed. It reads another source, `market`, which has its own limit on open calls.",
      binds: [["item_ids", '["A0001", ... 1,000 ids]'], ["item_ids", '["A1001", ... 1,000 ids]'], ["item_ids", '["A2001", ... 105 ids]']], fail: "If `market` still fails after its retries, the run stops as unavailable, with exit code 4. The first dataset to fail stops the rest.", rec: "2,105 rows." },
    ratings: { at: [3, 1], line: "ratings = RATINGS.given([[issuers]]=\n    trellis.compute(issuers_of,\n        positions, scores))", calls: "1 call", got: "312 rows", edges: [["positions", "issuers"], ["scores", "issuers"]],
      decl: ["datasets/ratings.py", 'RATINGS = Dataset("ratings", Rating,\n    source="warehouse",\n    query=SQL / "ratings.sql",\n    key=("issuer_id",),\n    needs={"[[issuers]]": list[str]})'],
      sql: ["datasets/sql/ratings.sql", "SELECT r.issuer_id, r.rating\nFROM   contoso.issuer_ratings r\nWHERE  r.issuer_id IN (SELECT id FROM\n         OPENJSON(%([[issuers]])s)\n         WITH (id VARCHAR(64) '$'))\n  AND  r.as_of_date = %(as_of_date)s"],
      what: "`ratings` needs `issuers`, and no single column holds them. A function of yours, `issuers_of`, works them out from the frames of `positions` and `scores`. trellis calls it in the parent process when both have landed. It is model code, so it receives frames, returns values, and is tested like any other function.",
      binds: [["issuers", '["K001", ... 312 ids]']], fail: "If the function raises, or returns something that is not a list of strings, the load fails, and the error names the need and what filled it.", rec: "312 rows." },
  } },
};
const GX = {
  def: { n: "The class is defined", what: "Python runs the class body when `model.py` is imported, and trellis checks the wiring there and then. Every need must be filled, from a dataset this class reads, by a column of the right type, and no dataset may end up waiting for itself. Nothing has been connected to yet.", binds: "No query has run.", fail: "The import fails, with a message that names the dataset and says what to write. The next figure shows five of them.", rec: "Nothing is recorded. `trellis describe` prints each dataset's needs, what fills them, and the order the datasets load in." },
  end: { n: "Every dataset has landed", what: "Every frame has been checked against its row model and its key, and the load is over. No model code has run yet. The frames are saved to the snapshot next, and they do not change again, so every portfolio is decided on the same data whatever order the datasets landed in.", binds: "Every query has finished.", fail: "A run never decides without a dataset its model declared. Deciding without the list of restricted items would be worse than not deciding.", rec: "`run.json` records where each dataset came from, its rows, how many rows it dropped, how long it took, and how many calls were tried again." },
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
  const binds = d ? `<div class="binds">${d.binds.map(([k, v]) => `<code>${esc(k)}</code><code>${esc(v)}</code>`).join("")}</div>${d.binds.length > 1 && d.binds[0][0] === d.binds[1][0] ? "One call for each batch, each with one list." : d.binds.some(b => b[1][0] === "[") ? "The list is bound as one JSON array." : "One value, and one call."}` : md(x.binds);
  $("#gcap").innerHTML = `<dl class="steps">${[["What happens", md(x.what)], ["What the query is given", binds], ["If it fails", md(x.fail)], ["Recorded", md(x.rec)]].map(([h, p]) => `<div><dt>${h}</dt><dd>${p}</dd></div>`).join("")}</dl>`;
  drawDag();
}
$("#gsrc").addEventListener("click", e => { const b = e.target.closest("[data-n]"); if (b) gpick(b.dataset.n); });
pickable(dagsvg, "data-n", n => { gpick(n); const g = dagsvg.querySelector(`[data-n="${n}"]`); if (document.activeElement !== document.body && g) g.focus({ preventScroll: true }); });
const gmove = d => gpick(gsteps()[Math.max(0, Math.min(gsteps().length - 1, gsteps().indexOf(gsel) + d))]);
$("#gprev").onclick = () => gmove(-1); $("#gnext").onclick = () => gmove(1);
const gmodel = k => { gmod = k; press([$("#gm0"), $("#gm1")], $(k === "skel" ? "#gm0" : "#gm1")); $("#gnote").textContent = k === "skel" ? "This is the skeleton's own Data class, datasets and SQL. The ids are the rows of its test fixture. A run on the fixture reads files and binds nothing, so the figure shows what a run against the warehouse would bind." : "This model is made up, to show what the skeleton is too small to show: batches, two datasets filling one need, and a function. Its row counts are invented."; gpick(k === "skel" ? "scores" : "prices"); gantt(); };
$("#gm0").onclick = () => gmodel("skel"); $("#gm1").onclick = () => gmodel("big");
new ResizeObserver(drawDag).observe(dagsvg.parentElement);

/* what the class refuses: each message is what trellis 0.3.1 raises for that line */
const BADS = [
  ["A need left unfilled", "scores = SCORES", "TypeError: Data.scores: dataset scores needs ['item_ids']: fill each with scores = SCORES.given(item_ids=...)"],
  ["A column of the wrong type", 'scores = SCORES.given(item_ids=positions["amount"])', 'TypeError: dataset scores: need item_ids is list[str], which positions["amount"] cannot fill: a column fills a list of its values\' type'],
  ["A column that does not exist", 'scores = SCORES.given(item_ids=positions["item"])', "KeyError: \"dataset positions has no column 'item': its columns are ['portfolio_id', 'item_id', 'amount']\""],
  ["A need the dataset does not have", 'scores = SCORES.given(items=positions["item_id"])', "TypeError: dataset scores: it has no need named ['items']; its needs are ['item_ids']"],
  ["A dataset the class does not read", 'scores = SCORES.given(item_ids=POSITIONS["item_id"])', "TypeError: Data.scores: need item_ids is filled from dataset positions, which Data does not read: add it", 1],
  ["A cycle", "issuers = ISSUERS.given(ids=RATINGS[\"issuer_id\"])\n    ratings = RATINGS.given(ids=issuers[\"issuer_id\"])", "TypeError: Data: its datasets' needs form a cycle, issuers -> ratings -> issuers: no dataset can load first", 2],
];
$("#bbtn").innerHTML = BADS.map((b, i) => `<button class="chip" data-i="${i}">${b[0]}</button>`).join("");
function bad(i) {
  const [, line, msg, k] = BADS[i]; press($$("#bbtn .chip"), $$("#bbtn .chip")[i]);
  $("#bcode").innerHTML = `class Data(trellis.Datasets):\n    portfolios = PORTFOLIOS\n${k ? "" : "    positions = POSITIONS\n"}<span class="del">    ${esc(line)}</span>`;
  $("#bsay").textContent = msg;
  $("#bnote").textContent = k === 2 ? "This pair is made up, since the skeleton has no two datasets that could need each other." : "";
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
  $("#gsum").innerHTML = `Each bar is one call of the larger model above${slots < 4 ? ", and a hatched bar is a call waiting for the warehouse to have a call free" : ""}. With ${slots === 1 ? "one call" : slots + " calls"} open at once on the warehouse, the load takes ${tot} seconds for ${sum} seconds of queries. The times are made up.`;
}
$$("#gslots button").forEach(b => { b.onclick = () => { slots = +b.dataset.s; press($$("#gslots button"), b); gantt(); }; });
gmodel("skel");
$("#limits").innerHTML = [["max_concurrent", "4", "calls open at once. A batch's transaction counts as one."], ["batch_size", "1,000", "values of a list sent in one call"], ["max_rows", "1,000,000", "a call that returns more fails"], ["timeout_s", "120", "seconds for one call"], ["retries", "2", "for a failed connection or a timeout only, after waiting 1 second, then 2"]].map(([a, b, d]) => `<tr><td>${c(a)}</td><td class="n">${b}</td><td>${d}</td></tr>`).join("");

/* 4. layers: `a` gives, per dataset, the layer that answers it (0 the run's layers, 1 the environment's folders,
   2 its source), what it reads there, the `layer` run.json records, and a patch if one applies */
const LY = [["The run's layers", "`--data` entries, then the run being replayed"], ["The environment's data folders", "files an environment names, as a desktop's `dev` may"], ["The dataset's source", "the only layer that opens a connection"]];
const SRC = [2, "warehouse", "source"], RUN = [0, "the saved run", "run:RUN_ID"];
const LP = [
  { n: "Scheduled run", cmd: "trellis run income --params models/income/params/default.json --as-of 2026-10-16", a: [SRC, SRC, SRC],
    f: ["Saved under `TRELLIS_SNAPSHOT_ROOT`, which the command line requires.", "Delivers each output to the destination the environment defines.", "Can be `latest`, the run a later what-if builds on, and `regress` replays it."] },
  { n: "Desktop, on QA or production data", cmd: 'run(model, params="params/default.json", env=".env.qa")     # or env=".env.prod"', a: [SRC, SRC, SRC],
    f: ["The settings file names the environment, and holds its read-only credentials.", "Saved in the repo's `snapshots/`, whichever settings file the run reads.", "Renders its outputs and delivers none, like every run from Python."] },
  { n: "Desktop, dev environment with data folders", cmd: 'run(model, env=".env")     # .env names dev, and dev sets data = ["mock/warehouse"]', a: [[1, "portfolios.csv", "folder:mock/warehouse"], [1, "positions.csv", "folder:mock/warehouse"], SRC],
    f: ["The environments file gives `dev` folders of files, and a dataset with a file there is read from it.", "The datasets are unchanged. Each one still has one source and one query.", "A dataset with no file is read from the dev source, here with the item ids of the positions file."] },
  { n: "Test fixture", cmd: 'run(model, data="tests/fixture")', a: ["portfolios.csv", "positions.csv", "scores.csv"].map(f => [0, f, "folder:tests/fixture"]),
    f: ["Opens no connection, so it needs no settings file.", "Takes its as-of date from the folder's `fixture.json`.", "Saved in the repo's `snapshots/`. Renders its outputs and delivers none."] },
  { n: "One dataset from a file", cmd: 'run(model, data="mock", env=".env.qa")     # mock/ holds positions.csv alone', a: [SRC, [0, "positions.csv", "folder:mock"], SRC],
    f: ["A folder with one file replaces that dataset alone.", "`scores` is still read from its source, with the item ids of the mock positions.", "To change a few rows of real data, write a patch instead."] },
  { n: "Replay", cmd: 'replay(model, "RUN_ID", portfolios=["P2"])     # or: trellis replay RUN_ID', a: [RUN, RUN, RUN],
    f: ["Decides the saved data again with the code as it is today, and saves a new run.", "A dataset the model has gained since is read from its source, with its needs worked out from the saved frames.", "Renders its outputs and delivers none. It is never `latest`, and `regress` skips it."] },
  { n: "What-if", cmd: "trellis run income --params FILE --data latest --patches models/income/whatif", a: [[0, "the latest run", "run:RUN_ID", "budget changed"], [0, "the latest run", "run:RUN_ID"], [0, "the latest run", "run:RUN_ID"]],
    f: ["Renders its outputs and delivers none, until someone runs `trellis publish`.", "Is never `latest`, so the next what-if still builds on real data, and `regress` skips it.", "A dataset that a layer answers is not read again, so a patch that adds a position does not fetch that item's score."] },
];
$("#lbtn").innerHTML = LP.map((p, i) => `<button class="chip" data-i="${i}">${p.n}</button>`).join("");
function layers(i) {
  const p = LP[i], used = r => p.a.some(a => a[0] === r); press($$("#lbtn .chip"), $$("#lbtn .chip")[i]);
  $("#lcmd").textContent = p.cmd;
  let o = `<div class="hd"></div>` + ["portfolios", "positions", "scores"].map(n => `<div class="hd">${n}</div>`).join("");
  LY.forEach(([n, d], r) => {
    const on = used(r) || r === 2 && p.a.some(a => a[0] === 2);
    o += `<div class="nm${on ? "" : " off"}"><b>${n}</b><small>${md(d)}${on ? "" : ". Not used in this run."}</small></div>`;
    p.a.forEach(([at, who, rec]) => {
      if (r === at) o += `<div class="cell"><span class="box ${rec.startsWith("run:") ? "sv" : at === 2 ? "src" : ""}">${who}<small>${rec}</small></span></div>`;
      else if (r < at) o += used(r) ? `<div class="cell"><span class="box none">not here</span></div>` : `<div class="cell fall"></div>`;
      else o += `<div class="cell"></div>`;
    });
  });
  const patched = p.a.some(a => a[3]);
  o += `<div class="nm${patched ? "" : " off"}"><b>Patches</b><small>then change rows by key, with <code>--patches</code>${patched ? "" : ". Not used in this run."}</small></div>` + p.a.map(a => `<div class="cell">${a[3] ? `<span class="box pt">${a[3]}</span>` : ""}</div>`).join("");
  $("#lay").innerHTML = o;
  $("#lfacts").innerHTML = p.f.map(t => `<li>${md(t)}</li>`).join("");
}
$("#lbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) layers(+b.dataset.i); });
layers(1);

/* 5. the snapshot */
const TREE = [
  ["Once the data has loaded", [["inputs/NAME.parquet", "Each dataset, as it loaded"], ["dropped/NAME.parquet", "Only for a dataset that dropped rows: those rows, with the reason for each"], ["run.json", "The run's id, params, code version and environment, how each dataset was read, and the state `loaded`"]], "If the run stops before `run.json` is written, the folder has no record, and every listing skips it."],
  ["Once every portfolio has decided", [["portfolios.parquet", "Each portfolio's status, and how long it took"], ["reasons.parquet", "Why each rejected portfolio was rejected"], ["metrics.parquet", "A row for each portfolio and metric"], ["results/NAME.parquet", "Each result table, with every decided portfolio's rows, accepted or not"], ["run.json", "Written again, last, with the state `decided`"]], "If the run stops before this, its state is still `loaded`, and it can be replayed once the code is fixed."],
  ["Then, for each output", [["outputs/NAME.EXT", "The output, rendered"], ["outputs/status.json", "The state of each output, written again after each delivery"]], "If the run stops here, it is already decided, and each output's state says how far it got."],
];
$("#tree").innerHTML = TREE.map(([h, files, stop], i) => `<li class="ph"><span class="num">${i + 1}</span><h3>${h}</h3><ul>${files.map(([f, d]) => `<li><code>${f}</code><span>${md(d)}</span></li>`).join("")}</ul><p class="stop">${md(stop)}</p></li>`).join("");
const node = (x, y, w, t, z) => { const k = role(z); return rect(x, y, w, 36, k.fill, 7, k.edge) + text(x + w / 2, y + 22, t, "h", "middle"); };
const s1 = $("#sm1 svg"), s2 = $("#sm2 svg");
watch(s1, () => {
  const W = s1.parentElement.clientWidth - 40, w = Math.min(104, W * .26), x2 = W / 2 - w / 2, x3 = W - w - 1; s1.setAttribute("height", 62);
  s1.innerHTML = node(1, 24, w, "nothing saved", "") + node(x2, 24, w, "loaded", "saved") + node(x3, 24, w, "decided", "saved") + arrow([[w + 2, 42], [x2 - 3, 42]]) + arrow([[x2 + w + 1, 42], [x3 - 3, 42]])
    + text((w + x2) / 2, 14, "data saved", "s", "middle") + text((x2 + w + x3) / 2, 14, "results saved", "s", "middle");
});
watch(s2, () => {
  const W = s2.parentElement.clientWidth - 40, w = Math.min(100, W * .27), x = W - w - 24, m = w + (x - w) * .2, wide = W >= 380; s2.setAttribute("height", 232);
  s2.innerHTML = text(1, 12, wide ? "the output's function returned" : "function returned", "s") + node(1, 20, w, "rendered", "saved")
    + node(x, 20, w, "delivered", "io") + node(x, 76, w, "skipped", "") + node(x, 132, w, "failed", "bad")
    + arrow([[w + 2, 38], [x - 3, 38]]) + arrow([[m, 38], [m, 94], [x - 3, 94]]) + arrow([[m, 94], [m, 150], [x - 3, 150]])
    + text(x - 10, 32, "sent", "s", "end") + text(x - 10, 88, wide ? "no destination defined" : "no destination", "s", "end") + text(x - 10, 144, wide ? "could not be sent" : "not sent", "s", "end")
    + arrow([[x + w + 1, 150], [x + w + 16, 150], [x + w + 16, 38], [x + w + 3, 38]], "var(--mute)", 1.5, "4 3") + text(x + w + 16, 180, wide ? "trellis publish sends it again" : "publish sends again", "s", "end")
    + text(1, 188, wide ? "the output's function raised" : "function raised", "s") + node(1, 196, w, "failed", "bad") + text(w + 12, 218, wide ? "replay the run to render it again" : "replay to render", "s");
});

/* 6. saved runs */
const SV = `<span class="tag saved">saved</span>`;
$("#qs tbody").innerHTML = [
  ["replay", "trellis replay RUN_ID --portfolios P1", "Does today's code decide this run the same way? Why was P1 rejected?", SV, SV + ", or a file you give", "all, or the ones you name", "a new run"],
  ["sweep", "trellis sweep RUN_ID VARIANTS", "Which params work best?", SV, "one file for each variant", "all", "nothing"],
  ["regress", "trellis regress income", "Did my change alter the results of any recent run?", SV + ", from each of the model's 20 newest runs", SV + ", each run's own", "all", "nothing"],
  ["run --data latest --patches", "trellis run income --params FILE --data latest --patches FOLDER", "What if P1 had more budget?", SV + ", with your patches applied", "a file you give", "all, or the ones you name", "a what-if run"],
  ["trial", "trellis.research.trial(snapshot, \"P1\")", "What exactly did one portfolio see?", SV, SV + ", or others you give", "one", "nothing"],
].map(r => `<tr><td data-l="Tool"><span>${c(r[0])}<small class="call">${esc(r[1])}</small></span></td>${r.slice(2).map((v, i) => `<td data-l="${["Question", "Data", "Params", "Portfolios", "Saves"][i]}"><span>${v}</span></td>`).join("")}</tr>`).join("");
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
  $("#turnwho").innerHTML = (inturn ? [["pure", "Workers", "prepare P1, P2 and P3 at the same time."], ["pure", "The parent", "calls `order`, which returns P3, P1, P2."], ["pure", "The parent", "calls `decide` for one portfolio at a time, and gives each one `earlier`."]] : [["pure", "Workers", "prepare and decide P1, P2 and P3 at the same time."], ["", "No portfolio", "sees what another decided."]]).map(([z, a, t]) => `<li class="${z}"><span><b>${a}</b> ${md(t)}</span></li>`).join("");
  $("#turnsay").innerHTML = md(inturn
    ? (rej ? "P1 is rejected, so its results are not in `earlier`, and the 40 it wanted stays available. P2 gets all 30 it wants." : "P3 decides first and takes 50. P1 sees that 50 is left and takes 40. P2 wants 30 and finds 10. `run.json` records the order and the snapshot holds the accepted results, so a replay of P2 alone is given exactly what it saw.")
    : (over ? `Without \`order\`, each portfolio sees the full supply of 100, and together they take ${got}.` : `Each portfolio sees the full supply of 100. Together they take ${got}, which fits only because P1 was rejected.`));
}
$("#t1").onclick = () => { inturn = true; press([$("#t1"), $("#t0")], $("#t1")); drawTurn(); };
$("#t0").onclick = () => { inturn = false; press([$("#t1"), $("#t0")], $("#t0")); drawTurn(); };
$("#trej").addEventListener("input", drawTurn); watch(tsvg, drawTurn);

/* 8. failures: each row is [step of the run figure, what went wrong, portfolios stopped, exit code, left on disk, what to do] */
const sq = k => `<span class="sq" aria-hidden="true">${[0, 1, 2, 3, 4, 5].map(i => `<i class="${k === "all" ? "x" : k === "one" && i === 2 ? "x" : ""}"></i>`).join("")}</span><small>${k}</small>`;
$("#fail tbody").innerHTML = [
  ["Stops the run before any portfolio is decided"],
  [1, "A param is misspelt or has the wrong type", "all", "70", "Nothing", "Fix the params file."],
  [2, "The environment does not define a source, or a credential is not set", "all", "70", "Nothing", "Define the source, or set the variable the message names."],
  [2, "A dataset has no rows, or its dated file has not arrived", "all", "3", "Nothing", "Wait, and run again. A scheduler can retry on this code."],
  [2, "A source still fails after its retries, or the load passes its deadline", "all", "4", "Nothing", "Raise an alert."],
  [2, "A row breaks its dataset's rules, or two rows share a key", "all", "5", "Nothing. The error lists the first 20 bad rows and counts the rest.", "Raise an alert, and fix the data."],
  [4, "`prepare_shared` or `order` raises", "all", "70", "The data, with the run's state `loaded`", "Fix the code, then replay the run."],
  ["Rejects one portfolio"],
  [5, "`prepare_portfolio` or `decide` raises", "one", "1", "The whole run", "Replay that portfolio. Its reason names the line that raised."],
  [5, "A result table breaks its row model or its key", "one", "1", "The whole run", "Read the reason, which names the table and the column."],
  [5, "`decide` returns reasons", "one", "1", "The whole run", "Read the reasons. A portfolio with no feasible answer is an ordinary outcome."],
  [5, "A portfolio is named that the model does not list", "one", "1", "The whole run", "Check the id. The reason says it is not one of the model's portfolios on that date."],
  [5, "A worker process dies, as when it runs out of memory", "one", "1", "The whole run", "Its unfinished portfolios are tried once more in a new pool. One that is lost again is rejected. Give the run more memory."],
  ["Fails one output"],
  [7, "An output's function raises", "none", "6", "The whole run", "Fix the function, then replay the run to render it again."],
  [8, "An output cannot be delivered", "none", "6", "The whole run", "`trellis publish` sends it once the destination is back."],
].map(r => r.length === 1 ? `<tr class="grp"><td colspan="6">${r[0]}</td></tr>` : `<tr><td data-l="Step"><span><span class="stp">${r[0]}</span></span></td><td data-l="What"><span>${md(r[1])}</span></td><td data-l="Stopped"><span>${sq(r[2])}</span></td><td data-l="Exit code"><span><span class="tag${r[3] === "3" ? "" : " bad"}">${r[3]}</span></span></td><td data-l="On disk"><span>${md(r[4])}</span></td><td data-l="What to do"><span>${md(r[5])}</span></td></tr>`).join("");

/* 9. from a spec to validated code. Each step is drawn in the lane of whoever does it, above what it leaves behind.
   `l` is the lane: 0 the analyst, 1 the coding agent, 2 the pipeline and the scheduler. `k` is the kind of thing left:
   git, a file in the repo; out, an exit code and printed text; saved, a file trellis writes. */
const CS = [
  { t: ["Describe", "the change"], n: "Describe the change", l: 0, k: "git", left: ["README.md", "in git"],
    what: "The work starts as a description in business terms. Each model's `README.md` says what the model decides, what it sends, what it reads and its known limits, and a change to the model changes that page. `trellis describe` prints what the code itself declares, as JSON, so an agent can learn a model without reading its code.",
    who: "The analyst writes the description. The agent reads it, with `describe` and the contract in the repo's `AGENTS.md`.", proves: "Nothing yet. No check compares the README with the code, so a reviewer reads both.", leaves: "The README, in git. `describe` only prints.",
    ex: ["models/income/README.md, then uv run trellis describe income", "## What it decides\nFor each portfolio, a target amount for each of the `top` items it holds that score best, among\nthose scoring at least `min_score`. The amounts split the portfolio's budget in proportion to score, so they\nadd up to the budget.\n\n\"results\": {\"targets\": {\"key\": [\"item_id\"], \"columns\": {\"item_id\": {...}, \"amount\": {...}}}},\n\"metrics\": {\"properties\": {\"items\": {...}, \"allocated\": {...}}, \"required\": [\"items\", \"allocated\"]},\n\"outputs\": {\"targets\": {\"to\": \"targets_file\", \"render\": \"targets\"}}"] },
  { t: ["Start from", "the skeleton"], n: "Start from the skeleton", l: 1, k: "git", left: ["models/NAME/", "in git"], opt: 1,
    what: "A new model starts as a copy of the skeleton, which already has a fixture, default params and tests that pass. `trellis new model` writes the folder, adds its entry point to `pyproject.toml` and its row to the README. A change to a model that exists skips this step.",
    who: "The agent, following the `trellis-new-model` skill.", proves: "The starting point passes every check, so a later failure comes from the change.", leaves: "The new folder, in git.",
    ex: ["uv run trellis new model ladder", "created /home/you/sma-optimizer/models/ladder\n\nwhat it wrote:\nmodels/ladder/\n  main.py  model.py  outputs.py  README.md\n  datasets/  params/default.json\n  tests/  builders.py  test_contract.py  test_model.py  fixture/"] },
  { t: ["Make", "the change"], n: "Make the change", l: 1, k: "git", left: ["the diff", "in git"],
    what: "The agent edits `model.py`, keeps the fixture, the default params and the README true, and writes a behaviour test for each hook it changed. A test builds a portfolio from a few rows with the model's `tests/builders.py`, so it states only what it is about. In this example the change is one line of `decide`, which now rounds each target to cents. The README's sentence about the amounts adding up to the budget changes with it.",
    who: "The agent, following the `trellis-dev` skill, which has a reference file for each kind of change.", proves: "Nothing yet.", leaves: "The diff.",
    ex: ["models/income/model.py", " def decide(portfolio: Portfolio, shared: Shared, params: Params) -> Results:\n     ...\n     chosen = eligible.sort_values([\"score\", \"item_id\"], ascending=[False, True]).head(params.top)\n-    amounts = portfolio.budget * chosen[\"score\"] / chosen[\"score\"].sum()\n+    amounts = (portfolio.budget * chosen[\"score\"] / chosen[\"score\"].sum()).round(2)"] },
  { t: ["Run", "the checks"], n: "Run the checks", l: 1, k: "out", left: ["exit code 0", "printed, no file"],
    what: "`pytest`, `ruff` and `ty` must pass before the work counts as done, and both skills say so. The contract tests refuse default params that do not validate, a fixture portfolio that is rejected, a query that binds the wrong names, and an import that can reach I/O. The whole suite takes a fraction of a second, so the agent runs it after every edit.",
    who: "The agent, and then the first stage of the pipeline, on Linux and on Windows.", proves: "The hooks behave on small inputs, the model still keeps the contract, and the agent's instructions match the installed trellis.", leaves: "An exit code, and what the tools print. No file.",
    ex: ["uv run pytest", "models/income/tests/test_contract.py ....                                [ 44%]\nmodels/income/tests/test_model.py ....                                   [ 88%]\ntests/test_agent_files.py .                                              [100%]\n\n======================= 9 passed, 1 deselected in 0.10s ========================"] },
  { t: ["Run on", "the fixture"], n: "Run it on the fixture", l: 1, k: "saved", left: ["a snapshot", "in snapshots/"],
    what: "The whole loop runs on the fixture's files: load, prepare, decide, check, save and render. It needs no database and no settings file. The run prints a row for each portfolio and saves a snapshot. Its `run.json` records the commit the code was at, and `dirty: true` while the change is not committed.",
    who: "The agent. The `trellis-dev` skill ends with this run, and `trellis-new-model` uses it to see a change work.", proves: "The loop runs from end to end with the change, and the outputs render.", leaves: "A snapshot in the repo's `snapshots/`, with the data, the results, the rendered outputs and `run.json`.",
    ex: ["uv run python models/income/main.py     # with data=\"tests/fixture\"", "run 01a23f3a-0f3e-74cb-b796-415b6cf9f4d9\nportfolio_id   status  seconds  items  allocated\n          P1 accepted 0.004753    3.0     999.99\n          P2 accepted 0.003361    2.0     500.00\n\nsnapshots/01a23f3a-0f3e-74cb-b796-415b6cf9f4d9/run.json\n  \"code\": {\"git_sha\": \"d6682a11c4a4...\", \"image\": null, \"dirty\": true},"] },
  { t: ["Regress", "on saved runs"], n: "Regress against saved runs", l: 1, k: "out", left: ["table of changes", "exit code 1"],
    what: "The new code decides the model's recent saved runs again, each with its own params, and `regress` lists every value, row, metric and status that changed. Here every test passed, and regress still shows each amount that moved, and that P1 now allocates 999.99 of its 1,000. Whether that is what was asked for is the analyst's decision.",
    who: "The analyst or the agent, by hand. No stage of the pipeline runs it.", proves: "Exactly which saved results the change alters. Here the saved run is one on the fixture, made before the change. With production's settings file, `regress` reads production's recent runs.", leaves: "A table of the changes, printed as CSV, or written to a file with `--out`. Exit code 1 when anything changed.",
    ex: ["uv run trellis regress income     # the run id is shortened here", "run_id,portfolio_id,status_before,status_after,table,key,column,before,after\n01a23f39,P1,accepted,accepted,targets,\"{\"\"item_id\"\": \"\"A\"\"}\",amount,444.44444444444446,444.44\n01a23f39,P1,accepted,accepted,targets,\"{\"\"item_id\"\": \"\"B\"\"}\",amount,333.3333333333333,333.33\n01a23f39,P1,accepted,accepted,targets,\"{\"\"item_id\"\": \"\"C\"\"}\",amount,222.22222222222223,222.22\n01a23f39,P1,accepted,accepted,,,allocated,1000.0,999.99\n\nexit code 1"] },
  { t: ["Run", "in QA"], n: "Run it in QA", l: 2, k: "saved", left: ["two snapshots", "labelled e2e"],
    what: "On main, the pipeline builds the image with the commit baked in, and the QA suite runs each model against QA's sources. The suite refuses to start unless its settings name QA. It decides the first three portfolios each model lists in QA, replays that run from its snapshot, and requires the replay to give the same statuses and result tables.",
    who: "The pipeline. The pipeline file a new repo gets is a stub, with a placeholder at each stage for the firm's own templates.", proves: "The real queries run, the rows pass their row models, the run completes, and it can be decided again from what it saved.", leaves: "One passed test for each model, and two snapshots under QA's snapshot root, both labelled `purpose=e2e`.",
    ex: ["uv run --env-file .env.qa pytest -m e2e", "the suite runs, for each model:\n  trellis run income --params models/income/params/default.json\n      --portfolios ID1 ID2 ID3 --label purpose=e2e\n  trellis replay RUN_ID --label purpose=e2e\n\noutside QA it stops before any query:\n  refusing to run the e2e suite outside QA:\n  TRELLIS_ENVIRONMENT (prod) is not qa, which trellis_e2e_environment names"] },
  { t: ["Run in", "production"], n: "Run in production, and explain it later", l: 2, k: "saved", left: ["a snapshot", "and log lines"],
    what: "The scheduler runs the image. The run's `run.json` records the trellis version, the commit baked into the image, the params file with its hash, the labels the scheduler passed, and which source or layer answered each dataset. It records the image's name when the scheduler sets `TRELLIS_IMAGE`. Every log line carries the run id. Later, `trellis replay RUN_ID --portfolios P1` decides one portfolio again from exactly that data.",
    who: "The scheduler runs it. An analyst or an agent explains it from a desktop, with read-only access to production's snapshots.", proves: "Which code, which params and which data produced each decision.", leaves: "A snapshot under production's root, an exit code the scheduler acts on, and JSON log lines.",
    ex: ["TRELLIS_SNAPSHOT_ROOT/RUN_ID/run.json", "\"trellis_version\": \"0.3.1\",\n\"params_file\": {\"path\": \"models/income/params/default.json\",\n                \"sha256\": \"f2a0a6a67b1c...\", \"git_commit\": null},\n\"labels\": {\"purpose\": \"production\"},\n\"code\": {\"git_sha\": \"d6682a11c4a4...\", \"image\": \"IMAGE\", \"dirty\": null},\n\"datasets\": {\"scores\": {\"source\": \"warehouse\", \"layer\": \"source\", \"rows\": 1840, ...}, ...},"] },
];
const LANES = ["Analyst", "Coding agent", "Pipeline and scheduler"];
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
    o += rect(0, by, W, bh, "var(--saved-bg)", 9).replace("style=\"", "style=\"opacity:.55;") + text(12, by + 20, "What it leaves behind", "h", "start", "var(--saved-ink)");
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
    CS.forEach((s, i) => { o += g(i, box(i, 10, 6 + i * rh, sw, 44)) + text(sw + 24, 6 + i * rh + 20, LANES[s.l], "s") + text(sw + 24, 6 + i * rh + 36, "leaves " + s.left[0], "s"); });
  }
  csvg.innerHTML = o;
}
function cpick(i) {
  ccur = Math.max(0, Math.min(CS.length - 1, i)); const s = CS[ccur];
  $("#chtitle").textContent = `Step ${ccur + 1} of ${CS.length}: ${s.n}`;
  $("#chprev").disabled = ccur === 0; $("#chnext").disabled = ccur === CS.length - 1;
  $("#chex").innerHTML = `<b>${esc(s.ex[0])}</b><pre>${esc(s.ex[1]).replace(/^([-+]) .*$/gm, m => `<span class="${m[0] === "-" ? "del" : "add"}">${m}</span>`)}</pre>`;
  $("#chcap").innerHTML = `<dl class="steps">${[["What happens", s.what], ["Who does it", s.who], ["What it proves", s.proves], ["What it leaves behind", s.leaves]].map(([h, p]) => `<div><dt>${h}</dt><dd>${md(p)}</dd></div>`).join("")}</dl>`;
  drawChange();
}
pickable(csvg, "data-c", i => { cpick(+i); const el = csvg.querySelector(`[data-c="${i}"]`); if (document.activeElement !== document.body && el) el.focus({ preventScroll: true }); });
$("#chprev").onclick = () => cpick(ccur - 1); $("#chnext").onclick = () => cpick(ccur + 1);
new ResizeObserver(drawChange).observe(csvg.parentElement); cpick(5);

/* 10. the repo: each line of the tree is [path, what it holds, a label for where it comes from, and 1 when
   `trellis new repo` writes it all the same] */
const FT = [["sma-optimizer/", ""], ["  README.md", "the start page: which file each kind of change goes in"], ["  AGENTS.md", "the trellis contract, for coding agents", "kept current by trellis sync", 1], ["  .agents/skills/trellis-*/", "five skills, for the longer procedures", "kept current by trellis sync", 1], ["  pyproject.toml", "the trellis version range, and an entry point per model"], ["  .env.example", "the template for the settings files"], ["  .env, .env.qa, .env.prod", "settings and credentials, ignored by git", "you copy these"], ["  environments.example.toml", "sources and destinations, per environment"], ["  Dockerfile, azure-pipelines.yml", "the image, and a stub of the pipeline"], ["  snapshots/", "every run from Python, ignored by git", "appears when you run"], ["  tests/test_agent_files.py", "the agent files match the installed trellis"], ["  tests/e2e/test_smoke.py", "the QA suite"], ["  models/income/", "one model"], ["    README.md", "what it decides, in business terms"], ["    main.py", "what you run"], ["    model.py", "the model"], ["    outputs.py", "a function per output"], ["    datasets/", "a module per dataset"], ["    datasets/sql/", "each dataset's query"], ["    params/default.json", "the default params"], ["    tests/builders.py", "builds a portfolio from a few rows"], ["    tests/test_contract.py", "the four contract tests"], ["    tests/test_model.py", "behaviour tests"], ["    tests/fixture/", "a CSV per dataset, and fixture.json"], ["  models/shared/", "what two or more models use", "with the second model"]];
$("#ft").innerHTML = FT.map(([f, d, from, made], i) => `<li data-i="${i}"${from && !made ? ' class="late"' : ""}><code>${f}</code>${d ? `<span>${d}</span>` : ""}${from ? `<em>${from}</em>` : ""}</li>`).join("");
const RB = [
  ["Run the model", [14, 6, 9], "Press Run on `main.py`. It holds one `trellis.run(...)` call, with every value it uses written out: the params file, the settings file and the portfolios. The run reads the settings file it names and is saved in `snapshots/`."],
  ["Run on QA or production data", [14, 6], "Pass `env=\".env.qa\"` or `env=\".env.prod\"` in `main.py`. Each settings file names its environment and holds that environment's read-only credentials. The figure below shows what changes."],
  ["Run on data you make", [14, 23], "Pass `data=\"tests/fixture\"` in `main.py` to run with no database, or `data=\"mock\"`, a folder with a file for each dataset you want to replace."],
  ["Change a param", [19, 15], "Edit a value in `params/default.json`. A new param is a field of `Params` in `model.py`."],
  ["Add a dataset", [17, 18, 15, 23], "Add a module in `datasets/` and its query in `datasets/sql/`, add an attribute to `Data` in `model.py`, and add a CSV to the fixture."],
  ["Change what is decided", [15, 22, 20], "Change `decide`, or the hooks before it, in `model.py`, and add a behaviour test, which builds its portfolio with `tests/builders.py`."],
  ["Return another table", [15], "Declare a row model in `model.py`, and add a `Table` to `Results`."],
  ["Send results somewhere", [16, 15, 7], "Write a function in `outputs.py`, add an `Output` to `Outputs` in `model.py`, and define its destination in the environments file."],
  ["Try a what-if", [14], "Pass `patches=\"whatif\"` in `main.py`, a folder of files that change rows by key. A what-if is never delivered."],
  ["See why a portfolio was rejected", [14, 9], "Call `replay(...)` in `main.py` with the run's id, as its docstring shows. The id is looked up in `snapshots/`, then under the snapshot root the settings file names, such as production's in `.env.prod`. The replay is saved in `snapshots/`."],
  ["Compare params", [14, 19], "Call `sweep(...)` in `main.py` on a saved run, with one params file for each variant."],
  ["Work with a coding agent", [2, 3, 10, 1], "`AGENTS.md` holds the trellis contract in a block that `trellis sync` writes, and what you write outside the block is kept. `.agents/skills/` holds five skills: `trellis-dev`, `trellis-new-model`, `trellis-why-rejected`, `trellis-research-sweep` and `trellis-e2e-triage`. A test fails when any of these differs from the installed trellis."],
  ["Add a second model", [4, 1, 24], "`trellis new model NAME` adds `models/NAME/`, its entry point in `pyproject.toml` and its row in the README. With the repo's second model it also adds `models/shared/`."],
  ["Upgrade trellis", [4, 2, 3, 10], "Move the version range in `pyproject.toml`, then run `trellis sync`, which rewrites the agent files. Until then `tests/test_agent_files.py` fails."],
];
$("#rbtn").innerHTML = RB.map((r, i) => `<button class="chip" data-i="${i}">${r[0]}</button>`).join("");
function repo(i) { press($$("#rbtn .chip"), $$("#rbtn .chip")[i]); $$("#ft li").forEach(l => l.classList.toggle("on", RB[i][1].includes(+l.dataset.i))); $("#rsay").innerHTML = md(RB[i][2]); }
$("#rbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) repo(+b.dataset.i); });
repo(1);

/* which settings a run reads: the file it names picks a section of the environments file, and where the run starts
   decides where it is saved and whether it delivers. The values are the ones in the repo's example files, except the
   two shares' snapshot roots, which are made up. */
const ENVS = {
  ".env": { e: "dev", root: "snapshots", rootsay: "`snapshots/` in the repo, the snapshot root `.env` names", reads: "The `dev` warehouse. A dataset with a file in the section's `data` folders, if it names any, is read from that file instead.", dest: ['kind = "file"', 'path = "deliveries/..."'], to: "a file under `deliveries/` in the repo" },
  ".env.qa": { e: "qa", root: "//qa-share/trellis/snapshots", rootsay: "`//qa-share/trellis/snapshots`, the snapshot root `.env.qa` names", reads: "QA's warehouse, with the read-only credentials in `.env.qa`.", dest: ['kind = "file"', 'path = "//share.contoso.com/qa/..."'], to: "a file on QA's share" },
  ".env.prod": { e: "prod", root: "//prod-share/trellis/snapshots", rootsay: "`//prod-share/trellis/snapshots`, the snapshot root `.env.prod` names", reads: "Production's warehouse, with the read-only credentials in `.env.prod`.", dest: ['kind = "mssql-table"', 'table = "staging.targets"'], to: "the table `staging.targets`" },
};
let efile = ".env.qa", epy = true;
function settings() {
  const v = ENVS[efile];
  $("#setfig").innerHTML = [
    ["The call", epy ? "models/income/main.py" : "a terminal, or the scheduler", epy ? `run(model,\n    params="params/default.json",\n    env="[[${efile}]]")` : `uv run --env-file [[${efile}]] \\\n  trellis run income --params \\\n  models/income/params/default.json`],
    ["The settings file", efile + ", at the repo's root", `TRELLIS_ENVIRONMENTS=environments.example.toml\nTRELLIS_ENVIRONMENT=[[${v.e}]]\nWAREHOUSE_CONNECTION_STRING=...\nTRELLIS_SNAPSHOT_ROOT=${v.root}`],
    ["The environments file", "one section for each environment", ["dev", "qa", "prod"].map(e => e === v.e ? `[[[environments.${e}]].sources.warehouse]\nkind = "mssql"\n[[[environments.${e}]].destinations.targets_file]\n${v.dest.join("\n")}` : `[environments.${e}. ...]`).join("\n")],
  ].map(([h, f, code]) => `<li><b>${h}</b><small>${f}</small><pre>${marks(code)}</pre></li>`).join("")
    + `<li class="out"><dl><div><dt>Reads from</dt><dd>${md(v.reads)}</dd></div><div><dt>Saves in</dt><dd>${md(epy ? "The repo's `snapshots/`, whichever settings file it reads." : v.rootsay[0].toUpperCase() + v.rootsay.slice(1) + ".")}</dd></div><div><dt>Delivers to</dt><dd>${md(epy ? "Nowhere. A run from Python renders its outputs into the snapshot and stops." : "The destination the section defines, " + v.to + ".")}</dd></div></dl></li>`;
}
$$("#sfile button").forEach(b => { b.onclick = () => { efile = b.dataset.f; press($$("#sfile button"), b); settings(); }; });
$$("#sfrom button").forEach(b => { b.onclick = () => { epy = b.dataset.p === "1"; press($$("#sfrom button"), b); settings(); }; });
settings();

/* 11. commands: per column, 2 always, 1 only with some options */
const CH = ["Opens sources", "Reads a saved run", "Decides", "Saves a run", "Delivers", "Writes repo files"], CC = ["io", "saved", "pure", "saved", "io", "mute"];
const CMD = [
  ["Run a model"],
  ["run", [2, 1, 2, 2, 2, 0], "Decides portfolios, saves the run, and delivers its outputs.", "trellis run MODEL --params FILE\n  [--as-of DATE] [--portfolios ID ...]\n  [--data ENTRY]... [--patches FOLDER]...\n  [--label KEY=VALUE] [--workers N]", "It saves under `TRELLIS_SNAPSHOT_ROOT`, which it requires, and delivers each output once the run is saved. A run with `--patches` is a what-if. It renders its outputs and delivers none. `trellis.run` saves in the repo's `snapshots/` and never delivers.", "trellis.run(model)", "0, 1, 3, 4, 5, 6, 70"],
  ["load", [2, 1, 0, 2, 0, 0], "Loads a model's data and saves it, and decides nothing.", "trellis load MODEL [--as-of DATE]\n  [--portfolios ID ...] [--data ENTRY]...\n  [--patches FOLDER]... [--params FILE]\n  [--label KEY=VALUE]", "A check of the data, or data to replay later. From Python, `load` returns the data and saves nothing.", "trellis.load(model)", "0, 3, 4, 5, 70"],
  ["replay", [1, 2, 2, 2, 0, 0], "Decides a saved run again, with today's code.", "trellis replay RUN [--params FILE]\n  [--portfolios ID ...] [--data ENTRY]...\n  [--patches FOLDER]...\n  [--label KEY=VALUE] [--workers N]", "`RUN` is a run id, `latest`, a path or a URL. A replay opens a source only for a dataset the saved run does not have. It saves a new run, renders its outputs and delivers none.", "trellis.replay(model, run)", "the same as run"],
  ["publish", [0, 2, 0, 0, 2, 0], "Delivers what a saved run has not delivered yet.", "trellis publish RUN\n  [--only NAME ...] [--again NAME ...]", "Sends the outputs whose state is `rendered` or `failed`. It sends a delivered output again only when `--again` names it. It writes `outputs/status.json` after each delivery, and saves no run.", "", "0, 2, 6, 70"],
  ["Research"],
  ["runs", [0, 2, 0, 0, 0, 0], "Lists the runs that have decided, newest first.", "trellis runs [MODEL]\n  [--snapshots ROOT] [--last N] [--out FILE]", "Prints CSV, with the last 50 runs by default.", "", "0, or 70 on an error"],
  ["sweep", [0, 2, 2, 0, 0, 0], "Decides one saved run once for each params file.", "trellis sweep RUN VARIANTS\n  [--out FILE] [--workers N]", "Every params file is validated before any of them decides. From Python, `sweep` also takes a `grid` of values.", "trellis.sweep(model, run, params=[...])", "0, or 70 on an error"],
  ["regress", [0, 2, 2, 0, 0, 0], "Replays recent runs, and lists every result that changed.", "trellis regress MODEL\n  [--snapshots ROOT] [--last N]\n  [--label KEY=VALUE] [--tolerance X]\n  [--out FILE] [--workers N]", "Compares result tables row by row, metrics and statuses, over the last 20 runs by default. It skips replays and what-ifs.", "trellis.research.regress", "0 when nothing changed, 1 when something did, 70 on an error"],
  ["describe", [0, 0, 0, 0, 0, 0], "Prints what a model is, as JSON.", "trellis describe MODEL", "The params schema, the datasets and their graph, the load order, the result tables, the metrics and the outputs. It decides nothing and opens no source, which makes it the place a coding agent starts.", "trellis.research.describe", "0, or 70 on an error"],
  ["Set up and maintain a repo"],
  ["new repo", [0, 0, 0, 0, 0, 2], "Makes a model repo with one model in it.", "trellis new repo NAME MODEL\n  (--index URL | --trellis-path PATH)\n  [--template TEMPLATE] [--dir DIR]\n  [--no-sync]", "Copies the skeleton, or a template repo given as a path or a git URL. Runs `git init` and `uv sync`, and leaves the first commit to you.", "", "0, or 70 on an error"],
  ["new model", [0, 0, 0, 0, 0, 2], "Adds a model to the repo you are in.", "trellis new model NAME\n  [--template TEMPLATE] [--no-sync]", "Adds the model's folder, its entry point and its row in the README. With a repo's second model it also adds `models/shared/`.", "", "0, or 70 on an error"],
  ["sync", [0, 0, 0, 0, 0, 2], "Brings the agent files up to the installed trellis.", "trellis sync", "Rewrites the contract block in `AGENTS.md` and the `trellis-*` skills. What you wrote outside the block is kept.", "", "0, or 70 on an error"],
  ["docs", [0, 0, 0, 0, 0, 0], "Prints one page of the docs, or lists them.", "trellis docs [PAGE]", "The docs ship inside the package, so they match the installed version: a tutorial, 11 how-to guides, the reference and the explanation.", "", "0, or 70 for a page that does not exist"],
];
const dots = (v, cols) => v.map((k, i) => `<td>${k ? `<span class="dot${k === 2 ? " f" : ""}" style="--c:var(--${cols[i]})" role="img" aria-label="${k === 2 ? "by default" : "with some options"}"></span>` : ""}</td>`).join("");
$("#cmx").innerHTML = `<thead><tr><th>Command</th>${CH.map(h => `<th><span>${h}</span></th>`).join("")}</tr></thead><tbody>` + CMD.map((r, i) => r.length === 1 ? `<tr class="grp"><td colspan="7">${r[0]}</td></tr>` : `<tr class="pick" data-i="${i}"><td><button aria-pressed="false"><code>${r[0]}</code></button></td>${dots(r[1], CC)}</tr>`).join("") + "</tbody>";
function showCmd(i) {
  const r = CMD[i];
  $$("#cmx tr.pick").forEach(t => { const on = t.dataset.i === String(i); t.classList.toggle("sel", on); $("button", t).setAttribute("aria-pressed", String(on)); });
  $("#cmd").innerHTML = `<h3>trellis ${r[0]}</h3><p style="margin-top:4px">${r[2]}</p><pre>${esc(r[3])}</pre><p>${md(r[4])}</p><dl>${r[5] ? `<dt>From Python</dt><dd>${c(r[5])}</dd>` : ""}<dt>Exit codes</dt><dd>${r[6]}</dd></dl>`;
}
$("#cmx").addEventListener("click", e => { const t = e.target.closest("tr.pick"); if (t) showCmd(+t.dataset.i); });
showCmd(1);

/* 12. tests. The ladder says what each check runs on and what it leaves unproven. */
$("#ladder tbody").innerHTML = [
  ["Behaviour tests", "tests/test_model.py", "pure", "A few rows written in the test, built with the model's `tests/builders.py`.", "A hook does what the test says for that input.", "That real data ever looks like that input. Loading and SQL are not involved.", "Every `pytest`"],
  ["Contract tests", "tests/test_contract.py", "pure", "The fixture's files, the default params, the text of each SQL file and the model's imports.", "The default params validate. The hooks accept every fixture portfolio and report the declared metrics. Each query binds the right names. The model's code cannot reach I/O.", "That a query runs, or returns the right rows. No query runs, and no output is rendered.", "Every `pytest`"],
  ["Agent files", "tests/test_agent_files.py", "", "`AGENTS.md` and the five skills.", "A coding agent is reading the instructions of the installed trellis.", "Anything about the model.", "Every `pytest`"],
  ["A run on the fixture", "main.py, with data=\"tests/fixture\"", "saved", "The fixture's files, through the whole loop.", "The run loads, decides, checks, saves a snapshot and renders its outputs.", "That the SQL works, or that a destination accepts the output. A run from Python delivers nothing.", "By hand. The `trellis-dev` skill ends with it."],
  ["Regress", "trellis regress MODEL", "saved", "The model's 20 newest saved runs, each with its own params. It opens no source.", "Exactly which saved results the changed code alters.", "That each difference is intended, which is the analyst's decision. That the queries still work.", "By hand. No stage of the pipeline runs it."],
  ["The QA suite", "pytest -m e2e", "io", "QA's sources, for three portfolios of each model.", "The real queries run, the rows pass their row models, the run completes, and a replay of it gives the same statuses and result tables.", "That the results are right. Metrics, reasons and outputs are not compared, and only three portfolios are decided.", "In the pipeline, after the image builds. By hand with `.env.qa`."],
].map(([n, f, z, on, yes, no, when]) => `<tr><td><b class="lad${z ? " " + z : ""}">${n}</b><span class="call">${esc(f)}</span></td><td data-l="Runs on"><span>${md(on)}</span></td><td data-l="Proves"><span>${md(yes)}</span></td><td data-l="Does not prove"><span>${md(no)}</span></td><td data-l="Runs"><span>${md(when)}</span></td></tr>`).join("");

/* the fixture, followed through the contract test. `stop` is the column the test fails in; the messages are the real ones. */
const FXF = { portfolios: [["portfolio_id", "budget"], ["P1", "1000"], ["P2", "500"]], scores: [["item_id", "score"], ["A", "4"], ["B", "3"], ["C", "2"], ["D", "1"], ["E", "1"]], positions: [["portfolio_id", "item_id", "amount"], ["P1", "A", "10"], ["P1", "B", "20"], ["P1", "C", "5"], ["P1", "D", "1"], ["P2", "B", "4"], ["P2", "E", "7"]] };
const FXS = [
  { n: "The fixture as it ships", params: '{"top": 3, "min_score": 0.0}', stop: 9, say: "4 passed",
    hooks: [["P1", "holds A, B, C and D, which score 4, 3, 2 and 1. The best three share its 1,000 in proportion to score."], ["P2", "holds B and E, which score 3 and 1. Both share its 500."]],
    res: [["P1", "accepted", ["A 444.44", "B 333.33", "C 222.22"], "items 3.0, allocated 1000.0"], ["P2", "accepted", ["B 375.00", "E 125.00"], "items 2.0, allocated 500.0"]],
    cap: "The test loads the fixture with `trellis.load(model, data=fixture, env=None)` and decides it with `trellis.decide`, in memory. It passes when every portfolio is accepted and reports exactly the metrics the model declares. It saves nothing." },
  { n: "min_score raised to 3.5", params: '{"top": 3, "[[min_score": 3.5]]}', stop: 3, say: "income rejects portfolios of its fixture /home/you/sma-optimizer/models/income/tests/fixture:\nP2: no item scores at least 3.5",
    hooks: [["P1", "holds one item that scores at least 3.5, which is A. It takes the whole 1,000."], ["P2", "holds B and E, which score 3 and 1. Neither reaches 3.5, so `decide` returns a reason."]],
    res: [["P1", "accepted", ["A 1000.00"], "items 1.0, allocated 1000.0"], ["P2", "rejected", [], "no item scores at least 3.5"]],
    cap: "A change to the default params, or to `decide`, that rejects a fixture portfolio fails the test with the portfolio's own reasons. Either the change is wrong, or the fixture needs a portfolio the new rule accepts." },
  { n: "A cell of the wrong type", params: '{"top": 3, "min_score": 0.0}', stop: 1, bad: ["scores", 2, 1, "high"], say: "scores: 1 of 5 rows fail validation\nscores.score at item_id 'B': Input should be a valid number, unable to parse string as a number (got 'high')",
    cap: "Every cell of a CSV is text, and the dataset's row model gives each column its type. A cell that does not fit fails the load, and the message names the dataset, the column and the row's key. A query that returned such a row would fail a run the same way." },
  { n: "A file is missing", params: '{"top": 3, "min_score": 0.0}', stop: 1, gone: "scores", say: "income's fixture /home/you/sma-optimizer/models/income/tests/fixture has no file for ['scores']: add NAME.csv or NAME.parquet for each",
    cap: "The fixture must have a file for every dataset the model declares, so adding a dataset to `Data` fails this test until its file is added. That keeps the fixture able to run the model with no database." },
];
$("#fxbtn").innerHTML = FXS.map((s, i) => `<button class="chip" data-i="${i}">${s.n}</button>`).join("");
function fixture(i) {
  const s = FXS[i]; press($$("#fxbtn .chip"), $$("#fxbtn .chip")[i]);
  const tbl = k => s.gone === k ? `<div class="gone">${k}.csv<br>no file</div>` : `<table class="mini"><caption>${k}.csv</caption>${FXF[k].map((r, y) => `<tr>${r.map((v, x) => { const b = s.bad && s.bad[0] === k && s.bad[1] === y && s.bad[2] === x; return y ? `<td${b ? ' class="x"' : ""}>${b ? s.bad[3] : v}</td>` : `<th>${v}</th>`; }).join("")}</tr>`).join("")}</table>`;
  const off = k => s.stop < k ? ' class="off"' : "", at = k => s.stop === k ? " bad" : "";
  $("#fx").innerHTML = `<li><b>The fixture</b><small>models/income/tests/fixture/</small><div class="files">${tbl("portfolios")}${tbl("scores")}${tbl("positions")}</div><span class="r">fixture.json  {"as_of_date": "2026-10-16"}</span></li>`
    + `<li class="io${at(1)}"><b>trellis loads it</b><small>no settings file, no database</small><p>Each file answers its dataset whole, so no SQL runs and no need is computed.</p><p>Each row is checked against the dataset's row model and key, as a row from a query is.</p>${s.stop === 1 ? '<span class="r x">the load fails here</span>' : '<span class="r">portfolios  2 rows\npositions   6 rows\nscores      5 rows</span>'}</li>`
    + `<li${s.stop < 2 ? ' class="pure off"' : ' class="pure"'}><b>The hooks decide</b><small>params/default.json</small><span class="r">${marks(s.params)}</span>${(s.hooks || []).map(([p, t]) => `<p><b class="in">${p}</b> ${md(t)}</p>`).join("") || "<p>not reached</p>"}</li>`
    + `<li class="${s.stop === 3 ? "bad" : "saved"}${s.stop < 3 ? " off" : ""}"><b>The test checks each result</b><small>accepted, with the declared metrics</small>${(s.res || []).map(([p, st, rows, m]) => `<div class="res"><b class="in">${p}</b> <span class="${st === "rejected" ? "x" : "ok"}">${st}</span>${rows.length ? `<span class="r">${rows.join("\n")}</span>` : ""}<span class="m">${m}</span></div>`).join("") || "<p>not reached</p>"}</li>`;
  const say = $("#fxsay"); say.className = "say" + (s.stop < 9 ? " bad" : ""); say.textContent = s.say; $("#fxcap").innerHTML = md(s.cap);
}
$("#fxbtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) fixture(+b.dataset.i); });
fixture(0);

/* the contract test for imports */
const IM = [["No I/O", ["models.income.model", "models.shared.curves"], ""], ["Direct", ["models.income.model", "requests"], "bad"], ["Through another module", ["models.income.model", "models.shared.curves", "httpx"], "bad"]];
$("#ibtn").innerHTML = IM.map((m, i) => `<button data-i="${i}">${m[0]}</button>`).join("");
function imp(i) {
  const [, ch, bad] = IM[i]; press($$("#ibtn button"), $$("#ibtn button")[i]);
  $("#ichain").innerHTML = ch.map((m, k) => `<span class="${bad && k === ch.length - 1 ? "bad" : ""}">${m}</span>`).join("imports");
  const s = $("#isay"); s.className = "say " + bad;
  s.textContent = bad ? `income can reach I/O through its imports, which model code must not do: data arrives in its Data.\n${ch.join(" -> ")}` : "passed";
}
$("#ibtn").addEventListener("click", e => { const b = e.target.closest("[data-i]"); if (b) imp(+b.dataset.i); });
imp(2);

/* the QA suite's case for one model, step by step. `z` is io for a step that touches QA. */
const QS = [
  { t: ["Check", "the settings"], n: "Check that this is QA", z: "",
    what: "Before the first case, the `trellis_qa` fixture compares the settings of the pytest process with two lines of `pyproject.toml`. `TRELLIS_ENVIRONMENT` must be the environment `trellis_e2e_environment` names. `TRELLIS_SNAPSHOT_ROOT` must be listed in `trellis_e2e_writes`, character for character.",
    runs: "uv run --env-file .env.qa pytest -m e2e", fail: "refusing to run the e2e suite outside QA:\nTRELLIS_ENVIRONMENT (prod) is not qa, which trellis_e2e_environment names", todo: "Fix the settings, and leave the safeguard as it is. A new repo lists no snapshot root, so the suite refuses until someone lists QA's." },
  { t: ["Pick three", "portfolios"], n: "Pick three portfolios", z: "io",
    what: "`trellis_qa.listed(model)` reads the model's `portfolios` dataset from QA, in a read-only transaction, and takes the first three ids. The case follows QA's data as it is today, so no id written in a test goes stale.",
    runs: "the model's own portfolios query, as of today", fail: "income does not list its portfolios in a `portfolios` dataset: pick them with QA.portfolios and a SELECT", todo: "A model with no `portfolios` dataset picks its ids with a SQL file instead, passed to `trellis_qa.portfolios`. The file must start with `SELECT` or `WITH` and return `portfolio_id`." },
  { t: ["Run", "the model"], n: "Run the model", z: "io",
    what: "The suite runs the command line, as the scheduler does, with the default params and the three ids. With `trellis_e2e_command` set, that command is the deployed image's `trellis`. Without it, it is this checkout's. The run reads QA's sources, saves under QA's snapshot root and delivers to QA's destinations.",
    runs: "trellis run income\n  --params models/income/params/default.json\n  --portfolios ID1 ID2 ID3 --label purpose=e2e", fail: "trellis run did not complete (exit 4):\n...the run's last log lines", todo: "The exit code sorts the failure. 3 is data that has not arrived. 4 is a source that stayed unavailable, so run again once QA is back. 5 is invalid data, which is drift in QA. 70 is anything else, and the `error` log line names the cause." },
  { t: ["Check", "the run"], n: "Check the run", z: "saved",
    what: "The suite reads the run's results from its snapshot. The run must have decided exactly the three portfolios, and each must be accepted, or rejected with reasons. A rejection with reasons passes, because a portfolio with no feasible answer is an ordinary outcome.",
    runs: "reads RUN_ID/ under QA's snapshot root", fail: "the run decided ['ID1', 'ID2'], not ['ID1', 'ID2', 'ID3']\nrejected without reasons: ['ID3']", todo: "A rejection without reasons is a bug in the model or in trellis. Report it with the run id. To look inside a rejection with reasons, replay that portfolio from `main.py` with `env=\".env.qa\"`." },
  { t: ["Replay", "the run"], n: "Replay the run", z: "saved",
    what: "The suite replays the run by its id. The replay reads the snapshot and opens no source, decides the same three portfolios with the same code, and saves a second run.",
    runs: "trellis replay RUN_ID --label purpose=e2e", fail: "trellis replay did not complete (exit 70):\n...the replay's last log lines", todo: "A run that cannot be decided again from what it saved cannot be explained later. Read the `error` log line, which names the cause." },
  { t: ["Compare", "the two"], n: "Compare the run with its replay", z: "saved",
    what: "The two runs must give each portfolio the same status and the same rows in every result table. Rows are sorted before they are compared, and floats are compared to pandas' default tolerance. Metrics, reasons, rendered outputs and exit codes are not compared.",
    runs: "assert_frame_equal, from pandas,\non the statuses and on each table", fail: "status, run then replayed\nresult table targets, run then replayed", todo: "The model reads something outside its snapshot, such as the clock or a random number with no seed, or a search stopped at a time limit. Make it read the run's `as_of_date`, a seed from its params, or a limit that does not depend on time." },
];
let qcur = 2; const qsvg = $("#qafig svg");
function drawQa() {
  const W = qsvg.parentElement.clientWidth - 40, wide = W >= 700; let o = "";
  const box = (i, x, y, w, h) => { const s = QS[i], z = role(s.z); return `<g data-q="${i}" role="button" tabindex="0" aria-label="Step ${i + 1}: ${s.n}" aria-pressed="${i === qcur}">${i === qcur ? rect(x - 4, y - 4, w + 8, h + 8, "none", 10, "var(--ink)", 2) : ""}${rect(x, y, w, h, z.fill, 7, z.edge)}${text(x + w / 2, y + h / 2 - 2, s.t[0], "h", "middle")}${text(x + w / 2, y + h / 2 + 14, s.t[1], "", "middle", "var(--ink2)")}${num(x + 1, y + 1, i)}</g>`; };
  if (wide) {
    const g = W < 860 ? 14 : 26, w = (W - 10 - 5 * g) / 6, h = 50; qsvg.setAttribute("height", 96);
    o += text(5 + w + g, 86, "touches QA's sources", "s", "start", "var(--io-ink)") + `<path d="M${5 + w + g} 70H${5 + 3 * w + 2 * g}" style="stroke:var(--io);stroke-width:2"/>`;
    o += text(5 + 3 * (w + g), 86, "reads only the two snapshots", "s", "start", "var(--saved-ink)") + `<path d="M${5 + 3 * (w + g)} 70H${5 + 6 * w + 5 * g}" style="stroke:var(--saved);stroke-width:2"/>`;
    QS.forEach((s, i) => { const x = 5 + i * (w + g); if (i) o += arrow([[x - g + 2, 31], [x - 3, 31]]); o += box(i, x, 6, w, h); });
  } else {
    const rh = 58; qsvg.setAttribute("height", QS.length * rh);
    QS.forEach((s, i) => { o += box(i, 10, 6 + i * rh, 140, 44) + text(164, 6 + i * rh + 27, ["checks the settings", "reads QA", "reads and writes QA", "reads the snapshot", "reads the snapshot", "reads both snapshots"][i], "s"); });
  }
  qsvg.innerHTML = o;
}
function qpick(i) {
  qcur = Math.max(0, Math.min(QS.length - 1, i)); const s = QS[qcur];
  $("#qtitle").textContent = `Step ${qcur + 1} of ${QS.length}: ${s.n}`;
  $("#qprev").disabled = qcur === 0; $("#qnext").disabled = qcur === QS.length - 1;
  $("#qcap").innerHTML = `<dl class="steps"><div><dt>What happens</dt><dd>${md(s.what)}</dd></div><div><dt>What it runs</dt><dd><span class="mono">${esc(s.runs)}</span></dd></div><div><dt>How it fails</dt><dd><span class="mono x">${esc(s.fail)}</span></dd></div><div><dt>What to do then</dt><dd>${md(s.todo)}</dd></div></dl>`;
  drawQa();
}
pickable(qsvg, "data-q", i => { qpick(+i); const el = qsvg.querySelector(`[data-q="${i}"]`); if (document.activeElement !== document.body && el) el.focus({ preventScroll: true }); });
$("#qprev").onclick = () => qpick(qcur - 1); $("#qnext").onclick = () => qpick(qcur + 1);
new ResizeObserver(drawQa).observe(qsvg.parentElement); qpick(2);

/* the safeguard, with the real messages */
function gate() {
  const e = $("#ee").value, r = $("#er").value, w = $("#ew").value ? [$("#ew").value] : [], p = [];
  if (e !== "qa") p.push(`TRELLIS_ENVIRONMENT (${e || "not set"}) is not qa, which trellis_e2e_environment names`);
  if (!w.includes(r)) p.push(`TRELLIS_SNAPSHOT_ROOT (${r || "not set"}) is not in trellis_e2e_writes [${w.map(v => `'${v}'`).join("")}]`);
  const s = $("#esay"); s.className = "say" + (p.length ? " bad" : "");
  s.textContent = p.length ? "refusing to run the e2e suite outside QA:\n" + p.join("\n") : "The environment is QA's and the snapshot root is listed, so the suite runs.";
}
$("#ee").value = "prod"; ["ee", "er", "ew"].forEach(id => $("#" + id).addEventListener("input", gate)); gate();

/* 13. modules: lines of code and imports as grimp reads them, type-checking imports left out.
   Each is [lines, what it imports, what it does, group]. */
const MOD = {
  trellis: [58, "api contract data.dataset data.graph errors outputs schema", "holds the names a model imports. It loads the Python API on first use, so importing trellis reaches no source.", 0], cli: [413, "context data.layers errors logs models new publish research runs settings storage sync", "holds every command, one handler each, and the exit codes.", 0], api: [373, "context contract data.layers deciding logs models research runs settings snapshots storage", "holds load, decide, run, replay and sweep, as main.py and notebooks call them.", 0], testing: [188, "trellis contract data.dataset data.frames models runs sync", "holds ContractTests, the import check, and the builders a model's tests use.", 0], pytest_plugin: [136, "context contract models runs settings snapshots sources storage", "holds the trellis_qa fixture and its safeguards.", 0], new: [262, "sync", "makes a repo or a model, from the skeleton or a template.", 0], sync: [69, "trellis", "writes the agent files.", 0],
  runs: [404, "trellis contract data.layers data.loader deciding logs models publish snapshots sources.file storage", "holds run_model, replay_run and Run, which the command line and the Python API share.", 1], research: [181, "trellis contract deciding models runs snapshots storage", "holds sweep, regress, describe and trial.", 1], publish: [170, "destinations logs outputs schema sources.environments storage", "renders outputs into the snapshot, and delivers them.", 1], context: [57, "data.layers data.loader settings sources.environments storage", "is the only place sources are opened, from the environment the settings name.", 1], settings: [71, "storage", "reads the TRELLIS_* environment variables.", 1],
  "data.loader": [434, "contract data.dataset data.frames data.graph data.layers errors logs schema sources", "loads datasets in the graph's order, in batches and read-only transactions.", 2], snapshots: [276, "contract data.dataset data.frames data.layers data.loader deciding schema storage", "writes and reads the snapshot, in its two phases.", 2], destinations: [243, "outputs schema sources.environments sources.mssql storage", "holds the mssql-table, file and http destinations, and adapters.", 2], "data.layers": [216, "data.dataset data.frames errors schema sources sources.file storage", "reads the folders and saved runs that answer datasets, and applies patches.", 2], "sources.environments": [227, "sources sources.file sources.mssql sources.oracle sources.rest", "reads the environments file, and opens each source on first use.", 2], "sources.sql": [173, "logs sources", "holds what the two SQL kinds share: bounded fetches.", 2], "sources.rest": [104, "logs sources", "reads JSON over HTTP.", 2], storage: [104, "", "reads and writes the snapshot root, a path or a URL, with atomic writes.", 2], "sources.oracle": [66, "sources sources.sql", "reads Oracle, in thin or thick mode.", 2], "sources.file": [56, "data.frames errors sources storage", "reads CSV and Parquet, by path or URL.", 2], "sources.mssql": [46, "sources sources.sql", "reads SQL Server, in snapshot isolation.", 2],
  contract: [267, "data.dataset data.frames data.graph schema", "holds Params, Datasets, Results, Table and Metrics, the classes a model subclasses.", 3], deciding: [247, "contract engine errors logs models", "calls the hooks for every portfolio, and checks each one's Results.", 3], "data.frames": [235, "errors schema sources", "validates rows, column by column.", 3], "data.graph": [198, "", "holds the ways a need can be filled, trellis.compute among them.", 3], "data.dataset": [196, "data.frames data.graph errors schema sources", "declares a dataset, its needs and its rules.", 3], models: [125, "contract outputs", "finds a model, and reads its hooks.", 3], outputs: [88, "", "holds Output, Excel and Message.", 3], engine: [82, "logs", "runs one piece of work per portfolio, in this process or a pool. Moving to a cluster would change only this module.", 3], errors: [34, "", "holds NotReady, Unavailable and InvalidData, with their exit codes.", 3], schema: [23, "", "holds Row, Id and RunId.", 3],
  logs: [212, "", "writes JSON lines, with the run, model and portfolio ids on every record.", 4], sources: [78, "schema", "holds the Source protocol and Transient, and imports no driver.", 4],
};
const GR = [["Entry points", ""], ["Orchestration", ""], ["I/O, in the parent process only", "io"], ["Pure, enforced by lint", "pure"], ["Used by both sides", ""]];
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
  const list = a => a.length ? a.map(c).join(", ") : "nothing";
  $("#msay").innerHTML = `${c(msel === "trellis" ? "trellis/__init__" : msel)} ${esc(MOD[msel][2])}<br>It imports ${list(down)}. It is imported by ${list(up)}.`;
}
$("#map").addEventListener("click", e => { const b = e.target.closest("[data-m]"); if (b) { msel = b.dataset.m; drawMap(); } });
new ResizeObserver(drawMap).observe($("#map"));
const cross = keys.filter(n => MOD[n][3] === 3).flatMap(n => imps(n).filter(m => MOD[m][3] < 3)).length;
$("#wall").textContent = cross ? `The graph below has ${cross} imports from the pure group into the groups to its left.` : "In the graph below, no pure module imports anything from the three groups to its left.";
}
