"use strict";
// AWE-20 수위 감시 화면. 서버 API(/api/...)만 사용하고 외부 스크립트는 쓰지 않음.
// 브이월드 지도 타일만 인터넷에서 받음 (인증키 필요).

const STAGES = { interest: "관심", caution: "주의", warning: "경계", critical: "심각" };
const STAGE_COLOR = { normal: "#2e7d4f", interest: "#1f6fd1", caution: "#d4a600",
  warning: "#e06c00", critical: "#c62828", off: "#7a828c" };
const REFRESH_MS = 10000;
const $ = (s) => document.querySelector(s);
const state = { devices: [], settings: null, tab: "overview", map: null, markers: {}, tiles: null };

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
    else e.setAttribute(k, v);
  }
  for (const k of kids) e.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return e;
}
const fmtTime = (ts) => new Date(ts * 1000).toLocaleString("ko-KR", { hour12: false });
function fmtAge(s) {
  if (s == null) return "-";
  if (s < 90) return `${s}초 전`;
  if (s < 5400) return `${Math.round(s / 60)}분 전`;
  return `${Math.round(s / 3600)}시간 전`;
}
async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
}
async function postJSON(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.ok === false) throw new Error(j.error || `오류 ${r.status}`);
  return j;
}
function showMsg(id, text, ok) {
  const m = $(id); m.textContent = text; m.className = "msg " + (ok ? "ok" : "err");
  if (ok) setTimeout(() => { if (m.textContent === text) m.textContent = ""; }, 4000);
}
function stageOf(d) {
  if (d.alarms.some((a) => a.kind === "offline" || a.kind === "stale")) return "off";
  return d.stage || "normal";
}
const stageLabel = (s) => (s === "normal" ? "정상" : s === "off" ? "연결 확인" : STAGES[s]);
const isNum = (v) => typeof v === "number" && isFinite(v);

// ---------- 탭 ----------
document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#tabs button").forEach((x) => x.classList.toggle("on", x === b));
  state.tab = b.dataset.tab;
  document.querySelectorAll("main > section").forEach((s) => { s.hidden = s.id !== "tab-" + state.tab; });
  if (state.tab === "map") showMap();
  if (state.tab === "chart") drawChart();
  if (state.tab === "log") loadEvents();
  if (state.tab === "settings") renderSettings();
}));

// ---------- 현황 ----------
function renderLegend() {
  const lv = state.settings ? state.settings.thresholds.default : {};
  const box = $("#legend"); box.replaceChildren();
  const items = [["normal", "정상"]].concat(Object.entries(STAGES).map(([k, v]) => {
    const t = lv[k + "_mm"]; return [k, t == null ? `${v} (꺼짐)` : `${v} ${t}mm 이상`];
  })).concat([["off", "연결 확인"]]);
  for (const [k, t] of items) {
    const i = el("i"); i.style.background = STAGE_COLOR[k];
    box.append(el("span", {}, i, t));
  }
}

function renderCards() {
  const box = $("#cards"); box.replaceChildren();
  $("#no-devices").hidden = state.devices.length > 0;
  for (const d of state.devices) {
    const p = d.last_payload || {};
    const st = stageOf(d);
    const head = el("h3", {}, el("span", {}, d.dev, d.name ? ` · ${d.name}` : ""),
      el("span", { class: `stage st-${st}`, text: stageLabel(st) }));
    const lvl = isNum(p.water_level_mm) ? p.water_level_mm : "-";
    const level = el("div", { class: "level" }, lvl, el("small", { text: " mm" }));
    const info = el("div", { class: "muted" },
      `${d.status === "offline" ? "offline" : d.status === "online" ? "online" : "상태 미수신"} · 마지막 수신 ${fmtAge(d.age_s)}`);
    const chips = el("div", { class: "chips" });
    for (const a of d.alarms) {
      if (STAGES[a.kind]) continue;
      chips.append(el("span", { class: "chip hot", text: a.label }));
    }
    const tbl = el("table");
    for (const [k, v] of Object.entries(p)) {
      if (k === "dev" || k === "raw" || v === null || typeof v === "object") continue;
      tbl.append(el("tr", {}, el("td", { text: k }), el("td", { text: String(v) })));
    }
    const more = el("details", {}, el("summary", { text: "전체 값" }), tbl);
    box.append(el("div", { class: `card st-${st}` }, head, level, info, chips, more));
  }
}

