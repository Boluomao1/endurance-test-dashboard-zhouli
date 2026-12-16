/* 耐久测试监控 · 前端 */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const COUNTER_LABELS = {
  task_hours: '任务执行时长', mileage_km: '实测里程', vacuum_starts: '吸风启停',
  disc_starts: '盘刷启停', roll_starts: '滚刷启停', side_starts: '边刷启停',
  pump_starts: '水泵启停', lift_brush_cycles: '刷盘升降', lift_squeegee_cycles: '吸趴升降',
  charge_cycles: '充放电', supply_count: '上下水', dock_count: '对桩',
  self_clean_cycles: '自清洁启停', self_clean_hours: '自清洁时长', run_days: '运行天数',
};
const SOURCE_LABELS = { task: '任务', log: '日志', odom: '里程', msg: '消息',
  history: '历史', level: '液位', manual: '人工' };
const STATUS_LABELS = { reached: '已达标', running: '进行中', abnormal: '异常',
  pending: '待记录', recorded: '已记录', pending_caliber: '待确认口径',
  monitoring: '监控中' };
const RESULT_LABELS = { normal: '正常', wear: '轻微磨损', abnormal: '异常' };
const RESULT_CLASS = { normal: 'st-reached', wear: 'st-pending', abnormal: 'st-abnormal' };

const DAILY_ITEM_CODE = 'CL-08';
const WO_STATUS_LABELS = {
  pending: '待处理', in_progress: '处理中', resolved: '已解决',
  closed: '已关闭', done: '已完成', cancelled: '已取消',
};

let CATALOG = null;

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function fmt(value, digits = 2) {
  if (value == null || value === '') return '—';
  const n = Number(value);
  if (Number.isNaN(n)) return esc(value);
  if (Number.isInteger(n)) return n.toLocaleString('zh-CN');
  return n.toLocaleString('zh-CN', { maximumFractionDigits: digits });
}

function powerBadge(c) {
  if (c.no_telemetry) return '<span class="badge off">未采集</span>';
  if (c.power_state === 'on') {
    const t = c.collected_at ? c.collected_at.slice(11, 16) : '';
    return `<span class="badge">开机${t ? ' · ' + t + ' 采集' : ''}</span>`;
  }
  if (c.power_state === 'off') return '<span class="badge red">关机</span>';
  return c.online ? '<span class="badge">在线</span>'
    : `<span class="badge off">离线 · ${esc(minutesAgo(c.last_seen_min))}</span>`;
}

function daysSince(dateText) {
  if (!dateText) return null;
  const start = new Date(dateText + 'T00:00:00');
  if (Number.isNaN(start.getTime())) return null;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  return Math.max(0, Math.floor((today - start) / 86400000) + 1);
}

function minutesAgo(min) {
  if (min == null) return '从未';
  if (min < 1) return '刚刚';
  if (min < 60) return `${min} 分钟前`;
  const h = Math.floor(min / 60);
  if (h < 24) return `${h} 小时前`;
  return `${Math.floor(h / 24)} 天前`;
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* empty */ }
  if (!res.ok) throw new Error((data && data.error) || `请求失败 (${res.status})`);
  return data;
}

let toastTimer = null;
function toast(message, isError = false) {
  let el = $('#toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'toast';
    document.body.appendChild(el);
  }
  el.textContent = message;
  el.classList.toggle('error', isError);
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 3200);
}

function tickClock() {
  const el = $('#clock');
  if (!el) return;
  const now = new Date();
  el.innerHTML = now.toLocaleTimeString('zh-CN', { hour12: false }) +
    `<small>${now.toLocaleDateString('zh-CN')} · 每小时采集</small>`;
}

function setActiveNav() {
  const path = location.pathname;
  $$('aside a.nav').forEach(a => {
    const href = a.getAttribute('href');
    const active = href === path || (href !== '/' && path.startsWith(href));
    a.classList.toggle('active', active);
  });
}

function statusPill(status) {
  return `<span class="status-pill st-${esc(status)}">${esc(STATUS_LABELS[status] || status)}</span>`;
}

function progressBar(pct, klass = '') {
  const width = Math.max(0, Math.min(100, Number(pct) || 0));
  return `<span class="bar ${klass}"><i style="width:${width}%"></i></span>`;
}

function counterChip(metric) {
  const label = COUNTER_LABELS[metric.counter] || metric.label || metric.counter;
  const unit = metric.unit || '';
  const tag = metric.pending ? '待确认'
    : (SOURCE_LABELS[metric.source] || '实测');
  const tagClass = metric.pending ? '' : (metric.source === 'log' || metric.source === 'odom' ? 'real' : 'manual');
  const value = metric.pending ? '—' : fmt(metric.actual);
  return `<span class="chip">
    <span class="tag ${tagClass}">${esc(tag)}</span>
    ${esc(label)} <b>${value}</b>/${fmt(metric.target)}${esc(unit)}
    ${metric.pending ? '' : progressBar(metric.pct)}
    <span class="muted">${metric.pending ? '待定' : fmt(metric.pct) + '%'}</span>
  </span>`;
}

async function loadCatalog() {
  if (!CATALOG) CATALOG = await api('api/catalog');
  return CATALOG;
}

/* ------------------------------------------------------------------ 总览 */
async function renderOverview() {
  const data = await api('api/summary');
  const rows = data.vehicles || [];
  const models = [...new Set(rows.map(v => v.model || '未填车型'))].sort();
  const params = new URLSearchParams(location.search);
  let selected = params.get('model') || '';
  if (selected && !models.includes(selected)) selected = '';

  const select = $('#model-filter');
  if (select) {
    select.innerHTML = '<option value="">全部车型</option>' +
      models.map(m => `<option value="${esc(m)}"${m === selected ? ' selected' : ''}>${esc(m)}</option>`).join('');
    select.onchange = () => {
      const url = new URL(location.href);
      if (select.value) url.searchParams.set('model', select.value);
      else url.searchParams.delete('model');
      history.replaceState(null, '', url);
      renderOverview();
    };
  }

  const fleet = selected ? rows.filter(v => (v.model || '未填车型') === selected) : rows;
  const t = {
    vehicles: fleet.length,
    online: fleet.filter(v => (v.counters || {}).online).length,
    reached: fleet.reduce((n, v) => n + (v.totals.reached || 0), 0),
    running: fleet.reduce((n, v) => n + (v.totals.running || 0), 0),
    abnormal: fleet.reduce((n, v) => n + (v.totals.abnormal || 0), 0),
    task_hours: fleet.reduce((n, v) => n + ((v.counters || {}).task_hours || 0), 0),
    mileage_km: fleet.reduce((n, v) => n + ((v.counters || {}).mileage_km || 0), 0),
  };
  const count = $('#fleet-count');
  if (count) count.textContent = selected ? `筛选 ${fleet.length} / 共 ${rows.length} 台` : `共 ${rows.length} 台`;

  $('#kpis').innerHTML = `
    <div><label>登记车辆</label><strong>${t.vehicles}</strong><small>${t.online} 台采集时开机</small></div>
    <div><label>已达标测试项</label><strong>${t.reached}</strong><small>按累计进度统计</small></div>
    <div><label>进行中</label><strong>${t.running}</strong><small>未到 100%</small></div>
    <div><label>异常</label><strong class="${t.abnormal ? 'red' : ''}">${t.abnormal}</strong><small>人工记录判为异常</small></div>
    <div><label>任务执行</label><strong>${fmt(t.task_hours)}</strong><small>小时（实测）</small></div>
    <div><label>实测里程</label><strong>${fmt(t.mileage_km)}</strong><small>公里（里程计）</small></div>`;

  const dbNote = data.history_ok
    ? `遥测库：${esc(data.history_db)}`
    : `遥测库不可读：${esc(data.history_db)}`;
  $('#db-note').textContent = dbNote;

  const grid = $('#fleet');
  if (!rows.length) {
    grid.innerHTML = `<div class="empty" style="grid-column:1/-1">
      <div class="icon">▤</div><h3>还没有登记耐久测试车辆</h3>
      <p class="muted">只统计已登记的车；生产车不会被自动纳入。</p>
      <a class="btn primary" href="manage">去登记车辆</a></div>`;
    return;
  }
  if (!fleet.length) {
    grid.innerHTML = `<div class="empty" style="grid-column:1/-1">
      <div class="icon">▤</div><h3>该车型下没有车辆</h3>
      <p class="muted">换一个车型，或点“全部车型”。</p></div>`;
    return;
  }
  grid.innerHTML = fleet.map(v => {
    const c = v.counters || {};
    const online = powerBadge(c);
    const alert = c.alerts_active
      ? `<div class="alert-line">⚠ ${c.alerts_active} 条待确认告警</div>` : '';
    const openReminders = (v.reminders || []).filter(r => !r.acked_at);
    const reminderLine = openReminders.length
      ? `<div class="alert-line">📷 拍照提醒 ${openReminders.length} 条（最近 ${esc(
          (openReminders[0].created_at || '').replace('T', ' ').slice(5, 16))}）</div>`
      : '';
    const err = c.error
      ? `<div class="alert-line">⚠ ${esc(c.error)}</div>` : '';
    const noData = c.no_telemetry
      ? '<div class="alert-line">还没有读到日志：请确认设备 IP、采集服务状态</div>'
      : (c.collect_error ? `<div class="alert-line">采集异常：${esc(c.collect_error)}</div>` : '');
    return `<article class="card">
      <div class="card-head">
        <div><a class="number" href="vehicle?sn=${encodeURIComponent(v.sn)}">${esc(v.sn)}</a>
          <small class="model">${esc(v.model || '未填车型')} · 开始 ${esc(v.start_date || '未填')}${daysSince(v.start_date) != null ? ` · 已运行 ${daysSince(v.start_date)} 天` : ''}</small></div>
        ${online}
      </div>
      <div class="overall">
        <div class="ring" style="--p:${Math.max(0, Math.min(100, v.overall_pct))}"><b>${fmt(v.overall_pct)}%</b></div>
        <div style="flex:1">
          <small>整体进度 · 已达标 ${v.totals.reached}/${v.totals.items} 项</small>
          ${progressBar(v.overall_pct)}
        </div>
      </div>
      <div class="mini">
        <div><b>${fmt(c.task_hours)}</b><span>任务执行(h)</span></div>
        <div><b>${fmt(c.mileage_km)}</b><span>实测里程(km)</span></div>
        <div><b>${fmt(c.task_count)}</b><span>完成任务</span></div>
        <div><b>${fmt(c.charge_cycles)}</b><span>充放电</span></div>
        <div><b>${fmt(c.supply_count)}</b><span>上下水</span></div>
        <div><b>${fmt(c.dock_count)}</b><span>对桩（消息）</span></div>
      </div>
      ${alert}${reminderLine}${err}${noData}
      <div class="card-foot">
        <span>采集于 ${esc(c.collected_at ? c.collected_at.replace('T', ' ').slice(0, 19) : '未采集')}</span>
        <a class="link" href="vehicle?sn=${encodeURIComponent(v.sn)}">查看测试项 →</a>
      </div>
    </article>`;
  }).join('');
}

