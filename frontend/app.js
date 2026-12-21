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
  const map = L.map(el, {zoomControl:true, attributionControl:true});
  // OpenStreetMap tiles, washed out in CSS (.tiles-soft) to match the SABIL colours; no API key needed
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    {maxZoom:19, className:"tiles-soft", attribution:"© OpenStreetMap"}).addTo(map);
  net.pipes.forEach(p => L.polyline([pos[p.from], pos[p.to]], {color:BRAND.deep, weight:1.5 + p.diameter_mm / 200, opacity:.55})
    .bindTooltip(`Conduite ${p.id} · Ø${p.diameter_mm} mm · ${p.length_m} m`).addTo(map));
  net.nodes.forEach(n => {
    if (n.type === "Reservoir") L.marker(pos[n.id], {icon:L.divIcon({className:"res-pin", html:"<span>R</span>", iconSize:[26, 26]})})
      .bindTooltip("Réservoir + compteur d'entrée").addTo(map);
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
  nodeIds = net.nodes.filter(n => n.type !== "Reservoir").map(n => n.id);
  maps.sup = baseMap("map");
  maps.valves = baseMap("vmap");
  for (const [k, m] of Object.entries(maps)) net.nodes.filter(n => n.type !== "Reservoir" && !n.station).forEach(n =>
    L.circleMarker(pos[n.id], {radius:3.5, color:BRAND.deep, fillColor:"#fff", fillOpacity:1, weight:1.5})
      .bindTooltip(`Nœud ${n.id}`).on("click", () => { if (k === "valves") pickNode(n.id); else showIsolation(n.id); }).addTo(m.nodes));
  net.stations.forEach(s => {
    stMarkers[s] = L.marker(pos[s], {icon:dropIcon(BRAND.sky), zIndexOffset:500})
      .bindTooltip(`Station AQ-${s}`).on("click", () => openStation(s)).addTo(maps.sup.map);
    L.marker(pos[s], {icon:dropIcon(BRAND.sky, "", 22), zIndexOffset:500}).bindTooltip(`Station AQ-${s}`)
      .on("click", () => pickNode(s)).addTo(maps.valves.map);
  });
  $("v-node").innerHTML = '<option value="">-- choisir --</option>' + nodeIds.map(n => `<option>${esc(n)}</option>`).join("");
  $("clear-iso").onclick = () => clearIso(maps.sup);
}

function drawCandidates(m, a) {
  m.cands.clearLayers();
  (a?.details.candidates || []).forEach((c, i) => L.circle(pos[c.node], {radius:170 - i * 40, color:PRIO_COL[a.priority] || "#d63031",
    weight:2, fillOpacity:.22 - i * .06}).bindTooltip(`n°${i + 1} · nœud ${c.node} · ${(c.score * 100).toFixed(0)} % · ~${c.est_size_m3h} m³/h`)
    .on("click", () => m === maps.valves ? pickNode(c.node) : showIsolation(c.node)).addTo(m.cands));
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
async function loadAlerts() {
  const alerts = await get(`/api/alerts?limit=30${alertFilter ? "&status=" + alertFilter : ""}`);
  if (!alertFilter) { lastAlerts = alerts; fillAlertSelect(alerts); }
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
      ${cands ? "· zone : nœuds " + esc(cands) : ""}${a.details.faulty_sensor ? " · station AQ-" + esc(a.details.faulty_sensor) : ""}</div>
      <div class="actions">
        <button data-v="confirmed">Confirmer</button><button data-v="false_alarm">Fausse alerte</button>
        <button data-v="resolved">Résolue</button>
        ${lead ? `<button data-iso="${esc(lead.node)}" class="primary">Isoler</button>` : ""}<button data-ask="1">Expliquer</button></div>`;
    li.onclick = (e) => {
      const b = e.target.closest("button");
      if (b?.dataset.v) return post(`/api/alerts/${a.id}/feedback`, {verdict:b.dataset.v}).then(refresh);
      if (b?.dataset.iso) { drawCandidates(maps.sup, a); return showIsolation(b.dataset.iso); }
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
  const names = Object.keys(s.pressures || {});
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
    m.setIcon(dropIcon(STATE_COL[stClass(s.state)]));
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
initMaps().then(() => { renderPlan(); refresh(); }); setInterval(refresh, REFRESH_MS);
say("bot", "Bonjour, je suis l'assistant SABIL. Posez-moi une question sur le réseau, une alerte ou les vannes à fermer.");