// ---------- 지도 ----------
function ensureMap() {
  if (state.map || typeof L === "undefined") return;
  const m = state.settings.map;
  state.map = L.map("map", { zoomControl: true }).setView(m.center, m.zoom);
  applyTiles();
}
function applyTiles() {
  if (!state.map) return;
  const m = state.settings.map;
  if (state.tiles) { state.map.removeLayer(state.tiles); state.tiles = null; }
  const note = $("#map-note");
  if (!m.vworld_key) {
    note.hidden = false;
    note.textContent = "브이월드 인증키가 없어 배경 지도 없이 위치만 표시합니다. 설정 탭에서 키를 넣으세요.";
    return;
  }
  note.hidden = true;
  let errors = 0;
  // 브이월드 WMTS: /req/wmts/1.0.0/{키}/{종류}/{z}/{y}/{x}.{확장자}
  const url = `https://api.vworld.kr/req/wmts/1.0.0/${encodeURIComponent(m.vworld_key)}/${m.vworld_layer}/{z}/{y}/{x}.${m.ext}`;
  state.tiles = L.tileLayer(url, { maxZoom: 19, minZoom: 6, attribution: "브이월드 (국토교통부)" });
  state.tiles.on("tileerror", () => {
    if (++errors === 3) {
      note.hidden = false;
      note.textContent = "배경 지도를 받지 못했습니다. 인터넷 연결과 인증키(등록 주소 조건)를 확인하세요. 위치 점은 그대로 표시됩니다.";
    }
  });
  state.tiles.addTo(state.map);
}
function showMap() {
  ensureMap();
  if (!state.map) {
    const note = $("#map-note"); note.hidden = false;
    note.textContent = "지도 모듈을 불러오지 못했습니다."; return;
  }
  setTimeout(() => state.map.invalidateSize(), 50);
  renderMarkers(true);
}
function renderMarkers(fit) {
  const tb = $("#map-table tbody"); tb.replaceChildren();
  const pts = [];
  for (const d of state.devices) {
    const st = stageOf(d);
    const p = d.last_payload || {};
    tb.append(el("tr", {}, el("td", { text: d.dev }), el("td", { text: d.name || "" }),
      el("td", { class: `stage st-${st}`, text: stageLabel(st) }),
      el("td", { text: isNum(p.water_level_mm) ? p.water_level_mm : "-" }),
      el("td", { text: d.lat ?? "미입력" }), el("td", { text: d.lon ?? "미입력" })));
    if (!state.map) continue;
    const old = state.markers[d.dev];
    if (d.lat == null || d.lon == null) {
      if (old) { state.map.removeLayer(old); delete state.markers[d.dev]; }
      continue;
    }
    const ll = [d.lat, d.lon]; pts.push(ll);
    const style = { radius: 10, color: "#fff", weight: 2, fillColor: STAGE_COLOR[st], fillOpacity: 0.95 };
    const popup = el("div", {}, el("b", { text: `${d.dev}${d.name ? " · " + d.name : ""}` }), el("br"),
      `${stageLabel(st)} · 수위 ${isNum(p.water_level_mm) ? p.water_level_mm : "-"} mm`, el("br"),
      `마지막 수신 ${fmtAge(d.age_s)}`);
    if (old) { old.setLatLng(ll).setStyle(style).setPopupContent(popup); }
    else {
      state.markers[d.dev] = L.circleMarker(ll, style).bindPopup(popup)
        .bindTooltip(d.dev, { permanent: true, direction: "right", offset: [10, 0] }).addTo(state.map);
    }
  }
  if (fit && state.map && pts.length) state.map.fitBounds(pts, { maxZoom: 16, padding: [40, 40] });
}

