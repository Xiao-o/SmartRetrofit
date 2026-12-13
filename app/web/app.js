/* ============================================================
   网页工作台前端逻辑（原生 JS，无框架、无 CDN）
   数据全部来自 /api/web/*，与桌面端共用同一份引擎状态。
   ============================================================ */
'use strict';

/* ------------------------------------------------------------ 全局状态 */
const S = {
  page: 'monitor',
  boot: null,          // /api/web/bootstrap 全量
  layout: 4,           // 1 / 4 / 9
  pageIdx: 0,
  boxes: true,
  evSev: '',
  evKeyword: '',
  evUnack: false,
  evLimit: 50,
  logTab: 'push',
  ai: {},
  timerTicker: 0,
  timerPage: 0,
  setDraft: {},        // 设置页草稿
};

const SEV_ZH = { critical: '紧急', warning: '重要', info: '一般' };
const SEV_CLS = { critical: 'crit', warning: 'warning', info: 'info' };
const WD_ZH = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
const TILE_SVG = '<svg viewBox="0 0 24 24"><rect x="2.5" y="5" width="19" height="12.5" rx="2"/><path d="M8 20.5h8M12 17.5v3"/></svg>';

/* 类别英文名 -> 中文（与桌面端 CLASS_ZH 一致） */
function zhClass(k) {
  const c = ((S.boot && S.boot.classes) || []).find(x => x.key === k);
  return c && c.zh && c.zh !== k ? c.zh : k;
}

/* ------------------------------------------------------------ 工具 */
const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
  c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function toast(msg, type, ms) {
  const el = document.createElement('div');
  el.className = 'toast ' + (type || '');
  el.textContent = msg;
  $('#toasts').appendChild(el);
  setTimeout(() => el.remove(), ms || 2600);
}

async function api(path, opt) {
  opt = opt || {};
  const init = { method: opt.method || 'GET', headers: {} };
  if (opt.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = typeof opt.body === 'string' ? opt.body : JSON.stringify(opt.body);
  }
  let r;
  try {
    r = await fetch(path, init);
  } catch (e) {
    throw new Error('连不上服务，检查电脑端是否在运行');
  }
  const txt = await r.text();
  let j;
  try { j = txt ? JSON.parse(txt) : {}; } catch (e) { j = { ok: false, error: txt.slice(0, 180) }; }
  if (!r.ok || j.ok === false) throw new Error(j.error || j.msg || ('HTTP ' + r.status));
  return j;
}

