// AquaLeak dashboard - plain JS, no build step. Talks to the FastAPI middleware.
// Same file locally and on Huawei Cloud (ECS); only the API's .env changes.
const API = "";              // same origin; set to "http://<ecs-ip>:8000" if hosted elsewhere (e.g. OBS static site)
const DISTRICT = "D1";
const REFRESH_MS = 5000;
const COLORS = {critical:"#c0392b",high:"#e67e22",medium:"#d4ac0d",info:"#2e86c1",maintenance:"#7d3c98",ignore:"#99a"};
const CLS = {burst:"Casse", growing_leak:"Fuite qui s'aggrave", background_leak:"Fuite de fond",
  unusual_consumption:"Consommation inhabituelle", operational_change:"Manœuvre vanne / pompe", sensor_fault:"Panne de capteur"};
const PRIO = {critical:"Critique", high:"Haute", medium:"Moyenne", info:"Information", maintenance:"Maintenance", ignore:"Ignorée"};
const STATUS = {open:"Ouverte", confirmed:"Confirmée", false_alarm:"Fausse alerte", resolved:"Résolue", closed:"Clôturée"};
const WO = {assigned:"Assigné", on_site:"Sur place", done:"Terminé"};
const ST = {ok:"OK", no_data:"Pas de données", stale:"Silencieuse", low_battery:"Batterie faible",
  weak_signal:"Signal faible", sensor_fault:"Capteur en panne"};
const stClass = (s) => s === "ok" ? "st-ok" : ["low_battery", "weak_signal"].includes(s) ? "st-warn" : "st-bad";

let map, net, pos, layerCands, layerIso, stMarkers = {}, charts = {}, selected = null, history = [], drawerNode = null;
let alertFilter = "";

const $ = (id) => document.getElementById(id);
const get = (p) => fetch(API + p).then(r => { if (!r.ok) throw new Error(p + " " + r.status); return r.json(); });
const send = (method, p, body) => fetch(API + p, {method, headers:{"Content-Type":"application/json"},
  body:JSON.stringify(body)}).then(r => r.json());
const post = (p, b) => send("POST", p, b);
const fmtTs = (t) => t ? t.replace("T", " ").slice(0, 16) : "-";
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const num = (v, d = 1) => v == null ? "-" : Number(v).toLocaleString("fr-FR", {maximumFractionDigits:d, minimumFractionDigits:d});

// ---------------------------------------------------------------- tabs
document.querySelectorAll(".tabs button").forEach(b => b.onclick = () => {
  document.querySelectorAll(".tabs button").forEach(x => x.classList.toggle("on", x === b));
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("on", t.id === "tab-" + b.dataset.tab));
  if (b.dataset.tab === "sup") { map.invalidateSize(); Object.values(charts).forEach(c => c.resize()); }
  refresh();
});

// ---------------------------------------------------------------- map
async function initMap() {
  net = await get("/api/network");
  $("district").textContent = net.district;
  $("map-note").textContent = "Réseau de démonstration : " + net.note;
  pos = Object.fromEntries(net.nodes.map(n => [n.id, [n.lat, n.lon]]));
  map = L.map("map").setView(pos[net.stations[0]], 14);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {maxZoom:19, attribution:"© OpenStreetMap"}).addTo(map);
  net.pipes.forEach(p => L.polyline([pos[p.from], pos[p.to]], {color:"#0b6e99", weight:1 + p.diameter_mm / 250, opacity:.7})
    .bindTooltip(`Conduite ${p.id} · Ø${p.diameter_mm} mm · ${p.length_m} m`).addTo(map));
  net.nodes.forEach(n => {
    if (n.type === "Reservoir") L.rectangle([[n.lat - .0006, n.lon - .0008], [n.lat + .0006, n.lon + .0008]],
      {color:"#0d2a3a", fillColor:"#1e8449", fillOpacity:.9, weight:1}).bindTooltip("Réservoir + compteur d'entrée").addTo(map);
    else if (!n.station) L.circleMarker(pos[n.id], {radius:3, color:"#0b6e99", fillColor:"#0b6e99", fillOpacity:1, weight:1})
      .bindTooltip(`Nœud ${n.id}`).on("click", () => showIsolation(n.id)).addTo(map);
  });
  layerCands = L.layerGroup().addTo(map);
  layerIso = L.layerGroup().addTo(map);
  net.stations.forEach(s => {
    stMarkers[s] = L.circleMarker(pos[s], {radius:8, color:"#0d2a3a", weight:2, fillColor:"#4fc3f7", fillOpacity:1})
      .bindTooltip(`Station AQ-${s}`).on("click", () => openStation(s)).addTo(map);
  });
  map.fitBounds(Object.values(pos));
  $("clear-iso").onclick = clearIsolation;
}

