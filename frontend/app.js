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
const TITLES = {sup:"Supervision", valves:"Vannes & isolement", stations:"Stations", wo:"Interventions", cloud:"Huawei Cloud"};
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
  $("page-title").textContent = TITLES[t];
  setTimeout(() => { Object.values(maps).forEach(m => m.map.invalidateSize()); Object.values(charts).forEach(c => c.resize());
    if (t === "valves" && !vPlan) maps.valves.fit(); }, 30);
  refresh();
}

// ---------------------------------------------------------------- maps
function baseMap(el) {
  const map = L.map(el, {zoomControl:true, attributionControl:true, renderer:L.canvas({tolerance:5})});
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
  $("district").textContent = net.district;
  $("map-note").textContent = net.note;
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
  const cands = a?.details.candidates || [];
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
  iso.close_pipes.forEach(pid => { const p = pipesById[pid]; if (!p) return;
    const done = closed?.has(pid);
    L.polyline([pos[p.from], pos[p.to]], {color:done ? BRAND.deep : "#d63031", weight:8, opacity:.85, dashArray:done ? null : "7 7"})
      .bindTooltip(`Vanne / conduite ${pid}${done ? " : fermée" : " : à fermer"}`).addTo(m.iso); });
  iso.nodes_without_water.forEach(n => L.circleMarker(pos[n], {radius:6, color:"#5b6b7a", fillColor:"#b8c3cc", fillOpacity:.95, weight:1.5})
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
  $("h-reasons").innerHTML = h.reasons.slice(0, 3).map(r => `<li>${esc(r)}</li>`).join("") || "<li>Aucun problème détecté</li>";
}

async function loadSystem() {
  const s = await get("/api/system");
  $("cloud-chips").innerHTML = s.services.map(x =>
    `<span class="chip ${x.cloud ? "on" : ""}" title="${esc(x.role)} : ${esc(x.detail)}">${esc(x.short || x.name)}</span>`).join("");
  const on = Object.fromEntries(s.services.map(x => [x.id, x.cloud]));
  document.querySelectorAll(".flow .hw").forEach(e => e.classList.toggle("on", !!on[e.dataset.svc]));
  $("cloud-grid").innerHTML = s.services.map(x => `<div class="svc ${x.cloud ? "on" : ""}">
    <div class="row"><b>${esc(x.name)}</b><span class="tag ${x.cloud ? "hw-on" : ""}">${x.cloud ? "Huawei Cloud" : "Local"}</span></div>
    <div class="small">${esc(x.role)}</div><div class="small muted">${esc(x.detail)}</div></div>`).join("");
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
        ${lead ? `<button data-iso="${esc(lead.node)}" class="primary">Isoler</button>` : ""}<button data-zone="1">Détails</button>
        <button data-ask="1">Expliquer</button>${a.details.incident ? '<button data-inc="1">Agent</button>' : ""}</div>`;
    li.onclick = (e) => {
      const b = e.target.closest("button");
      if (b?.dataset.v) return post(`/api/alerts/${a.id}/feedback`, {verdict:b.dataset.v}).then(refresh);
      if (b?.dataset.iso) { drawCandidates(maps.sup, a); return showIsolation(b.dataset.iso); }
      if (b?.dataset.zone) return openZone(a.id);
      if (b?.dataset.inc) return openIncident(a);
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
  for (const col of ["assigned", "on_site", "done"]) {
    const list = wos.filter(w => w.status === col);
    $("wo-" + col).innerHTML = list.length ? list.map(w => `<div class="woc ${w.alert?.priority || ""}">
      <div class="row"><b>OT n°${w.id}</b><span class="tag p-${w.alert?.priority}">${PRIO[w.alert?.priority] || ""}</span></div>
      <div class="small">${w.alert ? CLS[w.alert.cls] || w.alert.cls : ""} · alerte n°${w.alert_id}</div>
      <div class="small muted">${esc(w.team)} · ${fmtTs(w.created_at)}</div>
      <p class="small">${esc(w.instructions)}</p>
      <div class="actions">${col === "assigned" ? `<button data-id="${w.id}" data-s="on_site">Sur place →</button>` : ""}
        ${col !== "done" ? `<button data-id="${w.id}" data-s="done" class="primary">Terminé ✓</button>` : ""}</div></div>`).join("")
      : '<p class="muted small">-</p>';
  }
  document.querySelectorAll(".board button[data-s]").forEach(b => b.onclick = () =>
    send("PATCH", `/api/workorders/${b.dataset.id}`, {status:b.dataset.s}).then(refresh));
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
  $("agent-mode").textContent = r.mode === "llm" ? "ModelArts Studio (MaaS)" : "mode hors ligne";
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
$("siren-test").onclick = () => {
  if (!sirenOn) $("siren-btn").click();
  showAlarm({siren:"burst", why:"test", alert:{id:0, cls:"burst", priority:"critical", confidence:.9,
    opened_at:new Date().toISOString().slice(0, 19), details:{candidates:[{node:net?.stations[0] ?? "21", est_size_m3h:net && big() ? 25 : 450}]}}});
  $("alarm-title").textContent = "TEST DE LA SIRÈNE";
};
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
  ["alert", "incident"].forEach(t => es.addEventListener(t, e => { const ev = JSON.parse(e.data); lastSeq = ev.seq; onLiveEvent(ev); }));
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
        <span class="tag ${h.cloud ? "hw-on" : ""}">${h.cloud ? "Huawei Cloud" : "Local"}</span></div>
        <div class="small">${esc(h.what)}</div><div class="small muted">${esc(h.detail)}</div></div>`).join('<i class="arr">→</i>')}</div>
    </section>

    <div class="zactions">
      ${a.status === "open" ? '<button data-za="confirm">Confirmer la fuite</button><button data-za="false">Fausse alerte</button>' : ""}
      ${c.isolation ? '<button data-za="valves" class="primary">Préparer la manœuvre des vannes</button>' : ""}
      <button data-za="wo">Créer un ordre de travail</button>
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
    if (k === "wo") { const w = await post("/api/workorders", {alert_id:a.id}); b.textContent = `Ordre de travail n°${w.id} créé ✓`; b.disabled = true; refresh(); return; }
    if (k === "valves") { closeZone(); go("valves"); $("v-alert").value = a.id; return lead && pickNode(lead.node); }
    if (k === "ask") { closeZone(); openChat(); return ask(`pourquoi l'alerte ${a.id} a-t-elle été levée ?`); }
    if (k === "map") { closeZone(); go("sup"); return lead && setTimeout(() => maps.sup.map.setView(pos[lead.node], 16), 60); }
    refresh(); openZone(a.id);
  });
}
function closeZone() { $("zone").classList.add("hidden"); zoneId = null; }
$("zone").onclick = (e) => { if (e.target.id === "zone") closeZone(); };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeZone(); closeIncident(); stopSiren(); } });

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

// ---------------------------------------------------------------- refresh loop
async function refresh() {
  try {
    await Promise.all([loadKpis(), loadAlerts(), loadCharts(), loadStations(), loadWorkOrders(), loadNotifications(), loadSystem()]);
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
