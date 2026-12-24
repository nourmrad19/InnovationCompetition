// SABIL dashboard - plain JS, no build step. Talks to the FastAPI middleware.
// Same file locally and on Huawei Cloud (ECS); only the API's .env changes.
const API = "";              // same origin; set to "http://<ecs-ip>:8000" if hosted elsewhere (e.g. OBS static site)
const DISTRICT = "D1";
const REFRESH_MS = 5000;
const BRAND = {navy:"#003161", deep:"#003470", blue:"#0186d0", sky:"#019edb", cyan:"#02c3cb"};
const PRIO_COL = {critical:"#d63031",high:"#e67e22",medium:"#d4ac0d",info:BRAND.blue,maintenance:"#7d3c98",ignore:"#9aa7b4"};
const STATE_COL = {"st-ok":"#14a38b", "st-warn":"#e67e22", "st-bad":"#d63031", "st-none":BRAND.sky};
const CLS = {burst:"Casse", growing_leak:"Fuite qui s'aggrave", background_leak:"Fuite de fond",
  unusual_consumption:"Consommation inhabituelle", operational_change:"Manœuvre vanne / pompe", sensor_fault:"Panne de capteur"};
const PRIO = {critical:"Critique", high:"Haute", medium:"Moyenne", info:"Information", maintenance:"Maintenance", ignore:"Ignorée"};
const STATUS = {open:"Ouverte", confirmed:"Confirmée", false_alarm:"Fausse alerte", resolved:"Résolue", closed:"Clôturée"};
const ST = {ok:"OK", no_data:"Pas de données", stale:"Silencieuse", low_battery:"Batterie faible",
  weak_signal:"Signal faible", sensor_fault:"Capteur en panne"};
const TITLES = {sup:"Supervision", valves:"Vannes & isolement", stations:"Stations", wo:"Interventions", teams:"Équipes",
  residents:"SMS habitants", cloud:"Huawei Cloud"};
const KIND = {Pipe:"Conduite", Valve:"Vanne régulatrice", Pump:"Pompe"};
const big = () => net.nodes.length > 100;          // L-Town: 782 nodes, 33 stations
const LEAKS = ["burst", "growing_leak", "background_leak"];
const stClass = (s) => s === "ok" ? "st-ok" : s === "no_data" ? "st-none" : ["low_battery", "weak_signal"].includes(s) ? "st-warn" : "st-bad";

let net, pos, nodeIds, pipesById, maps = {}, stMarkers = {}, charts = {}, selected = null, history = [], drawerNode = null;
let alertFilter = "", tab = "sup", lastAlerts = [], vPlan = null, vClosed = new Set();

const $ = (id) => document.getElementById(id);
const get = (p) => fetch(API + p).then(r => { if (!r.ok) throw new Error(p + " " + r.status); return r.json(); });
const send = (method, p, body) => fetch(API + p, {method, headers:{"Content-Type":"application/json"},
  body:JSON.stringify(body)}).then(r => r.json());
const post = (p, b) => send("POST", p, b);
const fmtTs = (t) => t ? t.replace("T", " ").slice(0, 16) : "-";
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const num = (v, d = 1) => v == null ? "-" : Number(v).toLocaleString("fr-FR", {maximumFractionDigits:d, minimumFractionDigits:d});
const int = (v) => v == null ? "-" : Math.round(v).toLocaleString("fr-FR");

// drop-shaped marker, like the drop of the SABIL logo
const dropIcon = (color, label = "", size = 30) => L.divIcon({className:"drop-pin", iconSize:[size, size * 1.25], iconAnchor:[size / 2, size * 1.2],
  html:`<svg viewBox="0 0 24 30" width="${size}" height="${size * 1.25}"><path d="M12 1.5C12 1.5 3 12 3 18a9 9 0 0 0 18 0C21 12 12 1.5 12 1.5z"
    fill="${color}" stroke="#fff" stroke-width="2"/><text x="12" y="21.5" text-anchor="middle">${label}</text></svg>`});

// ---------------------------------------------------------------- navigation
document.querySelectorAll(".nav button").forEach(b => b.onclick = () => go(b.dataset.tab));
function go(t) {
  tab = t;
  document.querySelectorAll(".nav button").forEach(x => x.classList.toggle("on", x.dataset.tab === t));
  document.querySelectorAll(".tab").forEach(x => x.classList.toggle("on", x.id === "tab-" + t));
    setTimeout(() => { Object.values(maps).forEach(m => m.map.invalidateSize()); Object.values(charts).forEach(c => c.resize());
    if (t === "valves" && !vPlan) maps.valves.fit(); }, 30);
  refresh();
}

// ---------------------------------------------------------------- maps
function baseMap(el) {
  const map = L.map(el, {zoomControl:true, attributionControl:true, renderer:L.canvas({tolerance:5}), zoomSnap:0.25});
  // OpenStreetMap tiles, washed out in CSS (.tiles-soft) to match the SABIL colours; no API key needed
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    {maxZoom:19, className:"tiles-soft", attribution:"© OpenStreetMap"}).addTo(map);
  net.pipes.forEach(p => L.polyline([pos[p.from], pos[p.to]], {color:BRAND.deep, weight:(big() ? 1 : 1.5) + p.diameter_mm / 200, opacity:.55})
    .bindTooltip(`${KIND[p.type] || "Conduite"} ${p.id}${p.type === "Pump" ? "" : ` · Ø${p.diameter_mm} mm`}${p.length_m ? ` · ${p.length_m} m` : ""}`).addTo(map));
  net.nodes.forEach(n => {
    if (n.type === "Reservoir") L.marker(pos[n.id], {icon:L.divIcon({className:"res-pin", html:"<span>R</span>", iconSize:[26, 26]})})
      .bindTooltip("Réservoir + compteur d'entrée").addTo(map);
    if (n.type === "Tank") L.marker(pos[n.id], {icon:L.divIcon({className:"res-pin", html:"<span>C</span>", iconSize:[26, 26]})})
      .bindTooltip(`Château d'eau ${n.id}`).addTo(map);
  });
  const fit = () => { map.invalidateSize(); map.fitBounds(Object.values(pos), {padding:[30, 30]}); };
  fit(); setTimeout(fit, 300); window.addEventListener("load", fit);
  return {fit, map, cands:L.layerGroup().addTo(map), iso:L.layerGroup().addTo(map), nodes:L.layerGroup().addTo(map)};
}

async function initMaps() {
  net = await get("/api/network");
  pos = Object.fromEntries(net.nodes.map(n => [n.id, [n.lat, n.lon]]));
  pipesById = Object.fromEntries(net.pipes.map(p => [p.id, p]));
  nodeIds = net.nodes.filter(n => n.type === "Junction").map(n => n.id);
  maps.sup = baseMap("map");
  maps.valves = baseMap("vmap");
  for (const [k, m] of Object.entries(maps)) net.nodes.filter(n => n.type === "Junction" && !n.station).forEach(n =>
    L.circleMarker(pos[n.id], {radius:big() ? 1.8 : 3.5, color:BRAND.deep, fillColor:"#fff", fillOpacity:1, weight:big() ? 1 : 1.5})
      .bindTooltip(`Nœud ${n.id}`).on("click", () => { if (k === "valves") pickNode(n.id); else showIsolation(n.id); }).addTo(m.nodes));
  net.stations.forEach(s => {
    stMarkers[s] = L.marker(pos[s], {icon:dropIcon(BRAND.sky, "", big() ? 20 : 30), zIndexOffset:500})
      .bindTooltip(`Station AQ-${s}`).on("click", () => openStation(s)).addTo(maps.sup.map);
    L.marker(pos[s], {icon:dropIcon(BRAND.sky, "", big() ? 16 : 22), zIndexOffset:500}).bindTooltip(`Station AQ-${s}`)
      .on("click", () => pickNode(s)).addTo(maps.valves.map);
  });
  $("v-node").innerHTML = '<option value="">-- choisir --</option>' + nodeIds.map(n => `<option>${esc(n)}</option>`).join("");
  $("clear-iso").onclick = () => clearIso(maps.sup);
}

function drawCandidates(m, a) {
  m.cands.clearLayers();
  // skip nodes that are not on this map (e.g. alerts left in the database from another network)
  const cands = (a?.details.candidates || []).filter(c => pos[c.node]);
  cands.forEach((c, i) => L.circle(pos[c.node], {radius:170 - i * 40, color:PRIO_COL[a.priority] || "#d63031",
    weight:2, fillOpacity:.22 - i * .06}).bindTooltip(`n°${i + 1} · nœud ${c.node} · ${(c.score * 100).toFixed(0)} % · ~${c.est_size_m3h} m³/h
    <br><b>Cliquer pour le détail de la zone</b>`)
    .on("click", () => m === maps.valves ? pickNode(c.node) : openZone(a.id)).addTo(m.cands));
  // pulsing marker on the most likely leak point of an active leak
  if (cands[0] && LEAKS.includes(a.cls) && ["open", "confirmed"].includes(a.status) && m === maps.sup)
    L.marker(pos[cands[0].node], {icon:L.divIcon({className:"leak-pulse", iconSize:[22, 22],
      html:`<span class="p1"></span><span class="p2"></span><svg viewBox="0 0 24 24"><use href="#i-drop"/></svg>`}), zIndexOffset:1000})
      .bindTooltip(`${CLS[a.cls]} probable ici · cliquer pour le détail`).on("click", () => openZone(a.id)).addTo(m.cands);
}

function drawIso(m, iso, closed = null) {
  m.iso.clearLayers();
  iso.close_pipes.forEach(pid => { const p = pipesById[pid]; if (!p || !pos[p.from] || !pos[p.to]) return;
    const done = closed?.has(pid);
    L.polyline([pos[p.from], pos[p.to]], {color:done ? BRAND.deep : "#d63031", weight:8, opacity:.85, dashArray:done ? null : "7 7"})
      .bindTooltip(`Vanne / conduite ${pid}${done ? " : fermée" : " : à fermer"}`).addTo(m.iso); });
  iso.nodes_without_water.filter(n => pos[n]).forEach(n => L.circleMarker(pos[n], {radius:6, color:"#5b6b7a", fillColor:"#b8c3cc", fillOpacity:.95, weight:1.5})
    .bindTooltip(`Nœud ${n} : sans eau pendant l'isolement`).addTo(m.iso));
}