function showCandidates(a) {
  layerCands.clearLayers();
  (a.details.candidates || []).forEach((c, i) => L.circle(pos[c.node], {radius:160 - i * 35, color:COLORS[a.priority] || "#c0392b",
    fillOpacity:.25 - i * .06}).bindTooltip(`n°${i + 1} · nœud ${c.node} · ${(c.score * 100).toFixed(0)} % · ~${c.est_size_m3h} m³/h`)
    .on("click", () => showIsolation(c.node)).addTo(layerCands));
}

async function showIsolation(node) {
  const iso = await get(`/api/isolate/${node}`);
  layerIso.clearLayers();
  const byId = Object.fromEntries(net.pipes.map(p => [p.id, p]));
  iso.close_pipes.forEach(pid => { const p = byId[pid];
    if (p) L.polyline([pos[p.from], pos[p.to]], {color:"#c0392b", weight:7, opacity:.85, dashArray:"6 6"})
      .bindTooltip(`Fermer la conduite ${pid}`).addTo(layerIso); });
  iso.nodes_without_water.forEach(n => L.circleMarker(pos[n], {radius:5, color:"#555", fillColor:"#999", fillOpacity:.9, weight:1})
    .bindTooltip(`Nœud ${n} : sans eau pendant l'isolement`).addTo(layerIso));
  $("iso-box").innerHTML = `<b>Isoler le nœud ${esc(node)}</b> : fermer les conduites <b>${iso.close_pipes.map(esc).join(", ")}</b>.
    ${iso.nodes_without_water.length} nœud(s) privé(s) d'eau, demande coupée ≈ <b>${num(iso.demand_cut_m3h)} m³/h</b>.`;
  $("iso-box").classList.remove("hidden"); $("clear-iso").classList.remove("hidden");
}

function clearIsolation() {
  layerIso.clearLayers(); $("iso-box").classList.add("hidden"); $("clear-iso").classList.add("hidden");
}

// ---------------------------------------------------------------- KPIs & cloud chips
async function loadKpis() {
  const k = await get("/api/kpis");
  const set = (id, v) => $(id).textContent = v ?? "-";
  set("k-open", k.open_alerts); set("k-crit", k.critical_open); set("k-leaks", k.confirmed_leaks);
  set("k-fa", k.false_alarm_rate == null ? "-" : (k.false_alarm_rate * 100).toFixed(0) + " %");
  set("k-saved", k.water_saved_m3_estimate?.toLocaleString("fr-FR"));
}

async function loadSystem() {
  const s = await get("/api/system");
  $("cloud-chips").innerHTML = s.services.map(x =>
    `<span class="chip ${x.cloud ? "on" : ""}" title="${esc(x.role)} : ${esc(x.detail)}">${esc(x.short || x.name)}</span>`).join("");
  $("cloud-grid").innerHTML = s.services.map(x => `<div class="svc ${x.cloud ? "on" : ""}">
    <div class="row"><b>${esc(x.name)}</b><span class="tag ${x.cloud ? "green" : ""}">${x.cloud ? "Huawei Cloud" : "Local"}</span></div>
    <div class="small">${esc(x.role)}</div><div class="small muted">${esc(x.detail)}</div></div>`).join("");
}

