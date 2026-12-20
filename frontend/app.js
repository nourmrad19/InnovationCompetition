// AquaLeak dashboard - plain JS, no build step. Talks to the FastAPI middleware.
const API = "";              // same origin; set to "http://<ecs-ip>:8000" if hosted elsewhere (e.g. OBS static site)
const DISTRICT = "D1";
const COLORS = {critical:"#c0392b",high:"#e67e22",medium:"#d4ac0d",info:"#2e86c1",maintenance:"#7d3c98",ignore:"#99a"};
let map, net, layerCands, chart, selected = null, history = [];

const get = (p) => fetch(API + p).then(r => r.json());
const post = (p, body) => fetch(API + p, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)}).then(r => r.json());
const label = (s) => s.replaceAll("_", " ");

async function initMap() {
  net = await get("/api/network");
  document.getElementById("district").textContent = net.district;
  document.getElementById("map-note").textContent = net.note;
  const pos = Object.fromEntries(net.nodes.map(n => [n.id, [n.lat, n.lon]]));
  map = L.map("map").setView(pos[net.stations[0]], 14);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {maxZoom:19, attribution:"© OpenStreetMap"}).addTo(map);
  net.pipes.forEach(p => L.polyline([pos[p.from], pos[p.to]], {color:"#0b6e99", weight:1 + p.diameter_mm / 250, opacity:.7})
    .bindTooltip(`Pipe ${p.id} · Ø${p.diameter_mm} mm · ${p.length_m} m`).addTo(map));
  net.nodes.forEach(n => {
    if (n.type === "Reservoir") L.rectangle([[n.lat - .0006, n.lon - .0008], [n.lat + .0006, n.lon + .0008]],
      {color:"#0d2a3a", fillColor:"#1e8449", fillOpacity:.9, weight:1}).bindTooltip("Reservoir + inlet flow meter").addTo(map);
    else L.circleMarker(pos[n.id], {radius: n.station ? 7 : 3, color: n.station ? "#0d2a3a" : "#0b6e99",
      fillColor: n.station ? "#4fc3f7" : "#0b6e99", fillOpacity: 1, weight: n.station ? 2 : 1})
      .bindTooltip(n.station ? `Station AQ-${n.id}` : `Node ${n.id}`).addTo(map);
  });
  map.fitBounds(Object.values(pos));
  layerCands = L.layerGroup().addTo(map);
}

function showCandidates(a) {
  layerCands.clearLayers();
  const pos = Object.fromEntries(net.nodes.map(n => [n.id, [n.lat, n.lon]]));
  (a.details.candidates || []).forEach((c, i) => L.circle(pos[c.node], {radius: 160 - i * 35, color: COLORS[a.priority] || "#c0392b",
    fillOpacity: .25 - i * .06}).bindTooltip(`#${i + 1} node ${c.node} · ${(c.score * 100).toFixed(0)} % · ~${c.est_size_m3h} m³/h`).addTo(layerCands));
}

async function loadKpis() {
  const k = await get("/api/kpis");
  const set = (id, v) => document.getElementById(id).textContent = v ?? "-";
  set("k-open", k.open_alerts); set("k-crit", k.critical_open); set("k-leaks", k.confirmed_leaks);
  set("k-fa", k.false_alarm_rate == null ? "-" : (k.false_alarm_rate * 100).toFixed(0) + " %");
  set("k-saved", k.water_saved_m3_estimate?.toLocaleString()); set("k-st", k.stations);
}

async function loadAlerts() {
  const alerts = await get("/api/alerts?limit=30");
  const ul = document.getElementById("alerts");
  ul.innerHTML = alerts.length ? "" : '<li class="muted">No alerts. The network behaves normally.</li>';
  alerts.forEach(a => {
    const li = document.createElement("li");
    li.className = a.priority + (selected === a.id ? " sel" : "");
    const cands = (a.details.candidates || []).map(c => c.node).join(", ");
    li.innerHTML = `<div class="row"><span class="t">#${a.id} ${label(a.cls)}</span><span class="tag">${a.status}</span></div>
      <div class="muted small">${a.priority} · ${(a.confidence * 100).toFixed(0)} % · ${a.opened_at.replace("T", " ").slice(0, 16)}
      ${cands ? "· zone: " + cands : ""}${a.details.faulty_sensor ? " · station AQ-" + a.details.faulty_sensor : ""}</div>
      <div class="actions">
        <button data-v="confirmed">Confirm</button><button data-v="false_alarm">False alarm</button>
        <button data-v="resolved">Resolved</button><button data-wo="1">Work order</button><button data-ask="1">Explain</button></div>`;
    li.onclick = (e) => {
      const b = e.target.closest("button");
      if (b?.dataset.v) return post(`/api/alerts/${a.id}/feedback`, {verdict: b.dataset.v}).then(refresh);
      if (b?.dataset.wo) return post("/api/workorders", {alert_id: a.id}).then(w => { say("bot", `Work order #${w.id}: ${w.instructions}`); refresh(); });
      if (b?.dataset.ask) return ask(`why was alert ${a.id} raised?`);
      selected = a.id; showCandidates(a); loadAlerts();
    };
    ul.appendChild(li);
  });
  if (selected == null && alerts[0]) { selected = alerts[0].id; showCandidates(alerts[0]); }
}

async function loadChart() {
  const s = await get(`/api/series/${DISTRICT}?last=96`);
  chart = chart || echarts.init(document.getElementById("chart"));
  chart.setOption({
    grid:{left:50,right:50,top:24,bottom:28}, tooltip:{trigger:"axis"}, legend:{data:["Inlet flow (m³/h)","Anomaly score"], top:0},
    xAxis:{type:"category", data:s.ts.map(t => t.slice(5, 16).replace("T", " "))},
    yAxis:[{type:"value", name:"m³/h", scale:true}, {type:"value", name:"score", splitLine:{show:false}}],
    series:[{name:"Inlet flow (m³/h)", type:"line", showSymbol:false, data:s.flow_m3h, lineStyle:{color:"#0b6e99"}},
      {name:"Anomaly score", type:"line", yAxisIndex:1, showSymbol:false, data:s.score, lineStyle:{color:"#c0392b"},
       markLine:{symbol:"none", data:[{yAxis:s.threshold, name:"alarm threshold"}], lineStyle:{type:"dashed", color:"#c0392b"}}}]
  });
}

function say(who, text, tools) {
  const d = document.createElement("div");
  d.className = "msg " + who;
  d.textContent = text;
  if (tools?.length) { const t = document.createElement("div"); t.className = "tools"; t.textContent = "tools: " + tools.map(x => x.tool).join(" → "); d.appendChild(t); }
  const box = document.getElementById("chat"); box.appendChild(d); box.scrollTop = box.scrollHeight;
}

async function ask(q) {
  say("me", q);
  const r = await post("/api/agent/chat", {message: q, history});
  history.push({role:"user", content:q}, {role:"assistant", content:r.reply});
  say("bot", r.reply + (r.mode === "offline" ? "" : ""), r.tool_calls);
  refresh();
}

document.getElementById("chat-form").onsubmit = (e) => { e.preventDefault(); const i = document.getElementById("chat-in"); if (i.value.trim()) ask(i.value.trim()); i.value = ""; };
const refresh = () => Promise.all([loadKpis(), loadAlerts(), loadChart()]);
setInterval(() => document.getElementById("clock").textContent = new Date().toLocaleString(), 1000);
initMap().then(refresh); setInterval(refresh, 10000);
say("bot", "Hello. Ask me about the network, an alert, or which valves to close.");