async function showIsolation(node) {
  const iso = await get(`/api/isolate/${node}`);
  drawIso(maps.sup, iso);
  $("iso-box").innerHTML = `<svg class="ic"><use href="#i-pipe"/></svg><div><b>Isoler le nœud ${esc(node)}</b> : fermer
    ${iso.close_pipes.length} vanne(s) sur les conduites <b>${iso.close_pipes.map(esc).join(", ")}</b>.
    ${iso.nodes_without_water.length} nœud(s) sans eau, ≈ <b>${num(iso.demand_cut_m3h)} m³/h</b> coupés.
    <a href="#" id="iso-go">Préparer la manœuvre →</a></div>`;
  $("iso-go").onclick = (e) => { e.preventDefault(); go("valves"); pickNode(node); };
  $("iso-box").classList.remove("hidden"); $("clear-iso").classList.remove("hidden");
}
function clearIso(m) { m.iso.clearLayers(); $("iso-box").classList.add("hidden"); $("clear-iso").classList.add("hidden"); }

// ---------------------------------------------------------------- valves page
$("v-alert").onchange = (e) => {
  const a = lastAlerts.find(x => String(x.id) === e.target.value);
  drawCandidates(maps.valves, a);
  const lead = a?.details.candidates?.[0]?.node;
  if (lead) pickNode(lead);
};
$("v-node").onchange = (e) => e.target.value && pickNode(e.target.value);

async function pickNode(node) {
  $("v-node").value = node;
  vPlan = await get(`/api/isolate/${node}`);
  vClosed = new Set();
  renderPlan();
  maps.valves.map.setView(pos[node], 15);
}

function renderPlan() {
  if (!vPlan) { $("v-plan").innerHTML = '<p class="muted small">Aucun nœud choisi.</p>'; $("v-wo").disabled = true; return; }
  drawIso(maps.valves, vPlan, vClosed);
  const n = vPlan.close_pipes.length, c = vClosed.size;
  $("v-plan").innerHTML = `<div class="vstats"><div><b>${n}</b><span>vanne(s)</span></div><div><b>${vPlan.nodes_without_water.length}</b><span>nœud(s) sans eau</span></div>
      <div><b>${num(vPlan.demand_cut_m3h)}</b><span>m³/h coupés</span></div></div>
    <div class="vprog"><i style="width:${n ? c / n * 100 : 0}%"></i></div><div class="small muted">${c} / ${n} vanne(s) fermée(s) sur le terrain</div>
    <ul class="valves">${vPlan.close_pipes.map(pid => `<li class="${vClosed.has(pid) ? "closed" : ""}">
      <svg class="ic"><use href="#i-pipe"/></svg><div><b>Conduite ${esc(pid)}</b><span class="small muted">
      ${pipesById[pid] ? `Ø${pipesById[pid].diameter_mm} mm · nœuds ${esc(pipesById[pid].from)} ↔ ${esc(pipesById[pid].to)}` : ""}</span></div>
      <button data-pid="${esc(pid)}" class="${vClosed.has(pid) ? "primary" : "ghost"}">${vClosed.has(pid) ? "Fermée ✓" : "Marquer fermée"}</button></li>`).join("")}</ul>`;
  $("v-plan").querySelectorAll("button[data-pid]").forEach(b => b.onclick = () => {
    vClosed.has(b.dataset.pid) ? vClosed.delete(b.dataset.pid) : vClosed.add(b.dataset.pid); renderPlan(); });
  $("v-wo").disabled = !$("v-alert").value;
  $("v-msg").textContent = $("v-alert").value ? "" : "Choisissez une alerte pour créer l'ordre de travail.";
}

$("v-wo").onclick = async () => {
  const instr = `Isoler le nœud ${vPlan.node} : fermer les vannes des conduites ${vPlan.close_pipes.join(", ")}. ` +
    `${vPlan.nodes_without_water.length} nœud(s) sans eau (≈ ${num(vPlan.demand_cut_m3h)} m³/h) : prévenir les abonnés. ` +
    `Confirmer à la tige d'écoute avant de creuser.`;
  const w = await post("/api/workorders", {alert_id:+$("v-alert").value, team:$("v-team").value || "Équipe A", instructions:instr});
  $("v-msg").innerHTML = `<span class="ok-txt">Ordre de travail n°${w.id} créé pour ${esc(w.team)}.</span>`;
  refresh();
};

function fillAlertSelect(alerts) {
  const cur = $("v-alert").value;
  const leaks = alerts.filter(a => LEAKS.includes(a.cls) && ["open", "confirmed"].includes(a.status));
  $("v-alert").innerHTML = '<option value="">-- aucune --</option>' + leaks.map(a =>
    `<option value="${a.id}">n°${a.id} · ${CLS[a.cls]} · ${PRIO[a.priority]}</option>`).join("");
  if (leaks.some(a => String(a.id) === cur)) $("v-alert").value = cur;
}

// ---------------------------------------------------------------- KPIs, health, cloud
async function loadKpis() {
  const k = await get("/api/kpis");
  $("k-open").textContent = k.open_alerts;
  $("k-crit").textContent = k.critical_open ? `${k.critical_open} critique(s)` : "";
  $("k-lost").textContent = int(k.water_lost_open_m3);
  $("k-saved").textContent = int(k.water_saved_m3_estimate);
  $("k-leaks").textContent = k.confirmed_leaks;
  $("k-fa").textContent = k.false_alarm_rate == null ? "" : `${(k.false_alarm_rate * 100).toFixed(0)} % de fausses alertes`;
  const h = k.health;
  const y = 120 - 116 * h.score / 100;                       // drop spans y = 4..120
  $("h-fill").setAttribute("y", y); $("h-wave").setAttribute("transform", `translate(0 ${y - 4})`);
  $("h-score").textContent = h.score;
  $("h-level").innerHTML = `<span class="lvl ${h.level}">${h.level}</span>`;
  $("h-reasons").textContent = h.reasons[0] || "Aucun problème détecté";
  $("health-card").title = h.reasons.join("\n") || "Aucun problème détecté";
}

// Huawei Cloud page: the cloud shown by what it does, not by its architecture
const AGENTS = {
  watch:{name:"Veilleur", ic:"i-station", role:"Écoute les stations toutes les 30 minutes et repère les fuites."},
  verify:{name:"Vérificateur", ic:"i-search", role:"Recoupe avec les capteurs voisins, la pompe et le passé avant d'alerter."},
  dispatch:{name:"Répartiteur", ic:"i-team", role:"Prépare l'intervention et l'envoie à l'équipe après votre accord."},
  follow:{name:"Suivi", ic:"i-wrench", role:"Relance l'équipe et vérifie que la pression revient à la normale."}};
const EFFECTS = {iotda:"relevés reçus des stations", modelarts:"alertes levées par l'IA", smn:"SMS envoyés aux équipes",
  dcs:"mises à jour en direct", rds:"données archivées", maas:"questions à l'assistant"};
const dur = (s) => s == null ? "-" : s < 1 ? "< 1 s" : s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.round(s / 60)} min`
  : `${Math.floor(s / 3600)} h` + (Math.round(s % 3600 / 60) ? " " + String(Math.round(s % 3600 / 60)).padStart(2, "0") : "");

async function loadSystem() {
  if (tab !== "cloud") return;
  const [s, alerts] = await Promise.all([get("/api/system"), get("/api/alerts?limit=50")]);
  const j = s.journey, svc = Object.fromEntries(s.services.map(x => [x.id, x]));
  $("trip-total").textContent = j ? dur(j.detect_h * 3600 + (j.sms_s || 0)) : "-";
  $("trip-sub").textContent = j ? `Dernière fuite (alerte n°${j.alert_id}, ${(CLS[j.cls] || j.cls).toLowerCase()}) : l'IA a eu besoin de `
    + `${Math.round(j.detect_h * 2)} relevé(s) pour être sûre, puis le cloud a prévenu l'équipe en ${dur(j.sms_s)}.`
    : "Aucune fuite pour l'instant : le délai réel s'affichera à la prochaine alerte.";
  const stops = [["i-drop", "La fuite commence", "0", "station sur le terrain"],
    ["i-cloud", "Le cloud reçoit les mesures", "30 min", "chaque station, en continu"],
    ["i-search", "L'IA repère la fuite", j ? "+" + dur(j.detect_h * 3600) : "-", "après la fuite"],
    ["i-sms", "SMS à l'équipe", j && j.sms_s != null ? "+" + dur(j.sms_s) : "-", "après la détection"],
    ["i-bell", "Plan prêt pour vous", j && j.plan_s != null ? "+" + dur(j.plan_s) : "-", "après la détection"]];
  $("trip").innerHTML = `<div class="trip-line"><i></i></div>` + stops.map(([ic, t, w, c], i) =>
    `<div class="stop" style="--i:${i}"><div class="bub"><svg class="ic"><use href="#${ic}"/></svg></div>
      <div class="when">${w}</div><b>${t}</b><div class="small muted">${c}</div></div>`).join("");

  const feed = [];
  alerts.forEach(a => {
    const d = a.details, lead = (d.candidates || [])[0];
    if (d.received_at) feed.push({who:"watch", at:d.received_at, a,
      text:`${CLS[a.cls] || a.cls} repérée${lead ? ` près du nœud ${lead.node} (~${num(lead.est_size_m3h, 0)} m³/h)` : ""} · alerte n°${a.id}`});
    (d.incident?.timeline || []).forEach((e, i) => feed.push({who:e.who || (i ? "follow" : "verify"), at:e.at, text:e.text, a}));
  });
  feed.sort((x, y) => y.at.localeCompare(x.at));
  const incs = alerts.map(a => a.details.incident).filter(Boolean);
  const waiting = incs.filter(i => ["proposed", "reopened"].includes(i.status)).length;
  const following = incs.filter(i => i.status === "approved").length;
  const state = {watch:["En veille sur le réseau", true], verify:["Au repos", false],
    dispatch:waiting ? [`${waiting} plan(s) attendent votre accord`, true] : ["Au repos", false],
    follow:following ? [`Suit ${following} intervention(s)`, true] : ["Au repos", false]};
  $("agents").innerHTML = Object.entries(AGENTS).map(([k, g]) => {
    const mine = feed.filter(e => e.who === k), [st, busy] = state[k];
    return `<div class="agent ag-${k} ${busy ? "busy" : ""}"><div class="row"><span class="ag-ic"><svg class="ic"><use href="#${g.ic}"/></svg></span>
      <b>${g.name}</b><span class="ag-n">${k === "watch" ? int(svc.iotda.count) + " relevés lus" : mine.length + " action(s)"}</span></div>
      <div class="small muted">${g.role}</div><div class="ag-st"><i></i>${st}</div>
      <div class="small">${mine[0] ? `<span class="muted">${fmtTs(mine[0].at).slice(11)}</span> ${esc(mine[0].text)}` : "&nbsp;"}</div></div>`;
  }).join("");
  $("feed").innerHTML = feed.length ? feed.slice(0, 14).map((e, i) => `<li class="ag-${e.who}" data-i="${i}"><i></i>
    <span class="muted">${fmtTs(e.at).slice(5)}</span><b>${AGENTS[e.who].name}</b><span>${esc(e.text)}</span></li>`).join("")
    : `<li class="muted">Rien à signaler. Les agents s'activent dès qu'une fuite est repérée.</li>`;
  $("feed").querySelectorAll("li[data-i]").forEach(li => li.onclick = () => {
    const a = feed[li.dataset.i].a;
    a.details.incident ? openIncident(a) : openZone(a.id);
  });

  $("cloud-grid").innerHTML = s.services.map(x => `<div class="svc ${x.cloud ? "on" : ""}">
    <div class="svc-n">${int(x.count)}</div><b>${EFFECTS[x.id]}</b>
    <div class="small muted">${esc(x.short)} · ${x.cloud ? "Huawei Cloud" : x.online ? "en ligne" : "en local"}</div></div>`).join("");
  const m = s.model;
  $("model-card").innerHTML = `<div class="mc-big">${m.found} <small>/ ${m.leaks}</small></div>
    <div class="small">fuites trouvées lors du test à l'aveugle sur toute l'année 2019</div>
    <ul class="plain small mc">
      <li><b>${m.false_alarms}</b> fausse alarme sur l'année</li>
      <li>à <b>${num(m.top3_m, 0)} m</b> de la vraie fuite (médiane, meilleur des 3 lieux proposés)</li>
      <li><b>${m.classes}</b> types d'événements reconnus : casse, fuite, panne de capteur, manœuvre…</li>
      <li>appris sur 2018 et des simulations, jamais sur 2019</li></ul>
    <div class="small muted">Entraîné ${String(m.trained_on).toLowerCase().includes("modelarts") ? "sur Huawei ModelArts" : "en local"}
      le ${esc(m.trained_at)}</div>`;
}