/* --------------------------------------------------------------- 车辆详情 */
async function renderVehicle() {
  const sn = new URLSearchParams(location.search).get('sn');
  if (!sn) { location.replace('./'); return; }
  const [detail, catalog] = await Promise.all([api(`api/vehicles/${encodeURIComponent(sn)}`), loadCatalog()]);
  const c = detail.counters;
  $('#title').textContent = `耐久测试 · ${detail.sn}`;
  $('#sub').innerHTML = `${esc(detail.model || '未填车型')} · 开始 ${esc(detail.start_date || '未填')} · ` +
    powerBadge(c);
  $('#vehicle-actions').innerHTML = `
    <button type="button" class="btn" id="report-issue">上报软件问题</button>
    <a class="btn" href="api/export.csv?sn=${encodeURIComponent(detail.sn)}">导出 CSV</a>
    <a class="btn" href="records?sn=${encodeURIComponent(detail.sn)}">人工记录</a>
    <a class="btn" href="./">← 返回总览</a>`;
  const reportBtn = $('#report-issue');
  if (reportBtn) reportBtn.addEventListener('click', () => openWorkOrderDialog(detail.sn));

  const noDataBox = $('#no-data');
  if (noDataBox) {
    noDataBox.innerHTML = c.no_telemetry
      ? `<div class="notice">这台车还没有日志采集结果。请先在「车辆管理」填设备 IP，
           采集服务会读取车上的 mcmesg 日志、里程计和 62004 任务报告；第一次采集可能需要几分钟。</div>`
      : (c.collect_error ? `<div class="notice">采集异常：${esc(c.collect_error)}</div>` : '');
  }
  $('#summary').innerHTML = `
    <div><label>整体进度</label><b>${fmt(detail.overall_pct)}%</b></div>
    <div><label>任务执行时长</label><b>${fmt(c.task_hours)} h</b></div>
    <div><label>实测里程</label><b>${fmt(c.mileage_km)} km</b></div>
    <div><label>完成任务</label><b>${fmt(c.task_count)}</b></div>
    <div><label>充放电</label><b>${fmt(c.charge_cycles)}</b></div>
    <div><label>上下水 / 对桩</label><b>${fmt(c.supply_count)} / ${fmt(c.dock_count)}</b></div>`;
  renderPhotoReminders(detail);
  renderDailyHours(detail);
  renderGantt(detail.sn);
  $('#legend').innerHTML = `
    <span><b>任务</b> 62004 任务报告：执行时长、上下水</span>
    <span><b>日志</b> mcmesg 信号跳变：启停次数</span>
    <span><b>里程</b> OdoData 位姿累加</span>
    <span><b>消息</b> 62004 消息流：对桩、自清洁</span>
    <span><b>人工</b> 每天早晚人工记录</span>`;

  let dailyToday = null;
  try {
    const board = await api('api/daily-clean');
    dailyToday = (board.items || []).find(i => i.sn === detail.sn) || null;
  } catch (err) { /* 每日清洁状态读取失败不影响车辆详情 */ }

  const body = $('#groups');
  body.innerHTML = detail.groups.map(group => {
    const reached = group.items.filter(i => i.status === 'reached').length;
    const rows = group.items.map(item => {
      const rec = item.record;
      const recHtml = rec
        ? `<b>${esc(rec.checked_on)} · ${esc(RESULT_LABELS[rec.result] || rec.result)}</b>共 ${item.record_count} 次`
        : '<span class="muted">暂无记录</span>';
      const targetHtml = `<div class="target"><p>${esc(item.target_text.split('\n')[0])}</p>
        ${item.note ? `<small class="muted">${esc(item.note)}</small>` : ''}</div>`;
      const dailyButton = item.code === DAILY_ITEM_CODE
        ? `<a class="btn" style="display:block;margin-top:6px;text-align:center" href="daily-clean?sn=${encodeURIComponent(detail.sn)}">${dailyToday && dailyToday.record ? '每日清洁已登记' : '每日清洁'}</a>`
        : '';
      const action = `<button type="button" class="small" data-record="${esc(item.code)}">登记记录</button>${dailyButton}`;
      const metrics = item.metrics.length ? item.metrics : [null];
      return metrics.map((metric, index) => {
        let progress, measured, today;
        if (!metric) {
          progress = '<span class="muted">人工判定</span>';
          measured = '<span class="muted">—</span>';
          today = '<span class="muted">—</span>';
        } else {
          const metricLabel = COUNTER_LABELS[metric.counter] || metric.label || '';
          const targetLine = `<small class="metric-target">${esc(metricLabel)} · ` +
            (metric.monitor ? '监控读数'
              : `目标 ${fmt(metric.target)}${esc(metric.unit)}`) + '</small>';
          progress = (metric.monitor
            ? '<span class="status-pill st-monitoring">监控中</span>'
            : (metric.pending
              ? '<span class="status-pill st-pending-caliber">待确认口径</span>'
              : `<div class="progress-cell">${progressBar(metric.pct)}<b>${fmt(metric.pct)}%</b></div>`)) + targetLine;
          measured = metric.pending
            ? '<span class="muted">—</span>'
            : `<b>${fmt(metric.actual)}${esc(metric.unit)}</b>`;
          const value = metric.today;
          if (metric.monitor) {
            today = (value == null || value === '')
              ? '<span class="muted">—</span>'
              : `<b>${fmt(value)}${esc(metric.unit)}</b>`;
          } else {
            today = (value == null || value === '')
              ? '<span class="muted">—</span>'
              : (Number(value) > 0
                ? `<span class="today-add">+${fmt(value)}${esc(metric.unit)}</span>`
                : `<span class="muted">0${esc(metric.unit)}</span>`);
          }
        }
        const head = index === 0 ? `
          <td class="item" rowspan="${metrics.length}"><b>${esc(item.name)}</b><small>${esc(item.code)}</small></td>` : '';
        const tail = index === 0 ? `
          <td rowspan="${metrics.length}">${targetHtml}</td>
          <td rowspan="${metrics.length}">${statusPill(item.status)}</td>
          <td class="record-info" rowspan="${metrics.length}">${recHtml}</td>
          <td rowspan="${metrics.length}">${action}</td>` : '';
        return `<tr data-code="${esc(item.code)}" class="${index ? 'metric-sub' : ''}">${head}
          <td>${progress}</td><td class="measured">${measured}</td>
          <td class="today-cell">${today}</td>${tail}</tr>`;
      }).join('');
    }).join('');
    return `<div class="panel" style="margin-bottom:18px">
      <div class="group-title"><h2>${esc(group.name)}</h2>
        <span>${group.items.length} 项 · 已达标 ${reached}</span></div>
      <table class="items-table"><thead><tr>
        <th style="width:13%">测试项</th><th style="width:22%">指标进度</th>
        <th style="width:12%">已测</th><th style="width:8%">今日</th>
        <th style="width:21%">目标（等效现场100天）</th><th style="width:8%">状态</th>
        <th style="width:9%">最近记录</th><th style="width:7%">操作</th>
      </tr></thead><tbody>${rows}</tbody></table>
    </div>`;
  }).join('');

  function renderGantt(sn) {
    const box = $('#gantt');
    if (!box) return;
    const today = new Date().toLocaleDateString('sv-SE');
    box.innerHTML = `<div class="panel gantt-panel">
      <div class="group-title"><h2>日工作甘特图 <span id="gantt-date-label" class="muted"></span></h2>
        <div class="gantt-tools"><input type="date" id="gantt-date" value="${today}">
        <button type="button" id="gantt-refresh">刷新</button></div></div>
      <div id="gantt-body"><span class="muted">加载中…</span></div>
      <div id="gantt-detail"></div>
      <div class="gantt-legend"><span class="g-clean">实际清洁</span>
        <span class="g-task">任务窗口</span>
        <span class="g-extra">窗口外清洁</span>
        <span class="g-charge">充电</span><span class="g-water">换水</span></div>
    </div>`;
    let seq = 0;
    const load = async () => {
      const date = $('#gantt-date').value || today;
      const mine = ++seq;
      const body = $('#gantt-body');
      const detail = $('#gantt-detail');
      $('#gantt-date-label').textContent = date;
      body.innerHTML = '<span class="muted">加载中…（读取机器人日志）</span>';
      detail.innerHTML = '';
      try {
        const data = await api(`api/gantt?sn=${encodeURIComponent(sn)}&date=${encodeURIComponent(date)}`);
        if (mine !== seq) return;   // a newer date was selected meanwhile
        let note = '';
        const cleanLane = (data.lanes || []).find(l => l.id === 'clean');
        if (data.clean_error || (cleanLane && !cleanLane.items.length && data.actual_minutes)) {
          note = `<div class="alert-line">实际清洁区间读取失败${data.clean_error ? '（' + esc(data.clean_error) + '）' : ''}；
            当天已累计实际清洁 <b>${fmt(data.actual_minutes)}</b> 分钟，见下方每日表。</div>`;
        }
        body.innerHTML = renderGanttBody(data) + note;
        detail.innerHTML = renderGanttDetail(data);
      } catch (err) {
        if (mine !== seq) return;
        body.innerHTML = `<span class="muted">${esc(err.message)}</span>`;
      }
    };
    $('#gantt-refresh').addEventListener('click', load);
    $('#gantt-date').addEventListener('change', load);
    load();
  }

  function renderGanttDetail(data) {
    const rows = data.lanes.map(lane => {
      const items = (lane.items || []).map(it =>
        `${esc(it.start)}–${esc(it.end)}（${fmt(it.minutes)} 分钟${it.cancelled ? '，取消' : ''}）`).join('；');
      return `<tr><td>${esc(lane.name)}</td><td>${items || '<span class="muted">无记录</span>'}</td></tr>`;
    }).join('');
    return `<div class="gantt-detail-table"><table><thead><tr><th>泳道</th><th>${esc(data.date)} 区间</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  }

  function renderGanttBody(data) {
    const dayStart = new Date(data.date + 'T00:00:00+08:00').getTime() / 1000;
    const axis = '<div class="gantt-axis">' +
      [0, 6, 12, 18, 24].map(h => `<span style="left:${h / 24 * 100}%">${h}:00</span>`).join('') + '</div>';
    const taskWindows = (data.lanes.find(l => l.id === 'task') || {}).items || [];
    const rows = data.lanes.map(lane => {
      const bars = (lane.items || []).map(it => {
        const left = Math.max(0, (it.start_ts - dayStart) / 86400 * 100);
        const width = Math.max(0.4, (it.end_ts - it.start_ts) / 86400 * 100);
        const outside = lane.id === 'clean' && taskWindows.length
          && !taskWindows.some(w => it.start_ts >= w.start_ts && it.end_ts <= w.end_ts);
        const cls = `gantt-bar g-${lane.id}${outside ? ' g-extra' : ''}${it.cancelled ? ' cancelled' : ''}`;
        return `<div class="${cls}" style="left:${left}%;width:${width}%"
          title="${esc(it.start)}–${esc(it.end)} · ${fmt(it.minutes)} 分钟${it.cancelled ? ' · 未完成/取消' : ''}"></div>`;
      }).join('');
      return `<div class="gantt-row"><div class="gantt-label">${esc(lane.name)}</div>
        <div class="gantt-track">${axis}${bars || '<span class="gantt-empty">无记录</span>'}</div></div>`;
    }).join('');
    return rows + `<div class="hint">实际清洁 = mcmesg 吸风/刷盘/滚刷/边刷/水泵动作区间；任务窗口 = 任务开始到结束（墙钟）；充电 = BMS 充电区间；换水 = 62004 补给流程（斜纹为取消/未完成）。</div>`;
  }

  function renderDailyHours(data) {
    const box = $('#daily-hours');
    if (!box) return;
    const map = new Map();
    (data.task_daily || []).forEach(d => {
      map.set(d.day, { day: d.day, tasks: d.tasks,
                       cleaned: d.cleaned_seconds, wall: d.wall_seconds,
                       runtime: null });
    });
    (data.daily_recent || []).forEach(d => {
      if (d.counters && d.counters.clean_hours !== undefined) {
        const row = map.get(d.day) || { day: d.day, tasks: null, cleaned: null,
                                        wall: null, runtime: null };
        row.actual = d.counters.clean_hours;
        map.set(d.day, row);
      }
    });
    (data.runtime_daily || []).forEach(r => {
      const row = map.get(r.day) || { day: r.day, tasks: null,
                                      cleaned: null, wall: null, runtime: null };
      row.runtime = r.hours;
      map.set(r.day, row);
    });
    const days = [...map.values()].sort((a, b) => b.day.localeCompare(a.day));
    if (!days.length) { box.innerHTML = ''; return; }
    box.innerHTML = `<div class="panel daily-panel">
      <div class="group-title"><h2>每日任务时长（分钟）</h2><span>${days.length} 天</span></div>
      <table><thead><tr><th>日期</th><th>完成任务</th><th>任务报告清洁</th><th>实际清洁</th><th>任务耗时（墙钟）</th><th>运行时间</th></tr></thead>
      <tbody>${days.map(d => `<tr><td>${esc(d.day)}</td>
        <td>${d.tasks == null ? '<span class="muted">—</span>' : fmt(d.tasks)}</td>
        <td>${d.cleaned == null ? '<span class="muted">—</span>' : `<b>${fmt(Math.round(d.cleaned / 60))}</b>`}</td>
        <td>${d.actual == null ? '<span class="muted">—</span>' : `<b>${fmt(Math.round(d.actual * 60))}</b>`}</td>
        <td>${d.wall == null ? '<span class="muted">—</span>' : `<b>${fmt(Math.round(d.wall / 60))}</b>`}</td>
        <td>${d.runtime == null ? '<span class="muted">—</span>' : `<b>${fmt(Math.round(d.runtime * 60))}</b>`}</td></tr>`).join('')}</tbody></table>
    </div>`;
  }

  function renderPhotoReminders(data) {
    const box = $('#reminders');
    if (!box) return;
    const all = data.reminders || [];
    const open = all.filter(r => !r.acked_at);
    const banners = open.map(r => `<div class="photo-reminder">
      <div><b>📷 ${esc(r.threshold_hours)}h 拍照提醒</b>
        <span>任务执行已到 ${fmt(r.task_hours)}h · 提醒时间 ${esc(
          (r.created_at || '').replace('T', ' ').slice(0, 16))}</span>
        <small>请对需人工检查的 ${esc(data.photo_item_count || '')} 项拍照并登记，拍完点右侧确认。</small></div>
      <button type="button" data-ack="${r.id}">标记已拍</button>
    </div>`).join('');
    const history = all.length ? `<details class="reminder-history">
      <summary>提醒记录（${all.length}）</summary>
      <table><thead><tr><th>节点</th><th>提醒时间</th><th>当时任务时长</th><th>确认时间</th></tr></thead>
      <tbody>${all.map(r => `<tr><td>${esc(r.threshold_hours)}h</td>
        <td>${esc((r.created_at || '').replace('T', ' ').slice(0, 16))}</td>
        <td>${fmt(r.task_hours)}h</td>
        <td>${r.acked_at ? esc(r.acked_at.replace('T', ' ').slice(0, 16)) + ' · ' + esc(r.acked_by || '') : '<span class="muted">待拍</span>'}</td>
      </tr>`).join('')}</tbody></table></details>` : '';
    box.innerHTML = banners + history;
    $$('[data-ack]', box).forEach(btn => btn.addEventListener('click', async () => {
      btn.disabled = true;
      try {
        await api(`api/reminders/${btn.dataset.ack}/ack`, { method: 'POST',
          body: JSON.stringify({}) });
        toast('已记录拍照确认');
        renderVehicle();
      } catch (err) { toast(err.message, true); btn.disabled = false; }
    }));
  }

  const itemByCode = {};
  detail.groups.forEach(g => g.items.forEach(i => { itemByCode[i.code] = { item: i, group: g }; }));

  function openRecord(code) {
    const entry = itemByCode[code];
    if (!entry) return;
    openRecordDialog(detail.sn, entry.item);
  }
  $$('[data-record]', body).forEach(btn => btn.addEventListener('click', () => openRecord(btn.dataset.record)));

  window.__openRecord = openRecord;
}

/* ----------------------------------------------------------- 人工记录弹窗 */
function openRecordDialog(sn, item, onSaved) {
  const dialog = $('#record-dialog');
  $('#record-title').textContent = `${item.name} · 人工记录`;
  $('#record-meta').textContent = `车辆 ${sn} · ${item.code} · 目标：${item.target_text.split('\n')[0]}`;
  $('#record-form').reset();
  $('#record-date').value = new Date().toISOString().slice(0, 10);
  const preview = $('#photo-preview');
  preview.style.display = 'none';
  preview.removeAttribute('src');
  dialog.dataset.sn = sn;
  dialog.dataset.code = item.code;
  dialog._photo = '';
  dialog._onSaved = onSaved;
  loadItemRecords(sn, item.code);
  dialog.showModal();
}

async function loadItemRecords(sn, code) {
  const box = $('#item-records');
  box.innerHTML = '<span class="muted">加载中…</span>';
  try {
    const data = await api(`api/records?sn=${encodeURIComponent(sn)}&item=${encodeURIComponent(code)}&limit=8`);
    if (!data.records.length) { box.innerHTML = '<span class="muted">该项还没有人工记录</span>'; return; }
    box.innerHTML = `<table><thead><tr><th>日期</th><th>判定</th><th>备注</th><th>照片</th></tr></thead><tbody>
      ${data.records.map(r => `<tr><td>${esc(r.checked_on)}</td>
        <td><span class="status-pill ${RESULT_CLASS[r.result] || ''}">${esc(RESULT_LABELS[r.result] || r.result)}</span></td>
        <td>${esc(r.note || '')}</td>
        <td>${r.photo ? `<a class="link" href="photos/${encodeURIComponent(r.photo)}" target="_blank">查看</a>` : '—'}</td>
      </tr>`).join('')}</tbody></table>`;
  } catch (err) {
    box.innerHTML = `<span class="muted">${esc(err.message)}</span>`;
  }
}

function watermarkFile(file, text) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      try {
        const maxW = 1600;
        const scale = Math.min(1, maxW / img.width);
        const w = Math.round(img.width * scale);
        const h = Math.round(img.height * scale);
        const canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        const ctx = canvas.getContext('2d');
        ctx.drawImage(img, 0, 0, w, h);
        const barH = Math.max(38, Math.round(h * 0.06));
        ctx.fillStyle = 'rgba(0,0,0,0.55)';
        ctx.fillRect(0, h - barH, w, barH);
        ctx.fillStyle = '#ffffff';
        ctx.font = `${Math.max(13, Math.round(barH * 0.38))}px sans-serif`;
        ctx.textBaseline = 'middle';
        ctx.fillText(text, 12, h - barH / 2);
        resolve(canvas.toDataURL('image/jpeg', 0.85));
      } catch (err) { reject(err); } finally { URL.revokeObjectURL(url); }
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片读取失败')); };
    img.src = url;
  });
}

async function onPhotoPicked(event) {
  const file = event.target.files && event.target.files[0];
  if (!file) return;
  const dialog = $('#record-dialog');
  const preview = $('#photo-preview');
  const now = new Date();
  const stamp = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')} ` +
    `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`;
  const text = `${dialog.dataset.sn} · ${$('#record-title').textContent.replace(' · 人工记录', '')} · ${stamp}`;
  try {
    const dataUrl = await watermarkFile(file, text);
    dialog._photo = dataUrl;
    preview.src = dataUrl;
    preview.style.display = 'block';
    $('#photo-hint').textContent = '已加水印（车号 · 测试项 · 时间），提交时上传。';
  } catch (err) {
    dialog._photo = '';
    toast(err.message, true);
  }
}

async function submitRecord(event) {
  event.preventDefault();
  const dialog = $('#record-dialog');
  const body = {
    sn: dialog.dataset.sn,
    item_code: dialog.dataset.code,
    checked_on: $('#record-date').value,
    result: $('#record-result').value,
    note: $('#record-note').value,
    operator: $('#record-operator').value,
    photo: dialog._photo || '',
  };
  const btn = $('#record-submit');
  btn.disabled = true;
  try {
    await api('api/records', { method: 'POST', body: JSON.stringify(body) });
    dialog.close();
    toast('人工记录已保存');
    if (dialog._onSaved) dialog._onSaved();
    else if (document.body.dataset.page === 'vehicle') renderVehicle();
    else if (document.body.dataset.page === 'records') renderRecords();
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

/* --------------------------------------------------------------- 人工记录 */
async function loadDeletionLog(sn) {
  const box = $('#deletion-rows');
  if (!box) return;
  try {
    const data = await api(`api/records/deleted${sn ? '?sn=' + encodeURIComponent(sn) : ''}`);
    if (!data.deletions.length) {
      box.innerHTML = '<tr><td colspan="6" class="muted" style="text-align:center;padding:24px">暂无删除记录</td></tr>';
      return;
    }
    box.innerHTML = data.deletions.map(r => `<tr>
      <td>${esc((r.deleted_at || '').replace('T', ' ').slice(0, 16))}</td>
      <td>${esc(r.sn)}</td>
      <td>${esc(r.item_code)}</td>
      <td>${esc(r.checked_on)}</td>
      <td class="note">${esc(r.reason || '')}</td>
      <td>${esc(r.deleted_by || '')}</td>
    </tr>`).join('');
  } catch (err) {
    box.innerHTML = `<tr><td colspan="6" class="muted">${esc(err.message)}</td></tr>`;
  }
}

async function renderRecords() {
  const params = new URLSearchParams(location.search);
  const sn = params.get('sn') || '';
  const [catalog, vehicles, data] = await Promise.all([
    loadCatalog(), api('api/vehicles'), api('api/records?limit=300'),
  ]);
  const items = catalog.groups.flatMap(g => g.items);
  const cat = Object.fromEntries(items.map(i => [i.code, i]));

  $('#filter-vehicle').innerHTML = `<option value="">全部车辆</option>` +
    vehicles.vehicles.map(v => `<option value="${esc(v.sn)}"${v.sn === sn ? ' selected' : ''}>${esc(v.sn)} ${esc(v.model || '')}</option>`).join('');
  $('#filter-item').innerHTML = `<option value="">全部测试项</option>` +
    items.map(i => `<option value="${esc(i.code)}">${esc(i.code)} ${esc(i.name)}</option>`).join('');

  const records = data.records.filter(r => !sn || r.sn === sn);
  $('#record-rows').innerHTML = records.length ? records.map(r => {
    const item = cat[r.item_code];
    return `<tr>
      <td>${esc(r.checked_on)}</td>
      <td><a class="link" href="vehicle?sn=${encodeURIComponent(r.sn)}">${esc(r.sn)}</a></td>
      <td>${esc(item ? `${r.item_code} ${item.name}` : r.item_code)}</td>
      <td><span class="status-pill ${RESULT_CLASS[r.result] || ''}">${esc(RESULT_LABELS[r.result] || r.result)}</span></td>
      <td class="note">${esc(r.note || '')}</td>
      <td>${r.photo ? `<a href="photos/${encodeURIComponent(r.photo)}" target="_blank"><img class="thumb" src="photos/${encodeURIComponent(r.photo)}" alt="照片"></a>` : '—'}</td>
      <td>${esc(r.operator || '')}</td>
      <td><button type="button" class="danger" data-del="${r.id}">删除</button></td>
    </tr>`;
  }).join('') : `<tr><td colspan="8" class="muted" style="text-align:center;padding:40px">没有人工记录</td></tr>`;

  const recordById = Object.fromEntries(records.map(r => [String(r.id), r]));
  $$('[data-del]').forEach(btn => btn.addEventListener('click', () => {
    const rec = recordById[btn.dataset.del];
    if (!rec) return;
    const dlg = $('#delete-dialog');
    dlg.dataset.id = btn.dataset.del;
    const item = cat[rec.item_code];
    $('#delete-meta').textContent =
      `${rec.sn} · ${item ? item.name : rec.item_code} · ${rec.checked_on} · ${RESULT_LABELS[rec.result] || rec.result}`;
    $('#delete-reason').value = '';
    dlg.showModal();
  }));
  loadDeletionLog(sn);

  const select = $('#filter-vehicle');
  select.addEventListener('change', () => {
    const q = new URLSearchParams();
    if (select.value) q.set('sn', select.value);
    location.search = q.toString();
  });
  $('#filter-item').addEventListener('change', () => {
    const code = $('#filter-item').value;
    const rows = $$('#record-rows tr');
    rows.forEach(tr => {
      if (!code) { tr.style.display = ''; return; }
      tr.style.display = tr.textContent.includes(code) ? '' : 'none';
    });
  });
}

/* ------------------------------------------------------------------ 每日清洁 */
async function showDailyCleanBanner() {
  if (document.body.dataset.page === 'password') return false;
  try {
    const st = await api('api/daily-clean/status');
    if (!st.after_cutoff || !st.missing || !st.missing.length) return false;
    const main = document.querySelector('main');
    if (!main) return false;
    const box = document.createElement('div');
    box.className = 'pwd-banner daily-banner';
    box.innerHTML = `⚠ 今日（${esc(st.day)}）${esc(st.cutoff)} 后还没有完成每日清洁：${esc(st.missing.join('、'))}。` +
      `请清洁「吸水胶条（CL-08）」并上传照片。 <a href="daily-clean">去每日清洁</a>`;
    main.insertBefore(box, main.firstChild);
    return true;
  } catch (err) {
    return false;
  }
}

async function refreshDailyBanner() {
  const old = document.querySelector('.daily-banner');
  if (old) old.remove();
  return showDailyCleanBanner();
}

function dailyPhotoUrl(name) {
  return name ? `photos/${encodeURIComponent(name)}` : '';
}

async function renderDailyClean() {
  const params = new URLSearchParams(location.search);
  const focusSn = params.get('sn') || '';
  const board = await api('api/daily-clean');
  const items = board.items || [];
  const summary = $('#daily-summary');
  if (summary) {
    summary.innerHTML = `
      <div><label class="field">今日</label><b>${esc(board.day)}</b></div>
      <div><label class="field">每日清洁完成</label><b>${board.done_count} / ${board.enabled_count}</b></div>
      <div><label class="field">提醒</label><span class="muted">${board.after_cutoff
        ? `已过 ${esc(board.cutoff)}，未完成的车辆会在页面顶部提示`
        : `${esc(board.cutoff)} 后仍未完成会在页面顶部提示`}</span></div>`;
  }
  const box = $('#daily-clean');
  if (!items.length) {
    box.innerHTML = `<div class="panel"><span class="muted">还没有登记车辆，请先到「车辆管理」登记。</span></div>`;
  } else {
    box.innerHTML = `<div class="panel"><table><thead><tr>
      <th>车辆</th><th>今日状态</th><th>照片</th><th>执行人</th><th>备注</th><th>更新时间</th><th>启用每日清洁</th><th>操作</th>
    </tr></thead><tbody>${items.map(it => {
      const rec = it.record;
      const state = !it.enabled
        ? '<span class="status-pill">已关闭</span>'
        : (rec ? '<span class="status-pill st-reached">已完成</span>'
               : '<span class="status-pill st-pending">未完成</span>');
      const photo = rec && rec.photo
        ? `<a href="${dailyPhotoUrl(rec.photo)}" target="_blank"><img class="thumb" src="${dailyPhotoUrl(rec.photo)}" alt="每日清洁照片"></a>`
        : '—';
      return `<tr${it.sn === focusSn ? ' style="background:#FFFDF3"' : ''}>
        <td><a class="link" href="vehicle?sn=${encodeURIComponent(it.sn)}">${esc(it.sn)}</a>
          <small class="muted">${esc(it.model || '')}</small></td>
        <td>${state}</td>
        <td>${photo}</td>
        <td>${rec ? esc(rec.operator || '') : '—'}</td>
        <td class="note">${rec ? esc(rec.note || '') : '—'}</td>
        <td>${rec ? esc((rec.updated_at || '').replace('T', ' ').slice(0, 16)) : '—'}</td>
        <td><label><input type="checkbox" data-daily-toggle="${esc(it.sn)}"${it.enabled ? ' checked' : ''}> 启用</label></td>
        <td>${it.enabled ? `<button type="button" class="small" data-daily="${esc(it.sn)}">${rec ? '修改' : '登记每日清洁'}</button>` : '—'}</td>
      </tr>`;
    }).join('')}</tbody></table></div>`;
  }
  $$('[data-daily-toggle]', box).forEach(input => input.addEventListener('change', async () => {
    try {
      await api('api/daily-clean/settings', {
        method: 'POST',
        body: JSON.stringify({ sn: input.dataset.dailyToggle, enabled: input.checked }),
      });
      toast(input.checked ? '已启用每日清洁' : '已关闭每日清洁');
      await renderDailyClean();
      refreshDailyBanner();
    } catch (err) {
      input.checked = !input.checked;
      toast(err.message, true);
    }
  }));
  $$('[data-daily]', box).forEach(btn => btn.addEventListener('click', () => {
    const it = items.find(x => x.sn === btn.dataset.daily);
    if (it) openDailyDialog(it.sn, it.record || null);
  }));
  await renderDailyHistory();
}

async function renderDailyHistory() {
  const box = $('#daily-history');
  if (!box) return;
  try {
    const data = await api('api/daily-clean/history?limit=60');
    const rows = data.records || [];
    box.innerHTML = `<div class="panel"><table><thead><tr>
      <th>日期</th><th>车辆</th><th>照片</th><th>执行人</th><th>备注</th><th>更新时间</th>
    </tr></thead><tbody>${rows.length ? rows.map(r => `<tr>
      <td>${esc(r.day)}</td>
      <td><a class="link" href="vehicle?sn=${encodeURIComponent(r.sn)}">${esc(r.sn)}</a></td>
      <td>${r.photo ? `<a href="${dailyPhotoUrl(r.photo)}" target="_blank"><img class="thumb" src="${dailyPhotoUrl(r.photo)}" alt="每日清洁照片"></a>` : '—'}</td>
      <td>${esc(r.operator || '')}</td>
      <td class="note">${esc(r.note || '')}</td>
      <td>${esc((r.updated_at || '').replace('T', ' ').slice(0, 16))}</td>
    </tr>`).join('') : `<tr><td colspan="6" class="muted" style="text-align:center;padding:30px">还没有每日清洁记录</td></tr>`}
    </tbody></table></div>`;
  } catch (err) {
    box.innerHTML = `<div class="panel"><span class="muted">${esc(err.message)}</span></div>`;
  }
}

function openDailyDialog(sn, record) {
  const dialog = $('#daily-dialog');
  dialog.dataset.sn = sn;
  dialog.dataset.hasPhoto = record && record.photo ? '1' : '0';
  dialog._photo = '';
  $('#daily-meta').textContent = `车辆 ${sn} · 吸水胶条（CL-08） · 每车每天一条，当天可修改`;
  $('#daily-form').reset();
  $('#daily-operator').value = record ? (record.operator || '') : '';
  $('#daily-note').value = record ? (record.note || '') : '';
  const preview = $('#daily-preview');
  if (record && record.photo) {
    preview.src = dailyPhotoUrl(record.photo);
    preview.style.display = 'block';
    $('#daily-photo-hint').textContent = '已上传照片；不选新照片则保持原图，重拍会自动覆盖水印。';
  } else {
    preview.style.display = 'none';
    preview.removeAttribute('src');
    $('#daily-photo-hint').textContent = '照片必填：拍照后会在浏览器端加「车号 · 每日清洁 · 时间」水印再上传。';
  }
  dialog.showModal();
}

async function onDailyPhotoPicked(event) {
  const file = event.target.files && event.target.files[0];
  if (!file) return;
  const dialog = $('#daily-dialog');
  const now = new Date();
  const stamp = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')} ` +
    `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`;
  try {
    const dataUrl = await watermarkFile(file, `${dialog.dataset.sn} · 每日清洁 · ${stamp}`);
    dialog._photo = dataUrl;
    const preview = $('#daily-preview');
    preview.src = dataUrl;
    preview.style.display = 'block';
    $('#daily-photo-hint').textContent = '已加水印（车号 · 每日清洁 · 时间），提交时上传。';
  } catch (err) {
    dialog._photo = '';
    toast(err.message, true);
  }
}

async function submitDailyClean(event) {
  event.preventDefault();
  const dialog = $('#daily-dialog');
  const operator = $('#daily-operator').value.trim();
  if (!operator) { toast('请填写执行人姓名', true); return; }
  if (!dialog._photo && dialog.dataset.hasPhoto !== '1') { toast('请上传照片', true); return; }
  const body = {
    sn: dialog.dataset.sn,
    operator,
    note: $('#daily-note').value.trim(),
    photo: dialog._photo || '',
  };
  const btn = $('#daily-save');
  btn.disabled = true;
  try {
    await api('api/daily-clean', { method: 'POST', body: JSON.stringify(body) });
    dialog.close();
    toast('每日清洁已保存');
    if (document.body.dataset.page === 'daily') {
      await renderDailyClean();
      refreshDailyBanner();
    } else if (document.body.dataset.page === 'vehicle') {
      renderVehicle();
    }
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

/* ------------------------------------------------------------- 软件问题 */
function woStatusLabel(status) {
  return WO_STATUS_LABELS[status] || status || '—';
}

async function renderWorkOrders() {
  const params = new URLSearchParams(location.search);
  const snFilter = params.get('sn') || '';
  const openId = params.get('id') || '';
  const [vehicles, list] = await Promise.all([
    api('api/vehicles'),
    api('api/work-orders' + (snFilter ? '?sn=' + encodeURIComponent(snFilter) : '')),
  ]);
  const select = $('#wo-filter-vehicle');
  if (select) {
    select.innerHTML = `<option value="">全部车辆</option>` +
      (vehicles.vehicles || []).map(v => `<option value="${esc(v.sn)}"${v.sn === snFilter ? ' selected' : ''}>${esc(v.sn)} ${esc(v.model || '')}</option>`).join('');
    select.onchange = () => {
      const q = new URLSearchParams();
      if (select.value) q.set('sn', select.value);
      location.search = q.toString();
    };
  }
  const items = list.items || [];
  $('#wo-list').innerHTML = `<div class="panel"><table><thead><tr>
    <th>工单号</th><th>车辆</th><th>标题</th><th>状态</th><th>当前接收人</th><th>来源报告人</th><th>创建时间</th><th>更新时间</th><th></th>
  </tr></thead><tbody>${items.length ? items.map(it => `<tr>
    <td><a class="link" href="workorders?id=${encodeURIComponent(it.id)}">${esc(it.id)}</a></td>
    <td><a class="link" href="vehicle?sn=${encodeURIComponent(it.sn)}">${esc(it.sn)}</a></td>
    <td>${esc(it.title)}</td>
    <td><span class="status-pill">${esc(woStatusLabel(it.status))}</span></td>
    <td>${it.receiver ? esc(it.receiver) : '<span class="muted">待派单</span>'}</td>
    <td>${esc(it.reporter || '')}</td>
    <td>${esc((it.created_at || '').replace('T', ' ').slice(0, 16))}</td>
    <td>${esc((it.updated_at || '').replace('T', ' ').slice(0, 16))}</td>
    <td><button type="button" class="small" data-wo-view="${esc(it.id)}">查看</button></td>
  </tr>`).join('') : `<tr><td colspan="9" class="muted" style="text-align:center;padding:40px">还没有上报过软件问题</td></tr>`}
  </tbody></table></div>`;
  $$('[data-wo-view]').forEach(btn => btn.addEventListener('click', () => showWorkOrderDetail(btn.dataset.woView)));
  if (openId) await showWorkOrderDetail(openId);
}

async function showWorkOrderDetail(id) {
  const box = $('#wo-detail');
  if (!box) return;
  box.innerHTML = '<div class="panel"><span class="muted">加载工单详情…</span></div>';
  try {
    const row = await api('api/work-orders/' + encodeURIComponent(id));
    const d = row.detail || {};
    const receiver = row.receiver || d.first_receiver || ((d.active_recipients || [])[0] || '');
    const events = d.events || [];
    box.innerHTML = `<div class="panel" style="margin-bottom:16px">
      <div class="group-title"><h2>${esc(row.title || '')}</h2>
        <span><span class="status-pill">${esc(woStatusLabel(row.status))}</span>
          ${row.sync_error ? `<span class="muted" style="margin-left:8px">同步失败：${esc(row.sync_error)}</span>` : ''}</span></div>
      <div class="form-grid" style="font-size:13px">
        <div><label class="field">工单号</label><b>${esc(row.id)}</b></div>
        <div><label class="field">车辆（机器人编号）</label><b>${esc(row.sn)}</b></div>
        <div><label class="field">当前版本</label><b>${esc(row.current_version || '—')}</b></div>
        <div><label class="field">绑定版本测试</label><b>${esc(row.test_version_label || '—')}</b></div>
        <div><label class="field">来源报告人</label><b>${esc(row.reporter || '—')}</b></div>
        <div><label class="field">发起人</label><b>${esc(d.initiator || d.created_by || '—')}</b></div>
        <div><label class="field">创建时间</label><b>${esc((row.created_at || '').replace('T', ' ').slice(0, 19))}</b></div>
        <div><label class="field">更新时间</label><b>${esc((row.updated_at || '').replace('T', ' ').slice(0, 19))}</b></div>
        <div><label class="field">当前接收人</label><b>${receiver ? esc(receiver) : '<span class="muted">尚未派发</span>'}</b></div>
        <div><label class="field">SLA 到期</label><b>${esc(d.sla_due_at ? String(d.sla_due_at).replace('T', ' ').slice(0, 19) : '—')}</b></div>
        <div class="wide"><label class="field">现场现象</label><div style="white-space:pre-wrap">${esc(d.description || '—')}</div></div>
      </div>
      ${receiver ? '' : `<div id="wo-dispatch-box" style="margin-top:14px;border-top:1px solid var(--line);padding-top:12px">
        <label class="field">派单给（可按姓名/职能搜索，全部人员）</label>
        <div class="toolbar" style="margin-bottom:0">
          <div><input id="wo-assignee-search" placeholder="搜索姓名/职能"></div>
          <div style="min-width:260px"><select id="wo-assignee"></select></div>
          <div><button type="button" class="primary" id="wo-dispatch">派单</button></div>
        </div>
        <span id="wo-assignee-hint" class="hint"></span>
      </div>`}
      <div style="margin-top:16px;border-top:1px solid var(--line);padding-top:12px">
        <div class="hint" style="margin-bottom:8px">时间线</div>
        ${events.length ? `<table><thead><tr><th>时间</th><th>类型</th><th>操作人</th><th>内容</th></tr></thead><tbody>
          ${events.map(e => `<tr><td>${esc((e.created_at || '').replace('T', ' ').slice(0, 19))}</td>
            <td>${esc(e.event_type || '')}</td><td>${esc(e.actor || '')}</td>
            <td class="note">${esc(String(e.content || ''))}</td></tr>`).join('')}
        </tbody></table>` : '<span class="muted">暂无事件</span>'}
      </div>
    </div>`;
    if (!receiver) initDispatchBox(row.id);
  } catch (err) {
    box.innerHTML = `<div class="panel"><span class="muted">${esc(err.message)}</span></div>`;
  }
}

function initDispatchBox(workOrderId) {
  const select = $('#wo-assignee');
  const search = $('#wo-assignee-search');
  const btn = $('#wo-dispatch');
  const hint = $('#wo-assignee-hint');
  if (!select || !btn) return;
  let people = [];
  const render = () => {
    const kw = ((search && search.value) || '').trim().toLowerCase();
    const list = people.filter(p => !kw ||
      `${p.display_name} ${p.function} ${p.department} ${p.username}`.toLowerCase().includes(kw));
    select.innerHTML = list.length
      ? list.map(p => `<option value="${esc(p.subject)}">${esc(p.display_name)}${p.function ? ' · ' + esc(p.function) : ''}</option>`).join('')
      : '<option value="">没有匹配的接收人</option>';
    if (hint) hint.textContent = `${list.length} 人可选`;
  };
  api('api/work-orders/assignees').then(data => {
    people = data.assignees || [];
    render();
    if (search) search.addEventListener('input', render);
  }).catch(err => {
    select.innerHTML = '<option value="">加载失败</option>';
    if (hint) hint.textContent = err.message;
  });
  btn.addEventListener('click', async () => {
    const subject = select.value;
    if (!subject) { toast('请选择接收人', true); return; }
    btn.disabled = true;
    try {
      await api(`api/work-orders/${encodeURIComponent(workOrderId)}/dispatch`, {
        method: 'POST', body: JSON.stringify({ subject }) });
      toast('已派单');
      await showWorkOrderDetail(workOrderId);
      renderWorkOrders().catch(() => {});
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
    }
  });
}

async function openWorkOrderDialog(sn) {
  const dialog = $('#workorder-dialog');
  if (!dialog) return;
  const form = $('#wo-form');
  form.reset();
  $('#wo-result').style.display = 'none';
  $('#wo-result').innerHTML = '';
  $('#wo-robot-help').style.display = 'none';
  $('#wo-submit').disabled = false;
  $('#wo-submit').textContent = '创建工单';
  $('#wo-meta').textContent = `车辆 ${sn}`;
  dialog.dataset.sn = sn;
  $('#wo-robot').value = sn;
  $('#wo-current-version').value = '';
  $('#wo-test-version').innerHTML = '<option value="">加载中…</option>';
  dialog.showModal();
  try {
    const options = await api('api/work-orders/options?sn=' + encodeURIComponent(sn));
    if (options.error) {
      toast(options.error, true);
      $('#wo-test-version').innerHTML = '<option value="">不可用</option>';
      $('#wo-submit').disabled = true;
      return;
    }
    const versions = options.test_versions || [];
    $('#wo-test-version').innerHTML = versions.map(v =>
      `<option value="${esc(v.id)}" data-version="${esc(v.version)}"${v.id === options.default_test_version_id ? ' selected' : ''}>${esc(v.version)} · ${esc(v.label)}</option>`).join('');
    const chosen = versions.find(v => v.id === options.default_test_version_id) || versions[0];
    $('#wo-current-version').value = chosen ? chosen.version : '';
    const robot = options.robot || {};
    if (!robot.found) {
      $('#wo-robot-help').style.display = 'block';
      toast('机器人离线，暂时取不到编号，请手动填写完整 vehicle_id', true);
    }
  } catch (err) {
    toast(err.message, true);
    $('#wo-test-version').innerHTML = '<option value="">加载失败</option>';
    $('#wo-submit').disabled = true;
  }
}

async function submitWorkOrder(event) {
  event.preventDefault();
  const dialog = $('#workorder-dialog');
  const sn = dialog.dataset.sn;
  const testSelect = $('#wo-test-version');
  const tvId = testSelect.value;
  const title = $('#wo-title').value.trim();
  const description = $('#wo-desc').value.trim();
  const reporterName = $('#wo-reporter-name').value.trim();
  const currentVersion = $('#wo-current-version').value.trim();
  const needManual = $('#wo-robot-help').style.display !== 'none';
  const manual = needManual ? $('#wo-robot-manual').value.trim() : '';
  if (!title) { toast('请填写标题', true); return; }
  if (!description) { toast('请填写现场现象', true); return; }
  if (!reporterName) { toast('请填写填表人姓名', true); return; }
  if (!tvId) { toast('请选择绑定版本测试', true); return; }
  if (needManual && !manual) { toast('请填写完整的 vehicle_id', true); return; }
  const body = {
    sn, title, description, reporter_name: reporterName,
    test_version_id: tvId, current_version: currentVersion,
  };
  if (manual) body.robot_id = manual;
  const btn = $('#wo-submit');
  btn.disabled = true;
  try {
    const created = await api('api/work-orders', { method: 'POST', body: JSON.stringify(body) });
    $('#wo-result').style.display = 'block';
    $('#wo-result').innerHTML = `工单已创建：<b>${esc(created.id)}</b>　<a class="link" href="workorders?id=${encodeURIComponent(created.id)}">查看详情 →</a>`;
    btn.textContent = '已创建';
    toast('工单已创建：' + created.id);
  } catch (err) {
    toast(err.message, true);
    btn.disabled = false;
  }
}

/* --------------------------------------------------------------- 车辆管理 */
async function renderManage() {
  const data = await api('api/vehicles');
  const rows = data.vehicles;
  $('#manage-rows').innerHTML = rows.length ? rows.map(v => `<tr>
      <td><a class="link" href="vehicle?sn=${encodeURIComponent(v.sn)}">${esc(v.sn)}</a></td>
      <td>${esc(v.model || '—')}</td>
      <td>${esc(v.ip || '—')}</td>
      <td>${esc(v.start_date || '—')}</td>
      <td>${esc(v.note || '—')}</td>
      <td class="muted">${esc((v.updated_at || '').replace('T', ' ').slice(0, 19))}</td>
      <td>
        <button type="button" data-edit="${esc(v.sn)}">编辑</button>
        <button type="button" class="danger" data-del="${esc(v.sn)}">删除</button>
      </td>
    </tr>`).join('') : `<tr><td colspan="7" class="muted" style="text-align:center;padding:40px">尚未登记车辆</td></tr>`;

  function fillForm(v) {
    $('#v-sn').value = v ? v.sn : '';
    $('#v-sn').readOnly = !!v;
    $('#v-model').value = v ? v.model : '';
    $('#v-ip').value = v ? v.ip : '';
    $('#v-start').value = v ? v.start_date : new Date().toISOString().slice(0, 10);
    $('#v-note').value = v ? v.note : '';
    $('#v-form-title').textContent = v ? `编辑车辆 ${v.sn}` : '登记耐久测试车辆';
    $('#v-cancel').style.display = v ? '' : 'none';
  }
  fillForm(null);

  $$('[data-edit]').forEach(btn => btn.addEventListener('click', () => {
    fillForm(rows.find(v => v.sn === btn.dataset.edit));
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }));
  $('#v-cancel').addEventListener('click', () => fillForm(null));

  $$('[data-del]').forEach(btn => btn.addEventListener('click', async () => {
    const sn = btn.dataset.del;
    if (!confirm(`停止监控 ${sn}？车辆登记会删除，人工记录会保留。`)) return;
    try {
      await api(`api/vehicles/${encodeURIComponent(sn)}`, { method: 'DELETE' });
      toast('已删除车辆登记，人工记录已保留');
      renderManage();
    } catch (err) { toast(err.message, true); }
  }));

  $('#v-form').addEventListener('submit', async event => {
    event.preventDefault();
    const sn = $('#v-sn').value.trim();
    const body = {
      model: $('#v-model').value.trim(),
      ip: $('#v-ip').value.trim(),
      start_date: $('#v-start').value,
      note: $('#v-note').value.trim(),
    };
    try {
      const editing = $('#v-sn').readOnly;
      if (editing) await api(`api/vehicles/${encodeURIComponent(sn)}`, { method: 'PATCH', body: JSON.stringify(body) });
      else await api('api/vehicles', { method: 'POST', body: JSON.stringify({ sn, ...body }) });
      toast(editing ? '已保存' : '已登记');
      renderManage();
    } catch (err) { toast(err.message, true); }
  });
}

/* ----------------------------------------------------------- 测试项目定义 */
async function renderCatalog() {
  const catalog = await loadCatalog();
  const counters = catalog.counters || {};
  $('#catalog-groups').innerHTML = catalog.groups.map(group => `
    <div class="panel" style="margin-bottom:18px">
      <div class="group-title"><h2>${esc(group.name)}</h2><span>${group.items.length} 项</span></div>
      <table><thead><tr><th style="width:9%">编码</th><th style="width:15%">测试项</th>
        <th style="width:26%">目标（${esc(catalog.baseline)}）</th>
        <th style="width:20%">监测口径</th><th style="width:30%">测试条件 / 备注</th></tr></thead><tbody>
      ${group.items.map(item => {
        const binding = item.metrics.length
          ? item.metrics.map(m => {
            const meta = counters[m.counter] || {};
            const src = meta.pending ? '待确认' : (SOURCE_LABELS[meta.source] || '实测');
            const target = m.monitor ? '监控读数' : `≥ ${fmt(m.target)}${esc(m.unit)}`;
            return `<div>${esc(COUNTER_LABELS[m.counter] || m.counter)} ${target}
              <span class="chip"><span class="tag ${meta.pending ? '' : 'real'}">${esc(src)}</span></span></div>`;
          }).join('')
          : '<span class="chip"><span class="tag manual">人工</span>按人工记录判定通过 / 异常</span>';
        return `<tr>
          <td class="muted">${esc(item.code)}</td>
          <td><b>${esc(item.name)}</b></td>
          <td class="target"><p>${esc(item.target_text)}</p></td>
          <td>${binding}${item.note ? `<div class="hint">${esc(item.note)}</div>` : ''}</td>
          <td class="target"><p>${esc(item.condition || '—')}</p>
            ${item.remark ? `<div class="hint">备注：${esc(item.remark)}</div>` : ''}</td>
        </tr>`;
      }).join('')}
      </tbody></table>
    </div>`).join('');
}

/* ------------------------------------------------------------------ 启动 */
const DIALOG_HTML = `
<dialog id="record-dialog">
  <h3 id="record-title">人工记录</h3>
  <p id="record-meta" class="muted" style="font-size:12px"></p>
  <form id="record-form">
    <div class="form-grid">
      <div><label class="field">记录日期</label><input type="date" id="record-date" required></div>
      <div><label class="field">判定</label>
        <select id="record-result" required>
          <option value="normal">正常</option>
          <option value="wear">轻微磨损（继续观察）</option>
          <option value="abnormal">异常（需处理）</option>
        </select></div>
      <div><label class="field">执行人</label><input id="record-operator" placeholder="姓名"></div>
      <div><label class="field">照片（自动加水印）</label>
        <input type="file" id="record-photo" accept="image/*" capture="environment"></div>
      <div class="wide"><label class="field">备注</label>
        <textarea id="record-note" placeholder="磨损量、异响、渗漏位置等"></textarea></div>
    </div>
    <p id="photo-hint" class="hint">照片会在浏览器端烧录「车号 · 测试项 · 时间」水印后上传。</p>
    <img id="photo-preview" class="photo-preview" alt="照片预览">
    <div class="dialog-actions">
      <button type="button" id="record-close">取消</button>
      <button type="submit" id="record-submit" class="primary">保存周检</button>
    </div>
  </form>
  <div style="margin-top:18px;border-top:1px solid var(--line);padding-top:12px">
    <div class="hint" style="margin-bottom:8px">最近记录</div>
    <div id="item-records"></div>
  </div>
</dialog>
<dialog id="delete-dialog">
  <h3>删除人工记录</h3>
  <p id="delete-meta" class="muted" style="font-size:12px"></p>
  <form id="delete-form">
    <label class="field">删除原因（必填）</label>
    <textarea id="delete-reason" required placeholder="例如：录入错误、重复登记、照片不符，需说明具体情况"></textarea>
    <p class="hint">删除后记录会进入「删除记录」审计，原因和操作人都会保留。</p>
    <div class="dialog-actions">
      <button type="button" id="delete-cancel">取消</button>
      <button type="submit" id="delete-confirm" class="danger">确认删除</button>
    </div>
  </form>
</dialog>
<dialog id="daily-dialog">
  <h3>每日清洁 · 吸水胶条</h3>
  <p id="daily-meta" class="muted" style="font-size:12px"></p>
  <form id="daily-form">
    <div class="form-grid">
      <div><label class="field">执行人（必填）</label><input id="daily-operator" placeholder="姓名" required></div>
      <div><label class="field">照片（必填，自动加水印）</label>
        <input type="file" id="daily-photo" accept="image/*" capture="environment"></div>
      <div class="wide"><label class="field">备注（选填）</label>
        <textarea id="daily-note" placeholder="例如：胶条已擦拭干净"></textarea></div>
    </div>
    <p id="daily-photo-hint" class="hint">照片会在浏览器端烧录「车号 · 每日清洁 · 时间」水印后上传。</p>
    <img id="daily-preview" class="photo-preview" alt="照片预览">
    <div class="dialog-actions">
      <button type="button" id="daily-cancel">取消</button>
      <button type="submit" id="daily-save" class="primary">保存每日清洁</button>
    </div>
  </form>
</dialog>
<dialog id="workorder-dialog">
  <h3>上报软件问题</h3>
  <p id="wo-meta" class="muted" style="font-size:12px"></p>
  <form id="wo-form">
    <div class="form-grid">
      <div><label class="field">来源</label><input id="wo-source" value="测试反馈" readonly></div>
      <div><label class="field">绑定版本测试</label><select id="wo-test-version" required></select></div>
      <div><label class="field">标题（必填）</label><input id="wo-title" required></div>
      <div><label class="field">机器人编号</label><input id="wo-robot" readonly></div>
      <div><label class="field">当前版本</label><input id="wo-current-version"></div>
      <div><label class="field">填表人姓名（必填）</label><input id="wo-reporter-name" placeholder="例如 张三" required></div>
      <div class="wide"><label class="field">现场现象（必填）</label>
        <textarea id="wo-desc" required placeholder="软件问题的现象、复现步骤、发生时间等"></textarea></div>
    </div>
    <div id="wo-robot-help" class="hint" style="display:none;margin-top:8px">
      机器人离线，暂时取不到编号，可手动填写完整 vehicle_id：
      <input id="wo-robot-manual" placeholder="例如 2602000891" style="margin-top:4px">
    </div>
    <div id="wo-result" class="hint" style="display:none;margin-top:10px"></div>
    <div class="dialog-actions">
      <button type="button" id="wo-cancel">取消</button>
      <button type="submit" id="wo-submit" class="primary">创建工单</button>
    </div>
  </form>
</dialog>`;

async function showPasswordSuggestion() {
  if (document.body.dataset.page === 'password') return;
  try {
    const me = await api('api/me');
    if (me.password_changed || sessionStorage.getItem('pwd-suggest-dismissed')) return;
    const main = document.querySelector('main');
    if (!main) return;
    const box = document.createElement('div');
    box.className = 'pwd-banner';
    box.innerHTML = `你正在使用初始密码，建议修改后再继续使用。
      <a href="password">现在修改</a>
      <button type="button">稍后</button>`;
    box.querySelector('button').addEventListener('click', () => {
      sessionStorage.setItem('pwd-suggest-dismissed', '1');
      box.remove();
    });
    main.insertBefore(box, main.firstChild);
  } catch (err) { /* 未登录时会跳转登录页 */ }
}

async function boot() {
  setActiveNav();
  tickClock();
  setInterval(tickClock, 30000);
  if (!$('#record-dialog')) document.body.insertAdjacentHTML('beforeend', DIALOG_HTML);
  const asideBottom = document.querySelector('.aside-bottom');
  if (asideBottom && !asideBottom.querySelector('.logout-link')) {
    const link = document.createElement('a');
    link.className = 'logout-link';
    link.href = 'logout';
    link.textContent = '退出登录';
    asideBottom.appendChild(link);
    const pwd = document.createElement('a');
    pwd.className = 'logout-link';
    pwd.href = 'password';
    pwd.textContent = '修改密码';
    asideBottom.appendChild(pwd);
  }
  showDailyCleanBanner().then(shown => { if (!shown) showPasswordSuggestion(); });
  const page = document.body.dataset.page;
  $('#record-form').addEventListener('submit', submitRecord);
  $('#record-photo').addEventListener('change', onPhotoPicked);
  $('#record-close').addEventListener('click', () => $('#record-dialog').close());
  $('#delete-cancel').addEventListener('click', () => $('#delete-dialog').close());
  $('#delete-form').addEventListener('submit', async event => {
    event.preventDefault();
    const dlg = $('#delete-dialog');
    const reason = $('#delete-reason').value.trim();
    if (!reason) { toast('请填写删除原因', true); return; }
    const btn = $('#delete-confirm');
    btn.disabled = true;
    try {
      await api(`api/records/${dlg.dataset.id}`, {
        method: 'DELETE', body: JSON.stringify({ reason }) });
      dlg.close();
      toast('已删除并记录原因');
      renderRecords();
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });
  const dailyForm = $('#daily-form');
  if (dailyForm) dailyForm.addEventListener('submit', submitDailyClean);
  const dailyPhoto = $('#daily-photo');
  if (dailyPhoto) dailyPhoto.addEventListener('change', onDailyPhotoPicked);
  const dailyCancel = $('#daily-cancel');
  if (dailyCancel) dailyCancel.addEventListener('click', () => $('#daily-dialog').close());
  const woForm = $('#wo-form');
  if (woForm) woForm.addEventListener('submit', submitWorkOrder);
  const woCancel = $('#wo-cancel');
  if (woCancel) woCancel.addEventListener('click', () => $('#workorder-dialog').close());
  const woVersion = $('#wo-test-version');
  if (woVersion) woVersion.addEventListener('change', () => {
    const opt = woVersion.options[woVersion.selectedIndex];
    if (opt && opt.dataset.version) $('#wo-current-version').value = opt.dataset.version;
  });
  try {
    if (page === 'overview') {
      await renderOverview();
      setInterval(() => renderOverview().catch(() => {}), 3600000);
    } else if (page === 'vehicle') {
      await renderVehicle();
      setInterval(() => renderVehicle().catch(() => {}), 3600000);
    } else if (page === 'records') {
      await renderRecords();
    } else if (page === 'manage') {
      await renderManage();
    } else if (page === 'catalog') {
      await renderCatalog();
    } else if (page === 'daily') {
      await renderDailyClean();
    } else if (page === 'workorders') {
      await renderWorkOrders();
    }
  } catch (err) {
    toast(err.message, true);
    const box = $('#error');
    if (box) box.textContent = err.message;
  }
}

document.addEventListener('DOMContentLoaded', boot);

/* 平台切换：9443 出厂检验 / 9444 生产耐久 / 9445 耐久测试（同一主机，换端口跳转） */
(function () {
 if (typeof document === 'undefined' || typeof location === 'undefined') return;
 var PAGES = [[9443, '出厂检验'], [9444, '生产耐久'], [9445, '耐久测试']];
 var here = String(location.port || '');
 var host = location.hostname || '127.0.0.1';
 var bar = document.createElement('div');
 bar.className = 'app-switcher';
 bar.setAttribute('role', 'navigation');
 bar.setAttribute('aria-label', '平台切换');
 for (var i = 0; i < PAGES.length; i++) {
  var a = document.createElement('a');
  a.href = location.protocol + '//' + host + ':' + PAGES[i][0] + '/';
  a.textContent = PAGES[i][1];
  if (String(PAGES[i][0]) === here) { a.className = 'active'; a.setAttribute('aria-current', 'page'); }
  bar.appendChild(a);
 }
 function mount() { if (!document.querySelector('.app-switcher')) document.body.appendChild(bar); }
 if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
 else mount();
})();