// ---------- 그래프 ----------
function fillDeviceSelects() {
  // 목록이 바뀔 때만 다시 만듦 (열어 둔 선택 상자가 10초마다 닫히지 않게)
  const d0 = state.devices.find((x) => x.dev === $("#c-dev").value) || state.devices[0];
  const sig = state.devices.map((d) => d.dev).join() + "|" +
    (d0 && d0.last_payload ? Object.keys(d0.last_payload).join() : "") + "|" + $("#c-dev").value;
  if (sig === state.selSig) return;
  state.selSig = sig;
  for (const id of ["#c-dev", "#l-dev"]) {
    const s = $(id); const cur = s.value;
    const keep = id === "#l-dev" ? [el("option", { value: "", text: "전체" })] : [];
    s.replaceChildren(...keep, ...state.devices.map((d) => el("option", { value: d.dev, text: d.dev })));
    if ([...s.options].some((o) => o.value === cur)) s.value = cur;
  }
  const d = state.devices.find((x) => x.dev === $("#c-dev").value);
  const fs = $("#c-field"); const cur = fs.value || "water_level_mm";
  const keys = d && d.last_payload ? Object.keys(d.last_payload).filter((k) => isNum(d.last_payload[k])) : [];
  fs.replaceChildren(...keys.map((k) => el("option", { value: k, text: k })));
  if (keys.includes(cur)) fs.value = cur;
}
async function drawChart() {
  fillDeviceSelects();
  const dev = $("#c-dev").value, field = $("#c-field").value, hours = $("#c-hours").value;
  const cv = $("#chart"); const ctx = cv.getContext("2d");
  const W = cv.clientWidth, narrow = W < 600, H = narrow ? 260 : 360; // 휴대폰은 낮게
  cv.style.height = H + "px";
  cv.width = W * devicePixelRatio; cv.height = H * devicePixelRatio;
  ctx.scale(devicePixelRatio, devicePixelRatio);
  const P = { l: narrow ? 40 : 56, r: narrow ? 8 : 16, t: 16, b: 32 };
  ctx.clearRect(0, 0, W, H); ctx.font = "12px sans-serif"; ctx.fillStyle = "#6b7480";
  if (!dev || !field) { ctx.fillText("표시할 데이터가 없습니다", P.l, 40); return; }
  const rows = await getJSON(`/api/series?dev=${encodeURIComponent(dev)}&hours=${hours}`);
  const pts = rows.filter((r) => isNum(r.data[field])).map((r) => [r.ts, r.data[field]]);
  $("#c-info").textContent = `${dev} ${field}: ${pts.length}개 점` + (pts.length ? `, 최근 ${+pts[pts.length - 1][1].toFixed(2)}` : "");
  if (!pts.length) { ctx.fillText("기간 안에 데이터가 없습니다", P.l, 40); return; }
  const now = Date.now() / 1000, x0 = now - hours * 3600, x1 = now;
  const dv = state.devices.find((x) => x.dev === dev);
  const lines = field === "water_level_mm" && dv ? Object.entries(STAGES)
    .map(([k, v]) => [k, v, dv.levels[k + "_mm"]]).filter((x) => x[2] != null) : [];
  let y0 = Math.min(...pts.map((p) => p[1])), y1 = Math.max(...pts.map((p) => p[1]));
  for (const l of lines) if (l[2] <= y1 * 1.5 + 10) { y0 = Math.min(y0, l[2]); y1 = Math.max(y1, l[2]); }
  if (y0 === y1) { y0 -= 1; y1 += 1; }
  const pad = (y1 - y0) * 0.08; y0 -= pad; y1 += pad;
  const X = (t) => P.l + (t - x0) / (x1 - x0) * (W - P.l - P.r);
  const Y = (v) => H - P.b - (v - y0) / (y1 - y0) * (H - P.t - P.b);
  ctx.strokeStyle = "#dde1e6"; ctx.lineWidth = 1;
  for (let i = 0; i <= 5; i++) {
    const v = y0 + (y1 - y0) * i / 5, y = Y(v);
    ctx.beginPath(); ctx.moveTo(P.l, y); ctx.lineTo(W - P.r, y); ctx.stroke();
    ctx.fillText(v.toFixed(Math.abs(y1 - y0) < 10 ? 1 : 0), 6, y + 4);
  }
  const nx = narrow ? 3 : 6; // 좁은 화면은 시각 글자가 겹치지 않게 줄임
  for (let i = 0; i <= nx; i++) {
    const t = x0 + (x1 - x0) * i / nx, d = new Date(t * 1000);
    const s = hours > 48 ? `${d.getMonth() + 1}/${d.getDate()} ${d.getHours()}시`
      : `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    ctx.fillText(s, Math.min(X(t) - 14, W - P.r - 60), H - 10);
  }
  ctx.setLineDash([6, 4]);
  for (const [k, v, th] of lines) {
    if (th < y0 || th > y1) continue;
    ctx.strokeStyle = STAGE_COLOR[k]; ctx.beginPath(); ctx.moveTo(P.l, Y(th)); ctx.lineTo(W - P.r, Y(th)); ctx.stroke();
    ctx.fillStyle = STAGE_COLOR[k]; ctx.fillText(`${v} ${th}`, W - P.r - 70, Y(th) - 4);
  }
  ctx.setLineDash([]); ctx.strokeStyle = "#1f5fa8"; ctx.lineWidth = 2; ctx.beginPath();
  pts.forEach(([t, v], i) => { // 5분 넘게 비면 선을 끊음
    if (i === 0 || t - pts[i - 1][0] > 300) ctx.moveTo(X(t), Y(v)); else ctx.lineTo(X(t), Y(v));
  });
  ctx.stroke();
}
$("#c-reload").addEventListener("click", drawChart);
$("#c-dev").addEventListener("change", drawChart);
$("#c-field").addEventListener("change", drawChart);
$("#c-hours").addEventListener("change", drawChart);
let resizeTimer = null; // 화면 크기·방향이 바뀌면 그래프를 다시 그림
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if (state.tab === "chart") drawChart();
    if (state.tab === "map" && state.map) state.map.invalidateSize();
  }, 200);
});

// ---------- 기록 ----------
const KIND = { status: "상태", alarm_on: "경보 발생", alarm_off: "경보 해제", resp: "명령 응답", bad_data: "잘못된 데이터" };
async function loadEvents() {
  fillDeviceSelects();
  const dev = $("#l-dev").value;
  const rows = await getJSON(`/api/events?limit=300${dev ? "&dev=" + encodeURIComponent(dev) : ""}`);
  $("#events tbody").replaceChildren(...rows.map((r) => el("tr", {}, el("td", { text: fmtTime(r.ts) }),
    el("td", { text: r.dev }), el("td", { text: KIND[r.kind] || r.kind }), el("td", { text: r.detail || "" }))));
}
$("#l-reload").addEventListener("click", loadEvents);
$("#l-dev").addEventListener("change", loadEvents);
{
  const today = new Date(Date.now() + 9 * 3600e3).toISOString().slice(0, 10);
  $("#x-from").value = today; $("#x-to").value = today;
}
$("#x-go").addEventListener("click", () => {
  const dev = $("#l-dev").value;
  location.href = `/api/export.csv?from=${$("#x-from").value}&to=${$("#x-to").value}${dev ? "&dev=" + encodeURIComponent(dev) : ""}`;
});

// ---------- 설정 ----------
function numInput(v, ph) {
  const i = el("input", { type: "number", step: "any", min: "0" });
  if (v != null) i.value = v; if (ph != null) i.placeholder = ph;
  return i;
}
function renderSettings() {
  const s = state.settings; if (!s) return;
  const keys = s.stages.map((x) => x.key);
  $("#th-table thead").replaceChildren(el("tr", {}, el("th", { text: "적용 대상" }),
    ...s.stages.map((x) => el("th", { text: x.label }))));
  const def = s.thresholds.default, per = s.thresholds.devices || {};
  const rows = [el("tr", { "data-dev": "" }, el("td", {}, el("b", { text: "공통" })),
    ...keys.map((k) => el("td", {}, numInput(def[k])))) ];
  for (const d of state.devices) {
    const o = per[d.dev] || {};
    rows.push(el("tr", { "data-dev": d.dev }, el("td", { text: d.dev }),
      ...keys.map((k) => el("td", {}, numInput(o[k], def[k] == null ? "꺼짐" : `공통 ${def[k]}`)))));
  }
  $("#th-table tbody").replaceChildren(...rows);

  $("#meta-table tbody").replaceChildren(...state.devices.map((d) => {
    const name = el("input", { maxlength: "40" }); name.value = d.name || "";
    const lat = el("input", { type: "number", step: "any" }); if (d.lat != null) lat.value = d.lat;
    const lon = el("input", { type: "number", step: "any" }); if (d.lon != null) lon.value = d.lon;
    const memo = el("input", { maxlength: "200" }); memo.value = d.memo || "";
    const btn = el("button", { text: "저장" });
    btn.addEventListener("click", async () => {
      try {
        await postJSON("/api/device_meta", { dev: d.dev, name: name.value, lat: lat.value,
          lon: lon.value, memo: memo.value });
        showMsg("#meta-msg", `${d.dev} 저장됨`, true); refresh();
      } catch (e) { showMsg("#meta-msg", e.message, false); }
    });
    return el("tr", {}, el("td", { text: d.dev }), el("td", {}, name), el("td", {}, lat),
      el("td", {}, lon), el("td", {}, memo), el("td", {}, btn));
  }));

  $("#map-key").value = s.map.vworld_key || "";
  $("#map-layer").replaceChildren(...s.map.layers.map((l) => el("option", { value: l, text: l })));
  $("#map-layer").value = s.map.vworld_layer;
}
$("#th-save").addEventListener("click", async () => {
  const keys = state.settings.stages.map((x) => x.key);
  const body = { default: {}, devices: {} };
  for (const tr of document.querySelectorAll("#th-table tbody tr")) {
    const vals = [...tr.querySelectorAll("input")].map((i) => i.value.trim());
    const dev = tr.dataset.dev;
    const obj = {};
    keys.forEach((k, i) => { if (vals[i] !== "") obj[k] = Number(vals[i]); else if (!dev) obj[k] = null; });
    if (!dev) body.default = obj; else if (Object.keys(obj).length) body.devices[dev] = obj;
  }
  try {
    await postJSON("/api/thresholds", body);
    showMsg("#th-msg", "저장했습니다", true); await loadSettings(); refresh();
  } catch (e) { showMsg("#th-msg", e.message, false); }
});
$("#new-dev-add").addEventListener("click", async () => {
  const dev = $("#new-dev").value.trim().toUpperCase();
  try {
    await postJSON("/api/device_meta", { dev });
    $("#new-dev").value = ""; showMsg("#meta-msg", `${dev} 추가됨`, true);
    await refresh(); renderSettings();
  } catch (e) { showMsg("#meta-msg", e.message, false); }
});
$("#map-save").addEventListener("click", async () => {
  try {
    const j = await postJSON("/api/map", { vworld_key: $("#map-key").value, vworld_layer: $("#map-layer").value });
    state.settings.map = j.map; applyTiles(); showMsg("#map-msg", "저장했습니다", true);
  } catch (e) { showMsg("#map-msg", e.message, false); }
});

// ---------- 주기 갱신 ----------
async function loadSettings() { state.settings = await getJSON("/api/settings"); renderLegend(); }
async function refresh() {
  try {
    const j = await getJSON("/api/devices");
    state.devices = j.devices;
    const b = $("#broker");
    b.textContent = j.broker.connected ? `브로커 연결됨 ${j.broker.broker}` : `브로커 끊김 ${j.broker.broker || ""}`;
    b.className = "pill " + (j.broker.connected ? "ok" : "bad");
    $("#updated").textContent = "갱신 " + new Date().toLocaleTimeString("ko-KR", { hour12: false });
    renderCards();
    if (state.map) renderMarkers(false);
    fillDeviceSelects();
  } catch (e) {
    const b = $("#broker"); b.textContent = "서버 응답 없음"; b.className = "pill bad";
  }
}
(async () => {
  await loadSettings();
  await refresh();
  setInterval(refresh, REFRESH_MS);
})();