// ---------------------------------------------------------------- alerts
// L-Town keeps following a leak after the first alarm: still running, growing, repaired
const follow = (d) => (d.repaired_at ? ` · réparation vue le ${fmtTs(d.repaired_at)}` : d.ongoing ? " · toujours en cours" : "")
  + (d.grown_at ? ` · s'aggrave depuis le ${fmtTs(d.grown_at)}` : "") + (d.slow_drift ? " · dérive lente sur plusieurs semaines" : "")
  + (d.merged_into ? ` · même fuite que l'alerte n°${d.merged_into}` : "");
async function loadAlerts() {
  const alerts = await get(`/api/alerts?limit=30${alertFilter ? "&status=" + alertFilter : ""}`);
  if (!alertFilter) { lastAlerts = alerts; fillAlertSelect(alerts); checkNewAlerts(alerts); }
  const ul = $("alerts");
  ul.innerHTML = alerts.length ? "" : `<li class="empty"><svg class="ic"><use href="#i-drop"/></svg>Aucune alerte. Le réseau se comporte normalement.</li>`;
  alerts.forEach(a => {
    const li = document.createElement("li");
    li.className = a.priority + (selected === a.id ? " sel" : "");
    const cands = (a.details.candidates || []).map(c => c.node).join(", ");
    const lead = (a.details.candidates || [])[0];
    li.innerHTML = `<div class="row"><span class="t">${CLS[a.cls] || a.cls} <span class="muted">n°${a.id}</span></span>
        <span class="tag s-${a.status}">${STATUS[a.status] || a.status}</span></div>
      <div class="conf"><i style="width:${(a.confidence * 100).toFixed(0)}%;background:${PRIO_COL[a.priority]}"></i></div>
      <div class="muted small">${PRIO[a.priority] || a.priority} · confiance ${(a.confidence * 100).toFixed(0)} % · ${fmtTs(a.opened_at)}
      ${cands ? "· zone : nœuds " + esc(cands) : ""}${a.details.faulty_sensor ? " · station AQ-" + esc(a.details.faulty_sensor) : ""}
      ${lead ? ` · ~${lead.est_size_m3h} m³/h` : ""}${follow(a.details)}</div>
      <div class="actions">
        <button data-v="confirmed">Confirmer</button><button data-v="false_alarm">Fausse alerte</button>
        <button data-v="resolved">Résolue</button>
        ${lead && ["open", "confirmed"].includes(a.status) ? `<button data-team="1" class="primary">Envoyer une équipe</button>` : ""}
        ${lead ? `<button data-iso="${esc(lead.node)}">Isoler</button>` : ""}<button data-zone="1">Détails</button>
        <button data-ask="1">Expliquer</button>${a.details.incident ? '<button data-inc="1">Agent</button>' : ""}</div>`;
    li.onclick = (e) => {
      const b = e.target.closest("button");
      if (b?.dataset.v) return post(`/api/alerts/${a.id}/feedback`, {verdict:b.dataset.v}).then(refresh);
      if (b?.dataset.iso) { drawCandidates(maps.sup, a); return showIsolation(b.dataset.iso); }
      if (b?.dataset.zone) return openZone(a.id);
      if (b?.dataset.inc) return openIncident(a);
      if (b?.dataset.team) return openTeams(a);
      if (b?.dataset.ask) { openChat(); return ask(`pourquoi l'alerte ${a.id} a-t-elle été levée ?`); }
      selected = a.id; drawCandidates(maps.sup, a); clearIso(maps.sup); loadAlerts();
    };
    ul.appendChild(li);
  });
  if (selected == null && alerts[0]) { selected = alerts[0].id; drawCandidates(maps.sup, alerts[0]); }
}
$("alert-filter").onchange = (e) => { alertFilter = e.target.value; loadAlerts(); };

// ---------------------------------------------------------------- charts
const chart = (id) => charts[id] = charts[id] || echarts.init($(id));
const axisStyle = {axisLine:{lineStyle:{color:"#c9d6e0"}}, axisLabel:{color:"#5f7183"}, splitLine:{lineStyle:{color:"#edf2f6"}}};
const area = (c) => ({color:{type:"linear", x:0, y:0, x2:0, y2:1, colorStops:[{offset:0, color:c + "55"}, {offset:1, color:c + "00"}]}});

async function loadCharts() {
  if (tab !== "sup") return;
  const s = await get(`/api/series/${DISTRICT}?last=96`);
  const x = s.ts.map(t => t.slice(5, 16).replace("T", " "));
  chart("chart").setOption({
    textStyle:{fontFamily:"Montserrat, system-ui"},
    grid:{left:52,right:50,top:34,bottom:28}, tooltip:{trigger:"axis"}, legend:{data:["Débit d'entrée (m³/h)","Score d'anomalie"], top:0},
    xAxis:{type:"category", data:x, ...axisStyle},
    yAxis:[{type:"value", name:"m³/h", scale:true, ...axisStyle}, {type:"value", name:"score", ...axisStyle, splitLine:{show:false}}],
    series:[{name:"Débit d'entrée (m³/h)", type:"line", smooth:true, showSymbol:false, data:s.flow_m3h,
        lineStyle:{color:BRAND.blue, width:2}, itemStyle:{color:BRAND.blue}, areaStyle:area(BRAND.blue)},
      {name:"Score d'anomalie", type:"line", yAxisIndex:1, smooth:true, showSymbol:false, data:s.score,
        lineStyle:{color:"#d63031", width:1.5}, itemStyle:{color:"#d63031"},
        markLine:{symbol:"none", data:[{yAxis:s.threshold}], lineStyle:{type:"dashed", color:"#d63031"}, label:{formatter:"seuil"}}}]
  });
  let names = Object.keys(s.pressures || {});
  if (names.length > 8) {                          // too many lines to read: the 8 stations nearest to the selected alert
    const c = lastAlerts.find(a => a.id === selected)?.details.candidates?.[0]?.node;
    if (c) names.sort((a, b) => maps.sup.map.distance(pos[a], pos[c]) - maps.sup.map.distance(pos[b], pos[c]));
    names = names.slice(0, 8);
  }
  const pal = [BRAND.deep, BRAND.blue, BRAND.cyan, "#5b8db8", "#00a6a6", "#7f9cc9", "#1b5e9b", "#3ccfd8"];
  chart("chart-p").setOption({
    textStyle:{fontFamily:"Montserrat, system-ui"}, color:pal,
    grid:{left:45,right:15,top:34,bottom:28}, tooltip:{trigger:"axis"}, legend:{top:0, data:names.map(n => "AQ-" + n)},
    xAxis:{type:"category", data:x, ...axisStyle}, yAxis:{type:"value", name:"m", scale:true, ...axisStyle},
    series:names.map(n => ({name:"AQ-" + n, type:"line", smooth:true, showSymbol:false, data:s.pressures[n], lineStyle:{width:1.6}}))
  }, true);
}

// ---------------------------------------------------------------- stations
async function loadStations() {
  const st = await get("/api/stations");
  $("k-st").textContent = `${st.filter(s => s.state === "ok").length} / ${st.length}`;
  st.forEach(s => {
    const m = stMarkers[s.node]; if (!m) return;
    m.setIcon(dropIcon(STATE_COL[stClass(s.state)], "", big() ? 20 : 30));
    m.setTooltipContent(`Station AQ-${s.node} · ${ST[s.state]}${s.pressure_m != null ? " · " + num(s.pressure_m) + " m" : ""}`);
  });
  $("st-cards").innerHTML = st.map(s => {
    const batt = s.battery_v == null ? null : Math.max(0, Math.min(100, (s.battery_v - 3.3) / (4.2 - 3.3) * 100));
    return `<div class="stc ${stClass(s.state)}" data-node="${esc(s.node)}">
      <div class="row"><b>AQ-${esc(s.node)}</b><svg class="ic st"><use href="#i-drop"/></svg></div>
      <div class="big">${num(s.pressure_m)} <small>m</small></div>
      <div class="badge ${stClass(s.state)}">${s.issues.length ? s.issues.map(i => ST[i]).join(", ") : "OK"}</div>
      <div class="meter"><i style="width:${batt ?? 0}%"></i></div>
      <div class="small muted">Batterie ${s.battery_v != null ? num(s.battery_v, 2) + " V" : "-"} · signal ${s.rssi_dbm != null ? s.rssi_dbm + " dBm" : "-"}</div>
      <div class="small muted">${fmtTs(s.last_seen)} · ${s.source === "iotda" ? "IoTDA" : s.source === "api" ? "API" : "-"}</div></div>`;
  }).join("");
  $("st-cards").querySelectorAll(".stc").forEach(c => c.onclick = () => openStation(c.dataset.node));
}