// ---------------------------------------------------------------- alerts
async function loadAlerts() {
  const alerts = await get(`/api/alerts?limit=30${alertFilter ? "&status=" + alertFilter : ""}`);
  const ul = $("alerts");
  ul.innerHTML = alerts.length ? "" : '<li class="muted empty">Aucune alerte. Le réseau se comporte normalement.</li>';
  alerts.forEach(a => {
    const li = document.createElement("li");
    li.className = a.priority + (selected === a.id ? " sel" : "");
    const cands = (a.details.candidates || []).map(c => c.node).join(", ");
    const lead = (a.details.candidates || [])[0];
    li.innerHTML = `<div class="row"><span class="t">n°${a.id} · ${CLS[a.cls] || a.cls}</span><span class="tag s-${a.status}">${STATUS[a.status] || a.status}</span></div>
      <div class="muted small">${PRIO[a.priority] || a.priority} · confiance ${(a.confidence * 100).toFixed(0)} % · ${fmtTs(a.opened_at)}
      ${cands ? "· zone : nœuds " + esc(cands) : ""}${a.details.faulty_sensor ? " · station AQ-" + esc(a.details.faulty_sensor) : ""}</div>
      <div class="actions">
        <button data-v="confirmed">Confirmer</button><button data-v="false_alarm">Fausse alerte</button>
        <button data-v="resolved">Résolue</button><button data-wo="1">Ordre de travail</button>
        ${lead ? `<button data-iso="${esc(lead.node)}">Isoler</button>` : ""}<button data-ask="1">Expliquer</button></div>`;
    li.onclick = (e) => {
      const b = e.target.closest("button");
      if (b?.dataset.v) return post(`/api/alerts/${a.id}/feedback`, {verdict:b.dataset.v}).then(refresh);
      if (b?.dataset.wo) return post("/api/workorders", {alert_id:a.id}).then(w => {
        say("bot", `Ordre de travail n°${w.id} créé (${w.team}). ${w.instructions}`); refresh(); });
      if (b?.dataset.iso) { showCandidates(a); return showIsolation(b.dataset.iso); }
      if (b?.dataset.ask) return ask(`pourquoi l'alerte ${a.id} a-t-elle été levée ?`);
      selected = a.id; showCandidates(a); clearIsolation(); loadAlerts();
    };
    ul.appendChild(li);
  });
  if (selected == null && alerts[0]) { selected = alerts[0].id; showCandidates(alerts[0]); }
}
$("alert-filter").onchange = (e) => { alertFilter = e.target.value; loadAlerts(); };

// ---------------------------------------------------------------- charts
function chart(id) { return charts[id] = charts[id] || echarts.init($(id)); }

async function loadCharts() {
  const s = await get(`/api/series/${DISTRICT}?last=96`);
  const x = s.ts.map(t => t.slice(5, 16).replace("T", " "));
  chart("chart").setOption({
    grid:{left:50,right:50,top:28,bottom:28}, tooltip:{trigger:"axis"}, legend:{data:["Débit d'entrée (m³/h)","Score d'anomalie"], top:0},
    xAxis:{type:"category", data:x},
    yAxis:[{type:"value", name:"m³/h", scale:true}, {type:"value", name:"score", splitLine:{show:false}}],
    series:[{name:"Débit d'entrée (m³/h)", type:"line", showSymbol:false, data:s.flow_m3h, lineStyle:{color:"#0b6e99"}, itemStyle:{color:"#0b6e99"}},
      {name:"Score d'anomalie", type:"line", yAxisIndex:1, showSymbol:false, data:s.score, lineStyle:{color:"#c0392b"}, itemStyle:{color:"#c0392b"},
       markLine:{symbol:"none", data:[{yAxis:s.threshold, name:"seuil d'alarme"}], lineStyle:{type:"dashed", color:"#c0392b"},
         label:{formatter:"seuil"}}}]
  });
  const names = Object.keys(s.pressures || {});
  chart("chart-p").setOption({
    grid:{left:50,right:20,top:28,bottom:28}, tooltip:{trigger:"axis"}, legend:{top:0, data:names.map(n => "AQ-" + n)},
    xAxis:{type:"category", data:x}, yAxis:{type:"value", name:"m", scale:true},
    series:names.map(n => ({name:"AQ-" + n, type:"line", showSymbol:false, data:s.pressures[n]}))
  }, true);
}

