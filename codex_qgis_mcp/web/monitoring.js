(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const fieldSelect = $("field-select");
  const indexSelect = $("index-select");
  const dateSelect = $("date-select");
  let fields = [];
  let points = [];
  let map;
  let vectorSource;
  let rasterLayer;
  let vectorLayer;

  async function api(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) {
      let detail = response.statusText;
      try { detail = (await response.json()).detail || detail; } catch (_) {}
      throw new Error(detail);
    }
    return response.json();
  }

  function formatDate(value) {
    if (!value) return "—";
    return new Intl.DateTimeFormat("uk-UA", {dateStyle: "medium", timeStyle: "short"}).format(new Date(value));
  }
  function formatNumber(value, digits) { return value == null ? "—" : Number(value).toFixed(digits == null ? 3 : digits); }

  function initMap(collection) {
    vectorSource = new ol.source.Vector({features: new ol.format.GeoJSON().readFeatures(collection, {featureProjection: "EPSG:3857"})});
    rasterLayer = new ol.layer.Image({opacity: 0.92});
    vectorLayer = new ol.layer.Vector({source: vectorSource, style: new ol.style.Style({stroke: new ol.style.Stroke({color: "#ffe176", width: 3}), fill: new ol.style.Fill({color: "rgba(55, 132, 83, .10)"})})});
    map = new ol.Map({
      target: "monitor-map",
      layers: [rasterLayer, vectorLayer],
      view: new ol.View({center: ol.proj.fromLonLat([31.2, 49.2]), zoom: 6})
    });
    if (vectorSource.getFeatures().length) map.getView().fit(vectorSource.getExtent(), {padding: [35, 35, 35, 35], maxZoom: 15});
    map.on("singleclick", function (event) {
      const hit = map.forEachFeatureAtPixel(event.pixel, (feature) => feature);
      if (hit) { fieldSelect.value = hit.get("field_id"); loadSeries(); }
    });
  }

  function drawSeries() {
    const canvas = $("series-chart");
    const ctx = canvas.getContext("2d");
    const width = canvas.clientWidth * devicePixelRatio;
    const height = canvas.clientHeight * devicePixelRatio;
    canvas.width = width; canvas.height = height;
    ctx.clearRect(0, 0, width, height);
    const pad = 44 * devicePixelRatio;
    ctx.strokeStyle = "#d9e4df"; ctx.lineWidth = 1;
    for (let i = 0; i < 5; i++) { const y = pad + i * (height - 2 * pad) / 4; ctx.beginPath(); ctx.moveTo(pad, y); ctx.lineTo(width - pad, y); ctx.stroke(); }
    if (!points.length) return;
    const values = points.map((p) => p.median).filter((v) => v != null);
    if (!values.length) return;
    const min = Math.min.apply(null, values.concat([-1]));
    const max = Math.max.apply(null, values.concat([1]));
    const xy = points.map((p, i) => ({x: pad + i * (width - 2 * pad) / Math.max(1, points.length - 1), y: height - pad - ((p.median - min) / (max - min)) * (height - 2 * pad)}));
    ctx.strokeStyle = "#43a76b"; ctx.lineWidth = 3 * devicePixelRatio; ctx.beginPath();
    xy.forEach((p, i) => i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)); ctx.stroke();
    xy.forEach((p) => { ctx.fillStyle = "#ffe176"; ctx.strokeStyle = "#173b2c"; ctx.lineWidth = 2 * devicePixelRatio; ctx.beginPath(); ctx.arc(p.x, p.y, 5 * devicePixelRatio, 0, Math.PI * 2); ctx.fill(); ctx.stroke(); });
  }

  function renderPoint() {
    const point = points[Number(dateSelect.value || 0)];
    if (!point) return;
    $("latest-date").textContent = formatDate(point.acquisition_time);
    $("cloud-kpi").textContent = point.cloud_percent == null ? "—" : formatNumber(point.cloud_percent, 1) + "%";
    $("valid-kpi").textContent = point.valid_percent == null ? "—" : formatNumber(point.valid_percent, 1) + "%";
    $("pixel-count").textContent = point.valid_pixels == null ? "Візуальний RGB-шар" : point.valid_pixels + " / " + point.total_pixels + " px";
    $("point-details").innerHTML = [
      ["Медіана", formatNumber(point.median)], ["Mean", formatNumber(point.mean)], ["p10 / p90", formatNumber(point.p10) + " / " + formatNumber(point.p90)],
      ["Min / max", formatNumber(point.minimum) + " / " + formatNumber(point.maximum)], ["Std", formatNumber(point.std)],
      ["Baseline", point.processing_baseline || "—"], ["Provider", point.provider], ["Scene", point.external_id]
    ].map((pair) => "<dt>" + pair[0] + "</dt><dd>" + pair[1] + "</dd>").join("");
    const link = $("geotiff-link");
    if (point.asset_id) { link.href = "/api/monitor/assets/" + point.asset_id; link.classList.remove("is-disabled"); } else { link.href = "#"; link.classList.add("is-disabled"); }
    updateRaster(point).catch((error) => { $("operation-log").textContent = error.message; });
  }

  async function updateRaster(point) {
    if (!rasterLayer || !point || !point.asset_id) { if (rasterLayer) rasterLayer.setSource(null); return; }
    const meta = await api("/api/monitor/assets/" + encodeURIComponent(point.asset_id) + "/preview-meta");
    const extent = ol.proj.transformExtent(meta.bounds_wgs84, "EPSG:4326", "EPSG:3857");
    rasterLayer.setSource(new ol.source.ImageStatic({
      url: meta.image_url + "&v=" + encodeURIComponent(meta.asset.sha256.slice(0, 12)),
      imageExtent: extent,
      projection: "EPSG:3857",
      interpolate: true
    }));
  }

  async function loadSeries() {
    if (!fieldSelect.value) return;
    const payload = await api("/api/monitor/series/" + encodeURIComponent(fieldSelect.value) + "?index=" + indexSelect.value);
    points = payload.points;
    $("series-label").textContent = payload.index;
    dateSelect.innerHTML = points.map((point, index) => "<option value=\"" + index + "\">" + formatDate(point.acquisition_time) + "</option>").join("");
    if (points.length) dateSelect.value = String(points.length - 1);
    renderPoint(); drawSeries();
  }

  async function refresh() {
    const [overview, collection, alertPayload] = await Promise.all([api("/api/monitor/overview"), api("/api/monitor/fields"), api("/api/monitor/alerts")]);
    $("mode-badge").textContent = overview.data_status;
    $("mode-badge").dataset.mode = overview.mode;
    $("field-count").textContent = overview.counts.fields + " полів";
    $("freshness").textContent = overview.latency_hours == null ? overview.latency_reason : "Latency: " + formatNumber(overview.latency_hours, 1) + " год";
    fields = collection.features;
    fieldSelect.innerHTML = fields.map((feature) => "<option value=\"" + feature.properties.field_id + "\">" + feature.properties.name + " · " + formatNumber(feature.properties.area_ha, 1) + " га</option>").join("");
    if (!map) initMap(collection); else { vectorSource.clear(); vectorSource.addFeatures(new ol.format.GeoJSON().readFeatures(collection, {featureProjection: "EPSG:3857"})); }
    const alerts = alertPayload.alerts;
    $("alert-count").textContent = String(alerts.length);
    $("alerts-list").innerHTML = alerts.length ? alerts.map((alert) => "<article><strong>" + alert.field_name + " · " + alert.index_name + "</strong><p>" + alert.explanation + "</p><a href=\"" + alert.source_url + "\">Сцена</a></article>").join("") : '<p class="empty">Немає алертів за поточними правилами.</p>';
    await loadSeries();
  }

  fieldSelect.addEventListener("change", loadSeries);
  indexSelect.addEventListener("change", loadSeries);
  dateSelect.addEventListener("change", renderPoint);
  window.addEventListener("resize", drawSeries);
  $("run-button").addEventListener("click", async function () {
    this.disabled = true; $("operation-log").textContent = "Job виконується…";
    try { const result = await api("/api/monitor/jobs", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({max_cloud_cover: 80})}); $("operation-log").textContent = JSON.stringify(result, null, 2); await refresh(); }
    catch (error) { $("operation-log").textContent = error.message; } finally { this.disabled = false; }
  });
  $("import-form").addEventListener("submit", async function (event) {
    event.preventDefault(); const data = new FormData(this); $("operation-log").textContent = "Перевірка та імпорт…";
    try { const result = await api("/api/monitor/fields/import", {method: "POST", body: data}); $("operation-log").textContent = JSON.stringify(result, null, 2); await refresh(); }
    catch (error) { $("operation-log").textContent = error.message; }
  });
  refresh().catch((error) => { $("operation-log").textContent = error.stack || error.message; });
})();