async function openStation(node) {
  drawerNode = node;
  const s = await get(`/api/stations/${node}`);
  $("drawer").classList.remove("hidden");
  $("d-title").textContent = `Station AQ-${node}`;
  $("d-state").innerHTML = `<span class="badge ${stClass(s.state)}">${s.issues.length ? s.issues.map(i => ST[i]).join(", ") : "OK"}</span>
    · batterie ${s.battery_v != null ? num(s.battery_v, 2) + " V" : "-"} · signal ${s.rssi_dbm != null ? s.rssi_dbm + " dBm" : "-"}
    · dernière mesure ${fmtTs(s.last_seen)}`;
  const x = s.ts.map(t => t.slice(5, 16).replace("T", " "));
  const lo = s.normal_low, band = s.normal_high.map((h, i) => h != null && lo[i] != null ? +(h - lo[i]).toFixed(2) : null);
  chart("d-chart").setOption({
    textStyle:{fontFamily:"Montserrat, system-ui"},
    grid:{left:45,right:15,top:30,bottom:28}, tooltip:{trigger:"axis"}, legend:{top:0, data:["Pression", "Profil normal"]},
    xAxis:{type:"category", data:x, ...axisStyle}, yAxis:{type:"value", name:"m", scale:true, ...axisStyle},
    series:[{name:"base", type:"line", data:lo, stack:"band", lineStyle:{opacity:0}, showSymbol:false, tooltip:{show:false}},
      {name:"Profil normal", type:"line", data:band, stack:"band", lineStyle:{opacity:0}, showSymbol:false,
       areaStyle:{color:"rgba(2,195,203,.2)"}, itemStyle:{color:BRAND.cyan}},
      {name:"Pression", type:"line", smooth:true, data:s.pressure_m, showSymbol:false, lineStyle:{color:BRAND.deep, width:2}, itemStyle:{color:BRAND.deep}}]
  }, true);
  setTimeout(() => charts["d-chart"].resize(), 50);
  $("d-stats").textContent = s.stats ? `Sur la période : min ${num(s.stats.min)} m · moyenne ${num(s.stats.mean)} m · max ${num(s.stats.max)} m.
    Bande turquoise : pression habituelle à la même heure (10e-90e centile).` : "Pas encore de mesures.";
  $("d-alerts").innerHTML = s.alerts.length ? s.alerts.map(a => `<li><b>n°${a.id}</b> ${CLS[a.cls] || a.cls} · ${STATUS[a.status] || a.status}
    · ${fmtTs(a.opened_at)}</li>`).join("") : '<li class="muted">Aucune alerte liée à cette station.</li>';
}
$("d-close").onclick = () => { $("drawer").classList.add("hidden"); drawerNode = null; };
$("d-locate").onclick = () => { const n = drawerNode; go("sup"); setTimeout(() => { maps.sup.map.setView(pos[n], 16); stMarkers[n].openTooltip(); }, 60); };

// ---------------------------------------------------------------- work orders & notifications
async function loadWorkOrders() {
  const wos = await get("/api/workorders");
  const active = wos.filter(w => w.status !== "done").length;
  $("k-wo").textContent = active;
  $("nav-wo").textContent = active; $("nav-wo").classList.toggle("hidden", !active);
  if (tab !== "wo") return;
  for (const col of ["assigned", "en_route", "on_site", "done"]) {
    const list = wos.filter(w => w.status === col);
    $("wo-" + col).innerHTML = list.length ? list.map(w => `<div class="woc ${w.alert?.priority || ""}">
      <div class="row"><b>OT n°${w.id}</b><span class="tag p-${w.alert?.priority}">${PRIO[w.alert?.priority] || ""}</span></div>
      <div class="small">${w.alert ? CLS[w.alert.cls] || w.alert.cls : ""} · alerte n°${w.alert_id}</div>
      <div class="small muted">${esc(w.team)} · ${fmtTs(w.created_at)}</div>
      <p class="small">${esc(w.instructions)}</p>
      <div class="actions"><button data-follow="${w.id}" class="${col === "done" ? "" : "primary"}">${col === "done" ? "Voir la mission" : "Suivre la mission"}</button></div></div>`).join("")
      : '<p class="muted small">-</p>';
  }
  document.querySelectorAll(".board button[data-follow]").forEach(b => b.onclick = () => openMission(+b.dataset.follow));
}

async function loadNotifications() {
  if (tab !== "wo") return;
  const n = await get("/api/notifications");
  $("notif").innerHTML = n.length ? n.map(x => `<li><span class="tag p-${x.priority}">${PRIO[x.priority] || ""}</span>
    ${esc(x.subject)} <div class="muted small">${fmtTs(x.at)} · ${x.channel === "smn" ? "SMN" : "console (local)"}</div></li>`).join("")
    : '<li class="muted">Aucune notification envoyée.</li>';
}

// ---------------------------------------------------------------- assistant
function openChat() { $("chat-panel").classList.remove("hidden"); $("chat-fab").classList.add("hidden"); $("chat-in").focus(); }
$("chat-fab").onclick = openChat;
$("chat-close").onclick = () => { $("chat-panel").classList.add("hidden"); $("chat-fab").classList.remove("hidden"); };
document.querySelectorAll(".sugg button").forEach(b => b.onclick = () => ask(b.dataset.q));

function say(who, text, tools) {
  const d = document.createElement("div");
  d.className = "msg " + who;
  d.textContent = text;
  if (tools?.length) { const t = document.createElement("div"); t.className = "tools"; t.textContent = "outils : " + tools.map(x => x.tool).join(" → "); d.appendChild(t); }
  const box = $("chat"); box.appendChild(d); box.scrollTop = box.scrollHeight;
}

async function ask(q) {
  say("me", q);
  const r = await post("/api/agent/chat", {message:q, history});
  history.push({role:"user", content:q}, {role:"assistant", content:r.reply});
  $("agent-mode").textContent = r.mode === "llm" ? `en ligne · ${r.model}` : "mode hors ligne";
  say("bot", r.reply + (r.note ? `\n(${r.note})` : ""), r.tool_calls);
  refresh();
}
$("chat-form").onsubmit = (e) => { e.preventDefault(); const i = $("chat-in"); if (i.value.trim()) ask(i.value.trim()); i.value = ""; };

// ---------------------------------------------------------------- live alerts + siren
let audio = null, sirenOn = false, sirenTimer = null, alarmAlert = null;
try { sirenOn = localStorage.getItem("sabil-siren") === "1"; } catch (e) {}

function setSirenBtn() {
  $("siren-btn").className = "siren-btn " + (sirenOn ? "on" : "off");
  $("siren-btn").textContent = sirenOn ? "🔔 Sirène activée" : "🔇 Sirène coupée";
}
$("siren-btn").onclick = () => {
  sirenOn = !sirenOn;
  try { localStorage.setItem("sabil-siren", sirenOn ? "1" : "0"); } catch (e) {}
  if (sirenOn) { audio = audio || new (window.AudioContext || window.webkitAudioContext)(); audio.resume(); beep(); }
  else stopSiren();
  setSirenBtn();
};

function beep() {            // short test tone when the siren is switched on
  const o = audio.createOscillator(), g = audio.createGain();
  o.frequency.value = 880; g.gain.value = .08; o.connect(g).connect(audio.destination); o.start(); o.stop(audio.currentTime + .15);
}

function playSiren(kind) {
  if (!sirenOn) return;
  audio = audio || new (window.AudioContext || window.webkitAudioContext)();
  audio.resume();
  stopSiren();
  const fast = kind === "burst";                     // burst: fast wail; slow leak: slower two-tone
  const cycle = fast ? .55 : 1.1, until = audio.currentTime + (fast ? 30 : 12);
  const o = audio.createOscillator(), g = audio.createGain();
  o.type = "sawtooth"; g.gain.value = .07; o.connect(g).connect(audio.destination);
  for (let t = audio.currentTime; t < until; t += cycle) {
    o.frequency.setValueAtTime(fast ? 650 : 520, t);
    o.frequency.linearRampToValueAtTime(fast ? 1350 : 780, t + cycle / 2);
    o.frequency.linearRampToValueAtTime(fast ? 650 : 520, t + cycle);
  }
  o.start(); o.stop(until);
  sirenTimer = {o, g};
}
function stopSiren() { if (sirenTimer) { try { sirenTimer.o.stop(); } catch (e) {} sirenTimer = null; } }

function showAlarm(ev) {
  const a = ev.alert;
  if (ev.why === "new" && alarmed.has(a.id)) return;         // already rung for this alert
  alarmed.add(a.id); knownAlerts?.add(a.id);
  alarmAlert = a;
  const lead = (a.details.candidates || [])[0];
  $("alarm").className = "alarm " + (ev.siren === "burst" ? "burst" : "leak");
  $("alarm-title").textContent = (ev.siren === "burst" ? "CASSE DÉTECTÉE" : CLS[a.cls].toUpperCase() + " DÉTECTÉE") +
    (ev.why === "escalated" ? " (aggravation)" : "");
  $("alarm-sub").textContent = `Alerte n°${a.id} · ${PRIO[a.priority]} · confiance ${(a.confidence * 100).toFixed(0)} %` +
    (lead ? ` · zone : nœud ${lead.node}, ~${lead.est_size_m3h} m³/h` : "") + ` · ${fmtTs(a.opened_at)}`;
  playSiren(ev.siren);
  if (window.Notification && Notification.permission === "granted")
    new Notification("SABIL · " + $("alarm-title").textContent, {body:$("alarm-sub").textContent, icon:"/static/img/favicon.png"});
  refresh();
}
$("alarm-open").onclick = () => { stopSiren(); if (alarmAlert && alarmAlert.id) { go("sup"); openZone(alarmAlert.id); } $("alarm").classList.add("hidden"); };
$("alarm-mute").onclick = stopSiren;
$("alarm-close").onclick = () => { stopSiren(); $("alarm").classList.add("hidden"); };

