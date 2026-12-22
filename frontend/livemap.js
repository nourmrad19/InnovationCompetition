// SABIL live mission map: the team's vehicle drives along the road to the leak, the road left to drive shrinks.
// Used by the dashboard mission window and by the technician's phone page. Needs Leaflet.
(function () {
  const BLUE = "#0186d0", DEEP = "#003470", RED = "#d63031";
  const fmtD = (m) => m == null ? "-" : m >= 1000 ? (m / 1000).toFixed(1).replace(".", ",") + " km" : Math.round(m) + " m";
  const rad = Math.PI / 180;
  const bearing = (a, b) => {
    const y = Math.sin((b[1] - a[1]) * rad) * Math.cos(b[0] * rad);
    const x = Math.cos(a[0] * rad) * Math.sin(b[0] * rad) - Math.sin(a[0] * rad) * Math.cos(b[0] * rad) * Math.cos((b[1] - a[1]) * rad);
    return Math.atan2(y, x) / rad;
  };
  const carIcon = (deg) => L.divIcon({className:"lm-car", iconSize:[44, 44], iconAnchor:[22, 22], html:
    `<div class="lm-car-in" style="transform:rotate(${deg}deg)"><svg viewBox="0 0 24 24" width="26" height="26">
      <path d="M12 2 19 20 12 16 5 20z" fill="#fff"/></svg></div>`});
  const leakIcon = L.divIcon({className:"lm-leak", iconSize:[34, 44], iconAnchor:[17, 42], html:
    `<span class="lm-pulse"></span><svg viewBox="0 0 24 30" width="34" height="42"><path d="M12 1.5C12 1.5 3 12 3 18a9 9 0 0 0 18 0C21 12 12 1.5 12 1.5z"
      fill="${RED}" stroke="#fff" stroke-width="2"/></svg>`});
  const baseIcon = L.divIcon({className:"lm-base", iconSize:[24, 24], html:"<span>B</span>"});

  window.LiveMission = function (el) {
    const map = L.map(el, {zoomControl:true, attributionControl:true, zoomSnap:0.25});
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {maxZoom:19, attribution:"© OpenStreetMap"}).addTo(map);
    const done = L.polyline([], {color:"#9aa7b4", weight:6, opacity:.55, dashArray:"2 9", lineCap:"round"}).addTo(map);
    const halo = L.polyline([], {color:"#fff", weight:10, opacity:.9, lineCap:"round"}).addTo(map);
    const left = L.polyline([], {color:BLUE, weight:6, opacity:.95, lineCap:"round"}).addTo(map);
    let car = null, leak = null, base = null, cur = null, anim = null, fitted = false, roadKey = "", pts = [], lastFit = 0;
    const chip = L.control({position:"topright"});
    chip.onAdd = () => { const d = L.DomUtil.create("div", "lm-chip"); d.innerHTML = "-"; return d; };
    chip.addTo(map);

    function draw(p, reached) {
      // road already driven (grey) and road left to drive (blue), split at the vehicle
      done.setLatLngs([...pts.slice(0, reached), p]);
      left.setLatLngs([p, ...pts.slice(reached)]);
      halo.setLatLngs(left.getLatLngs());
      car.setLatLng(p);
    }

    this.update = function (m) {
      if (!m.road || !m.leak) return;
      const key = m.road.pts.length + ":" + m.road.pts[0];
      if (key !== roadKey) {
        roadKey = key; pts = m.road.pts;
        leak = leak || L.marker([m.leak.lat, m.leak.lon], {icon:leakIcon, zIndexOffset:500}).bindTooltip("Fuite · nœud " + m.leak.node).addTo(map);
        base = base || L.marker(pts[0], {icon:baseIcon}).bindTooltip("Base de l'équipe").addTo(map);
      }
      const st = m.work_order.status;
      const target = st === "on_site" || st === "done" ? pts[pts.length - 1]
        : m.position && st === "en_route" ? [m.position.lat, m.position.lon] : pts[0];
      const reached = st === "on_site" || st === "done" ? pts.length : (st === "en_route" ? m.road.reached : 0);
      if (!car) { car = L.marker(target, {icon:carIcon(0), zIndexOffset:1000}).bindTooltip(m.team.name).addTo(map); cur = target; }
      // glide smoothly from the last position to the new one
      const from = cur || target, to = target, t0 = performance.now(), dur = 1100;
      if (from[0] !== to[0] || from[1] !== to[1]) car.setIcon(carIcon(bearing(from, to)));
      cancelAnimationFrame(anim);
      const step = (t) => {
        const k = Math.min(1, (t - t0) / dur);
        const p = [from[0] + (to[0] - from[0]) * k, from[1] + (to[1] - from[1]) * k];
        cur = p; draw(p, reached);
        if (k < 1) anim = requestAnimationFrame(step);
      };
      anim = requestAnimationFrame(step);
      chip.getContainer().innerHTML = st === "done" ? "✓ Mission terminée" : st === "on_site" ? "✓ Équipe sur place"
        : `<b>${fmtD(m.distance_m)}</b> · ≈ ${Math.max(1, m.eta_min || 1)} min` + (st === "assigned" ? " <span>(pas encore partie)</span>" : "");
      chip.getContainer().className = "lm-chip " + (st === "on_site" || st === "done" ? "ok" : "");
      const fit = () => { map.invalidateSize(); map.fitBounds(L.latLngBounds([...pts, [m.leak.lat, m.leak.lon]]), {padding:[50, 50]}); };
      if (!fitted) { fit(); setTimeout(fit, 250); fitted = true; }    // the window may still be opening
      else if (st === "en_route" && performance.now() - lastFit > 3000) {
        // keep the vehicle and the whole road left to drive in view: the map zooms in as the team gets closer
        lastFit = performance.now();
        map.fitBounds(L.latLngBounds([target, ...pts.slice(reached), [m.leak.lat, m.leak.lon]]), {padding:[60, 60], maxZoom:17, animate:true});
      }
    };
    this.resize = () => map.invalidateSize();
    this.destroy = () => { cancelAnimationFrame(anim); map.remove(); };
  };
})();