function fmtTime(ts, text) {
  if (text) return text;
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/* ------------------------------------------------------------ 导航 */
const PAGE_META = {
  monitor:    ['实时监控', '多路画面实时查看，识别框与桌面端一致'],
  ai:         ['AI 值班员', '对接视觉大模型，按间隔分析画面并留存结论'],
  ask:        ['智能问答', '用自然语言查询通行量、告警与现场情况'],
  devices:    ['设备管理', '监控通道的接入、启停与报警类别设置'],
  rules:      ['规则策略', '报警规则一览，可在这里快速启停'],
  events:     ['事件中心', '按等级与关键词筛选，查看抓图与详情'],
  triggerlog: ['触发日志', '事件推送明细与程序运行日志'],
  settings:   ['系统设置', '识别参数、报警、录像与存储策略'],
};

function goto(page) {
  if (!PAGE_META[page]) return;
  S.page = page;
  $$('#nav a').forEach(a => a.classList.toggle('on', a.dataset.page === page));
  $$('.page').forEach(p => p.classList.toggle('on', p.id === 'pg-' + page));
  const m = PAGE_META[page];
  $('#pgTitle').textContent = m[0];
  $('#pgDesc').textContent = m[1];
  location.hash = page;
  document.body.classList.toggle('full-monitor', page === 'monitor');
  // 离开监控页时释放 MJPEG 连接，省带宽也省 CPU
  if (page !== 'monitor') {
    $$('#wall img').forEach(im => { im.src = ''; });
    $('#viewer').hidden = true;
  } else {
    buildWall();
  }
  clearInterval(S.timerPage);
  if (page === 'events' || page === 'triggerlog') {
    S.timerPage = setInterval(() => { page === 'events' ? loadEvents() : loadLogs(); }, 8000);
  }
  if (page === 'ai') { loadAi(); S.timerPage = setInterval(loadAi, 8000); }
  if (page === 'devices') renderDevices();
  if (page === 'rules') renderRules();
  if (page === 'events') loadEvents();
  if (page === 'triggerlog') loadLogs();
  if (page === 'settings') renderSettings();
}

/* ------------------------------------------------------------ 首屏 */
async function boot() {
  let d;
  try {
    d = await api('/api/web/bootstrap');
  } catch (e) {
    document.body.innerHTML = '<div style="padding:40px;font-size:14px;color:#ff8ba1">' +
      '无法连接桌面端服务：' + esc(e.message) + '</div>';
    return;
  }
  S.boot = d;
  S.ai = d.ai || {};
  $('#brandSub').textContent = '网页工作台 v' + d.ver;
  $('#sfApi').textContent = (d.status && d.status.api) ? d.status.api.replace('http://', '') : '—';
  $('#sfState').textContent = '运行中';
  paintTop(d.status, d.stats);
  renderMonitorChrome();
  buildWall();
  renderAI();
  renderDevices();
  renderRules();
  renderEvents(d.events || []);
  renderAskChips();
  renderSettings();
  S.timerTicker = setInterval(tickTop, 4000);
  // 默认进入 hash 指定的页
  const h = (location.hash || '').replace('#', '');
  goto(PAGE_META[h] ? h : 'monitor');
}

async function tickTop() {
  if (document.hidden) return;
  try {
    const d = await api('/api/web/ticker');
    paintTop(d.status, d.stats);
    if (S.boot) S.boot.streams = d.streams;
    if (S.page === 'monitor') syncTileState(d.streams);
  } catch (e) { /* 服务重启中，静默 */ }
}

function paintTop(st, stats) {
  if (!st) return;
  const on = st.online || 0, tot = st.total || 0;
  $('#tOnline').textContent = on + ' / ' + tot;
  $('#ledOnline').className = 'led ' + (tot && on === tot ? 'ok' : on ? 'warn' : 'crit');
  $('#tCpu').textContent = (st.cpu != null ? st.cpu + '%' : '—');
  $('#tIp').textContent = st.ip || '—';
  if (stats) {
    $('#tEvents').textContent = stats.total || 0;
  }
  const dot = $('#navEventDot');
  if (stats && stats.unack > 0) { dot.hidden = false; dot.title = stats.unack + ' 条未确认'; }
  else dot.hidden = true;
}

/* ------------------------------------------------------------ 实时监控 */
function renderMonitorChrome() {
  $$('#segLayout button').forEach(b => {
    b.onclick = () => {
      $$('#segLayout button').forEach(x => x.classList.toggle('on', x === b));
      S.layout = parseInt(b.dataset.v, 10); S.pageIdx = 0; buildWall();
    };
  });
  $('#pgPrev').onclick = () => { S.pageIdx = Math.max(0, S.pageIdx - 1); buildWall(); };
  $('#pgNext').onclick = () => { S.pageIdx += 1; buildWall(); };
  $('#ckBoxes').onchange = e => { S.boxes = e.target.checked; buildWall(); };
  $('#viewer').onclick = () => { $('#viewer').hidden = true; };
  $('#wall').addEventListener('wheel', e => {
    if (S.layout !== 1) { e.preventDefault(); return; }
    e.preventDefault();
    const n = activeStreams().length;
    if (!n) return;
    S.pageIdx = (S.pageIdx + (e.deltaY > 0 ? 1 : -1) + n) % n;
    buildWall();
  }, { passive: false });
}

function activeStreams() {
  const list = (S.boot && S.boot.streams) || [];
  return list.filter(s => s.enabled !== 0);
}

function buildWall() {
  const wall = $('#wall');
  if (!wall) return;
  wall.className = 'wall c' + (S.layout === 1 ? 1 : S.layout === 4 ? 2 : 3);
  const list = activeStreams();
  const per = S.layout;
  const pages = Math.max(1, Math.ceil(list.length / per));
  if (S.pageIdx >= pages) S.pageIdx = pages - 1;
  if (S.pageIdx < 0) S.pageIdx = 0;
  $('#pgNum').textContent = (S.pageIdx + 1) + '/' + pages;
  $('#wallFootL').textContent = list.length + ' 路启用 · 共 ' + pages + ' 页 · ' +
    (S.layout === 1 ? '单画面（滚轮切通道）' : S.layout === 4 ? '四分屏' : '九分屏');
  const slice = list.slice(S.pageIdx * per, S.pageIdx * per + per);
  const w = S.layout === 1 ? 1600 : S.layout === 4 ? 960 : 640;
  let html = '';
  for (let i = 0; i < per; i++) {
    const s = slice[i];
    if (!s) { html += '<div class="tile"><div class="ph">' + TILE_SVG + '<span>无通道</span></div></div>'; continue; }
    const q = S.boxes ? '&boxes=1' : '&boxes=0';
    html += '<div class="tile" data-id="' + s.id + '">' +
      '<img alt="' + esc(s.name) + '" src="/stream/' + s.id + '?w=' + w + '&q=70&fps=10' + q + '">' +
      '<div class="tl">' + esc(s.name) + '</div>' +
      '<div class="tr"><i class="led ' + (s.status === 'online' ? 'ok' : s.status === 'error' ? 'crit' : '') + '"></i>' +
      '<span>' + (s.status === 'online' ? '在线' : s.status === 'error' ? '异常' : '连接中') + '</span></div>' +
      '<div class="tf"><span>' + (s.fps || 0) + ' fps</span><span>' + esc((s.error || '').slice(0, 40)) + '</span></div>' +
      '</div>';
  }
  wall.innerHTML = html;
  $$('#wall .tile[data-id]').forEach(t => {
    t.onclick = () => {
      const im = $('img', t);
      if (!im || !im.src) return;
      $('#viewerImg').src = im.src.replace(/w=\d+/, 'w=1600');
      $('#viewer').hidden = false;
    };
  });
}

function syncTileState(streams) {
  if (!streams || !S.boot) return;
  S.boot.streams = streams.map(s => Object.assign({ enabled: 1 }, s));
  $$('#wall .tile[data-id]').forEach(t => {
    const s = streams.find(x => String(x.id) === t.dataset.id);
    if (!s) return;
    const led = $('.tr .led', t);
    if (led) led.className = 'led ' + (s.status === 'online' ? 'ok' : s.status === 'error' ? 'crit' : '');
  });
}

/* ------------------------------------------------------------ 设备管理 */
function renderDevices() {
  const tbody = $('#tbDevices tbody');
  const devs = (S.boot && S.boot.devices) || [];
  const streams = (S.boot && S.boot.streams) || [];
  $('#devSum').textContent = devs.length + ' 个通道，启用 ' +
    devs.filter(d => d.enabled).length + ' 路';
  if (!devs.length) {
    tbody.innerHTML = '<tr><td colspan="8" class="empty">还没有通道，点「+ 新增通道」接入摄像头</td></tr>';
    return;
  }
  tbody.innerHTML = devs.map(d => {
    const st = streams.find(s => s.id === d.id) || {};
    const on = st.status === 'online';
    const cls = on ? 'ok' : st.status === 'error' ? 'crit' : d.enabled ? 'warning' : 'off';
    const txt = on ? '在线' : st.status === 'error' ? '异常' : d.enabled ? '连接中' : '停用';
    const cs = d.alarm_classes || [];
    return '<tr data-id="' + d.id + '">' +
      '<td><span class="tag ' + cls + '">' + txt + '</span></td>' +
      '<td class="nowrap"><b>' + esc(d.name || ('通道' + d.id)) + '</b></td>' +
      '<td class="mono">' + esc(d.ip || '—') + '</td>' +
      '<td class="nowrap mono" title="' + esc(d.rtsp_url || '') + '">' + esc(d.rtsp_url || '—') + '</td>' +
      '<td>' + (d.group_name ? '<span class="tag">' + esc(d.group_name) + '</span>' : '—') + '</td>' +
      '<td>' + (cs.length ? esc(cs.map(zhClass).join('、')) : '<span class="sub">全部类别</span>') + '</td>' +
      '<td>' + (d.detect ? '<span class="tag blue">识别</span>' : '<span class="tag off">不识别</span>') + '</td>' +
      '<td><button class="btn sm ghost" data-act="edit">编辑</button> ' +
      '<button class="btn sm ghost" data-act="del">删除</button></td>' +
      '</tr>';
  }).join('');
  $$('#tbDevices tbody tr[data-id]').forEach(tr => {
    const id = parseInt(tr.dataset.id, 10);
    tr.querySelector('[data-act="edit"]').onclick = () => devForm(id);
    tr.querySelector('[data-act="del"]').onclick = async () => {
      if (!confirm('确定删除该通道？历史事件与抓图会保留。')) return;
      try {
        await api('/api/web/devices/' + id + '/delete', { method: 'POST' });
        toast('已删除', 'ok');
        refreshDevices();
      } catch (e) { toast(e.message, 'err'); }
    };
  });
}

async function refreshDevices() {
  try {
    const b = await api('/api/web/bootstrap');
    S.boot.devices = b.devices; S.boot.streams = b.streams;
    paintTop(b.status, b.stats);
    renderDevices(); buildWall(); renderRules();
  } catch (e) { toast(e.message, 'err'); }
}

function devForm(id) {
  const d = ((S.boot && S.boot.devices) || []).find(x => x.id === id) || {};
  const classes = (S.boot && S.boot.classes) || [];
  const picked = new Set(d.alarm_classes || []);
  const common = ['person', 'car', 'truck', 'bus', 'motorcycle', 'bicycle', 'dog', 'cat'];
  $('#mdTitle').textContent = id ? '编辑通道' : '新增通道';
  $('#mdBody').innerHTML =
    rowText('通道名称', 'f_name', d.name || '', '例如：东门入口') +
    rowText('播放地址', 'f_url', d.rtsp_url || '', 'rtsp://admin:密码@192.168.1.64:554/Streaming/Channels/101') +
    rowText('设备 IP', 'f_ip', d.ip || '', '可留空，从地址里自动识别') +
    rowText('端口', 'f_port', d.port || 554, '', 'number') +
    rowText('通道号', 'f_ch', d.channel || 1, '', 'number') +
    rowText('分组', 'f_group', d.group_name || '', '例如：一号门 / 仓库') +
    rowText('用户名', 'f_user', '', '留空表示不修改已保存的账号') +
    rowText('密码', 'f_pass', '', '留空表示不修改已保存的密码', 'password') +
    '<div class="row"><span>启用</span><div class="ctl">' + ck('f_en', d.enabled !== 0) +
      '<span class="sub" style="margin-left:14px">关闭后不拉流、不识别</span></div></div>' +
    '<div class="row"><span>AI 识别</span><div class="ctl">' + ck('f_det', d.detect !== 0) +
      '<span class="sub" style="margin-left:14px">关闭仍可观看画面</span></div></div>' +
    '<div class="row"><span>车牌识别</span><div class="ctl">' + ck('f_plate', d.plate_on !== 0) + '</div></div>' +
    '<div class="row"><span>报警类别</span><div class="ctl"><div style="flex:1">' +
      '<div class="cls-pick">' + common.map(k => {
        const zh = (classes.find(c => c.key === k) || {}).zh || k;
        return '<label><input type="checkbox" data-cls="' + k + '"' + (picked.has(k) ? ' checked' : '') + '>' + esc(zh) + '</label>';
      }).join('') + '</div><div class="hint" style="margin-top:6px">不勾选 = 全部类别都参与报警</div></div></div></div>';

  $('#modalMask').hidden = false;
  $('#mdOk').onclick = async () => {
    const body = {
      id: id || 0,
      name: val('f_name').trim(),
      rtsp_url: val('f_url').trim(),
      ip: val('f_ip').trim(),
      port: parseInt(val('f_port') || '554', 10),
      channel: parseInt(val('f_ch') || '1', 10),
      group_name: val('f_group').trim(),
      username: val('f_user').trim(),
      password: val('f_pass'),
      enabled: checked('f_en'),
      detect: checked('f_det'),
      plate_on: checked('f_plate'),
      alarm_classes: $$('#mdBody [data-cls]').filter(c => c.checked).map(c => c.dataset.cls),
    };
    if (!body.name) return toast('通道名称不能为空', 'err');
    if (!body.rtsp_url) return toast('播放地址不能为空', 'err');
    try {
      const r = await api('/api/web/devices', { method: 'POST', body });
      $('#modalMask').hidden = true;
      toast(r.msg || '已保存', 'ok');
      refreshDevices();
    } catch (e) { toast(e.message, 'err'); }
  };
}

function rowText(label, id, value, ph, type) {
  return '<div class="row"><span>' + label + '</span><div class="ctl">' +
    '<input id="' + id + '" type="' + (type || 'text') + '" value="' + esc(value) + '"' +
    ' placeholder="' + esc(ph || '') + '"></div></div>';
}
function ck(id, on) {
  return '<input type="checkbox" id="' + id + '" class="cb"' + (on ? ' checked' : '') + '>';
}
function val(id) { const e = $('#' + id); return e ? e.value : ''; }
function checked(id) { const e = $('#' + id); return !!(e && e.checked); }

/* ------------------------------------------------------------ 规则 */
function renderRules() {
  const tbody = $('#tbRules tbody');
  const rules = (S.boot && S.boot.rules) || [];
  const devs = (S.boot && S.boot.devices) || [];
  const on = rules.filter(r => r.enabled).length;
  $('#ruleSum').textContent = rules.length + ' 条规则，启用 ' + on + ' 条';
  if (!rules.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="empty">还没有规则，请先在桌面端「规则策略」新建</td></tr>';
    return;
  }
  const devName = ids => {
    if (!ids || !ids.length) return '<span class="sub">全部通道</span>';
    return ids.map(i => {
      const d = devs.find(x => x.id === i);
      return esc(d ? (d.name || ('通道' + i)) : ('#' + i));
    }).join('、');
  };
  const winText = r => {
    const wd = String(r.weekdays || '').trim();
    const t0 = String(r.time_start || '').trim(), t1 = String(r.time_end || '').trim();
    if (!wd && !t0 && !t1) return '<span class="sub">全天</span>';
    let w = '每天';
    if (wd && /^[1-7](,[1-7])*$/.test(wd)) {
      const ds = wd.split(',');
      w = ds.length === 7 ? '每天' : ds.map(d => WD_ZH[parseInt(d, 10) - 1]).join('、');
    } else if (wd) w = wd;
    return esc(w + ' ' + (t0 || '00:00') + '-' + (t1 || '23:59'));
  };
  tbody.innerHTML = rules.map(r => {
    const sv = SEV_CLS[r.severity] || 'info';
    return '<tr data-id="' + r.id + '">' +
      '<td><button class="btn sm ' + (r.enabled ? 'primary' : 'ghost') + '" data-act="tg">' +
        (r.enabled ? '已启用' : '已停用') + '</button></td>' +
      '<td class="nowrap"><b>' + esc(r.name || ('规则' + r.id)) + '</b></td>' +
      '<td class="nowrap">' + devName(r.device_ids) + '</td>' +
      '<td class="nowrap">' + ((r.classes && r.classes.length) ? esc(r.classes.map(zhClass).join('、')) : '<span class="sub">全部</span>') + '</td>' +
      '<td><span class="tag ' + sv + '">' + (SEV_ZH[r.severity] || r.severity || '—') + '</span></td>' +
      '<td class="mono">' + (r.conf != null ? Number(r.conf).toFixed(2) : '—') + '</td>' +
      '<td class="mono">' + (r.cooldown != null ? r.cooldown + 's' : '—') + '</td>' +
      '<td class="nowrap">' + winText(r) + '</td>' +
      '<td class="nowrap sub">' + esc(r.remark || '') + '</td>' +
      '</tr>';
  }).join('');
  $$('#tbRules tbody tr[data-id]').forEach(tr => {
    const id = parseInt(tr.dataset.id, 10);
    $('[data-act="tg"]', tr).onclick = async () => {
      try {
        const r = await api('/api/web/rules/' + id + '/toggle', { method: 'POST' });
        toast(r.enabled ? '规则已启用' : '规则已停用', 'ok');
        const b = await api('/api/web/bootstrap'); S.boot.rules = b.rules; renderRules();
      } catch (e) { toast(e.message, 'err'); }
    };
  });
}

/* ------------------------------------------------------------ 事件 */
async function loadEvents(append) {
  const q = new URLSearchParams();
  q.set('limit', S.evLimit);
  if (S.evSev) q.set('severity', S.evSev);
  if (S.evKeyword) q.set('q', S.evKeyword);
  if (S.evUnack) q.set('unack', '1');
  try {
    const d = await api('/api/web/events?' + q.toString());
    renderEvents(d.items || []);
    $('#btnEvMore').style.display = (d.count >= S.evLimit) ? '' : 'none';
  } catch (e) { toast(e.message, 'err'); }
}

function renderEvents(items) {
  const tbody = $('#tbEvents tbody');
  if (!items || !items.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="empty">没有符合条件的告警记录</td></tr>';
    return;
  }
  tbody.innerHTML = items.map(e => {
    const sv = SEV_CLS[e.severity] || 'info';
    const thumb = e.snapshot_url
      ? '<img class="thumb" loading="lazy" src="' + e.snapshot_url + '" alt="抓图">'
      : '<div class="thumb-ph">无图</div>';
    const ack = Number(e.ack) ? '<span class="tag ok">已确认</span>' : '<span class="tag off">待确认</span>';
    return '<tr data-id="' + e.id + '">' +
      '<td>' + thumb + '</td>' +
      '<td><span class="tag ' + sv + '">' + (SEV_ZH[e.severity] || e.severity) + '</span></td>' +
      '<td class="mono nowrap">' + fmtTime(e.ts, e.ts_text) + '</td>' +
      '<td class="nowrap">' + esc(e.device_name || ('通道' + (e.device_id || 0))) + '</td>' +
      '<td class="nowrap">' + esc(e.rule_name || '—') + '</td>' +
      '<td class="nowrap">' + esc(e.obj_label || (e.obj_class ? zhClass(e.obj_class) : '—')) + '</td>' +
      '<td class="mono">' + (e.conf != null ? Math.round(Number(e.conf) * 100) + '%' : '—') + '</td>' +
      '<td>' + ack + '</td>' +
      '<td><button class="btn sm ghost" data-act="view">详情</button>' +
      (Number(e.ack) ? '' : ' <button class="btn sm ghost" data-act="ack">确认</button>') + '</td>' +
      '</tr>';
  }).join('');
  $$('#tbEvents tbody tr[data-id]').forEach(tr => {
    const id = parseInt(tr.dataset.id, 10);
    const row = items.find(x => x.id === id);
    tr.onclick = ev => {
      if (ev.target.closest('[data-act]')) return;
      openEvent(row);
    };
    const bv = tr.querySelector('[data-act="view"]');
    if (bv) bv.onclick = () => openEvent(row);
    const ba = tr.querySelector('[data-act="ack"]');
    if (ba) ba.onclick = async () => {
      try {
        await api('/api/events/' + id + '/ack', { method: 'POST', body: { by: 'web' } });
        toast('已确认', 'ok');
        loadEvents();
      } catch (e) { toast(e.message, 'err'); }
    };
    const im = tr.querySelector('.thumb');
    if (im) im.onclick = () => { if (im.src) { $('#viewerImg').src = im.src; $('#viewer').hidden = false; } };
  });
}

function openEvent(e) {
  if (!e) return;
  const wrap = $('#dwBody');
  wrap.innerHTML =
    (e.snapshot_url ? '<img src="' + e.snapshot_url + '" alt="抓图">' : '') +
    '<div class="pairs">' +
      '<span class="k">时间</span><span>' + fmtTime(e.ts, e.ts_text) + '</span>' +
      '<span class="k">等级</span><span>' + (SEV_ZH[e.severity] || e.severity || '—') + '</span>' +
      '<span class="k">通道</span><span>' + esc(e.device_name || '—') + '</span>' +
      '<span class="k">规则</span><span>' + esc(e.rule_name || '—') + '</span>' +
      '<span class="k">目标</span><span>' + esc(e.obj_label || e.obj_class || '—') +
        '（' + (e.conf != null ? Math.round(Number(e.conf) * 100) + '%' : '—') + '）</span>' +
      '<span class="k">位置</span><span>' + esc(e.bbox || '—') + '</span>' +
      (e.plate ? '<span class="k">车牌</span><span>' + esc(e.plate) + '</span>' : '') +
      (Number(e.speed) > 0 ? '<span class="k">车速</span><span>' + Math.round(Number(e.speed)) + ' km/h</span>' : '') +
      '<span class="k">推送</span><span>' + (Number(e.push_ok) ? '已送达' : (e.pushed ? '未送达' : '未推送')) + '</span>' +
      '<span class="k">状态</span><span>' + (Number(e.ack) ? '已确认' : '待确认') + '</span>' +
    '</div>' +
    (e.detail ? '<div><div class="k sub" style="margin-bottom:6px">详情 / AI 分析</div>' +
      '<div class="report">' + esc(e.detail) + '</div></div>' : '') +
    '<div style="display:flex;gap:8px;margin-top:auto;padding-top:10px">' +
      (Number(e.ack) ? '' : '<button class="btn primary" id="dwAck">确认该事件</button>') +
      (e.snapshot_url ? '<button class="btn ghost" id="dwOpen">查看原图</button>' : '') +
    '</div>';
  $('#dwTitle').textContent = '事件详情 #' + e.id;
  $('#drawer').hidden = false; $('#drawerMask').hidden = false;
  const a = $('#dwAck');
  if (a) a.onclick = async () => {
    try {
      await api('/api/events/' + e.id + '/ack', { method: 'POST', body: { by: 'web' } });
      toast('已确认', 'ok'); closeDrawer(); loadEvents();
    } catch (err) { toast(err.message, 'err'); }
  };
  const o = $('#dwOpen');
  if (o) o.onclick = () => { $('#viewerImg').src = e.snapshot_url; $('#viewer').hidden = false; };
}

function closeDrawer() {
  $('#drawer').hidden = true; $('#drawerMask').hidden = true;
}

/* ------------------------------------------------------------ AI 值班员 */
async function loadAi() {
  try {
    const d = await api('/api/web/ai');
    S.ai = d;
    renderAI();
  } catch (e) { /* 静默 */ }
}

function renderAI() {
  const a = S.ai || {};
  const kv = $('#aiKv');
  if (kv) {
    kv.innerHTML =
      '<span class="k">运行状态</span><span class="v">' +
        (a.running ? '<span class="tag ok">运行中</span>' : '<span class="tag off">未运行</span>') + '</span>' +
      '<span class="k">就绪</span><span class="v">' +
        (a.ready ? '<span class="tag ok">权重与运行时齐全</span>'
                 : '<span class="tag crit">缺 ' + esc((a.missing || ['未知']).join('、')) + '</span>') + '</span>' +
      '<span class="k">推理后端</span><span class="v">' + esc(a.backend || 'CPU') + '</span>' +
      '<span class="k">服务端口</span><span class="v">' + esc(a.port || '—') + '</span>' +
      '<span class="k">分析间隔</span><span class="v">' + esc(a.interval || '—') + ' 秒</span>' +
      '<span class="k">权重文件</span><span class="v">' + esc(a.model || '—') + '</span>' +
      '<span class="k">近期结论</span><span class="v">' + (a.records || 0) + ' 条</span>';
  }
  const tag = $('#aiTag');
  if (tag) {
    tag.className = 'tag ' + (a.running ? 'ok' : a.ready ? 'blue' : 'crit');
    tag.textContent = a.running ? '运行中' : a.ready ? '待启动' : '环境未就绪';
  }
  const list = $('#aiList');
  if (list && S.boot) {
    const rows = (S.boot.events || []).filter(e => (e.detail || '').indexOf('AI') >= 0 ||
      (e.rule_name || '').indexOf('AI') >= 0).slice(0, 20);
    list.innerHTML = rows.length ? rows.map(e =>
      '<div class="item"><span class="it-t">' + fmtTime(e.ts, e.ts_text).slice(-5) + '</span>' +
      '<span class="it-c"><b style="color:#9ed3ff">' + esc(e.device_name || '') + '</b> ' +
      esc((e.detail || e.rule_name || '').slice(0, 240)) + '</span></div>').join('')
      : '<div class="empty">暂无 AI 分析记录</div>';
  }
  const bs = $('#btnAiStart'), bt = $('#btnAiStop');
  if (bs) bs.disabled = !!a.running;
  if (bt) bt.disabled = !a.running;
}

function bindAi() {
  $('#btnAiStart').onclick = async () => {
    const b = $('#btnAiStart'); b.disabled = true; b.textContent = '启动中…';
    try {
      const r = await api('/api/web/ai/start', { method: 'POST' });
      toast(r.msg || '已启动', r.ok ? 'ok' : 'err');
      S.ai = r.ai || S.ai; renderAI();
    } catch (e) { toast(e.message, 'err'); }
    b.textContent = '启动 AI';
  };
  $('#btnAiStop').onclick = async () => {
    try {
      const r = await api('/api/web/ai/stop', { method: 'POST' });
      toast(r.msg || '已停止', 'ok'); S.ai = r.ai || S.ai; renderAI();
    } catch (e) { toast(e.message, 'err'); }
  };
}

/* ------------------------------------------------------------ 智能问答 */
const ASK_SAMPLES = ['刚才发生了什么', '今天有多少人经过', '有没有违停', '最近一小时的车流量',
  '有没有检测到车牌', '哪一路最忙'];

function renderAskChips() {
  const box = $('#askChips');
  if (!box) return;
  box.innerHTML = ASK_SAMPLES.map(q => '<button>' + esc(q) + '</button>').join('');
  $$('#askChips button').forEach(b => b.onclick = () => { $('#askInput').value = b.textContent; ask(); });
  $('#btnAsk').onclick = ask;
  $('#askInput').onkeydown = e => { if (e.key === 'Enter') ask(); };
}

async function ask() {
  const q = ($('#askInput').value || '').trim();
  if (!q) return toast('先输入问题', 'err');
  const btn = $('#btnAsk'); btn.disabled = true; btn.textContent = '分析中…';
  try {
    const d = await api('/api/ask?q=' + encodeURIComponent(q) +
      '&llm=' + ($('#ckLlm').checked ? '1' : '0'));
    $('#askOut').hidden = false;
    $('#askAnswer').textContent = d.answer || '没有找到相关数据';
    $('#askMeta').textContent =
      (d.window ? '时间窗 ' + d.window : '') +
      (d.device ? ' · 通道 ' + d.device : '') +
      (d.ms ? ' · 耗时 ' + Math.round(d.ms) + ' ms' : '') +
      (d.used_llm ? ' · 大模型润色' : ' · 统计直答');
    const facts = $('#askFacts');
    facts.innerHTML =
      factCard('时间窗', d.window || '—') +
      factCard('通道', d.device || '全部') +
      factCard('事件数', d.events != null ? d.events : '—') +
      factCard('通行量', d.traffic && typeof d.traffic === 'object'
        ? (d.traffic.total != null ? d.traffic.total : JSON.stringify(d.traffic)) : (d.traffic != null ? d.traffic : '—'));
  } catch (e) {
    toast(e.message, 'err');
  }
  btn.disabled = false; btn.textContent = '提问';
}

function factCard(k, v) {
  return '<div class="fact"><div class="fk">' + esc(k) + '</div><div class="fv">' + esc(v) + '</div></div>';
}

/* ------------------------------------------------------------ 触发日志 */
async function loadLogs() {
  if (S.logTab === 'push') {
    try {
      const d = await api('/api/web/events?limit=' + S.evLimit);
      renderPush(d.items || []);
    } catch (e) { toast(e.message, 'err'); }
  } else {
    try {
      const d = await api('/api/web/logs?limit=300');
      const box = $('#runLog');
      box.innerHTML = (d.items || []).map(l =>
        '<div class="ln"><span class="t">' + esc(l.ts) + '</span>' +
        '<span class="lv-' + esc(l.level || 'info') + '">' + esc(l.msg) + '</span></div>').join('')
        || '<div class="empty">暂无运行日志</div>';
      box.parentElement.scrollTop = box.parentElement.scrollHeight;
    } catch (e) { toast(e.message, 'err'); }
  }
}

function renderPush(items) {
  const tbody = $('#tbPush tbody');
  if (!items.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="empty">暂无推送记录</td></tr>';
    return;
  }
  tbody.innerHTML = items.map(e => {
    const sv = SEV_CLS[e.severity] || 'info';
    const topics = Array.isArray(e.topics) ? e.topics.join('　') : (e.topics || '');
    const ok = Number(e.push_ok);
    const res = ok ? '<span class="tag ok">送达</span>'
      : (String(e.pushed || '') === '0' ? '<span class="tag crit">失败</span>'
        : '<span class="tag off">未推送</span>');
    return '<tr>' +
      '<td class="mono">' + fmtTime(e.ts, e.ts_text) + '</td>' +
      '<td><span class="tag ' + sv + '">' + (SEV_ZH[e.severity] || '—') + '</span></td>' +
      '<td class="nowrap">' + esc(e.device_name || '—') + '</td>' +
      '<td class="nowrap mono">' + esc(topics || '—') + '</td>' +
      '<td>' + res + '</td>' +
      '<td class="nowrap sub">' + esc(ok ? '' : (e.detail || '').slice(0, 80)) + '</td>' +
      '</tr>';
  }).join('');
}

/* ------------------------------------------------------------ 设置 */
function renderSettings() {
  const cfg = (S.boot && S.boot.config) || {};
  const d = cfg.detect || {}, al = cfg.alarm || {}, vd = cfg.video || {},
    st = cfg.storage || {}, ak = cfg.ask || {}, vl = cfg.vlm || {};
  const stt = (S.boot && S.boot.status) || {};
  const model = (stt.model && stt.model.path) || d.model || '—';
  const prov = (stt.model && (stt.model.device_label || stt.model.device)) || '—';
  const ms = (stt.model && stt.model.ms) || '—';

  const grid = $('#setGrid');
  grid.innerHTML = [
    sec('AI 识别', [
      ro('模型', model),
      ro('推理后端', prov + (ms !== '—' ? '　' + ms + ' ms/帧' : '')),
      num('d.conf', '置信度', d.conf, 0.05, 0.95, 0.05, '低于此值的目标不报警'),
      num('d.iou', 'NMS IoU', d.iou, 0.1, 0.9, 0.05, '重叠框合并阈值'),
      num('d.max_fps', '每路识别帧率', d.max_fps, 1, 30, 1, '越高越灵敏，CPU 占用也越高'),
      num('d.threads', 'CPU 线程数', d.threads, 1, 32, 1, '限制推理线程，避免占满'),
      sel('d.tiling', '高分辨率增强', d.tiling, [['auto', '自动'], ['off', '关闭'], ['2x2', '2 × 2'], ['3x2', '3 × 2'], ['3x3', '3 × 3']],
        '切块补检远处小目标，需显卡后端'),
      sel('d.pole_filter', '立柱误检抑制', d.pole_filter, [['normal', '标准（推荐）'], ['strict', '严格（含水泥墩）'], ['off', '关闭']],
        '红白隔离柱被识别成人时用，按需调档'),
      sel('d.device', '计算设备', d.device, [['auto', '自动'], ['cuda', 'NVIDIA CUDA'], ['dml', 'DirectML'], ['cpu', 'CPU']],
        '切换后引擎会重建会话'),
      bool('d.smooth', '检测框平滑', d.smooth !== false, '消除框拖后、跳动'),
    ]),
    sec('报警', [
      bool('al.sound', '声音提示', al.sound !== false),
      num('al.sound_repeat', '重复次数', al.sound_repeat, 1, 10, 1),
      bool('al.fullscreen_flash', '全屏闪烁', al.fullscreen_flash !== false),
      bool('al.visual', '界面弹条', al.visual !== false),
      text('al.webhook', 'Webhook 地址', al.webhook || '', 'POST 事件的第三方地址，可留空'),
    ]),
    sec('录像与存储', [
      bool('vd.record_on_alarm', '报警自动录像', vd.record_on_alarm !== false),
      num('vd.record_seconds', '录像时长（秒）', vd.record_seconds, 2, 60, 1),
      num('vd.pre_seconds', '预录（秒）', vd.pre_seconds, 0, 20, 1),
      num('st.keep_days', '事件保留天数', st.keep_days, 1, 365, 1),
      num('st.max_snapshots', '抓图上限（张）', st.max_snapshots, 500, 200000, 500),
    ]),
    sec('AI 与问答', [
      bool('ak.llm', '问答用大模型润色', ak.llm !== false, '关闭后只给统计直答'),
      sel('ak.dir_axis', '通行方向判定轴', ak.dir_axis, [['auto', '自动'], ['y', '上下（纵向通道）'], ['x', '左右（横向通道）']]),
      num('vl.interval', 'AI 采样间隔（秒）', vl.interval, 1, 30, 0.5),
      num('vl.cooldown', 'AI 同类冷却（秒）', vl.cooldown, 5, 300, 5),
    ]),
    sec('服务', [
      ro('网页地址', location.origin + '/'),
      ro('HTTP 端口', (cfg.http && cfg.http.port) || 8808),
      ro('在线通道', (stt.online || 0) + ' / ' + (stt.total || 0)),
      ro('今日事件', (S.boot.stats && S.boot.stats.total) || 0),
      ro('机型 / 架构', stt.platform || '—'),
      '<div class="row"><span>快捷操作</span><div class="ctl">' +
        '<button class="btn sm ghost" id="setTest">测试报警</button>' +
        '<a class="btn sm ghost" href="/live" target="_blank">简易监看页</a></div></div>',
    ]),
  ].join('');

  bindSettingInputs();
  const t = $('#setTest');
  if (t) t.onclick = testAlarm;
}

function sec(title, rows) {
  return '<div class="sec"><div class="sec-h">' + title + '</div><div class="sec-b">' +
    rows.filter(Boolean).join('') + '</div></div>';
}
function ro(label, value) {
  return '<div class="row ro"><span>' + label + '</span><div class="ctl">' +
    '<span class="sub" style="word-break:break-all">' + esc(value) + '</span></div></div>';
}
function num(path, label, value, min, max, step, tip) {
  return '<div class="row" title="' + esc(tip || '') + '"><span>' + label + '</span>' +
    '<div class="ctl"><input type="number" data-k="' + path + '" value="' + esc(value != null ? value : '') +
    '" min="' + min + '" max="' + max + '" step="' + step + '"></div></div>';
}
function text(path, label, value, tip) {
  return '<div class="row" title="' + esc(tip || '') + '"><span>' + label + '</span>' +
    '<div class="ctl"><input type="text" data-k="' + path + '" value="' + esc(value || '') + '"></div></div>';
}
function bool(path, label, on, tip) {
  return '<div class="row" title="' + esc(tip || '') + '"><span>' + label + '</span>' +
    '<div class="ctl"><input type="checkbox" class="cb" data-k="' + path + '"' + (on ? ' checked' : '') + '></div></div>';
}
function sel(path, label, value, opts, tip) {
  return '<div class="row" title="' + esc(tip || '') + '"><span>' + label + '</span>' +
    '<div class="ctl"><select data-k="' + path + '">' +
    opts.map(o => '<option value="' + o[0] + '"' + (String(value) === o[0] ? ' selected' : '') + '>' +
      esc(o[1]) + '</option>').join('') + '</select></div></div>';
}

function bindSettingInputs() {
  $$('#setGrid [data-k]').forEach(el => {
    el.onchange = () => {
      const k = el.dataset.k;
      let v = el.type === 'checkbox' ? el.checked : el.value;
      if (el.type === 'number') v = parseFloat(v);
      S.setDraft[k] = v;
      $('#setHint').textContent = '有未保存的修改（' + Object.keys(S.setDraft).length + ' 项）';
    };
  });
  $('#btnSetSave').onclick = saveSettings;
  $('#btnSetReset').onclick = () => {
    S.setDraft = {};
    $('#setHint').textContent = '已还原为当前生效值';
    renderSettings();
  };
}

async function saveSettings() {
  const keys = Object.keys(S.setDraft);
  if (!keys.length) return toast('没有修改', '');
  const patch = {};
  keys.forEach(k => {
    const [g, f] = k.split('.');
    patch[g] = patch[g] || {};
    patch[g][f] = S.setDraft[k];
  });
  try {
    const r = await api('/api/web/config', { method: 'POST', body: { patch } });
    S.setDraft = {};
    toast('已保存：' + (r.msg || ''), 'ok', 3200);
    if (S.boot) S.boot.config = r.config;
    $('#setHint').textContent = '已保存并生效';
    const b = await api('/api/web/bootstrap');
    S.boot.config = b.config; S.boot.status = b.status;
    paintTop(b.status, b.stats);
    renderSettings();
  } catch (e) { toast(e.message, 'err', 4000); }
}

/* ------------------------------------------------------------ 杂项绑定 */
function bindGlobal() {
  $('#nav').onclick = e => {
    const a = e.target.closest('a[data-page]');
    if (a) goto(a.dataset.page);
  };
  $('#btnTestAlarm').onclick = testAlarm;
  $('#btnFull').onclick = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else document.documentElement.requestFullscreen().catch(() => { });
  };
  $('#segSev').onclick = e => {
    const b = e.target.closest('button');
    if (!b) return;
    $$('#segSev button').forEach(x => x.classList.toggle('on', x === b));
    S.evSev = b.dataset.v; S.evLimit = 50; loadEvents();
  };
  let t = 0;
  $('#evSearch').oninput = e => {
    clearTimeout(t);
    t = setTimeout(() => { S.evKeyword = e.target.value.trim(); S.evLimit = 50; loadEvents(); }, 320);
  };
  $('#ckUnack').onchange = e => { S.evUnack = e.target.checked; S.evLimit = 50; loadEvents(); };
  $('#btnEvRefresh').onclick = () => loadEvents();
  $('#btnEvMore').onclick = () => { S.evLimit += 50; loadEvents(); };

  $('#segLog').onclick = e => {
    const b = e.target.closest('button');
    if (!b) return;
    $$('#segLog button').forEach(x => x.classList.toggle('on', x === b));
    S.logTab = b.dataset.v;
    $('#wrapPush').hidden = S.logTab !== 'push';
    $('#wrapRun').hidden = S.logTab !== 'run';
    loadLogs();
  };
  $('#btnLogRefresh').onclick = loadLogs;

  $('#btnAddDev').onclick = () => devForm(0);
  $('#btnReloadDev').onclick = refreshDevices;

  $('#dwClose').onclick = closeDrawer;
  $('#drawerMask').onclick = closeDrawer;
  $('#mdClose').onclick = $('#mdCancel').onclick = () => { $('#modalMask').hidden = true; };
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      $('#modalMask').hidden = true;
      closeDrawer();
      $('#viewer').hidden = true;
      if (document.fullscreenElement) document.exitFullscreen();
    }
    if (S.page === 'monitor') {
      if (e.key === 'ArrowLeft') { S.pageIdx = Math.max(0, S.pageIdx - 1); buildWall(); }
      if (e.key === 'ArrowRight') { S.pageIdx += 1; buildWall(); }
    }
  });
  window.addEventListener('hashchange', () => {
    const p = location.hash.replace('#', '');
    if (PAGE_META[p] && p !== S.page) goto(p);
  });
  bindAi();
}

async function testAlarm() {
  try {
    await api('/api/test', { method: 'POST', body: { severity: 'critical' } });
    toast('已触发测试报警，电脑端与手机端都会收到', 'ok', 3000);
  } catch (e) { toast(e.message, 'err'); }
}

/* ------------------------------------------------------------ 启动 */
document.addEventListener('DOMContentLoaded', () => {
  bindGlobal();
  boot();
});