function onLiveEvent(ev) {
  if (ev.type === "incident") {
    if (["proposed", "reopened"].includes(ev.incident.status) || incId === ev.alert.id) openIncident(ev.alert);
    refresh();
  } else if (ev.type === "alert" && ev.siren) showAlarm(ev);
  else if (ev.type === "alert") refresh();
  if (ev.type === "mission") { refresh(); if (missionId === ev.work_order_id) loadMission(); }
}

let lastSeq = null, streamOk = false, knownAlerts = null, alarmed = new Set();
// Safety net: even if the live stream is blocked (proxy, old API, antivirus), a new leak alert
// seen by the normal 5 s refresh still raises the banner and the siren.
function checkNewAlerts(alerts) {
  if (knownAlerts == null) { knownAlerts = new Set(alerts.map(a => a.id)); return; }
  for (const a of alerts) {
    if (knownAlerts.has(a.id)) continue;
    knownAlerts.add(a.id);
    if (LEAKS.includes(a.cls) && ["open", "confirmed"].includes(a.status) && !alarmed.has(a.id))
      showAlarm({siren:a.cls === "burst" ? "burst" : "leak", why:"new", alert:a});
  }
}
function connectStream() {
  if (!window.EventSource) return pollEvents();
  const es = new EventSource(API + "/api/stream" + (lastSeq != null ? `?after=${lastSeq}` : ""));
  es.addEventListener("hello", e => {
    const last = JSON.parse(e.data).last;
    if (lastSeq == null || last < lastSeq) lastSeq = last;        // first connection, or the API restarted
    streamOk = true;
  });
  for (const k of ["alert", "incident", "mission", "residents_sms"])
    es.addEventListener(k, e => { const ev = JSON.parse(e.data); lastSeq = ev.seq; onLiveEvent(ev); });
  es.onerror = () => { es.close(); streamOk = false; setTimeout(connectStream, 3000); };
}
async function pollEvents() {         // fallback when the browser or a proxy blocks SSE
  try {
    const r = await get(`/api/events?after=${lastSeq ?? 0}`);
    if (lastSeq == null) lastSeq = r.last; else r.events.forEach(ev => { lastSeq = ev.seq; onLiveEvent(ev); });
  } catch (e) {}
  setTimeout(pollEvents, 3000);
}

// ---------------------------------------------------------------- leak-zone pop-up
const fmt = (v, d = 1, u = "") => v == null ? "<span class='muted'>-</span>" : num(v, d) + (u ? " " + u : "");
const signed = (v, d = 1, u = "") => v == null ? "<span class='muted'>-</span>" :
  `<span class="${v < 0 ? "neg" : v > 0 ? "pos" : ""}">${v > 0 ? "+" : ""}${num(v, d)}${u ? " " + u : ""}</span>`;
let zoneId = null;

async function openZone(id) {
  zoneId = id;
  const c = await get(`/api/alerts/${id}/context`);
  const a = c.alert, lead = c.zone[0];
  $("zone").classList.remove("hidden");
  $("z-head").className = "zone-head " + a.priority;
  $("z-head").innerHTML = `<svg class="ic big"><use href="#i-drop"/></svg>
    <div><div class="z-kicker">Alerte n°${a.id} · ${PRIO[a.priority]} · ${STATUS[a.status]}</div>
      <h2>${CLS[a.cls] || a.cls}${c.leak.node ? ` · nœud ${esc(c.leak.node)}` : ""}</h2>
      <div class="small">Début ${fmtTs(a.opened_at)} · depuis ${fmt(c.duration_h, 1, "h")} · confiance ${(a.confidence * 100).toFixed(0)} %</div></div>
    <button id="z-close" class="ghost">✕</button>`;
  $("z-close").onclick = closeZone;

  const kpi = (v, l, cls = "") => `<div class="zk ${cls}"><b>${v}</b><span>${l}</span></div>`;
  const near = c.stations.filter(s => s.distance_m != null).slice(0, 3);
  const vals = (k) => c.stations.map(s => s[k]).filter(v => v != null);
  const maxVib = vals("peak_vibration").length ? Math.max(...vals("peak_vibration")) : null;
  const minDrop = vals("peak_drop_bar_s").length ? Math.min(...vals("peak_drop_bar_s")) : null;
  const probs = Object.entries(c.classification).sort((x, y) => y[1] - x[1]);

  $("z-body").innerHTML = `
    <div class="zks">
      ${kpi(fmt(c.leak.est_size_m3h, 0), "m³/h de fuite estimés", "red")}
      ${kpi(c.leak.water_lost_m3 != null ? int(c.leak.water_lost_m3) : "-", "m³ perdus depuis le début", "red")}
      ${kpi(signed(c.flow.change_pct, 1, "%"), "débit d'entrée vs normal")}
      ${kpi(near[0] ? signed(near[0].delta_m, 1, "m") : "-", `pression à ${near[0]?.station || "-"} vs normal`)}
      ${kpi(fmt(c.score.now, 2) + ` <small>/ ${num(c.score.threshold, 2)}</small>`, "score d'anomalie / seuil")}
      ${kpi(fmt(maxVib, 2, "m/s²"), "vibration max depuis le début")}
      ${kpi(fmt(minDrop, 2, "bar/s"), "chute de pression la plus brutale")}
      ${kpi(c.isolation ? c.isolation.close_pipes.length : "-", "vannes à fermer")}
    </div>

    <div class="zgrid">
      <section><h3>Débit d'entrée et score d'anomalie</h3><div id="z-ch-flow" class="zch"></div></section>
      <section><h3>Pression des 3 stations les plus proches</h3><div id="z-ch-p" class="zch"></div></section>
    </div>

    <section><h3>Mesures des capteurs <small>triées par distance à la fuite · reçues via IoTDA</small></h3>
      <div class="tbl-wrap"><table class="tbl ztbl"><thead><tr><th>Station</th><th>Distance</th><th>Pression</th><th>Normale</th><th>Écart</th>
        <th>Min / max</th><th>Écart-type</th><th>Chute max*</th><th>Vibration</th><th>Vib. max*</th><th>Batterie</th><th>Signal</th><th>Temp.</th><th>Message</th><th>Dernière mesure</th></tr></thead>
      <tbody>${c.stations.map((s, i) => `<tr class="${i < 3 ? "near" : ""}">
        <td><b>${s.station}</b></td><td>${s.distance_m != null ? int(s.distance_m) + " m" : "-"}</td>
        <td>${fmt(s.pressure_m, 1, "m")}</td><td class="muted">${fmt(s.pressure_normal_m, 1, "m")}</td><td>${signed(s.delta_m, 1, "m")}</td>
        <td>${s.pressure_min_bar != null ? num(s.pressure_min_bar, 2) + " / " + num(s.pressure_max_bar, 2) + " bar" : "-"}</td>
        <td>${fmt(s.pressure_sd_bar, 3, "bar")}</td><td class="${(s.peak_drop_bar_s ?? 0) < -0.5 ? "neg b" : ""}">${fmt(s.peak_drop_bar_s, 2, "bar/s")}</td>
        <td class="${(s.vibration ?? 0) > 0.2 ? "neg b" : ""}">${fmt(s.vibration, 2, "m/s²")}</td>
        <td class="${(s.peak_vibration ?? 0) > 0.2 ? "neg b" : ""}">${fmt(s.peak_vibration, 2, "m/s²")}</td>
        <td>${fmt(s.battery_v, 2, "V")}</td><td>${s.rssi_dbm != null ? s.rssi_dbm + " dBm" : "-"}</td><td>${fmt(s.temp_c, 1, "°C")}</td>
        <td>${s.msg_type === "event" ? '<span class="tag s-open">événement</span>' : s.msg_type ? "normal" : "-"}</td>
        <td class="small">${fmtTs(s.last_seen)} ${s.source === "iotda" ? "· IoTDA" : s.source === "api" ? "· API" : ""}</td></tr>`).join("")}</tbody></table></div>
      <p class="small muted">* valeur extrême depuis le début de l'événement (historique gardé dans le cache DCS). Les autres colonnes : dernière mesure.</p>
      ${c.stations.every(s => s.vibration == null) ? '<p class="small muted">Vibration, chute de pression, batterie et température arrivent avec les messages IoTDA des stations (replay : option <code>--iotda</code>).</p>' : ""}
    </section>

    <div class="zgrid">
      <section><h3>Ce que dit l'IA <small>classification</small></h3>
        ${probs.map(([k, v]) => `<div class="pb"><span>${CLS[k] || k}</span><i><b style="width:${(v * 100).toFixed(0)}%"></b></i><em>${(v * 100).toFixed(0)} %</em></div>`).join("")}
        <h3 class="mt">Localisation <small>tronçons candidats</small></h3>
        ${c.zone.map((z, i) => `<div class="cand"><b>n°${i + 1} · nœud ${esc(z.node)}</b> <span class="muted">${(z.score * 100).toFixed(0)} % · ~${z.est_size_m3h} m³/h</span>
          <div class="small muted">Conduites : ${z.pipes.map(p => `${esc(p.id)} (Ø${p.diameter_mm} mm, ${p.length_m} m)`).join(" · ")}</div></div>`).join("") || '<p class="muted small">Pas de localisation pour ce type d\'événement.</p>'}
        <p class="small muted">Premières 4 h : débit ${signed(c.flow.first_4h_change_pct, 1, "%")}, pression ${signed(c.flow.first_4h_pressure_change_m, 2, "m")}.</p>
      </section>
      <section><h3>Isolement</h3>
        ${c.isolation ? `<p>Fermer les vannes des conduites <b>${c.isolation.close_pipes.map(esc).join(", ")}</b>.</p>
          <p>${c.isolation.nodes_without_water.length} nœud(s) privé(s) d'eau, ≈ <b>${num(c.isolation.demand_cut_m3h)} m³/h</b> de demande coupée.</p>`
          : '<p class="muted small">Pas de plan d\'isolement pour cet événement.</p>'}
        <h3 class="mt">Interventions et notifications</h3>
        <ul class="plain small">${(a.work_orders || []).map(w => `<li>Ordre de travail n°${w.id} · ${esc(w.team)} · ${w.status === "done" ? "terminé" : w.status === "on_site" ? "sur place" : "assigné"}</li>`).join("")}
          ${c.notifications.map(n => `<li>${n.channel === "smn" ? "SMS / e-mail SMN" : "Notification (console locale)"} · ${fmtTs(n.at)} · ${esc(n.subject)}</li>`).join("")
          || (a.work_orders?.length ? "" : '<li class="muted">Aucune pour l\'instant.</li>')}</ul>
      </section>
    </div>

    <section><h3>Chaîne Huawei Cloud de cette alerte</h3>
      <div class="hwchain">${c.huawei.map(h => `<div class="hwstep ${h.cloud ? "on" : ""}"><div class="row"><b>${esc(h.short || h.name)}</b>
        <span class="tag ${h.cloud ? "hw-on" : ""}">${h.cloud ? "Huawei Cloud" : h.online ? "En ligne" : "Local"}</span></div>
        <div class="small">${esc(h.what)}</div><div class="small muted">${esc(h.detail)}</div></div>`).join('<i class="arr">→</i>')}</div>
    </section>

    <div class="zactions">
      ${a.status === "open" ? '<button data-za="confirm">Confirmer la fuite</button><button data-za="false">Fausse alerte</button>' : ""}
      ${c.isolation ? '<button data-za="valves">Préparer la manœuvre des vannes</button>' : ""}
      ${c.leak.node && ["open", "confirmed"].includes(a.status) ? '<button data-za="team" class="primary">Envoyer une équipe</button>' : ""}
      ${c.isolation ? '<button data-za="sms">Prévenir les habitants (SMS)</button>' : ""}
      <button data-za="ask">Expliquer (assistant)</button>
      <button data-za="map">Voir sur la carte</button>
    </div>`;

  const x = c.series.ts.map(t => t.slice(5, 16).replace("T", " "));
  const onset = c.series.onset.slice(5, 16).replace("T", " ");
  const onsetX = x.find(t => t >= onset);
  const mark = onsetX ? {symbol:"none", data:[{xAxis:onsetX}], lineStyle:{color:"#d63031", type:"solid", width:2},
    label:{formatter:"début", color:"#d63031", position:"insideStartTop"}} : undefined;
  chart("z-ch-flow").setOption({textStyle:{fontFamily:"Montserrat, system-ui"},
    grid:{left:50,right:45,top:30,bottom:26}, tooltip:{trigger:"axis"}, legend:{top:0, data:["Débit (m³/h)", "Score"]},
    xAxis:{type:"category", data:x, ...axisStyle}, yAxis:[{type:"value", scale:true, ...axisStyle}, {type:"value", ...axisStyle, splitLine:{show:false}}],
    series:[{name:"Débit (m³/h)", type:"line", smooth:true, showSymbol:false, data:c.series.flow_m3h, lineStyle:{color:BRAND.blue},
      itemStyle:{color:BRAND.blue}, areaStyle:area(BRAND.blue), markLine:mark},
      {name:"Score", type:"line", yAxisIndex:1, smooth:true, showSymbol:false, data:c.series.score, lineStyle:{color:"#d63031"}, itemStyle:{color:"#d63031"},
       markLine:{symbol:"none", data:[{yAxis:c.score.threshold}], lineStyle:{type:"dashed", color:"#d63031"}, label:{formatter:"seuil"}}}]}, true);
  const pn = Object.keys(c.series.pressures);
  chart("z-ch-p").setOption({textStyle:{fontFamily:"Montserrat, system-ui"}, color:[BRAND.deep, BRAND.blue, BRAND.cyan],
    grid:{left:45,right:15,top:30,bottom:26}, tooltip:{trigger:"axis"}, legend:{top:0, data:pn},
    xAxis:{type:"category", data:x, ...axisStyle}, yAxis:{type:"value", name:"m", scale:true, ...axisStyle},
    series:pn.map((n, i) => ({name:n, type:"line", smooth:true, showSymbol:false, data:c.series.pressures[n], markLine:i ? undefined : mark}))}, true);
  setTimeout(() => { charts["z-ch-flow"].resize(); charts["z-ch-p"].resize(); }, 60);

  $("z-body").querySelectorAll("button[data-za]").forEach(b => b.onclick = async () => {
    const k = b.dataset.za;
    if (k === "confirm") await post(`/api/alerts/${a.id}/feedback`, {verdict:"confirmed"});
    if (k === "false") await post(`/api/alerts/${a.id}/feedback`, {verdict:"false_alarm"});
    if (k === "team") { closeZone(); return openTeams(a); }
    if (k === "sms") { closeZone(); return openSms(a.id); }
    if (k === "valves") { closeZone(); go("valves"); $("v-alert").value = a.id; return lead && pickNode(lead.node); }
    if (k === "ask") { closeZone(); openChat(); return ask(`pourquoi l'alerte ${a.id} a-t-elle été levée ?`); }
    if (k === "map") { closeZone(); go("sup"); return lead && setTimeout(() => maps.sup.map.setView(pos[lead.node], 16), 60); }
    refresh(); openZone(a.id);
  });
}
function closeZone() { $("zone").classList.add("hidden"); zoneId = null; }
$("zone").onclick = (e) => { if (e.target.id === "zone") closeZone(); };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeZone(); closeIncident(); stopSiren(); closeModals(); } });