// ---------------------------------------------------------------- stations
async function loadStations() {
  const st = await get("/api/stations");
  const okCount = st.filter(s => s.state === "ok").length;
  $("k-st").textContent = `${okCount} / ${st.length}`;
  st.forEach(s => {
    const m = stMarkers[s.node]; if (!m) return;
    const col = {"st-ok":"#27ae60", "st-warn":"#e67e22", "st-bad":"#c0392b"}[stClass(s.state)];
    m.setStyle({fillColor: s.state === "no_data" ? "#4fc3f7" : col});
    m.setTooltipContent(`Station AQ-${s.node} · ${ST[s.state]}${s.pressure_m != null ? " · " + num(s.pressure_m) + " m" : ""}`);
  });
  $("st-table").querySelector("tbody").innerHTML = st.map(s => `<tr data-node="${esc(s.node)}">
    <td><b>AQ-${esc(s.node)}</b></td><td><span class="badge ${stClass(s.state)}">${s.issues.length ? s.issues.map(i => ST[i]).join(", ") : "OK"}</span></td>
    <td>${num(s.pressure_m)}</td><td>${s.battery_v != null ? num(s.battery_v, 2) + " V" : "-"}</td>
    <td>${s.rssi_dbm != null ? s.rssi_dbm + " dBm" : "-"}</td><td>${s.temp_c != null ? num(s.temp_c) + " °C" : "-"}</td>
    <td>${fmtTs(s.last_seen)}</td><td>${s.source === "iotda" ? "IoTDA" : s.source === "api" ? "API" : "-"}</td></tr>`).join("");
  $("st-table").querySelectorAll("tbody tr").forEach(tr => tr.onclick = () => openStation(tr.dataset.node));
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
    grid:{left:45,right:15,top:28,bottom:28}, tooltip:{trigger:"axis"}, legend:{top:0, data:["Pression", "Profil normal"]},
    xAxis:{type:"category", data:x}, yAxis:{type:"value", name:"m", scale:true},
    series:[{name:"base", type:"line", data:lo, stack:"band", lineStyle:{opacity:0}, showSymbol:false, tooltip:{show:false}},
      {name:"Profil normal", type:"line", data:band, stack:"band", lineStyle:{opacity:0}, showSymbol:false,
       areaStyle:{color:"rgba(39,174,96,.18)"}, itemStyle:{color:"rgba(39,174,96,.5)"}},
      {name:"Pression", type:"line", data:s.pressure_m, showSymbol:false, lineStyle:{color:"#0b6e99", width:2}, itemStyle:{color:"#0b6e99"}}]
  }, true);
  setTimeout(() => charts["d-chart"].resize(), 50);
  $("d-stats").textContent = s.stats ? `Sur la période : min ${num(s.stats.min)} m · moyenne ${num(s.stats.mean)} m · max ${num(s.stats.max)} m.
    Bande verte : 10e-90e centile de la pression à la même heure.` : "Pas encore de mesures.";
  $("d-alerts").innerHTML = s.alerts.length ? s.alerts.map(a => `<li><b>n°${a.id}</b> ${CLS[a.cls] || a.cls} · ${STATUS[a.status] || a.status}
    · ${fmtTs(a.opened_at)}</li>`).join("") : '<li class="muted">Aucune alerte liée à cette station.</li>';
}
$("d-close").onclick = () => { $("drawer").classList.add("hidden"); drawerNode = null; };
$("d-locate").onclick = () => { document.querySelector('.tabs button[data-tab="sup"]').click();
  map.setView(pos[drawerNode], 16); stMarkers[drawerNode].openTooltip(); };

// ---------------------------------------------------------------- work orders & notifications
async function loadWorkOrders() {
  const wos = await get("/api/workorders");
  $("k-wo").textContent = wos.filter(w => w.status !== "done").length;
  $("wo-table").querySelector("tbody").innerHTML = wos.length ? wos.map(w => `<tr>
    <td>${w.id}</td><td>n°${w.alert_id} ${w.alert ? (CLS[w.alert.cls] || w.alert.cls) : ""}
      ${w.alert ? `<span class="tag p-${w.alert.priority}">${PRIO[w.alert.priority]}</span>` : ""}</td>
    <td>${esc(w.team)}</td><td>${fmtTs(w.created_at)}</td><td class="small">${esc(w.instructions)}</td>
    <td><span class="tag wo-${w.status}">${WO[w.status]}</span></td>
    <td class="actions">${w.status === "assigned" ? `<button data-id="${w.id}" data-s="on_site">Sur place</button>` : ""}
      ${w.status !== "done" ? `<button data-id="${w.id}" data-s="done">Terminé</button>` : ""}</td></tr>`).join("")
    : '<tr><td colspan="7" class="muted">Aucun ordre de travail. Créez-en un depuis une alerte.</td></tr>';
  $("wo-table").querySelectorAll("button[data-s]").forEach(b => b.onclick = () =>
    send("PATCH", `/api/workorders/${b.dataset.id}`, {status:b.dataset.s}).then(refresh));
}

async function loadNotifications() {
  const n = await get("/api/notifications");
  $("notif").innerHTML = n.length ? n.map(x => `<li><span class="tag p-${x.priority}">${PRIO[x.priority] || ""}</span>
    ${esc(x.subject)} <span class="muted small">· ${fmtTs(x.at)} · ${x.channel === "smn" ? "SMN" : "console (local)"}</span></li>`).join("")
    : '<li class="muted">Aucune notification envoyée.</li>';
}

// ---------------------------------------------------------------- assistant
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
  $("agent-mode").textContent = r.mode === "llm" ? "· ModelArts Studio (MaaS)" : "· mode hors ligne";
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
initMap().then(refresh); setInterval(refresh, REFRESH_MS);
say("bot", "Bonjour. Posez-moi une question sur le réseau, une alerte, ou les vannes à fermer.");