// ---------------------------------------------------------------- incident card: the agent verifies, proposes, acts after approval, follows up
const DECISION = {raise:"Escalader", hold:"Attendre", lower:"Abaisser"};
const EFFECT = {raise:"✔", ok:"✔", hold:"⚠", lower:"✖"};
const INC = {proposed:"Proposé", approved:"Approuvé", rejected:"Rejeté", reopened:"Rouvert", closed:"Clos"};
let incId = null;

function openIncident(a) {
  const inc = a.details.incident, p = inc.plan, open = ["proposed", "reopened"].includes(inc.status);
  incId = a.id;
  $("inc").classList.remove("hidden");
  $("i-head").className = "zone-head " + a.priority;
  $("i-head").innerHTML = `<svg class="ic big"><use href="#i-bell"/></svg>
    <div><div class="z-kicker">Agent SABIL · alerte n°${a.id} · ${INC[inc.status]}</div>
      <h2>${CLS[a.cls] || a.cls}${p.node ? ` · nœud ${esc(p.node)}` : ""}</h2></div>
    <button id="i-close" class="ghost">✕</button>`;
  $("i-close").onclick = closeIncident;
  $("i-body").innerHTML = `
    <section><h3>Vérifications</h3><ul class="plain checks">${inc.checks.map(c => `<li><span class="e ${c.effect}">${EFFECT[c.effect]}</span>
      <div><b>${esc(c.check)}</b> <span class="small">${esc(c.result)}</span></div></li>`).join("")}</ul>
      <p><span class="tag d-${inc.decision}">${DECISION[inc.decision]}</span> ${esc(inc.why)}</p></section>
    <section><h3>Plan proposé</h3>
      ${p.node ? `<p class="small">Fuite ~${num(p.size_m3h, 0)} m³/h au nœud <b>${esc(p.node)}</b> · fermer les conduites <b>${p.close_pipes.map(esc).join(", ")}</b></p>` : ""}
      <label class="fld">Ordre de travail<textarea id="i-text" ${open ? "" : "disabled"}>${esc(p.work_order_text)}</textarea></label>
      <p class="small muted">SMS à l'équipe : ${esc(p.sms)}</p></section>
    <section><h3>Suivi</h3><ul class="plain small">${inc.timeline.map(e => `<li>${fmtTs(e.at)} · ${esc(e.text)}</li>`).join("")}</ul></section>
    ${open ? `<div class="zactions"><button data-i="reject">Rejeter</button>
      <button data-i="edit" title="Envoyer l'ordre avec le texte modifié">Modifier</button>
      <button data-i="approve" class="primary">Approuver</button></div><p id="i-msg" class="small"></p>` : ""}`;
  $("i-body").querySelectorAll("button[data-i]").forEach(b => b.onclick = async () => {
    const body = {action:b.dataset.i, text:$("i-text").value};
    if (body.action === "reject") {
      body.reason = prompt("Motif du rejet ?");
      if (body.reason == null) return;
      body.false_alarm = confirm("Enregistrer comme fausse alerte ?");
    }
    const r = await post(`/api/alerts/${a.id}/incident`, body);
    if (r.detail) { $("i-msg").textContent = typeof r.detail === "string" ? r.detail : "Requête refusée."; return; }
    openIncident({...a, details:{...a.details, incident:r}});
    refresh();
  });
}
function closeIncident() { $("inc").classList.add("hidden"); incId = null; }
$("inc").onclick = (e) => { if (e.target.id === "inc") closeIncident(); };

// ---------------------------------------------------------------- field: team, mission, residents SMS
const MS = {assigned:"Assignée", en_route:"En route", on_site:"Sur place", done:"Terminée"};
const MS_ORDER = ["assigned", "en_route", "on_site", "done"];
const EV = {assigned:"Équipe envoyée", link_sms:"Lien de mission au technicien", en_route:"Départ", on_site:"Arrivée sur place",
  done:"Mission terminée", residents_sms:"SMS aux habitants"};
const km = (m) => m == null ? "-" : m >= 1000 ? num(m / 1000, 1) + " km" : int(m) + " m";
let missionId = null, missionTimer = null, missionEvery = 0, live = null, smsAlert = null;

function smsLine(sms, team) {
  if (!sms) return '<p class="small muted">-</p>';
  const text = sms.text ? `<div class="sms-bubble">${esc(sms.text)}</div>` : "";
  if (sms.reason === "no_phone") return `<div class="note warn">Aucun numéro pour ${esc(team.name)} : le SMS n'est pas parti.
    Ajoutez le numéro du chef d'équipe dans <code>data/teams.csv</code>, puis renvoyez une équipe.
    Pour tester : <a href="${esc(sms.url)}" target="_blank" rel="noopener">ouvrir la page du technicien</a>.</div>${text}`;
  if (sms.sent) return `<div class="note ok">SMS envoyé au ${esc(sms.to)} à ${fmtTs(sms.at).slice(11)} (Huawei Message &amp; SMS) :</div>${text}`;
  if (sms.reason === "local") return `<div class="note">SMS préparé pour le ${esc(sms.to)}. Il partira réellement quand
    Huawei Message &amp; SMS sera configuré (en local, il est écrit dans le terminal du serveur). Pour tester :
    <a href="${esc(sms.url)}" target="_blank" rel="noopener">ouvrir la page du technicien</a>.</div>${text}`;
  return `<div class="note warn">Échec de l'envoi du SMS au ${esc(sms.to)}. Vérifiez la configuration Message &amp; SMS.</div>${text}`;
}

function closeModals() {
  ["team-modal", "mission-modal", "sms-modal"].forEach(id => $(id).classList.add("hidden"));
  missionId = null; clearInterval(missionTimer);
}
document.querySelectorAll("[data-close]").forEach(b => b.onclick = () => { $(b.dataset.close).classList.add("hidden");
  if (b.dataset.close === "mission-modal") { missionId = null; clearInterval(missionTimer); } });
["team-modal", "mission-modal", "sms-modal"].forEach(id => $(id).addEventListener("click", e => {
  if (e.target.id === id) { $(id).classList.add("hidden"); if (id === "mission-modal") { missionId = null; clearInterval(missionTimer); } } }));

// 1. choose the team
async function openTeams(a) {
  const lead = (a.details.candidates || [])[0];
  $("tm-kicker").textContent = `Alerte n°${a.id} · ${CLS[a.cls] || a.cls} · nœud ${lead?.node || "-"}`;
  $("team-modal").classList.remove("hidden");
  $("tm-body").innerHTML = '<p class="muted">Chargement des équipes…</p>';
  const teams = await get(`/api/teams?alert_id=${a.id}`);
  $("tm-body").innerHTML = `<p class="small muted">Les équipes libres sont classées de la plus proche à la plus éloignée de la fuite.
    Le lien de mission est envoyé automatiquement par SMS au numéro du chef d'équipe.</p>
    <div class="teams">${teams.map((t, i) => `<div class="team ${t.busy ? "busy" : ""}">
      <div class="row"><b>${esc(t.name)}</b>${t.busy ? `<span class="tag s-open">En mission (OT n°${t.work_order_id} · ${MS[t.mission_status]})</span>`
        : i === 0 ? '<span class="tag s-resolved">Disponible · la plus proche</span>' : '<span class="tag s-resolved">Disponible</span>'}</div>
      <div class="small">${esc(t.leader || "-")} · ${esc(t.vehicle || "")}</div>
      <div class="small ${t.phone ? "" : "warn-txt"}">📱 ${t.phone ? esc(t.phone) : "pas de numéro : le lien de mission ne pourra pas partir par SMS"}</div>
      <div class="small muted">Base : ${esc(t.base_label || "-")}</div>
      <div class="tdist"><b>${km(t.distance_m)}</b><span>≈ ${t.eta_min ?? "-"} min</span></div>
      <button data-team-id="${t.id}" class="${t.busy ? "" : "primary"}" ${t.busy ? "disabled" : ""}>Envoyer cette équipe</button></div>`).join("")}</div>`;
  $("tm-body").querySelectorAll("button[data-team-id]").forEach(b => b.onclick = async () => {
    b.disabled = true; b.textContent = "Envoi…";
    const wo = await post("/api/missions", {alert_id:a.id, team_id:+b.dataset.teamId});
    $("team-modal").classList.add("hidden");
    refresh();
    openMission(wo.id);
  });
}

// 2. follow the mission on Google Maps until the team is on site, then "mission done"
async function openMission(id) {
  missionId = id; missionEvery = 0;
  $("mission-modal").classList.remove("hidden");
  if (live) live.destroy();
  live = new LiveMission($("ms-live"));
  await loadMission();
  clearInterval(missionTimer); missionTimer = setInterval(loadMission, 5000);
}

async function loadMission() {
  if (!missionId) return;
  const m = await get(`/api/missions/${missionId}`);
  const w = m.work_order, st = w.status, k = MS_ORDER.indexOf(st), a = m.alert;
  $("ms-head").className = "zone-head " + (st === "done" ? "ok" : a?.priority || "");
  $("ms-head").innerHTML = `<svg class="ic big"><use href="#i-wrench"/></svg><div><div class="z-kicker">Ordre de travail n°${w.id} · alerte n°${w.alert_id}
    · ${CLS[a?.cls] || ""}</div><h2>${esc(m.team.name)} → nœud ${esc(m.leak?.node || "-")}</h2>
    <div class="small">${MS[st]}${m.position ? " · dernière position GPS " + fmtTs(m.position.at) : " · en attente du GPS du technicien"}</div></div>
    <button class="ghost" id="ms-close">✕</button>`;
  $("ms-close").onclick = () => { $("mission-modal").classList.add("hidden"); missionId = null; clearInterval(missionTimer); };
  live.update(m);                      // the vehicle moves along the road, the road left to drive shrinks
  const every = st === "en_route" ? 1000 : 5000;
  if (every !== missionEvery) { missionEvery = every; clearInterval(missionTimer); missionTimer = setInterval(loadMission, every); }
  $("ms-gdir").href = m.google.directions || "#";
  $("ms-maphint").textContent = m.road?.source === "osrm" ? "Itinéraire routier (OpenStreetMap / OSRM)" : "Itinéraire le long du réseau";
  const lastSms = m.notices[0];
  $("ms-side").innerHTML = `
    <div class="steps">${MS_ORDER.map((s, i) => `<div class="${i < k ? "done" : i === k ? "on" : ""}">${MS[s]}</div>`).join("")}</div>
    ${st === "assigned" ? '<div class="note">En attente : le technicien doit appuyer sur « Démarrer la mission » sur son téléphone.</div>' : ""}
    ${st === "on_site" ? '<div class="note ok">L\'équipe est sur place. Cliquez « Mission terminée » quand la réparation est faite.</div>' : ""}
    ${st !== "done" && st !== "on_site" ? `<div class="note">Arrivée détectée automatiquement à moins de ${m.arrive_m} m de la fuite.</div>` : ""}
    <div class="ms-actions">
      ${st === "on_site" ? '<button class="primary big" data-ms="done">✔ Mission terminée</button>' : ""}
      ${["assigned", "en_route"].includes(st) ? '<button data-ms="on_site">Marquer l\'équipe sur place</button>' : ""}
      ${st !== "done" ? `<button data-ms="sms">${lastSms ? "Renvoyer un SMS aux habitants" : "Prévenir les habitants (SMS)"}</button>` : ""}
    </div>
    ${lastSms ? `<div class="note">SMS envoyé à ${lastSms.recipients} habitant(s) le ${fmtTs(lastSms.sent_at)} (${lastSms.channel === "msgsms" ? "Huawei Message & SMS" : "mode local"}).</div>` : ""}
    <h3>Lien de mission du technicien</h3>
    ${smsLine(m.link_sms, m.team)}
    <h3>Équipe</h3>
    <p class="small">${esc(m.team.leader || "-")}${m.team.phone ? ` · <a href="tel:${esc(m.team.phone)}">${esc(m.team.phone)}</a>` : ""} · ${esc(m.team.vehicle || "")}</p>
    <h3>Historique</h3>
    <ul class="plain small timeline">${m.events.map(e => `<li><b>${fmtTs(e.at).slice(11)}</b> ${EV[e.kind] || e.kind}${e.note ? " · " + esc(e.note) : ""}</li>`).join("")}</ul>`;
  $("ms-side").querySelectorAll("button[data-ms]").forEach(b => b.onclick = async () => {
    const v = b.dataset.ms;
    if (v === "sms") return openSms(w.alert_id, w.id);
    if (v === "done" && !confirm("Confirmer que la fuite est réparée et que la mission est terminée ?")) return;
    await post(`/api/missions/${w.id}/operator-status`, {status:v});
    refresh(); loadMission();
  });
}
function haversine(a, b) {
  const r = Math.PI / 180, dLa = (b[0] - a[0]) * r, dLo = (b[1] - a[1]) * r;
  const h = Math.sin(dLa / 2) ** 2 + Math.cos(a[0] * r) * Math.cos(b[0] * r) * Math.sin(dLo / 2) ** 2;
  return 2 * 6371000 * Math.asin(Math.sqrt(h));
}

// 3. SMS to the residents of the zone (Arabic / English)
const segs = (t) => { const uni = /[^\x00-\x7F]/.test(t); const n = t.length, one = uni ? 70 : 160, part = uni ? 67 : 153;
  return n <= one ? 1 : Math.ceil(n / part); };

async function openSms(alertId, woId = null) {
  smsAlert = {alertId, woId};
  $("sms-modal").classList.remove("hidden");
  const d = await smsComposer($("sm-body"), alertId, woId);
  $("sm-kicker").textContent = `Alerte n°${alertId} · ${CLS[d.alert.cls] || d.alert.cls}`;
}

// the SMS composer, shown in the mission window and in the "SMS habitants · Huawei" tab
async function smsComposer(box, alertId, woId = null, hours = 4, start = null) {
  const q = (sel) => box.querySelector(sel);
  box.innerHTML = '<p class="muted">Calcul de la zone…</p>';
  const d = await get(`/api/alerts/${alertId}/residents?hours=${hours}${start ? "&start=" + encodeURIComponent(start) : ""}`);
  const viaHw = d.channel === "msgsms";
  box.innerHTML = `
    <div class="zks">
      <div class="zk"><b>${d.nodes.length}</b><span>nœud(s) dans la zone coupée</span></div>
      <div class="zk red"><b>${d.residents}</b><span>habitant(s) à prévenir</span></div>
      <div class="zk"><b>${d.by_lang.ar} / ${d.by_lang.en} / ${d.by_lang.both}</b><span>arabe / anglais / les deux</span></div>
      <div class="zk"><b>${num(d.isolation?.demand_cut_m3h ?? 0, 1)}</b><span>m³/h coupés pendant les travaux</span></div></div>
    ${d.residents ? "" : `<div class="note warn">Aucun habitant enregistré pour cette zone (nœuds ${d.nodes.map(esc).join(", ")}).
      Ajoutez les numéros dans <code>${esc(d.file)}</code> côté serveur (une ligne <code>nœud,téléphone,langue,nom</code>).</div>`}
    <div class="sm-params"><label class="fld">Début de la coupure<input class="sm-start" value="${esc(d.start)}"></label>
      <label class="fld">Durée (heures)<input class="sm-hours" type="number" min="0.5" step="0.5" value="${d.hours}"></label>
      <button data-sm="regen">Mettre à jour le texte</button></div>
    <label class="fld">Message en arabe <span class="sm-c-ar muted"></span><textarea class="sm-ar" dir="rtl" rows="5">${esc(d.text_ar)}</textarea></label>
    <label class="fld">Message en anglais <span class="sm-c-en muted"></span><textarea class="sm-en" rows="5">${esc(d.text_en)}</textarea></label>
    <div class="zactions"><span class="muted small sm-res"></span>
      <button data-sm="send" class="primary hw-send" ${d.residents ? "" : "disabled"}>
        <svg class="ic"><use href="#i-sms"/></svg>Envoyer le SMS à ${d.residents} habitant(s) via Huawei Cloud</button></div>
    ${viaHw ? "" : '<p class="small muted right">Huawei Cloud Message &amp; SMS n\'est pas encore configuré : les SMS sont préparés et écrits dans le terminal du serveur.</p>'}`;
  const count = () => { q(".sm-c-ar").textContent = `· ${q(".sm-ar").value.length} caractères, ${segs(q(".sm-ar").value)} SMS`;
    q(".sm-c-en").textContent = `· ${q(".sm-en").value.length} caractères, ${segs(q(".sm-en").value)} SMS`; };
  q(".sm-ar").oninput = q(".sm-en").oninput = count; count();
  box.querySelectorAll("button[data-sm]").forEach(b => b.onclick = async () => {
    const v = b.dataset.sm;
    if (v === "regen") return smsComposer(box, alertId, woId, +q(".sm-hours").value || 4, q(".sm-start").value);
    if (v === "send") {
      if (!confirm(`Envoyer ce SMS à ${d.residents} habitant(s) de la zone ?`)) return;
      b.disabled = true; b.textContent = "Envoi…";
      const r = await post(`/api/alerts/${alertId}/residents/notify`, {text_ar:q(".sm-ar").value, text_en:q(".sm-en").value, work_order_id:woId});
      q(".sm-res").textContent = r.channel === "msgsms" ? `${r.sent} SMS envoyé(s) sur ${r.recipients} par Huawei Cloud Message & SMS`
        : `${r.recipients} SMS préparé(s) · mode local : écrits dans le terminal du serveur`;
      b.textContent = "Envoyé ✓";
      if (missionId) loadMission();
      if (tab === "residents") loadResidentsTab();
    }
  });
  return d;
}

// ---------------------------------------------------------------- tab "Équipes"
let teamSel = null;
const openLeaks = () => lastAlerts.filter(a => LEAKS.includes(a.cls) && ["open", "confirmed"].includes(a.status));

async function loadTeamsTab() {
  if (tab !== "teams") return;
  const [teams, wos] = await Promise.all([get("/api/teams"), get("/api/workorders")]);
  if (!teams.length) return;
  if (!teams.some(t => t.id === teamSel)) teamSel = teams[0].id;
  $("team-seg").innerHTML = teams.map(t => `<button data-t="${t.id}" class="${t.id === teamSel ? "on" : ""}">
    <i class="dot ${t.busy ? "busy" : "free"}"></i>${esc(t.name)}</button>`).join("");
  $("team-seg").querySelectorAll("button").forEach(b => b.onclick = () => { teamSel = +b.dataset.t; loadTeamsTab(); });
  const t = teams.find(x => x.id === teamSel);
  const busyAlerts = new Set(wos.filter(w => w.status !== "done").map(w => w.alert_id));
  const todo = openLeaks().filter(a => !busyAlerts.has(a.id));
  const cur = t.busy ? wos.find(w => w.id === t.work_order_id) : null;
  const from = [t.base_lat, t.base_lon];
  const dist = (a) => { const n = (a.details.candidates || [])[0]?.node; return n && pos[n] ? haversine(from, pos[n]) : null; };
  const done = wos.filter(w => w.team === t.name && w.status === "done").slice(0, 5);
  $("team-page").innerHTML = `
    <div class="tp-grid">
      <div class="tp-info">
        <h3>${esc(t.name)}</h3>
        <span class="tag ${t.busy ? "s-open" : "s-resolved"}">${t.busy ? "En mission" : "Disponible"}</span>
        <dl><dt>Chef d'équipe</dt><dd>${esc(t.leader || "-")}</dd>
          <dt>Téléphone</dt><dd>${t.phone ? esc(t.phone) : '<span class="warn-txt">aucun (data/teams.csv)</span>'}</dd>
          <dt>Véhicule</dt><dd>${esc(t.vehicle || "-")}</dd><dt>Base</dt><dd>${esc(t.base_label || "-")}</dd></dl>
        ${done.length ? `<h3 class="mt">Dernières missions</h3><ul class="plain small">${done.map(w =>
          `<li>OT n°${w.id} · ${CLS[w.alert?.cls] || ""} · ${fmtTs(w.created_at)} <a href="#" data-follow="${w.id}">voir</a></li>`).join("")}</ul>` : ""}
      </div>
      <div class="tp-missions">
        ${cur ? `<h3>Mission en cours</h3><div class="mcard cur ${cur.alert?.priority || ""}">
          <div class="row"><b>${CLS[cur.alert?.cls] || "Intervention"} · OT n°${cur.id}</b><span class="tag">${MS[cur.status]}</span></div>
          <p class="small muted">${esc(cur.instructions)}</p>
          <button class="primary" data-follow="${cur.id}">Suivre la mission</button></div>` : ""}
        <h3>Missions à assigner</h3>
        ${todo.length ? todo.map(a => { const lead = (a.details.candidates || [])[0]; const dm = dist(a);
          return `<div class="mcard ${a.priority}">
          <div class="row"><b>💧 ${CLS[a.cls]} · nœud ${esc(lead?.node || "-")} <span class="muted">#${a.id}</span></b>
            <span class="tag s-${a.status}">${STATUS[a.status]}</span></div>
          <div class="small muted">Détectée le ${fmtTs(a.opened_at)} · ~${lead?.est_size_m3h ?? "-"} m³/h</div>
          <div class="mrow"><div><span>DISTANCE</span><b>${km(dm)}</b></div><div><span>TEMPS ESTIMÉ</span><b>${dm == null ? "-" : "≈ " + Math.max(1, Math.round(dm / 1000 / 30 * 60)) + " min"}</b></div></div>
          <button class="go" data-go="${a.id}" ${t.busy ? "disabled" : ""}>↑ Envoyer ${esc(t.name)}</button>
          <button data-fa="${a.id}">Fausse alerte</button></div>`; }).join("")
          : '<p class="muted small">Aucune fuite en attente d\'une équipe.</p>'}
        ${t.busy && todo.length ? '<p class="small muted">Cette équipe est déjà en mission : choisissez une équipe disponible.</p>' : ""}
      </div>
    </div>`;
  $("team-page").querySelectorAll("[data-follow]").forEach(b => b.onclick = (e) => { e.preventDefault(); openMission(+b.dataset.follow); });
  $("team-page").querySelectorAll("button[data-go]").forEach(b => b.onclick = async () => {
    b.disabled = true; b.textContent = "Envoi…";
    const wo = await post("/api/missions", {alert_id:+b.dataset.go, team_id:t.id});
    await refresh(); openMission(wo.id);
  });
  $("team-page").querySelectorAll("button[data-fa]").forEach(b => b.onclick = async () => {
    if (!confirm("Marquer cette alerte comme fausse alerte ?")) return;
    await post(`/api/alerts/${b.dataset.fa}/feedback`, {verdict:"false_alarm"}); refresh();
  });
}

// ---------------------------------------------------------------- tab "SMS habitants · Huawei"
let rsAlert = null;
async function loadResidentsTab() {
  if (tab !== "residents") return;
  const [sum, hist] = await Promise.all([get("/api/residents/summary"), get("/api/residents/notices")]);
  const hw = sum.channel === "msgsms";
  $("rs-status").innerHTML = `<span class="tag ${hw ? "hw-on" : ""}">${hw ? "Huawei Cloud Message & SMS : actif" : "Huawei Cloud Message & SMS : non configuré (mode local)"}</span>
    <span class="small muted">${sum.total} habitant(s) enregistré(s) dans <code>${esc(sum.file)}</code></span>`;
  const leaks = openLeaks();
  const opts = leaks.map(a => `<option value="${a.id}">Alerte n°${a.id} · ${CLS[a.cls]} · nœud ${esc((a.details.candidates || [])[0]?.node || "-")} · ${fmtTs(a.opened_at)}</option>`).join("");
  const sel = $("rs-alert");
  const keep = sel.value;
  if (sel.dataset.opts !== opts) { sel.innerHTML = '<option value="">-- choisir la fuite / la zone --</option>' + opts; sel.dataset.opts = opts; sel.value = keep; }
  if (!leaks.length) $("rs-body").innerHTML = '<p class="muted">Aucune fuite en cours : pas de coupure d\'eau à annoncer.</p>';
  else if (!sel.value && !rsAlert) $("rs-body").innerHTML = '<p class="muted">Choisissez la fuite : SABIL calcule la zone qui sera privée d\'eau et prépare le message en arabe et en anglais.</p>';
  $("rs-hist").innerHTML = hist.length ? hist.map(n => `<li><div class="row"><b>Alerte n°${n.alert_id} · ${CLS[n.alert?.cls] || ""}</b>
      <span class="small muted">${fmtTs(n.sent_at)}</span></div>
    <div class="small">${n.recipients} habitant(s) · ${n.channel === "msgsms" ? `${n.sent} envoyé(s) par Huawei Cloud` : "mode local (non envoyé)"}</div>
    <div class="small muted rtl">${esc(n.text_ar.slice(0, 110))}…</div></li>`).join("") : '<li class="muted">Aucun SMS envoyé pour l\'instant.</li>';
}
$("rs-alert").onchange = (e) => { rsAlert = e.target.value ? +e.target.value : null; if (rsAlert) smsComposer($("rs-body"), rsAlert); else loadResidentsTab(); };

// ---------------------------------------------------------------- refresh loop
async function refresh() {
  try {
    await Promise.all([loadKpis(), loadAlerts(), loadCharts(), loadStations(), loadWorkOrders(), loadNotifications(), loadSystem()]);
    await Promise.all([loadTeamsTab(), loadResidentsTab()]);
    if (drawerNode) openStation(drawerNode);
    $("live").className = "live ok"; $("live").title = "Connecté à l'API";
  } catch (e) { $("live").className = "live ko"; $("live").title = "API injoignable : " + e.message; }
}
setInterval(() => $("clock").textContent = new Date().toLocaleString("fr-FR"), 1000);
window.addEventListener("resize", () => Object.values(charts).forEach(c => c.resize()));
initMaps().then(() => { renderPlan(); refresh(); connectStream(); }); setInterval(refresh, REFRESH_MS);
setSirenBtn();
// browsers only allow sound after a user gesture: unlock audio on the first click anywhere
document.addEventListener("click", () => { if (sirenOn) { audio = audio || new (window.AudioContext || window.webkitAudioContext)(); audio.resume(); } }, {once:true});
if (window.Notification && Notification.permission === "default") $("siren-btn").addEventListener("click", () => Notification.requestPermission(), {once:true});
say("bot", "Bonjour, je suis l'assistant SABIL. Posez-moi une question sur le réseau, une alerte ou les vannes à fermer.");
