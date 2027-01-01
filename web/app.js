/* ============================================================
   Zeto工作智能体 · 前端（原生 JS，零构建）
   结构：状态 → 工具 → 鉴权 → 路由 → 七个页面 → 弹窗
   原则：所有服务端文本先转义再渲染 Markdown；权限由后端裁决，
        前端只负责「该不该显示入口」，不承担安全职责。
   ============================================================ */

const S = {
  token: localStorage.getItem('ws_token') || '',
  user: null,
  meta: null,
  runtime: {},
  booted: false,
};

const APP_VER = '1.6.9';
const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

const can = (p) => !!S.user && (S.user.perms.includes('*') || S.user.perms.includes(p));

/* ---------------- 手机网页端判定（不是 App，就是手机浏览器访问） ----------------
   规则：手机端只开放「工作台」与「金融情报」两页；管理员账号不提供手机端。
   判定与样式共用 html.mobile（由 syncMobileClass 同步），桌面宽屏不受影响。 */
const MOBILE_MQ = window.matchMedia('(max-width: 768px), (max-height: 500px) and (pointer: coarse)');
const isMobile = () => MOBILE_MQ.matches;
const isMobileBlocked = () => isMobile() && !!S.user && S.user.role_code === 'admin';
const MOBILE_TABS = [
  { id: 'workbench', label: '工作台', icon: 'chat' },
  { id: 'intel', label: '金融情报', icon: 'trend', perm: 'intel.read' },
];
function syncMobileClass() {
  document.documentElement.classList.toggle('mobile', isMobile());
}

/* ---------------- 线性图标（内联 SVG，24 网格、圆头线条，离线零依赖） ---------------- */
const _svg = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const IC = {
  chat: _svg('<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>'),
  calendar: _svg('<rect x="3" y="4" width="18" height="17" rx="3"/><path d="M8 2v4M16 2v4M3 10h18"/>'),
  docs: _svg('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/>'),
  book: _svg('<path d="M2 4h6a4 4 0 0 1 4 4v13a3 3 0 0 0-3-3H2z"/><path d="M22 4h-6a4 4 0 0 0-4 4v13a3 3 0 0 1 3-3h7z"/>'),
  trend: _svg('<path d="M3 17l6-6 4 4 8-8"/><path d="M15 7h6v6"/>'),
  grid: _svg('<rect x="3" y="3" width="7" height="7" rx="1.8"/><rect x="14" y="3" width="7" height="7" rx="1.8"/><rect x="3" y="14" width="7" height="7" rx="1.8"/><rect x="14" y="14" width="7" height="7" rx="1.8"/>'),
  sliders: _svg('<path d="M4 21v-6M4 11V3M12 21v-9M12 8V3M20 21v-4M20 13V3"/><path d="M1 15h6M9 8h6M17 17h6"/>'),
  layers: _svg('<path d="M12 3 3 7.5 12 12l9-4.5z"/><path d="M3 12l9 4.5 9-4.5"/><path d="M3 16.5 12 21l9-4.5"/>'),
  clock: _svg('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'),
  done: _svg('<circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.7 2.7L16 9.5"/>'),
  check: _svg('<rect x="3" y="3" width="18" height="18" rx="4"/><path d="M8 12.5l3 3 5-6.5"/>'),
  folder: _svg('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>'),
};

/* 侧栏彩色小图标：扁平多色（蓝绿色系：青绿/湖蓝/薄荷/翠绿，整体与界面主题一致） */
const NAV_IC = {
  workbench: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.2c-5.2 0-9.4 3.3-9.4 7.4 0 2.3 1.3 4.3 3.3 5.7-.1 1.3-.6 2.6-1.5 3.7 1.9-.2 3.5-.9 4.7-1.8 1 .2 1.9.4 2.9.4 5.2 0 9.4-3.3 9.4-7.4S17.2 3.2 12 3.2z" fill="#636ef0"/><circle cx="8" cy="10.6" r="1.35" fill="#fff"/><circle cx="12" cy="10.6" r="1.35" fill="#fff"/><circle cx="16" cy="10.6" r="1.35" fill="#fff"/></svg>',
  schedule: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4.6" width="18" height="16.4" rx="3.2" fill="#ffe7e4"/><path d="M3 7.8A3.2 3.2 0 0 1 6.2 4.6h11.6A3.2 3.2 0 0 1 21 7.8v1.9H3V7.8z" fill="#f4556e"/><rect x="7.1" y="2" width="1.9" height="4.8" rx=".95" fill="#d93a55"/><rect x="15" y="2" width="1.9" height="4.8" rx=".95" fill="#d93a55"/><rect x="6.8" y="12.2" width="2.7" height="2.7" rx=".85" fill="#f4556e"/><rect x="10.65" y="12.2" width="2.7" height="2.7" rx=".85" fill="#f4556e" opacity=".55"/><rect x="14.5" y="12.2" width="2.7" height="2.7" rx=".85" fill="#f4556e" opacity=".55"/></svg>',
  proposal: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.4 2.6h7.8l5.4 5.4v11a2.4 2.4 0 0 1-2.4 2.4H6.4A2.4 2.4 0 0 1 4 19V5a2.4 2.4 0 0 1 2.4-2.4z" fill="#4a9ff0"/><path d="M14.2 2.6v4a1.4 1.4 0 0 0 1.4 1.4h4z" fill="#a9d7ff"/><rect x="7.3" y="11.2" width="8.4" height="1.8" rx=".9" fill="#fff"/><rect x="7.3" y="15" width="6.2" height="1.8" rx=".9" fill="#fff" opacity=".9"/></svg>',
  kb: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11.5 6.5C10 5 7.4 4.2 4.4 4.2c-.7 0-1.2.5-1.2 1.2v10.8c0 .7.5 1.2 1.2 1.2 3 0 5.6.8 7.1 2.3V6.5z" fill="#2eae86"/><path d="M12.5 6.5C14 5 16.6 4.2 19.6 4.2c.7 0 1.2.5 1.2 1.2v10.8c0 .7-.5 1.2-1.2 1.2-3 0-5.6.8-7.1 2.3V6.5z" fill="#7ddcb8"/><rect x="5.2" y="8.4" width="4" height="1.4" rx=".7" fill="#fff" opacity=".85"/><rect x="5.2" y="11.4" width="3" height="1.4" rx=".7" fill="#fff" opacity=".7"/></svg>',
  intel: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3.2" y="13.4" width="4.5" height="7.4" rx="1.7" fill="#ffcf5c"/><rect x="9.75" y="9.2" width="4.5" height="11.6" rx="1.7" fill="#ff9a4d"/><rect x="16.3" y="4.6" width="4.5" height="16.2" rx="1.7" fill="#f4556e"/></svg>',
  admin: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3.4" y="3.4" width="7.6" height="7.6" rx="2.4" fill="#636ef0"/><rect x="13" y="3.4" width="7.6" height="7.6" rx="2.4" fill="#ffb020"/><rect x="3.4" y="13" width="7.6" height="7.6" rx="2.4" fill="#34b98a"/><rect x="13" y="13" width="7.6" height="7.6" rx="2.4" fill="#4a9ff0"/></svg>',
  system: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="6.1" width="18" height="1.9" rx=".95" fill="#c7cfe6"/><rect x="3" y="11.05" width="18" height="1.9" rx=".95" fill="#c7cfe6"/><rect x="3" y="15.9" width="18" height="1.9" rx=".95" fill="#c7cfe6"/><circle cx="8.4" cy="7.05" r="2.6" fill="#636ef0"/><circle cx="15.2" cy="12" r="2.6" fill="#34b98a"/><circle cx="9.8" cy="16.85" r="2.6" fill="#ff8a3d"/></svg>',
};

// 柔彩指标卡：浅彩底 + 白底图标块 + 标签 + 大数字（+ 小字说明）
function kpi({ cls = '', icon = 'docs', label = '', value = '—', unit = '', note = '', id = '', small = false }) {
  return `<div class="stat ${cls}"${id ? ` id="${id}"` : ''}>
    <div class="stat-ico">${IC[icon] || ''}</div>
    <div class="k">${esc(label)}</div>
    <div class="v${small ? ' sm' : ''}">${value}${unit ? `<small>${esc(unit)}</small>` : ''}</div>
    ${note ? `<div class="stat-note">${esc(note)}</div>` : ''}
  </div>`;
}

/* ---------------- 简体 / 繁體 切换（纯前端 DOM 层，不改原始文本） ----------------
   两个语种共用一个按钮：文本节点首次被转换前把原文存进 WeakMap，
   切回简体时原样还原，来回切换不丢字、不串义（发/髮、后/後 等歧义可还原）。
   新增的节点由 MutationObserver 自动补转；代码块、输入框不转。 */
const LANG_KEY = 'ws_lang';
let UI_LANG = localStorage.getItem(LANG_KEY) === 'zh-Hant' ? 'zh-Hant' : 'zh-Hans';
const _zhOrigText = new WeakMap();
const _zhConvText = new WeakMap();
const _ZH_SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEXTAREA', 'CODE', 'PRE']);
const _ZH_ATTRS = ['placeholder', 'title', 'aria-label'];

function _zhS2T(s) {
  return (window.ZhConv && typeof window.ZhConv.s2t === 'function') ? window.ZhConv.s2t(s) : s;
}
function _zhSkip(el) {
  for (let p = el; p && p !== document.documentElement; p = p.parentElement) {
    if (_ZH_SKIP.has(p.tagName)) return true;
    if (p.dataset && p.dataset.noTrad !== undefined) return true;
  }
  return false;
}
function _zhTextNode(node) {
  if (UI_LANG !== 'zh-Hant' || !node || typeof node.nodeValue !== 'string') return;
  if (_zhConvText.get(node) === node.nodeValue) return;      // 已是本轮转换的结果
  const parent = node.parentElement;
  if (parent && _zhSkip(parent)) return;
  const raw = node.nodeValue;
  const conv = /[\u3400-\u9fff]/.test(raw) ? _zhS2T(raw) : raw;
  _zhOrigText.set(node, raw);
  _zhConvText.set(node, conv);
  if (conv !== raw) node.nodeValue = conv;
}
function _zhAttr(el, name) {
  if (UI_LANG !== 'zh-Hant' || !el || el.nodeType !== 1 || _ZH_SKIP.has(el.tagName)) return;
  const cur = el.getAttribute(name);
  if (!cur || !/[\u3400-\u9fff]/.test(cur)) return;
  el.__zhAttrOrig = el.__zhAttrOrig || {};
  el.__zhAttrConv = el.__zhAttrConv || {};
  if (el.__zhAttrConv[name] === cur) return;
  const conv = _zhS2T(cur);
  el.__zhAttrOrig[name] = cur;
  el.__zhAttrConv[name] = conv;
  if (conv !== cur) el.setAttribute(name, conv);
}
function _zhTree(root) {
  if (!root) return;
  if (root.nodeType === 3) { _zhTextNode(root); return; }
  if (root.nodeType !== 1 || _ZH_SKIP.has(root.tagName)) return;
  _ZH_ATTRS.forEach((a) => _zhAttr(root, a));
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  while (w.nextNode()) _zhTextNode(w.currentNode);
  root.querySelectorAll('*').forEach((el) => {
    if (_ZH_SKIP.has(el.tagName)) return;
    _ZH_ATTRS.forEach((a) => _zhAttr(el, a));
  });
}
function _zhRestore(root) {
  if (!root) return;
  if (root.nodeType === 3) {
    if (_zhOrigText.has(root)) {
      const o = _zhOrigText.get(root);
      if (root.nodeValue !== o) root.nodeValue = o;
      _zhConvText.delete(root);
    }
    return;
  }
  if (root.nodeType !== 1) return;
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  while (w.nextNode()) {
    const n = w.currentNode;
    if (!_zhOrigText.has(n)) continue;
    const o = _zhOrigText.get(n);
    if (n.nodeValue !== o) n.nodeValue = o;
    _zhConvText.delete(n);
  }
  [root, ...root.querySelectorAll('*')].forEach((el) => {
    if (!el.__zhAttrOrig) return;
    Object.keys(el.__zhAttrOrig).forEach((a) => {
      if (el.getAttribute(a) !== el.__zhAttrOrig[a]) el.setAttribute(a, el.__zhAttrOrig[a]);
    });
    el.__zhAttrConv = {};
  });
}
let _zhObserver = null;
function _zhObserve() {
  if (_zhObserver || typeof MutationObserver === 'undefined') return;
  _zhObserver = new MutationObserver((muts) => {
    if (UI_LANG !== 'zh-Hant') return;
    for (const m of muts) {
      if (m.type === 'characterData') _zhTextNode(m.target);
      else if (m.type === 'attributes') _zhAttr(m.target, m.attributeName);
      else if (m.type === 'childList') m.addedNodes.forEach((n) => _zhTree(n));
    }
  });
  _zhObserver.observe(document.body, {
    childList: true, subtree: true, characterData: true,
    attributes: true, attributeFilter: _ZH_ATTRS,
  });
}
function _zhSync() {
  document.documentElement.lang = UI_LANG === 'zh-Hant' ? 'zh-Hant' : 'zh-CN';
  document.title = UI_LANG === 'zh-Hant' ? _zhS2T('Zeto工作智能体') : 'Zeto工作智能体';
  const btn = $('#langBtn');
  if (!btn) return;
  btn.textContent = UI_LANG === 'zh-Hant' ? '简体' : '繁體';
  btn.title = UI_LANG === 'zh-Hant' ? '切换为简体中文' : '切换为繁体中文';
}
function setUiLang(lang) {
  UI_LANG = lang === 'zh-Hant' ? 'zh-Hant' : 'zh-Hans';
  localStorage.setItem(LANG_KEY, UI_LANG);
  if (UI_LANG === 'zh-Hant') _zhTree(document.body);
  else _zhRestore(document.body);
  _zhSync();
}
function initLang() {
  _zhObserve();
  const btn = $('#langBtn');
  if (btn) btn.onclick = () => setUiLang(UI_LANG === 'zh-Hant' ? 'zh-Hans' : 'zh-Hant');
  _zhSync();
  if (UI_LANG === 'zh-Hant') _zhTree(document.body);
}

/* ---------------- HTTP ---------------- */
// 系统挂在子路径（如 /demo/）时，接口请求带上该前缀；挂在根路径时为空串。
const BASE_PATH = (() => {
  const p = location.pathname || '/';
  return (p.length > 1 && p.endsWith('/')) ? p.replace(/\/+$/, '') : '';
})();
let ROUTE_SEQ = 0;
const _hant = (s) => (UI_LANG === 'zh-Hant' ? _zhS2T(s) : s);
function friendlyChatFail(status, isAbort = false) {
  if (isAbort) return _hant('回答等待时间过长，已自动停止，请重试或把问题说得更具体些。');
  if (status === 502 || status === 504 || status === 408 || status === 0) {
    return _hant('回答耗时较长，连接被中断了，请重试一次；若仍失败，可把问题说得更具体些。');
  }
  return '';
}
async function api(path, { method = 'GET', body, raw, blob, signal } = {}) {
  if (BASE_PATH && path.startsWith('/')) path = BASE_PATH + path;
  const seq = ROUTE_SEQ;
  const fail = (msg, status) => {
    const err = new Error(msg || (status ? `请求失败（HTTP ${status}）` : '请求失败，请检查网络后重试'));
    err.routeSeq = seq;
    err.status = status || 0;
    return err;
  };
  const isChat = path === '/api/chat' || path.endsWith('/api/chat');
  const headers = {};
  if (S.token) headers['X-WS-Token'] = S.token;
  if (body && !raw) headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch(path, {
      method, headers, body: raw ? body : (body ? JSON.stringify(body) : undefined), signal,
    });
  } catch (e) {
    const isAbort = (e && e.name === 'AbortError') || (signal && signal.aborted);
    const tip = isChat ? friendlyChatFail(0, isAbort) : '';
    throw fail(tip || (e && e.message) || '请求失败，请检查网络后重试', 0);
  }
  if (res.status === 401) {
    S.token = ''; localStorage.removeItem('ws_token');
    if (S.booted) { S.booted = false; showLogin(); }
    throw fail('未登录或登录已过期', 401);
  }
  if (res.ok && blob) return res.blob();
  const ct = res.headers.get('content-type') || '';
  let data = null;
  try { data = ct.includes('application/json') ? await res.json() : await res.text(); } catch (_) { data = null; }
  if (!res.ok) {
    const detail = (data && data.detail) || (typeof data === 'string' ? data.trim() : '');
    const rawMsg = typeof detail === 'string' ? detail : JSON.stringify(detail);
    const tip = isChat ? friendlyChatFail(res.status) : '';
    throw fail(tip || rawMsg, res.status);
  }
  return data;
}

let toastTimer;
function toast(msg, isErr = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast' + (isErr ? ' err' : '');
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 2600);
}

/* ---------------- 时间 ---------------- */
const WEEK = ['日', '一', '二', '三', '四', '五', '六'];
const pad = (n) => String(n).padStart(2, '0');
const fmtDay = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const fmtTime = (iso) => (iso || '').slice(11, 16);
const fmtDateCN = (s) => {
  if (!s) return '—';
  const d = new Date(s.length <= 10 ? s + 'T00:00:00' : s);
  if (Number.isNaN(d.getTime())) return s;
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
};
const fmtDateTime = (s) => {
  if (!s) return '—';
  const d = new Date(s);
  if (Number.isNaN(d.getTime())) return s;
  return `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
const dayLabel = (iso) => {
  const d = new Date(iso);
  return `周${WEEK[d.getDay()]}`;
};
function weekStart(base = new Date()) {
  const d = new Date(base);
  const day = d.getDay() || 7;
  d.setDate(d.getDate() - day + 1);
  d.setHours(0, 0, 0, 0);
  return d;
}
function addDays(d, n) {
  const x = new Date(d); x.setDate(x.getDate() + n); return x;
}

/* ---------------- Markdown（够用即止） ---------------- */
function inlineMd(s) {
  return s
    .replace(/`([^`]+)`/g, (_, c) => `<code>${c}</code>`)
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      (_, t, u) => `<a href="${u}" target="_blank" rel="noopener">${t}</a>`);
}

function md(src) {
  const lines = esc(src || '').replace(/\r/g, '').split('\n');
  const out = [];
  let i = 0;
  let listType = null;
  let listItems = [];

  const flushList = () => {
    if (!listType) return;
    out.push(`<${listType}>` + listItems.map((x) => `<li>${inlineMd(x)}</li>`).join('') + `</${listType}>`);
    listType = null; listItems = [];
  };

  while (i < lines.length) {
    const line = lines[i];
    const t = line.trim();

    if (!t) { flushList(); i += 1; continue; }

    // 表格
    if (t.startsWith('|') && lines[i + 1] && /^\|[\s:\-|]+\|$/.test(lines[i + 1].trim())) {
      flushList();
      const cells = (row) => row.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
      const head = cells(t);
      i += 2;
      let body = '';
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        body += '<tr>' + cells(lines[i]).map((c) => `<td>${inlineMd(c)}</td>`).join('') + '</tr>';
        i += 1;
      }
      out.push(`<table><thead><tr>${head.map((c) => `<th>${inlineMd(c)}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table>`);
      continue;
    }

    const heading = t.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      flushList();
      const lv = heading[1].length;
      out.push(`<h${lv}>${inlineMd(heading[2])}</h${lv}>`);
      i += 1; continue;
    }

    if (/^(-{3,}|\*{3,})$/.test(t)) { flushList(); out.push('<hr>'); i += 1; continue; }

    if (t.startsWith('&gt;')) {
      flushList();
      const buf = [];
      while (i < lines.length && lines[i].trim().startsWith('&gt;')) {
        buf.push(lines[i].trim().replace(/^&gt;\s?/, ''));
        i += 1;
      }
      out.push(`<blockquote>${inlineMd(buf.join('<br>'))}</blockquote>`);
      continue;
    }

    const ol = t.match(/^\d+[.、]\s+(.*)$/);
    const ul = t.match(/^[-*]\s+(.*)$/);
    if (ol || ul) {
      const want = ol ? 'ol' : 'ul';
      if (listType !== want) { flushList(); listType = want; }
      let text = (ol ? ol[1] : ul[1]);
      const cb = text.match(/^\[( |x)\]\s*(.*)$/);
      if (cb) text = `${cb[1] === 'x' ? '☑' : '☐'} ${cb[2]}`;
      listItems.push(text);
      i += 1; continue;
    }

    // 列表项的续行（原文里为对齐而缩进），并入上一条，不要打断编号
    if (listType && listItems.length) {
      listItems[listItems.length - 1] += t;
      i += 1; continue;
    }

    flushList();
    const buf = [];
    while (i < lines.length) {
      const n = lines[i].trim();
      if (!n || n.startsWith('|') || /^#{1,4}\s/.test(n) || n.startsWith('&gt;') ||
          /^([-*]|\d+[.、])\s+/.test(n) || /^(-{3,}|\*{3,})$/.test(n)) break;
      buf.push(n);
      i += 1;
    }
    out.push(`<p>${inlineMd(buf.join('<br>'))}</p>`);
  }
  flushList();
  return out.join('\n');
}

/* ---------------- 登录 ---------------- */
async function loadMeta() {
  try {
    S.meta = await api('/api/meta');
    S.runtime = S.meta.runtime || {};
  } catch (e) { /* 元信息失败不阻塞登录 */ }
}

/* 记住上次登录成功的账号（仅存本机浏览器；不存密码）。
   第一次登录时账号框为空；同一台设备第二次登录起自动回填上次账号。 */
const LAST_ACCOUNT_KEY = 'ws_last_account';
function showLogin() {
  $('#app').hidden = true;
  $('#login').hidden = false;
  const acc = $('#account');
  if (acc && !acc.value) acc.value = localStorage.getItem(LAST_ACCOUNT_KEY) || '';
  const pw = $('#password');
  if (pw) pw.value = '';
}

async function login() {
  const btn = $('#loginBtn');
  btn.disabled = true;
  const account = $('#account').value.trim();
  try {
    const res = await api('/api/auth/login', {
      method: 'POST',
      body: {
        tenant: $('#tenant').value.trim(),
        account,
        password: $('#password').value,
      },
    });
    S.token = res.token;
    localStorage.setItem('ws_token', res.token);
    localStorage.setItem(LAST_ACCOUNT_KEY, account);
    S.user = res.user;
    S.runtime = res.runtime || {};
    boot();
  } catch (e) {
    toast(e.message, true);
  } finally { btn.disabled = false; }
}

function logout() {
  api('/api/auth/logout', { method: 'POST' }).catch(() => {});
  S.token = ''; S.user = null;
  localStorage.removeItem('ws_token');
  showLogin();
}

/* 改自己的密码：人人可用，不需要任何管理权限。
   管理员重置别人的密码在「系统设置 → 用户管理」里，走的是另一条路。 */
function selfPasswordModal() {
  openModal(`
    <div class="modal-h"><h3>修改登录密码</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <p class="form-note">${esc(S.user.name)}（${esc(S.user.account)}）· 改完当前会话照常可用，别处下次登录用新密码。</p>
      <label class="field"><span>当前密码</span>
        <input id="pmOld" type="password" autocomplete="current-password" placeholder="先确认是你本人"></label>
      <label class="field" style="margin-top:12px"><span>新密码</span>
        <input id="pmNew" type="password" autocomplete="new-password" placeholder="至少 8 位"></label>
      <label class="field" style="margin-top:12px"><span>再输一次</span>
        <input id="pmNew2" type="password" autocomplete="new-password" placeholder="两次要一致"></label>
      <p class="form-note" style="margin-top:14px">忘了密码不用自助：找管理员在「系统设置 → 用户管理」里重置，他不需要知道旧密码。</p>
    </div>
    <div class="modal-f"><button class="btn ghost" data-close>取消</button>
      <button class="btn primary" id="pmSave">保存新密码</button></div>`);

  $('#pmSave').onclick = async () => {
    const o = $('#pmOld').value;
    const n = $('#pmNew').value;
    const n2 = $('#pmNew2').value;
    if (!o) { toast('请填写当前密码', true); return; }
    if (n.length < 8) { toast('新密码至少 8 位', true); return; }
    if (n !== n2) { toast('两次输入的新密码不一致', true); return; }
    const b = $('#pmSave');
    b.disabled = true; b.textContent = '保存中…';
    try {
      await api('/api/auth/password', { method: 'POST', body: { old_password: o, new_password: n } });
      closeModal();
      toast('密码已更新');
    } catch (e) {
      toast(e.message, true);
      b.disabled = false; b.textContent = '保存新密码';
    }
  };
  $('#pmOld').focus();
}

/* ---------------- 导航与路由 ---------------- */
const NAV = [
  { group: '我的工作', items: [
    { id: 'workbench', label: '工作台', icon: 'chat' },
    { id: 'schedule', label: '日程任务', icon: 'calendar', perm: 'schedule.write' },
  ] },
  { group: '业务模块', items: [
    { id: 'proposal', label: '保险方案', icon: 'docs', perm: 'proposal.read' },
    { id: 'kb', label: '培训知识库', icon: 'book', perm: 'kb.read' },
    { id: 'intel', label: '金融情报', icon: 'trend', perm: 'intel.read' },
  ] },
  { group: '管理', items: [
    { id: 'admin', label: '管理后台', icon: 'grid', perm: 'admin.all' },
    { id: 'system', label: '系统', icon: 'sliders', perm: 'admin.all' },
  ] },
];

const TITLES = {
  workbench: ['工作台', '左边问 AI 助手，右边看日程、待办与最近产出'],
  schedule: ['日程任务', '共享日程由后台 Excel 导入、全员可见；个人日程仅本人可见，可新建 / Excel 导入 / 订阅到手机日历'],
  proposal: ['保险方案', '先找相似案例，再出草稿，人工复核后使用'],
  kb: ['培训知识库', '资料目录、导入与内容缺口；问答请到工作台 AI 助手'],
  intel: ['金融情报', '今日简报，直接读'],
  admin: ['管理后台', '运行状况与审计'],
  system: ['系统', '用户管理、角色权限、模型密钥；以后都放这里'],
};

//: 旧的地址留着不 404：模型与角色权限已经从「管理后台」搬到「系统」
const LEGACY_ROUTES = {
  'admin/models': 'system/models',
  'admin/roles': 'system/roles',
  'admin/users': 'system/users',
};

function renderNav(active) {
  $('#nav').innerHTML = NAV.map((g) => {
    const items = g.items.filter((it) => !it.perm || can(it.perm));
    if (!items.length) return '';
    return `<div class="nav-group">${esc(g.group)}</div>` + items.map((it) => `
      <a class="${it.id === active ? 'active' : ''}" data-go="#/${it.id}">
        <span class="ico">${NAV_IC[it.id] || IC[it.icon] || ''}</span><span>${esc(it.label)}</span>
      </a>`).join('');
  }).join('');
  document.querySelectorAll('[data-go]').forEach((a) => {
    a.onclick = () => { location.hash = a.dataset.go; };
  });
  renderMobileTabs(active);
}

function renderMobileTabs(active) {
  const box = $('#mtabs');
  if (!box) return;
  if (!isMobile() || !S.user || isMobileBlocked()) {
    box.hidden = true; box.innerHTML = '';
    return;
  }
  const items = MOBILE_TABS.filter((it) => !it.perm || can(it.perm));
  box.hidden = false;
  box.innerHTML = items.map((it) => `
    <a class="${it.id === active ? 'active' : ''}" data-mgo="#/${it.id}">
      <span class="ico">${NAV_IC[it.id] || IC[it.icon] || ''}</span><span>${esc(it.label)}</span>
    </a>`).join('');
  box.querySelectorAll('[data-mgo]').forEach((a) => {
    a.onclick = () => { location.hash = a.dataset.mgo; };
  });
}

function renderMobileBlocked() {
  // 管理员不需要手机端：手机浏览器登录管理员账号时，明确引导改用电脑端
  setHeader('workbench');
  const tabs = $('#mtabs');
  if (tabs) { tabs.hidden = true; tabs.innerHTML = ''; }
  $('#page').innerHTML = `
    <section class="card mobile-guard">
      <div class="doc-body"><div class="empty">
        <b>管理员账号请使用电脑端</b>
        手机端仅开放「工作台」与「金融情报」给业务团队使用。<br>
        管理后台、系统设置等功能请在电脑浏览器中打开本系统。
        <div style="margin-top:16px"><button class="btn sm ghost" id="mLogout">退出登录</button></div>
      </div></div>
    </section>`;
  const b = $('#mLogout');
  if (b) b.onclick = logout;
}

function setHeader(id, crumb = '') {
  const [title, sub] = TITLES[id] || ['工作台', ''];
  $('#pageTitle').textContent = title;
  $('#pageCrumb').textContent = crumb || sub;
  renderNav(id);
}

function route() {
  if (!S.user) return;
  ROUTE_SEQ += 1;
  const hash = (location.hash || '#/workbench').replace(/^#\//, '');
  if (LEGACY_ROUTES[hash]) { location.hash = '#/' + LEGACY_ROUTES[hash]; return; }
  const [page, arg] = hash.split('/');
  if (isMobileBlocked()) return renderMobileBlocked();
  let page_ = ['workbench', 'proposal', 'kb', 'intel', 'schedule', 'admin', 'system'].includes(page)
    ? page : 'workbench';
  // 手机端只有「工作台」「金融情报」两页，其余地址统一回到工作台
  if (isMobile() && page_ !== 'workbench' && page_ !== 'intel') {
    page_ = 'workbench';
    history.replaceState(null, '', '#/workbench');
  }
  setHeader(page_);
  const fn = {
    workbench: pageWorkbench,
    proposal: pageProposal,
    kb: pageKb,
    intel: pageIntel,
    schedule: pageSchedule,
    admin: pageAdmin,
    system: pageSystem,
  }[page_];
  fn(arg);
}

function loading(text = '加载中…') {
  $('#page').innerHTML = `<div class="empty"><b>${esc(text)}</b></div>`;
}

/* ---------------- 弹窗 ---------------- */
function openModal(html, { wide = false, tall = false } = {}) {
  $('#modalBody').className = 'modal' + (wide ? ' wide' : '') + (tall ? ' tall' : '');
  $('#modalBody').innerHTML = html;
  $('#modal').hidden = false;
  $('#modalBody').querySelectorAll('[data-close]').forEach((b) => {
    b.onclick = closeModal;
  });
}
function closeModal() {
  PDF_SEQ += 1;            // 关闭后迟到的 PDF 响应不再弹回
  if (PDF_TIMER) { clearInterval(PDF_TIMER); PDF_TIMER = null; }
  if (PDF_URL) { try { URL.revokeObjectURL(PDF_URL); } catch (_) {} PDF_URL = null; }
  $('#modal').hidden = true;
  $('#modalBody').innerHTML = '';
}
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

/* ---------------- 工作台 ---------------- */
// 工作台对话记在内存里：切到别的页再回来，刚才聊的内容还在。刷新页面才清空。
let WB_CHAT = [];
const WB_SUGS = [
  { label: '怕锁太久', desc: '客户说怕锁太久，孩子要买房，怎么回应' },
  { label: '分红不确定', desc: '分红以后不一定有，怎么讲' },
  { label: '高净值首访', desc: '高净值客户第一次见面问什么' },
];

async function pageWorkbench() {
  loading('正在取今天的安排…');
  let d;
  try { d = await api('/api/workbench'); } catch (e) { return errorPage(e); }

  const st = d.stats || {};
  const llmLocal = (d.runtime || {}).llm !== 'real';
  const events = d.events_today || [];
  const tasks = d.tasks || [];
  // 演示系统：首页示例问题换成本次演示知识库里的 5–10 组问题，点一下直接提问
  const demoQs = (S.meta && S.meta.demo_questions) || [];
  const sugs = demoQs.length
    ? demoQs.map((q) => ({ label: q.label, desc: q.question }))
    : WB_SUGS;

  $('#page').innerHTML = `
    <div class="wb-blue-bg" aria-hidden="true"></div>
    <div class="wb2">
      <section class="card wb-chat">
        <div class="wb-chat-h">
          <div class="asst-av">云</div>
          <div>
            <h2>Zeto AI 助手</h2>
          </div>
          <div class="spacer"></div>
          <span class="badge ${llmLocal ? '' : 'ok'}"><i class="dot-live"></i>${llmLocal ? '本地引擎' : '大模型已接入'}</span>
          <button type="button" class="btn sm ghost" id="wbReset" title="清空当前对话">新对话</button>
        </div>
        <div class="cx">
          <div class="cx-log" id="wbLog">
            <div class="cx-empty" id="wbEmpty">
              <div class="asst-av lg">云</div>
              <h3>${esc(d.greeting)}</h3>
              <p>可以问我培训资料里的做法、今天的日程与待办，或者今天的情报简报。支持简体、繁體以及粵語口語提問，會按你用嘅語言回答。资料类回答会标出处；资料里没有的会直接说找不到。</p>
              <div class="cx-sugs">
                ${sugs.map((s) => `
                  <button type="button" class="cx-sug" data-q="${esc(s.desc)}">
                    <b>${esc(s.label)}</b><span>${esc(s.desc)}</span>
                  </button>`).join('')}
              </div>
            </div>
          </div>
          <div class="composer-wrap">
            <form class="composer" id="wbForm">
              <textarea id="wbQ" rows="1" placeholder="问一个客户场景、讲义里的做法…支持简体 / 繁體 / 粵語"></textarea>
              <button class="send" type="submit" title="发送（Enter）" aria-label="发送"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 4.5a1.8 1.8 0 0 1 3.6 0V13"/><path d="M14.6 10.5a1.7 1.7 0 0 1 3.4 0v1.2"/><path d="M18 11.4a1.7 1.7 0 0 1 3.4 0v3.4c0 3.4-2.4 5.7-5.8 5.7h-1.7c-1.8 0-3.4-.8-4.5-2.2l-3.1-3.9a1.7 1.7 0 0 1 2.6-2.1L11 16.5V4.5"/></svg></button>
            </form>
            <div class="composer-foot">Enter 发送 · Shift+Enter 换行　资料类回答带出处；系统会按问题判断是查资料、看日程还是看情报。支持简体、繁體与粵語提问。</div>
          </div>
        </div>
      </section>

      <aside class="wb-side">
        <section class="card">
          <div class="card-h">
            <span class="card-ico blue">${IC.calendar}</span>
            <h2>今日日程</h2><span class="sub">${esc(fmtDateCN(d.today))} · ${events.length} 项</span>
            <div class="spacer"></div>
            <button class="btn sm ghost" id="wbCal" title="订阅到手机日历">手机日历</button>
            <button class="btn sm ghost" data-go2="#/schedule">打开</button>
          </div>
          <div class="card-b" id="wbEvents"></div>
        </section>

        <section class="card">
          <div class="card-h">
            <span class="card-ico amber">${IC.check}</span>
            <h2>待办</h2><span class="sub">${tasks.length} 件 · 按优先级与截止日</span>
          </div>
          <div class="card-b" id="wbTasks"></div>
        </section>

        <section class="card">
          <div class="card-h">
            <span class="card-ico purple">${IC.layers}</span>
            <h2>最近产出</h2><span class="sub">方案与情报</span>
          </div>
          <div class="card-b">
            <div class="col" style="gap:9px">
              ${(d.proposals || []).map((p) => `
                <div class="row" style="gap:8px">
                  <span class="badge ${p.status === 'approved' ? 'ok' : 'warn'} flex-none">${statusLabel(p.status)}</span>
                  <a href="#/proposal/${esc(p.id)}" class="wb-out-link">${esc(p.title)}</a>
                  <div class="spacer"></div>
                  <span class="tiny muted nowrap">${esc(fmtDateTime(p.updated_at))}</span>
                </div>`).join('') || '<p class="muted small">还没有方案。到「保险方案」新建第一份草稿。</p>'}
              ${(d.briefs || []).map((b) => `
                <div class="row" style="gap:8px">
                  <span class="badge navy flex-none">情报</span>
                  <a href="#/intel/${esc(b.id)}" class="wb-out-link">${esc(b.title)}</a>
                  <div class="spacer"></div>
                  <span class="tiny muted nowrap">${esc(b.brief_date)}</span>
                </div>`).join('')}
            </div>
          </div>
        </section>
      </aside>
    </div>`;

  // 日程时间线
  const box = $('#wbEvents');
  if (!events.length) {
    box.innerHTML = '<p class="muted small">今天没有安排。可以在左边问助手，或到日程里排期。</p>';
  } else {
    box.innerHTML = `<div class="timeline">${events.map((e) => `
      <div class="tl-item">
        <div class="tl-time">${esc(fmtTime(e.starts_at))}</div>
        <div class="tl-bar ${e.visibility === 'company' ? 'gold' : (e.is_mine ? 'navy' : '')}"></div>
        <div class="tl-body">
          <b>${esc(e.title)}</b>
          <div class="tl-meta">
            <span>${esc(e.owner_name || '')}</span>
            ${e.visibility === 'company' ? '<span class="badge gold">已发布</span>' : ''}
            ${e.location ? `<span>${esc(e.location)}</span>` : ''}
            <span>${esc(fmtTime(e.starts_at))}–${esc(fmtTime(e.ends_at))}</span>
          </div>
        </div>
      </div>`).join('')}</div>`;
  }

  // 待办
  const tbox = $('#wbTasks');
  if (!tasks.length) {
    tbox.innerHTML = '<p class="muted small">没有未完成的任务。</p>';
  } else {
    tbox.innerHTML = `<div class="tasklist">${tasks.map((t) => `
      <div class="task">
        <div class="check" data-task="${esc(t.id)}">✓</div>
        <div style="flex:1">
          <div class="t-title">${esc(t.title)}</div>
          <div class="t-meta">
            <span class="badge ${t.priority === 'high' ? 'danger' : ''}">${t.priority === 'high' ? '优先' : '常规'}</span>
            <span>${esc(t.owner_name || '')}</span>
            ${t.due_date ? `<span>截止 ${esc(t.due_date)}</span>` : ''}
          </div>
        </div>
      </div>`).join('')}</div>`;
    tbox.querySelectorAll('[data-task]').forEach((el) => {
      el.onclick = async () => {
        try { await api(`/api/schedule/tasks/${el.dataset.task}/toggle`, { method: 'POST' }); pageWorkbench(); }
        catch (e) { toast(e.message, true); }
      };
    });
  }

  // 恢复本页会话（切页回来不丢）
  if (WB_CHAT.length) {
    const empty = $('#wbEmpty');
    if (empty) empty.remove();
    $('#wbLog').insertAdjacentHTML('beforeend', WB_CHAT.map((m) => (
      m.role === 'user' ? cxUserHtml(m.text) : cxAiHtml(m.html, m.extra)
    )).join(''));
    $('#wbLog').scrollTop = $('#wbLog').scrollHeight;
  }

  document.querySelectorAll('[data-go2]').forEach((b) => { b.onclick = () => { location.hash = b.dataset.go2; }; });
  const wbCal = $('#wbCal');
  if (wbCal) wbCal.onclick = () => calendarSyncModal();
  document.querySelectorAll('[data-q]').forEach((b) => {
    b.onclick = () => { $('#wbQ').value = b.dataset.q; $('#wbForm').requestSubmit(); };
  });
  const reset = $('#wbReset');
  if (reset) reset.onclick = () => { WB_CHAT = []; pageWorkbench(); };
  bindChat($('#wbForm'), $('#wbQ'), $('#wbLog'), WB_CHAT);
  const pending = sessionStorage.getItem('pendingAsk');
  if (pending) {
    sessionStorage.removeItem('pendingAsk');
    $('#wbQ').value = pending;
    $('#wbForm').requestSubmit();
  }
}

/* ---------------- 对话组件（工作台与知识库共用） ---------------- */
function cxUserHtml(text) {
  return `<div class="cx-msg user"><div class="cx-bubble">${esc(text)}</div></div>`;
}
function cxAiHtml(inner, extra = '') {
  return `<div class="cx-msg ai${extra ? ' ' + extra : ''}"><div class="asst-av">云</div><div class="cx-body">${inner}</div></div>`;
}

function bindChat(form, input, log, store = null, opts = {}) {
  let busy = false;
  const autoGrow = () => {
    input.style.height = 'auto';
    input.style.height = Math.min(160, Math.max(24, input.scrollHeight)) + 'px';
  };
  input.addEventListener('input', autoGrow);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      form.requestSubmit();
    }
  });
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const q = input.value.trim();
    if (!q || busy) return;
    busy = true;
    input.value = '';
    autoGrow();
    const empty = log.querySelector('.cx-empty');
    if (empty) empty.remove();
    log.insertAdjacentHTML('beforeend', cxUserHtml(q));
    if (store) store.push({ role: 'user', text: q });
    const holder = document.createElement('div');
    holder.className = 'cx-msg ai';
    holder.innerHTML = '<div class="asst-av">云</div><div class="cx-body"><span class="cx-typing"><i></i><i></i><i></i></span></div>';
    log.appendChild(holder);
    log.scrollTop = log.scrollHeight;
    const send = form.querySelector('button[type="submit"]');
    if (send) send.disabled = true;
    const setWait = (msg) => {
      const typing = holder.querySelector('.cx-body .cx-typing');
      if (!typing) return;
      let tip = holder.querySelector('.cx-wait');
      if (!tip) {
        typing.insertAdjacentHTML('afterend', '<span class="cx-wait"></span>');
        tip = holder.querySelector('.cx-wait');
      }
      tip.textContent = msg;
    };
    // 等待超过 6 秒：可能正在排队（问答并发保护下会有短暂排队）
    const waitTip = setTimeout(() => {
      setWait(_hant('当前提问较多，正在排队，请稍候…'));
    }, 6000);
    // AI 整理资料本来就慢：超过 20 秒换上更明确的提示，避免用户以为卡死而重复发送
    const slowTip = setTimeout(() => {
      setWait(_hant('正在检索并整理较多资料，回答通常需要 20–40 秒，请稍候，无需重复发送…'));
    }, 20000);
    const ctrl = new AbortController();
    const hardStop = setTimeout(() => ctrl.abort(), 120000);
    try {
      const body = { question: q, locale: UI_LANG === 'zh-Hant' ? 'zh-hant' : 'zh-hans' };
      if (opts.mode) body.mode = opts.mode();
      const r = await api('/api/chat', { method: 'POST', body, signal: ctrl.signal });
      const inner = renderAnswer(r);
      const extra = r.refused ? 'refused' : '';
      holder.className = 'cx-msg ai' + (extra ? ' ' + extra : '');
      holder.innerHTML = `<div class="asst-av">云</div><div class="cx-body">${inner}</div>`;
      if (store) store.push({ role: 'ai', html: inner, extra });
    } catch (e) {
      holder.innerHTML = `<div class="asst-av">云</div><div class="cx-body"><span class="cx-err">${esc(e.message)}</span></div>`;
    }
    clearTimeout(waitTip);
    clearTimeout(slowTip);
    clearTimeout(hardStop);
    if (send) send.disabled = false;
    busy = false;
    log.scrollTop = log.scrollHeight;
    input.focus();
  };
}

function renderAnswer(r) {
  const conf = Math.round((r.confidence || 0) * 100);
  const cites = (r.citations || []).map((c) => {
    const canOpen = !!(c.doc_id && c.chunk_id);
    const attrs = canOpen
      ? ` class="cite link" role="button" tabindex="0" data-doc="${esc(c.doc_id)}" data-seq="${esc(c.seq == null ? '' : c.seq)}" title="点开看原文片段"`
      : ' class="cite"';
    return `
    <div${attrs}><span class="n">[${c.index}]</span>
      <span>${esc(c.title)}${c.heading ? ' · ' + esc(c.heading) : ''}${c.historical_year ? ` <em class="hist">历史资料·${c.historical_year}（以现行文件为准）</em>` : ''}</span></div>`;
  }).join('');
  const links = (r.links || []).map((l) => `<a class="cx-link" href="${esc(l.href)}">${esc(l.label)}</a>`).join('');
  const mode = r.mode || 'kb';
  const okLabel = mode === 'intel' ? '今日简报' : (mode === 'schedule' ? '今日安排' : '已给依据');
  const hasMeta = mode === 'kb' && (r.confidence != null || r.model);
  const langTag = r.locale === 'yue' ? '<span class="badge">粵語</span>' : (r.locale === 'zh-hant' ? '<span class="badge">繁體</span>' : '');
  return `
    <div class="cx-ans-h"><span class="badge ${r.refused ? 'warn' : 'ok'}">${r.refused ? '未给出结论' : okLabel}</span>${langTag}</div>
    <div class="md">${md(r.answer)}</div>
    ${cites ? `<div class="cites">${cites}</div>` : ''}
    ${links ? `<div class="cx-links">${links}</div>` : ''}
    ${hasMeta ? `<div class="conf"><span>相关度 ${conf}%</span><span class="bar"><i style="width:${Math.min(100, conf)}%"></i></span>
      <span>${esc(r.model || '')}</span></div>` : ''}`;
}

/* PDF 提取的文字每一行都是硬换行：直接按原样显示会变成「由2021 / 年4月26 / 日起…」。
   这里把句子中间被折断的行接回去，同时保留真正的列表项（➢ → • - 等）和空行。 */
function reflowText(text) {
  const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n');
  const BULLET = /^\s*(?:[➢►▶➤→←•·▪◦●○◆◇■□※*\-–—]|\d{1,2}[.、)）]|(?:i|ii|iii|iv|v|vi|vii|viii|ix|x)[)）、.]|[（(]?[一二三四五六七八九十]+[)）、.])\s*/;
  const ENDS = /[。！？!?：:；;】」』”’"'）)]$/;
  const cjk = (ch) => /[\u3400-\u9fff]/.test(ch || '');
  const out = [];
  let pathLine = false; // 当前最后一行是由「→」拼出来的路径行
  for (const rawLine of lines) {
    const t = rawLine.trim();
    if (!t) { out.push(''); pathLine = false; continue; }
    if (!out.length) { out.push(t); pathLine = false; continue; }
    const prev = out[out.length - 1];
    // 「→MPF」「→下载→表格」是上一行路径的续写，不是新起一条：并回上一行
    if (prev !== '' && /^(?:→|->)/.test(t)) { out[out.length - 1] = prev + ' ' + t; pathLine = true; continue; }
    // 路径行已经写完（上一行不以 → 结尾），下一行是新的段落/条目
    if (pathLine && !/→$/.test(prev) && !/^(?:➢|►|▶|➤|•|·|[\-*])/.test(t)) { out.push(t); pathLine = false; continue; }
    const isBullet = BULLET.test(t);
    if (prev === '' || isBullet || ENDS.test(prev)) { out.push(t); pathLine = false; continue; }
    const lastCh = prev[prev.length - 1];
    const firstCh = t[0];
    // 两侧都是 ASCII 单词时补一个空格；只要有一侧是中文或标点就直接拼上（如 2021 + 年 → 2021年）
    const sep = (cjk(lastCh) || cjk(firstCh) || /^[，。、；：！？）」』”’]/.test(firstCh)) ? '' : ' ';
    out[out.length - 1] = prev + sep + t;
  }
  return out.join('\n');
}

/* 展示用标题：去掉 [系列] 前缀，把扁平化进文件名的 __ 还原成路径分隔 */
function prettyTitle(t) {
  return String(t || '').replace(/^\[[^\]]+\]\s*/, '').replace(/__+/g, ' / ').trim();
}

/* PDF 表格被提取成「一行一个词/编号」时，还原成可读的表格：
   香港版 / 印刷版 / 英文 / 繁體中文 / 產品小冊子 / PTA999229.0520 ...。
   编号只是原文里的文件编号，不是可点的下载链接。 */
function parseCodeSheet(text) {
  const lines = String(text || '').split('\n').map((x) => x.trim()).filter(Boolean);
  const codeRe = /^[A-Z]{2,8}\d{3,}(?:[.\-/][0-9A-Za-z]+)*$/;
  if (lines.filter((x) => codeRe.test(x)).length < 3) return null;
  const groups = [];
  let g = null;
  const ensureG = () => { if (!g) { g = { edition: '', langs: [], rows: [], cur: null }; groups.push(g); } return g; };
  for (const line of lines) {
    if (/(?:版)$/.test(line) && !/^(印刷版|電子版|电子版|修訂版|修订版|英文版|繁體中文版|繁体中文版|簡體中文版|简体中文版|中文版)$/.test(line) && line.length <= 10) {
      g = { edition: line, langs: [], rows: [], cur: null }; groups.push(g); continue;
    }
    const G = ensureG();
    if (/^(印刷版|電子版|电子版|修訂版|修订版)$/.test(line)) { G.edition = G.edition ? `${G.edition} · ${line}` : line; continue; }
    if (/^(英文|繁體中文|繁体中文|簡體中文|简体中文|中文|English)$/i.test(line)) { if (!G.langs.includes(line)) G.langs.push(line); G.cur = null; continue; }
    if (codeRe.test(line)) {
      if (!G.cur) { G.cur = { cat: '', codes: [] }; G.rows.push(G.cur); }
      G.cur.codes.push(line); continue;
    }
    G.cur = { cat: line, codes: [] }; G.rows.push(G.cur);
  }
  const usable = groups.filter((x) => x.rows.some((r) => r.codes.length));
  return usable.length ? usable : null;
}

function codeSheetHtml(groups) {
  return `<div class="code-sheet">${groups.map((g) => {
    const langs = g.langs.filter(Boolean);
    const paired = langs.length > 1 && g.rows.every((r) => r.codes.length === langs.length);
    const head = paired
      ? `<tr><th>文件</th>${langs.map((l) => `<th>${esc(l)}</th>`).join('')}</tr>`
      : '<tr><th>文件</th><th>編號</th></tr>';
    const body = g.rows.filter((r) => r.codes.length || r.cat).map((r) => {
      if (paired) return `<tr><td>${esc(r.cat || '—')}</td>${r.codes.map((c) => `<td class="cs-code">${esc(c)}</td>`).join('')}</tr>`;
      return `<tr><td>${esc(r.cat || '—')}</td><td class="cs-code">${r.codes.length ? r.codes.map(esc).join('<br>') : '—'}</td></tr>`;
    }).join('');
    return `<div class="cs-group"><div class="cs-title">${esc(g.edition || '文件編號')}</div>
      <table class="cs-table"><thead>${head}</thead><tbody>${body}</tbody></table></div>`;
  }).join('')}</div>`;
}

/* 点引用看原文片段：服务器只存入库时的脱敏文字版，原 PDF 不在服务器上 */
document.addEventListener('click', (e) => {
  const el = e.target.closest && e.target.closest('.cite.link[data-doc]');
  if (el) openSourceView(el.dataset.doc, el.dataset.seq);
});
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const el = e.target.closest && e.target.closest('.cite.link[data-doc]');
  if (el) { e.preventDefault(); openSourceView(el.dataset.doc, el.dataset.seq); }
});

/* 原始 PDF 按需打开：目录列表不加载 PDF，点「打开 PDF」时才去服务器查找并取文件。
   资料库有几千份 PDF，查找+读取大文件可能要几秒，弹窗里明确提示并计时，避免用户以为卡死。 */
let PDF_SEQ = 0;
let PDF_TIMER = null;
let PDF_URL = null;

async function openPdf(docId, title) {
  const seq = ++PDF_SEQ;
  if (PDF_TIMER) { clearInterval(PDF_TIMER); PDF_TIMER = null; }
  if (PDF_URL) { try { URL.revokeObjectURL(PDF_URL); } catch (_) {} PDF_URL = null; }
  const heading = esc(prettyTitle(title || '') || '原始 PDF');
  const t0 = Date.now();
  openModal(`
    <div class="modal-h"><h3>${heading}</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <div class="pdf-wait">
        <span class="spinner" aria-hidden="true"></span>
        <div>
          <b>正在查找并读取原始 PDF…</b>
          <p class="muted small">原始 PDF 文件很多（几千份），查找需要一点时间，请稍候；文件较大时读取也会多等几秒。<span id="pdfWaitTime" class="pdf-wait-time"></span></p>
        </div>
      </div>
    </div>
    <div class="modal-f"><button class="btn ghost" data-close>先不等了</button></div>`, { wide: true, tall: true });
  PDF_TIMER = setInterval(() => {
    const el = $('#pdfWaitTime');
    if (!el) return;
    const s = Math.floor((Date.now() - t0) / 1000);
    if (s >= 3) el.textContent = `已等待 ${s} 秒`;
  }, 1000);
  let blob;
  try {
    blob = await api(`/api/kb/docs/${encodeURIComponent(docId)}/pdf`, { blob: true });
  } catch (e) {
    if (PDF_TIMER) { clearInterval(PDF_TIMER); PDF_TIMER = null; }
    if (seq !== PDF_SEQ) return;
    const missing = e && e.status === 404;
    const tip = missing
      ? '这篇资料目前没有关联到原始 PDF（资料库里只有文字版）。'
      : '可能是网络波动或文件读取较慢，请稍后重试；如持续失败请联系管理员。';
    openModal(`
      <div class="modal-h"><h3>${heading}</h3><button class="x" data-close>×</button></div>
      <div class="modal-b">
        <p class="src-warn"><b>没能打开原始 PDF</b></p>
        <p class="small muted" style="line-height:1.8">${esc(tip)}${(!missing && e && e.message) ? `<br><span class="tiny">（${esc(e.message)}）</span>` : ''}</p>
      </div>
      <div class="modal-f"><button class="btn primary" data-close>关闭</button></div>`, { wide: true, tall: true });
    return;
  }
  if (PDF_TIMER) { clearInterval(PDF_TIMER); PDF_TIMER = null; }
  if (seq !== PDF_SEQ) return;
  const url = URL.createObjectURL(blob);
  PDF_URL = url;
  const secs = Math.max(1, Math.round((Date.now() - t0) / 1000));
  const size = blob.size >= 1048576 ? `${(blob.size / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(blob.size / 1024))} KB`;
  openModal(`
    <div class="modal-h"><h3>${heading}</h3><button class="x" data-close>×</button></div>
    <div class="modal-b pdf-body">
      <iframe class="pdf-frame" src="${url}" title="原始 PDF"></iframe>
    </div>
    <div class="modal-f">
      <span class="muted small" style="margin-right:auto">${size} · 用时 ${secs} 秒</span>
      <a class="btn ghost" href="${url}" target="_blank" rel="noopener">新标签页打开</a>
      <a class="btn ghost" href="${url}" download="${esc(String(title || '原始文件').replace(/[\\/:*?"<>|]/g, '_'))}.pdf">下载</a>
      <button class="btn primary" data-close>关闭</button>
    </div>`, { wide: true, tall: true });
}

async function openSourceView(docId, seq) {
  if (!docId) return;
  openModal(`
    <div class="modal-h"><h3>原文片段</h3><button class="x" data-close>×</button></div>
    <div class="modal-b"><p class="muted small">正在读取入库的文字版…</p></div>`, { wide: true });
  let d;
  try { d = await api(`/api/kb/docs/${docId}`); } catch (e) { closeModal(); toast(e.message, true); return; }
  const chunks = d.chunks || [];
  if (!chunks.length) {
    openModal(`
      <div class="modal-h"><h3>${esc(prettyTitle(d.title))}</h3><button class="x" data-close>×</button></div>
      <div class="modal-b"><p class="muted small">这篇资料没有可显示的分段。</p></div>
      <div class="modal-f"><button class="btn primary" data-close>关闭</button></div>`, { wide: true });
    return;
  }
  const seqNum = Number(seq);
  const hit = chunks.find((c) => c.seq === seqNum) || chunks[0];
  const chunkHtml = (c) => `
    <div class="doc-chunk${c.seq === hit.seq ? ' hit' : ''}">
      <div class="chunk-h"><span class="n">${c.seq + 1}</span>${esc(c.heading || '正文')}</div>
      <div class="chunk-t">${esc(reflowText(c.text))}</div>
    </div>`;
  const samePage = chunks.filter((c) => hit.heading && c.heading === hit.heading);
  // PDF 里的表格经文字提取后会变成「一行一个编号/短词」，看不出行列关系。
  // 这种片段如实提示，别让用户以为编号是可点的链接或文件入口。
  const lines = String(hit.text || '').split('\n').map((x) => x.trim()).filter(Boolean);
  // 只有确实含多个 PTA/ADD 类文件编号时才当作「编号表」，普通正文不弹提示
  const codeLines = lines.filter((x) => /^[A-Z]{2,8}\d{3,}([.\-/][0-9A-Za-z]+)*$/.test(x)).length;
  const codeLike = codeLines >= 3;
  const sheet = codeLike ? parseCodeSheet(hit.text) : null;
  openModal(`
    <div class="modal-h"><h3>${esc(prettyTitle(d.title))}</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <div class="doc-meta">
        <span class="badge">${esc(d.source_type || 'md')}</span>
        <span>第 ${hit.seq + 1} / ${chunks.length} 段</span>
        ${hit.heading ? `<span>${esc(hit.heading)}</span>` : ''}
      </div>
      <p class="src-note">下面展示的是入库时保存的<strong>文字版</strong>（从原始 PDF 提取而成）；${d.pdf_available ? '可点下方「打开原始 PDF」核对原件。' : '这篇资料暂未关联原始 PDF。'}</p>
      ${sheet ? `<p class="src-warn">这一页原文是表格，已按原文的「版本 / 语言 / 文件类别」重新排成表格，方便阅读。PTA、ADD 开头的只是原文里的<strong>文件编号</strong>，不是可点击的链接，也不是可下载的附件${d.pdf_available ? '；可点「打开原始 PDF」核对原件。' : '——资料库里只有文字版，没有原始 PDF。'}</p>` : (codeLike ? `<p class="src-warn">这段文字像是从表格/编号页提取的：一行一个编号，列与列的关系在文字提取时已丢失。像 PTA999229.1214、ADD000092.1214 这样的编号只是原文里的文字，不是可点击的链接${d.pdf_available ? '；可点「打开原始 PDF」核对原件。' : '；原始 PDF 不在资料库内，无法从这里打开。'}</p>` : '')}
      <div class="src-label">引用片段</div>
      <div class="src-excerpt">${sheet ? codeSheetHtml(sheet) : esc(reflowText(hit.text))}</div>
      ${samePage.length > 1 ? `<div class="src-label" style="margin-top:14px">同一页的段落（共 ${samePage.length} 段，引用段已高亮）</div>
      <div class="doc-chunks" id="srcDoc">${samePage.map(chunkHtml).join('')}</div>` : '<div class="doc-chunks" id="srcDoc"></div>'}
      <div style="display:flex; gap:8px; margin-top:12px; align-items:center; flex-wrap:wrap">
        <button class="btn ghost" id="srcShowAll">查看全文（共 ${chunks.length} 段）</button>
        ${d.pdf_available ? '<button class="btn ghost" id="srcOpenPdf">打开原始 PDF</button>' : ''}
        <span class="muted small" id="srcState"></span>
      </div>
    </div>
    <div class="modal-f"><button class="btn primary" data-close>关闭</button></div>`, { wide: true });
  const pdfBtn = $('#srcOpenPdf');
  if (pdfBtn) pdfBtn.onclick = () => openPdf(docId, d.title);
  const box = $('#srcDoc');
  // 只滚内部列表，不把整个弹窗滚走（否则标题和引用片段会被滚出屏幕）
  const centerHit = () => {
    const cur = box && box.querySelector('.doc-chunk.hit');
    if (!cur) return;
    const br = box.getBoundingClientRect(), cr = cur.getBoundingClientRect();
    box.scrollTop += (cr.top - br.top) - (box.clientHeight - cr.height) / 2;
  };
  if (box && samePage.length > 1) setTimeout(centerHit, 0);
  const btn = $('#srcShowAll');
  if (btn) btn.onclick = () => {
    if (!box) return;
    box.innerHTML = chunks.map(chunkHtml).join('');
    centerHit();
    btn.disabled = true;
    const st = $('#srcState');
    if (st) st.textContent = `已显示全文 ${chunks.length} 段`;
  };
}

/* ---------------- 培训知识库 ---------------- */
// 资料目录一次有几千篇、几 MB JSON：页面内复用 60 秒，返回列表不必重新等待；
// 新导入/移除资料后传 force=true 强制刷新，用户也可点目录右上角「刷新」。
let KB_CACHE = null;
const KB_CACHE_MS = 60000;

async function pageKb(force = false) {
  const manage = can('admin.all');
  let data;
  if (!force && KB_CACHE && Date.now() - KB_CACHE.at < KB_CACHE_MS) {
    data = KB_CACHE.data;
  } else {
    loading('加载知识库…');
    try { data = await api('/api/kb/docs'); } catch (e) { return errorPage(e); }
    KB_CACHE = { at: Date.now(), data };
  }

  const docs = data.docs || [];
  const stats = data.stats.training || {};
  const gaps = data.gaps || [];
  const tags = {};
  const formats = new Set();
  docs.forEach((d) => {
    (d.tags || []).forEach((t) => { tags[t] = (tags[t] || 0) + 1; });
    if (d.source_type) formats.add(String(d.source_type).toLowerCase());
  });
  const latest = docs.reduce((a, d) => (d.created_at > a ? d.created_at : a), '');
  const tagList = Object.keys(tags).sort((a, b) => tags[b] - tags[a] || a.localeCompare(b));

  $('#page').innerHTML = `
    ${manage ? `
    <div class="stat-row">
      ${kpi({ cls: 'blue', icon: 'docs', label: '资料', value: stats.docs || 0, unit: '篇' })}
      ${kpi({ cls: 'purple', icon: 'layers', label: '分段', value: stats.chunks || 0, unit: '段' })}
      ${kpi({ cls: 'amber', icon: 'grid', label: '格式', value: formats.size, unit: '种' })}
      ${kpi({ cls: 'green', icon: 'clock', label: '最近更新', value: latest ? esc(fmtDateCN(latest)) : '—', small: true })}
    </div>` : ''}

    <div class="kb-grid${manage ? '' : ' solo'}">
      <section class="card">
        <div class="card-h"><h2>资料目录</h2><span class="sub">按原始网盘文件夹分类，逐层点开 · 点开 PDF 时才按需加载</span>
          <div class="spacer"></div>
          <button class="btn sm ghost" id="kbRefresh" title="重新从服务器加载资料目录">刷新目录</button>
          <input id="kbSearch" class="kb-search" placeholder="搜索标题、文件夹、标签…">
        </div>
        <div class="card-b">
          <div class="kb-crumbs" id="kbCrumbs"></div>
          <div id="docList"></div>
        </div>
      </section>

      <div class="col" style="gap:18px">
        ${manage ? `
        <section class="card">
          <div class="card-h"><h2>导入资料</h2><span class="sub">仅管理员</span></div>
          <div class="card-b">
            <div class="drop" id="drop">点击选择或拖入文件<br><span class="tiny muted">${esc(KB_HAVE)}</span></div>
            <input type="file" id="fileInput" hidden accept="${KB_ACCEPT}">
            <div class="form-note">压缩包会展开后逐篇入库（只读取支持的文字类文件）；扫描件取不出文字时如实说明，不会假装入库。</div>
            <button class="btn sm ghost" id="pasteBtn" style="margin-top:12px">粘贴纯文本入库</button>
          </div>
        </section>
        <section class="card">
          <div class="card-h"><h2>内容缺口</h2><span class="sub">最近 90 天没答上来的问题</span></div>
          <div class="card-b" id="gapList"></div>
        </section>
        <section class="card">
          <div class="card-h"><h2>资料说明</h2><span class="sub">仅管理员</span></div>
          <div class="card-b"><p class="small muted" style="line-height:1.8">资料按原始网盘文件夹归档：Agent、JP文件盘、区域秘书盘等可逐层点开；AIA 内部资料按原始 PDF 目录分为「产品线 › 产品 › 文件类型」，文件名即原始 PDF 名称；后台上传的资料在「新增与上传资料」。资料列表不加载 PDF 文件：已关联原始 PDF 的资料会显示「打开 PDF」按钮，点开时才去服务器查找原件（资料库有几千份 PDF，查找和读取可能需要几秒，弹窗里会提示等待）。找不到时用右上角搜索（标题、文件夹、标签都能搜），目录右上角「刷新目录」可重新加载最新列表。要提问请到工作台的 AI 助手；导入资料由管理员负责。</p></div>
        </section>` : ''}
      </div>
    </div>`;

  // ---- 按原始文件夹归类：原始路径还原在服务端 doc_folder()，这里只按 folder_path 组树 ----
  const folderIndex = new Map();
  const fkey = (path) => path.join('\u0001');
  const ensureFolder = (path) => {
    const k = fkey(path);
    let f = folderIndex.get(k);
    if (!f) { f = { path, count: 0, children: new Set(), docs: [] }; folderIndex.set(k, f); }
    return f;
  };
  ensureFolder([]);
  docs.forEach((d) => {
    const fp = (d.folder_path && d.folder_path.length) ? d.folder_path : ['未分类'];
    for (let i = 1; i <= fp.length; i += 1) {
      ensureFolder(fp.slice(0, i - 1)).children.add(fp[i - 1]);
      const f = ensureFolder(fp.slice(0, i));
      f.count += 1;
    }
    ensureFolder(fp).docs.push(d);
  });

  const list = $('#docList');
  const crumbs = $('#kbCrumbs');
  const PAGE = 100;
  let curPath = [];
  let kw = '';
  let shown = PAGE;

  const docItemHtml = (d, inSearch) => `
    <div class="doc-item doc-click" data-doc="${esc(d.id)}">
      <div class="file-ico">${esc((d.source_type || 'md').slice(0, 4))}</div>
      <div style="flex:1;min-width:0">
        <div style="font-size:12.5px;font-weight:600;line-height:1.5">${esc(d.doc_name || d.title)}</div>
        <div class="tiny muted">${d.series ? esc(d.series) + ' · ' : ''}${esc(d.chunk_count)} 段 · ${esc(fmtDateCN(d.created_at))}${inSearch && d.folder_path && d.folder_path.length ? ' · ' + esc(d.folder_path.join(' / ')) : ''}</div>
      </div>
      ${d.has_pdf !== false ? `<button class="btn sm ghost doc-pdf-btn" data-pdf="${esc(d.id)}" data-pdf-title="${esc(d.title)}" title="点击时才去查找原始 PDF（资料很多，可能需要几秒）">打开 PDF</button>` : ''}
      <span class="tiny muted">查看</span>
    </div>`;

  const render = () => {
    crumbs.innerHTML = [
      `<button class="kb-crumb ${curPath.length ? '' : 'on'}" data-depth="0">全部资料 <em>${docs.length}</em></button>`,
    ].concat(curPath.map((seg, i) => `<span class="kb-sep">›</span><button class="kb-crumb ${i === curPath.length - 1 ? 'on' : ''}" data-depth="${i + 1}">${esc(seg)}</button>`)).join('');
    crumbs.querySelectorAll('[data-depth]').forEach((b) => {
      b.onclick = () => { curPath = curPath.slice(0, Number(b.dataset.depth)); shown = PAGE; render(); };
    });

    let html = '';
    if (kw) {
      const q = kw.toLowerCase();
      const hits = docs.filter((d) => `${d.title} ${d.doc_name || ''} ${(d.folder_path || []).join(' ')} ${d.series || ''} ${(d.tags || []).join(' ')}`.toLowerCase().includes(q));
      html += `<div class="kb-hint">搜索「${esc(kw)}」：共 ${hits.length} 篇</div>`;
      html += hits.slice(0, shown).map((d) => docItemHtml(d, true)).join('') || '<p class="muted small">没有匹配的资料，换个关键词试试。</p>';
      if (hits.length > shown) html += `<button class="btn sm ghost kb-more" id="kbMore">显示更多（还有 ${hits.length - shown} 篇）</button>`;
    } else {
      const cur = folderIndex.get(fkey(curPath)) || ensureFolder(curPath);
      const kids = [...cur.children].map((name) => folderIndex.get(fkey(curPath.concat(name)))).filter(Boolean)
        .sort((a, b) => b.count - a.count || String(a.path[a.path.length - 1]).localeCompare(String(b.path[b.path.length - 1]), 'zh'));
      if (kids.length) {
        html += `<div class="kb-folders">${kids.map((k) => `
          <button class="kb-folder" data-folder="${esc(k.path[k.path.length - 1])}">
            <span class="kb-folder-ico">${IC.folder}</span>
            <span class="kb-folder-name">${esc(k.path[k.path.length - 1])}</span>
            <span class="kb-folder-n">${k.count} 篇</span>
            <span class="kb-folder-go">›</span>
          </button>`).join('')}</div>`;
      }
      const items = cur.docs.slice().sort((a, b) => String(a.doc_name || '').localeCompare(String(b.doc_name || ''), 'zh'));
      if (items.length) {
        html += `<div class="kb-hint">${curPath.length ? '本文件夹' : '全部'}资料 ${items.length} 篇</div>`;
        html += items.slice(0, shown).map((d) => docItemHtml(d, false)).join('');
        if (items.length > shown) html += `<button class="btn sm ghost kb-more" id="kbMore">显示更多（还有 ${items.length - shown} 篇）</button>`;
      }
      if (!kids.length && !items.length) html = '<p class="muted small">这个文件夹是空的。</p>';
    }
    list.innerHTML = html;
    list.querySelectorAll('[data-folder]').forEach((el) => {
      el.onclick = () => { curPath = curPath.concat(el.dataset.folder); shown = PAGE; render(); };
    });
    list.querySelectorAll('[data-pdf]').forEach((el) => {
      el.onclick = (e) => { e.stopPropagation(); openPdf(el.dataset.pdf, el.dataset.pdfTitle); };
    });
    list.querySelectorAll('[data-doc]').forEach((el) => {
      el.onclick = () => openDocDetail(el.dataset.doc, manage);
    });
    const more = $('#kbMore');
    if (more) more.onclick = () => { shown += PAGE; render(); };
  };
  render();
  $('#kbSearch').oninput = () => { kw = ($('#kbSearch').value || '').trim(); shown = PAGE; render(); };
  $('#kbRefresh').onclick = () => pageKb(true);

  const gapBox = $('#gapList');
  if (gapBox) {
    gapBox.innerHTML = gaps.length ? gaps.map((g) => `
      <div class="gap-item">
        <div class="gap-q">${esc(g.q)}</div>
        <div class="tiny muted">${g.reason === 'no_hit' ? '资料里搜不到相关内容' : '相关度不足，未给结论'} · 问过 ${g.count} 次 · 最近 ${esc(fmtDateCN(g.last))}</div>
      </div>`).join('') : '<p class="muted small">最近 90 天没有被拒答的问题。等团队问出「资料里没有」的问题时，会汇总在这里。</p>';
  }

  if (manage) {
    const input = $('#fileInput');
    const drop = $('#drop');
    drop.onclick = () => input.click();
    drop.ondragover = (e) => { e.preventDefault(); drop.classList.add('over'); };
    drop.ondragleave = () => drop.classList.remove('over');
    drop.ondrop = (e) => {
      e.preventDefault(); drop.classList.remove('over');
      if (e.dataTransfer.files[0]) uploadFile(e.dataTransfer.files[0]);
    };
    input.onchange = () => { if (input.files[0]) uploadFile(input.files[0]); };
    $('#pasteBtn').onclick = pasteModal;
  }
}

async function openDocDetail(id, manage) {
  try {
    const d = await api(`/api/kb/docs/${id}`);
    let tags = d.tags;
    if (typeof tags === 'string') { try { tags = JSON.parse(tags || '[]'); } catch (_) { tags = []; } }
    const chunks = d.chunks || [];
    openModal(`
      <div class="modal-h"><h3>${esc(prettyTitle(d.title))}</h3><button class="x" data-close>×</button></div>
      <div class="modal-b">
        <div class="doc-meta">
          <span class="badge">${esc(d.source_type || 'md')}</span>
          <span>${chunks.length} 段</span>
          <span>${esc(fmtDateCN(d.created_at))}</span>
          ${(tags || []).map((t) => `<span class="badge">${esc(t)}</span>`).join('')}
        </div>
        <div class="doc-chunks">
          ${chunks.map((c, i) => `
            <div class="doc-chunk">
              <div class="chunk-h"><span class="n">${i + 1}</span>${esc(c.heading || '正文')}</div>
              <div class="chunk-t">${esc(reflowText(c.text))}</div>
            </div>`).join('') || '<p class="muted small">这篇资料没有可显示的分段。</p>'}
        </div>
      </div>
      <div class="modal-f">
        ${d.pdf_available ? '<button class="btn ghost" id="docOpenPdf">打开原始 PDF</button>' : ''}
        ${manage ? '<button class="btn ghost" id="docDel">移除这篇资料</button>' : ''}
        <button class="btn primary" data-close>关闭</button>
      </div>`);
    if (d.pdf_available) {
      const pdfBtn = $('#docOpenPdf');
      if (pdfBtn) pdfBtn.onclick = () => openPdf(id, d.title);
    }
    if (manage) {
      const del = $('#docDel');
      if (del) del.onclick = async () => {
        if (!confirm('从知识库移除这篇资料？原文文件不受影响。')) return;
        try { await api(`/api/kb/docs/${id}`, { method: 'DELETE' }); closeModal(); toast('已移除'); pageKb(true); }
        catch (e) { toast(e.message, true); }
      };
    }
  } catch (e) { toast(e.message, true); }
}

const KB_MAX_BYTES = 200 * 1024 * 1024;
const KB_ACCEPT = '.pdf,.pptx,.docx,.md,.txt,.markdown,.zip,.rar,.7z,.tar,.gz,.tgz,.bz2,.tbz2,.xz,.txz';
const KB_HAVE = '支持 PDF / PPTX / DOCX / MD / TXT，以及 ZIP / RAR / 7Z / TAR / GZ 等压缩包；单文件 ≤ 200MB';

async function uploadFile(file) {
  if (file.size > KB_MAX_BYTES) {
    toast(`文件 ${(file.size / 1048576).toFixed(0)}MB 超过 200MB 上限，请拆分后再传`, true);
    return;
  }
  const fd = new FormData();
  fd.append('file', file);
  fd.append('tags', '培训');
  const drop = $('#drop');
  drop.innerHTML = `正在解析 ${esc(file.name)}（${(file.size / 1048576).toFixed(1)}MB）…`;
  try {
    const r = await api('/api/kb/upload', { method: 'POST', body: fd, raw: true });
    if (r.archive) {
      const t = r.totals || {};
      toast(`压缩包处理完：入库 ${t.ingested || 0} 篇` + (t.deduped ? `，${t.deduped} 篇已在库` : '') + (t.skipped ? `，跳过 ${t.skipped} 个` : ''));
      pageKb(true);
      showArchiveResult(r);
    } else {
      toast(r.deduped ? '这篇资料已在库里，未重复入库' : `入库完成：${r.chunks} 段`);
      pageKb(true);
    }
  } catch (e) {
    toast(e.message, true);
    drop.innerHTML = `点击选择或拖入文件<br><span class="tiny muted">${esc(KB_HAVE)}</span>`;
  }
}

function showArchiveResult(r) {
  const t = r.totals || {};
  const docs = r.documents || [];
  const skipped = r.skipped || [];
  openModal(`
    <div class="modal-h"><h3>压缩包导入结果</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <p class="small" style="margin-bottom:10px"><b>${esc(r.filename)}</b>：展开可读文件 ${t.extracted || 0} 个，新入库 <b>${t.ingested || 0}</b> 篇，已在库未重复 ${t.deduped || 0} 篇，跳过 ${t.skipped || 0} 个。</p>
      ${docs.length ? `<div style="max-height:240px;overflow:auto"><table class="tbl"><thead><tr><th>文档</th><th>来源文件</th><th style="text-align:right">段落</th></tr></thead><tbody>${docs.map((d) => `<tr><td>${esc(d.title)}</td><td class="tiny muted">${esc(d.source_name || '')}</td><td style="text-align:right">${d.deduped ? '<span class="badge">已在库</span>' : esc(d.chunks)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted small">没有文档入库。</p>'}
      ${skipped.length ? `<h4 style="margin:14px 0 6px;font-size:12.5px">未导入（${t.skipped || skipped.length}）</h4><div class="col" style="gap:4px;max-height:180px;overflow:auto">${skipped.map((s) => `<div class="tiny"><span class="muted">${esc(s.name)}</span> — ${esc(s.reason)}</div>`).join('')}</div>` : ''}
    </div>
    <div class="modal-f"><button class="btn primary" data-close>知道了</button></div>`);
}

function pasteModal() {
  openModal(`
    <div class="modal-h"><h3>粘贴纯文本入库</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <label class="field"><span>标题</span><input id="mTitle" placeholder="例如：2026-12 新人陪访要点"></label>
      <label class="field"><span>正文（支持 Markdown）</span><textarea id="mText" style="min-height:220px"></textarea></label>
      <p class="form-note">入库前会自动脱敏手机号、身份证与邮箱。</p>
    </div>
    <div class="modal-f"><button class="btn ghost" data-close>取消</button>
      <button class="btn primary" id="mSave">入库</button></div>`);
  $('#mSave').onclick = async () => {
    try {
      const r = await api('/api/kb/text', {
        method: 'POST',
        body: { title: $('#mTitle').value, text: $('#mText').value, tags: ['培训'] },
      });
      closeModal(); toast(`已入库：${r.chunks} 段`); pageKb(true);
    } catch (e) { toast(e.message, true); }
  };
}

/* ---------------- 保险方案 ---------------- */
const GOAL_HINT = {
  教育金: '用款年份决定期限，先问「最晚哪一年要用」',
  退休现金流: '保证部分打底，非保证只作补充',
  家庭保障: '保额优先于返还，先补收入中断',
  传承安排: '先定给谁、何时给、是否有能力管',
  储蓄增值: '先保后储，分红与保证分开讲',
};

async function pageProposal(pid) {
  if (pid) return proposalDetail(pid);
  loading('读取方案列表…');
  let data;
  try { data = await api('/api/proposals'); } catch (e) { return errorPage(e); }
  const items = data.items || [];

  $('#page').innerHTML = `
    <div class="proposal-bg" aria-hidden="true"></div>
    <div class="row" style="margin-bottom:16px">
      <p class="muted small">方案是先「找相似」再「改写」，不是凭空生成。草稿须复核后才能给客户。</p>
      <div class="spacer"></div>
      <button class="btn primary" id="newBtn">＋ 新建方案</button>
    </div>
    <section class="card">
      <div class="card-h"><h2>方案列表</h2><span class="sub">${can('proposal.review') ? '可查看全员方案' : '只显示我创建的方案'}</span></div>
      <div class="card-b tight">
        ${items.length ? `<table class="tbl">
          <thead><tr><th>方案</th><th>创建人</th><th>状态</th><th>生成引擎</th><th>更新时间</th></tr></thead>
          <tbody>${items.map((p) => `
            <tr class="clickable" data-open="${esc(p.id)}">
              <td><b>${esc(p.title)}</b></td>
              <td>${esc(p.creator_name || '—')}</td>
              <td><span class="badge ${p.status === 'approved' ? 'ok' : (p.status === 'review' ? 'warn' : '')}">${statusLabel(p.status)}</span></td>
              <td class="muted tiny">${esc(p.model || 'local')}</td>
              <td class="muted tiny">${esc(fmtDateTime(p.updated_at))}</td>
            </tr>`).join('')}</tbody></table>`
          : `<div class="empty"><b>还没有方案</b>点右上角「新建方案」，填客户条件后会先检索相似案例</div>`}
      </div>
    </section>`;

  $('#newBtn').onclick = newProposalModal;
  document.querySelectorAll('[data-open]').forEach((tr) => {
    tr.onclick = () => { location.hash = `#/proposal/${tr.dataset.open}`; };
  });
}

function newProposalModal() {
  openModal(`
    <div class="modal-h"><h3>新建方案</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <div class="hint" style="margin-bottom:14px">
        <b>填写要点：</b>条件越具体，检索到的相似方案越准。用款年份与预算是必须项，
        其余不确定的可以留空，草稿会把它们列进「待确认」。
      </div>
      <div class="form-grid">
        <label class="field"><span>客户称呼</span><input id="f_name" placeholder="如：陈先生"></label>
        <label class="field"><span>年龄</span><input id="f_age" type="number" min="18" max="80" placeholder="38"></label>
        <label class="field"><span>性别</span><select id="f_gender"><option>男</option><option>女</option></select></label>
        <label class="field"><span>家庭结构</span><input id="f_family" placeholder="已婚，1 孩 5 岁"></label>
        <label class="field"><span>年缴预算（万元）</span><input id="f_budget" type="number" min="1" step="0.5" placeholder="8"></label>
        <label class="field"><span>币种</span><input id="f_currency" value="人民币等值"></label>
        <label class="field"><span>缴费年期</span><input id="f_pay" type="number" min="1" max="30" value="10"></label>
        <label class="field"><span>距离用款（年）</span><input id="f_years" type="number" min="0" max="50" value="13"></label>
        <label class="field"><span>主要目标</span><select id="f_goal">
          <option>教育金</option><option>退休现金流</option><option>家庭保障</option><option>传承安排</option><option>储蓄增值</option>
        </select></label>
        <label class="field"><span>风险偏好</span><select id="f_risk"><option>稳健</option><option>平衡</option><option>进取</option></select></label>
        <label class="field full"><span>现有保障</span><input id="f_existing" placeholder="如：公司团险，无个人重疾"></label>
        <label class="field full"><span>客户原话 / 顾虑</span><input id="f_concerns" placeholder="如：怕锁太久，孩子要买房"></label>
        <label class="field full"><span>方案标题（可留空）</span><input id="f_title" placeholder="留空则按「客户 · 目标方案」自动命名"></label>
      </div>
      <p class="form-note" id="goalHint">${esc(GOAL_HINT['教育金'])}</p>
    </div>
    <div class="modal-f"><button class="btn ghost" data-close>取消</button>
      <button class="btn primary" id="createBtn">检索相似案例并生成草稿</button></div>`, { wide: true });

  $('#f_goal').onchange = (e) => { $('#goalHint').textContent = GOAL_HINT[e.target.value] || ''; };
  $('#createBtn').onclick = async (ev) => {
    const btn = ev.target;
    btn.disabled = true; btn.textContent = '正在检索与生成…';
    const profile = {
      name: $('#f_name').value.trim(), age: Number($('#f_age').value) || '',
      gender: $('#f_gender').value, family: $('#f_family').value.trim(),
      budget: Number($('#f_budget').value) || '',
      currency: $('#f_currency').value.trim(), pay_years: Number($('#f_pay').value) || '',
      goal: $('#f_goal').value, years_to_use: Number($('#f_years').value) || '',
      risk: $('#f_risk').value, existing: $('#f_existing').value.trim(),
      concerns: $('#f_concerns').value.trim(),
    };
    try {
      const r = await api('/api/proposals', {
        method: 'POST', body: { title: $('#f_title').value.trim(), profile },
      });
      closeModal(); toast('草稿已生成，请逐条核对'); location.hash = `#/proposal/${r.id}`;
    } catch (e) {
      toast(e.message, true); btn.disabled = false; btn.textContent = '检索相似案例并生成草稿';
    }
  };
}

async function proposalDetail(pid) {
  loading('打开方案…');
  let p;
  try { p = await api(`/api/proposals/${pid}`); } catch (e) { return errorPage(e); }
  const c = p.client || {};
  const editable = p.status !== 'approved' || can('proposal.manage');

  $('#page').innerHTML = `
    <div class="split">
      <section class="card">
        <div class="doc-head">
          <h2>${esc(p.title)}</h2>
          <div class="doc-meta">
            <span class="badge ${p.status === 'approved' ? 'ok' : (p.status === 'review' ? 'warn' : '')}">${statusLabel(p.status)}</span>
            <span class="tiny muted">创建人 ${esc(p.creator_name || '—')}</span>
            <span class="tiny muted">更新 ${esc(fmtDateTime(p.updated_at))}</span>
            <span class="badge">${esc(p.model || 'local')}</span>
          </div>
          <div class="doc-actions">
            <button class="btn sm ghost" id="backBtn">← 返回列表</button>
            ${editable ? '<button class="btn sm" id="editBtn">编辑正文</button>' : ''}
            ${p.status === 'draft' && can('proposal.generate') ? '<button class="btn sm" id="submitBtn">提交复核</button>' : ''}
            ${can('proposal.review') && p.status === 'review' ? '<button class="btn sm primary" id="approveBtn">复核通过</button>' : ''}
            <button class="btn sm ghost" id="exportBtn">导出 Markdown</button>
          </div>
        </div>
        <div class="doc-body" id="docBody"><div class="md">${mdNoTitle(p.content_md)}</div></div>
      </section>

      <div class="col" style="gap:14px">
        <section class="card">
          <div class="side-block"><h3>客户条件</h3>
            <dl class="kv">
              ${Object.entries({
                称呼: c.name, 年龄: c.age, 家庭: c.family, 预算: c.budget ? c.budget + ' 万/年' : '',
                目标: c.goal, 用款: c.years_to_use ? c.years_to_use + ' 年后' : '',
                缴费: c.pay_years ? c.pay_years + ' 年' : '', 风险: c.risk,
              }).filter(([, v]) => v).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}
            </dl>
            ${c.concerns ? `<div class="hint" style="margin-top:12px">「${esc(c.concerns)}」</div>` : ''}
          </div>
          <div class="side-block"><h3>参考的相似方案</h3>
            ${(p.refs || []).length ? p.refs.map((r) => `
              <div class="ref-item"><b>${esc(r.title)}</b>
                <span>${esc(r.heading || '')}</span>
                <span class="score-pill">${Math.round((r.score || 0) * 100)}%</span></div>`).join('')
              : '<p class="muted tiny">没有可比案例</p>'}
            <p class="tiny muted" style="margin-top:8px">相似度只代表「值得先看」，不能直接套用。</p>
          </div>
          ${p.review_note ? `<div class="side-block"><h3>复核意见</h3><p class="small">${esc(p.review_note)}</p></div>` : ''}
        </section>
      </div>
    </div>`;

  $('#backBtn').onclick = () => { location.hash = '#/proposal'; };
  $('#exportBtn').onclick = () => downloadMd(p.title + '.md', p.content_md);

  const editBtn = $('#editBtn');
  if (editBtn) {
    editBtn.onclick = () => {
      $('#docBody').innerHTML = `
        <textarea class="editor" id="docEdit">${esc(p.content_md)}</textarea>
        <div class="row" style="margin-top:10px">
          <button class="btn primary" id="saveDoc">保存</button>
          <button class="btn ghost" id="cancelDoc">取消</button>
          <span class="tiny muted">保存后状态变为「待复核」</span>
        </div>`;
      $('#cancelDoc').onclick = () => proposalDetail(pid);
      $('#saveDoc').onclick = async () => {
        try {
          await api(`/api/proposals/${pid}`, { method: 'PUT', body: { content: $('#docEdit').value } });
          toast('已保存'); proposalDetail(pid);
        } catch (e) { toast(e.message, true); }
      };
    };
  }
  const sub = $('#submitBtn');
  if (sub) sub.onclick = async () => {
    try { await api(`/api/proposals/${pid}/submit`, { method: 'POST' }); toast('已提交复核'); proposalDetail(pid); }
    catch (e) { toast(e.message, true); }
  };
  const appr = $('#approveBtn');
  if (appr) appr.onclick = () => {
    openModal(`
      <div class="modal-h"><h3>复核通过</h3><button class="x" data-close>×</button></div>
      <div class="modal-b">
        <p class="small muted">通过后这份方案标记为「已通过」，仍只是内部稿，不自动发给客户。</p>
        <label class="field"><span>复核意见（可选）</span><textarea id="rNote" placeholder="如：已核对预算与缴费期，币种待客户确认"></textarea></label>
      </div>
      <div class="modal-f"><button class="btn ghost" data-close>取消</button>
        <button class="btn primary" id="rOk">确认通过</button></div>`);
    $('#rOk').onclick = async () => {
      try {
        await api(`/api/proposals/${pid}/review`, { method: 'POST', body: { approve: true, note: $('#rNote').value } });
        closeModal(); toast('已通过'); proposalDetail(pid);
      } catch (e) { toast(e.message, true); }
    };
  };
}

function mdNoTitle(src) {
  return md((src || '').replace(/^\s*#\s+.*(\n|$)/, ''));
}

// 金融情报正文：把每条信息后的「对团队意味着什么」渲染成独立解读块，与下一条拉开层次。
function briefHtml(src) {
  let html = mdNoTitle(src);
  // 有的稿子把正文与「对团队意味着什么」写在同一段里（中间只是换行），先按换行拆成两段
  html = html.replace(/<br>\s*(?=(?:<strong>)?\s*(?:对团队意味着什么|关键信号))/g, '</p><p>');
  html = html.replace(
    /<p>(?:\s*<strong>)?\s*(?:对团队意味着什么|关键信号)\s*[：:]\s*(?:<\/strong>)?\s*([\s\S]*?)<\/p>/g,
    (_, rest) => `<div class="imp"><span class="imp-tag">关键信号</span><p>${rest}</p></div>`
  );
  return html;
}

function downloadMd(name, text) {
  const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name.replace(/[\\/:*?"<>|]/g, '-');
  a.click();
  URL.revokeObjectURL(a.href);
}

/* ---------------- 金融情报 ---------------- */
async function pageIntel(bid) {
  loading('读取今日简报…');
  let items = [];
  try { items = ((await api('/api/intel/briefs')).items) || []; }
  catch (e) { return errorPage(e); }

  const todayStr = fmtDay(new Date());
  let todayBrief = items.find((b) => b.brief_date === todayStr);

  // 今天还没有稿件：这不是「操作失败」，而是「还没到点」。说明白在等什么，然后现出一份。
  if (!bid && !todayBrief) {
    $('#page').innerHTML = `
      <section class="card">
        <div class="doc-body"><div class="empty">
          <b>正在准备今日简报…</b>
          系统正在读取官方公告与市场数据，通常需要半分钟。<br>
          每天八点半会自动准备好，之后打开就是现成的。
        </div></div>
      </section>`;
    try {
      const r = await api('/api/intel/today');
      if (r.brief) {
        items = ((await api('/api/intel/briefs')).items) || [];
        todayBrief = items.find((b) => b.brief_date === todayStr) || r.brief;
      }
    } catch (e) { toast('今日简报生成失败：' + e.message, true); }
  }

  const current = bid || (todayBrief && todayBrief.id) || null;

  const histCount = items.length;
  $('#page').innerHTML = `
    ${can('admin.all') ? `
    <div class="stat-row">
      ${kpi({ cls: 'red', icon: 'trend', label: '今日简报', value: todayBrief ? '已就绪' : '准备中', small: true, note: todayStr })}
      ${kpi({ cls: 'blue', icon: 'docs', label: '本期条目', value: '—', id: 'kpiItems' })}
      ${kpi({ cls: 'purple', icon: 'layers', label: '本期分题', value: '—', id: 'kpiSections' })}
      ${kpi({ cls: 'amber', icon: 'clock', label: '往期简报', value: items.length, unit: '篇' })}
    </div>` : ''}
    <section class="card">
      <div class="card-b tight" id="histBox" hidden></div>
      <div class="doc-body" id="briefBody"><div class="empty">加载中…</div></div>
    </section>`;

  if (histCount > 1) {
    $('#histBox').innerHTML = items.map((b) => `
      <div class="brief-item ${b.id === current ? 'active' : ''}" data-brief="${esc(b.id)}">
        <b>${esc(b.brief_date)}${b.brief_date === todayStr ? ' · 今天' : ''}</b>
        <div class="m"><span>${esc(b.title)}</span></div>
      </div>`).join('');
    $('#histBox').querySelectorAll('[data-brief]').forEach((el) => {
      el.onclick = () => { location.hash = `#/intel/${el.dataset.brief}`; pageIntel(el.dataset.brief); };
    });
  }

  if (current) {
    loadBrief(current, histCount);
  } else {
    $('#briefBody').innerHTML = `
      <div class="empty"><b>今天的简报还没准备好</b>
        系统每天八点半出稿。<button class="btn sm" id="retryBtn" style="margin-left:8px">立即准备</button>
      </div>`;
    $('#retryBtn').onclick = async (ev) => {
      ev.target.disabled = true; ev.target.textContent = '准备中…';
      try { await api('/api/intel/today'); pageIntel(); }
      catch (e) { toast(e.message, true); ev.target.disabled = false; ev.target.textContent = '立即准备'; }
    };
  }
}

async function loadBrief(bid, histCount) {
  const box = $('#briefBody');
  box.innerHTML = '<div class="empty">加载中…</div>';
  let b;
  try { b = await api(`/api/intel/briefs/${bid}`); } catch (e) { return errorPage(e); }
  const canReview = can('intel.review');
  const canEdit = can('intel.generate');
  // 本期条目 / 分题：从正文里数，不额外加接口
  const raw = b.content_md || '';
  const kIt = $('#kpiItems'), kSec = $('#kpiSections');
  if (kIt) kIt.querySelector('.v').innerHTML = `${(raw.match(/对团队意味着什么|关键信号/g) || []).length}<small>条</small>`;
  if (kSec) kSec.querySelector('.v').innerHTML = `${(raw.match(/^##\s+/gm) || []).length}<small>题</small>`;
  const hasHist = (histCount === undefined ? $('#histBox') !== null && $('#histBox').children.length > 0 : histCount > 1);

  // 正文就是正文：状态、生成方式、更新时间这些都不放在读者眼前。
  // 「导出」常驻，其余按钮只在真的能操作时出现。
  const actionBtns = [
    hasHist ? '<button class="btn sm ghost" id="histBtn">往期</button>' : '',
    canEdit ? '<button class="btn sm ghost" id="iEdit">编辑</button>' : '',
    canReview && b.status === 'draft' ? '<button class="btn sm" id="iApprove">审核通过</button>' : '',
    canReview && b.status === 'approved' ? '<button class="btn sm primary" id="iPublish">发布给团队</button>' : '',
    '<button class="btn sm ghost" id="iExport">导出</button>',
  ].filter(Boolean);

  box.innerHTML = `
    <div class="doc-actions" style="margin:0 0 4px"><div class="spacer"></div>${actionBtns.join('')}</div>
    <div id="iBody">${ZetoPoster.highlightsHtml(ZetoPoster.parseBrief(b.content_md))}<div class="md">${briefHtml(b.content_md)}</div></div>`;

  const hb = $('#histBtn');
  if (hb) hb.onclick = () => {
    const hbox = $('#histBox');
    if (!hbox) return;
    hbox.hidden = !hbox.hidden;
    hb.textContent = hbox.hidden ? '往期' : '收起';
  };

  const ed = $('#iEdit');
  if (ed) ed.onclick = () => {
    $('#iBody').innerHTML = `
      <textarea class="editor" id="iText">${esc(b.content_md)}</textarea>
      <div class="row" style="margin-top:10px"><button class="btn primary" id="iSave">保存草稿</button></div>`;
    $('#iSave').onclick = async () => {
      try { await api(`/api/intel/briefs/${bid}`, { method: 'PUT', body: { content: $('#iText').value } });
        toast('已保存'); loadBrief(bid, histCount);
      } catch (e) { toast(e.message, true); }
    };
  };
  const ap = $('#iApprove');
  if (ap) ap.onclick = async () => {
    try { await api(`/api/intel/briefs/${bid}/review`, { method: 'POST', body: { publish: false } });
      toast('已通过审核'); loadBrief(bid, histCount); pageIntelRefresh(bid);
    } catch (e) { toast(e.message, true); }
  };
  const pb = $('#iPublish');
  if (pb) pb.onclick = async () => {
    try { await api(`/api/intel/briefs/${bid}/review`, { method: 'POST', body: { publish: true } });
      toast('已发布，团队可见'); loadBrief(bid, histCount); pageIntelRefresh(bid);
    } catch (e) { toast(e.message, true); }
  };
  $('#iExport').onclick = () => ZetoPoster.openExportModal(b);
}

function pageIntelRefresh(bid) {
  // 审核/发布之后状态徽章要跟着变，重绘一次即可（正文内容本身不动）
  pageIntel(bid);
}

function addSourceModal() {
  openModal(`
    <div class="modal-h"><h3>登记来源</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <label class="field"><span>名称</span><input id="sName" placeholder="如：香港保监局 · 新闻稿"></label>
      <label class="field"><span>链接</span><input id="sUrl" placeholder="https://…"></label>
      <label class="field"><span>类型</span><select id="sKind">
        <option value="regulator">监管</option><option value="fx">外汇</option>
        <option value="market">市场</option><option value="company">公司</option><option value="media">媒体</option>
      </select></label>
      <label class="field"><span>口径提醒</span><input id="sNote" placeholder="如：咨询期与生效日要分开写"></label>
    </div>
    <div class="modal-f"><button class="btn ghost" data-close>取消</button>
      <button class="btn primary" id="sOk">保存</button></div>`);
  $('#sOk').onclick = async () => {
    try {
      await api('/api/intel/sources', {
        method: 'POST',
        body: { name: $('#sName').value, url: $('#sUrl').value, kind: $('#sKind').value, note: $('#sNote').value },
      });
      closeModal(); toast('已登记'); pageIntel(location.hash.split('/')[2]);
    } catch (e) { toast(e.message, true); }
  };
}

/* ---------------- 日程任务 ---------------- */
let calBase = weekStart();

let SCH_FILTER = 'all';
const CAT_LABEL = { work: '工作', meeting: '会议', training: '培训', client: '客户', personal: '私人' };

async function pageSchedule() {
  loading('读取日程…');
  const start = fmtDay(calBase);
  const end = fmtDay(addDays(calBase, 7));
  let data, tasks;
  try {
    data = await api(`/api/schedule/events?start=${start}&end=${end}`);
    tasks = await api('/api/schedule/tasks');
  } catch (e) { return errorPage(e); }

  const items = data.items || [];
  const days = Array.from({ length: 7 }, (_, i) => addDays(calBase, i));
  const todayStr = fmtDay(new Date());
  const tlist = tasks.items || [];
  const isAdmin = can('admin.all');
  const shared = items.filter((e) => e.visibility === 'company');
  const mine = items.filter((e) => e.visibility !== 'company');
  const todayCount = items.filter((e) => (e.starts_at || '').slice(0, 10) === todayStr).length;
  const openCount = tlist.filter((t) => t.status !== 'done').length;
  const doneCount = tlist.length - openCount;
  const shown = SCH_FILTER === 'shared' ? shared : (SCH_FILTER === 'mine' ? mine : items);
  const chips = [['all', '全部', items.length], ['shared', '共享日程', shared.length], ['mine', '我的日程', mine.length]];

  $('#page').innerHTML = `
    ${isAdmin ? `
    <div class="stat-row">
      ${kpi({ cls: 'blue', icon: 'clock', label: '本周日程', value: items.length, unit: '项', note: `今日 ${todayCount} 项` })}
      ${kpi({ cls: 'red', icon: 'layers', label: '共享日程', value: shared.length, unit: '项', note: '后台导入 · 全员可见' })}
      ${kpi({ cls: 'purple', icon: 'calendar', label: '我的日程', value: mine.length, unit: '项', note: '仅本人可见' })}
      ${kpi({ cls: 'green', icon: 'check', label: '未完成待办', value: openCount, unit: '件', note: `已完成 ${doneCount} 件` })}
    </div>` : ''}
    <div class="row wrap" style="margin-bottom:14px">
      <button class="btn sm ghost" id="prevW">← 上周</button>
      <button class="btn sm ghost" id="thisW">本周</button>
      <button class="btn sm ghost" id="nextW">下周 →</button>
      <span class="badge navy">${esc(start)} — ${esc(fmtDay(addDays(calBase, 6)))}</span>
      <div class="spacer"></div>
      <button class="btn sm" id="calSync" title="把共享日程与我的个人日程订阅到手机日历">手机日历订阅</button>
      <button class="btn sm" id="impCal" title="用 Excel 批量导入日程（个人 / 管理员可导入共享）">导入 Excel</button>
      <button class="btn sm" id="newTask">＋ 任务</button>
      <button class="btn sm primary" id="newEvent">＋ 个人日程</button>
    </div>

    <section class="card" style="margin-bottom:16px">
      <div class="card-h">
        <h2>本周日程</h2>
        <span class="sub">${esc(start)} — ${esc(fmtDay(addDays(calBase, 6)))}</span>
        <div class="spacer"></div>
        <div class="fchips" id="schChips">${chips.map(([k, l, n]) => `<button class="fchip ${SCH_FILTER === k ? 'on' : ''}" data-sf="${k}">${l} ${n}</button>`).join('')}</div>
      </div>
      <div class="card-b">
        <div class="sch-legend">
          <span><i class="dot shared"></i>共享日程 · 全体成员可见（管理员用 Excel 批量导入）</span>
          <span><i class="dot mine"></i>个人日程 · 仅本人可见（可新建或导入 Excel）</span>
          ${isAdmin ? '<div class="spacer"></div><a href="#/admin/shared" class="tiny" style="color:var(--red)">管理后台 → 共享日程</a>' : ''}
        </div>
        <div class="week">${days.map((d) => {
          const ds = fmtDay(d);
          const evs = shown.filter((e) => (e.starts_at || '').slice(0, 10) === ds);
          return `<div class="day ${ds === todayStr ? 'today' : ''}">
            <div class="day-h"><b>周${WEEK[d.getDay()]}</b><span>${d.getMonth() + 1}/${d.getDate()}</span></div>
            ${evs.map((e) => {
              const isShared = e.visibility === 'company';
              const when = e.all_day ? '全天' : `${fmtTime(e.starts_at)}${fmtTime(e.ends_at) ? '–' + fmtTime(e.ends_at) : ''}`;
              return `<div class="ev ${isShared ? 'shared' : 'mine'}" data-ev="${esc(e.id)}">
                <span class="t"><i class="ev-tag">${isShared ? '共享' : '我的'}</i>${esc(e.title)}</span>
                <span class="s">${esc(when)}${e.location ? ' · ' + esc(e.location) : ''}</span>
              </div>`;
            }).join('') || '<span class="tiny muted" style="padding:2px 4px">—</span>'}
          </div>`;
        }).join('')}</div>
      </div>
    </section>

    <section class="card">
      <div class="card-h"><h2>待办</h2><span class="sub">自己的与指派给自己的</span>
        <div class="spacer"></div><span class="badge">${tlist.length} 件</span></div>
      <div class="card-b" id="taskBox"></div>
    </section>`;

  $('#prevW').onclick = () => { calBase = addDays(calBase, -7); pageSchedule(); };
  $('#nextW').onclick = () => { calBase = addDays(calBase, 7); pageSchedule(); };
  $('#thisW').onclick = () => { calBase = weekStart(); pageSchedule(); };
  $('#newEvent').onclick = () => eventModal(null, data);
  $('#newTask').onclick = () => taskModal(data);

  document.querySelectorAll('[data-sf]').forEach((el) => {
    el.onclick = () => { SCH_FILTER = el.dataset.sf; pageSchedule(); };
  });
  $('#calSync').onclick = () => calendarSyncModal();
  $('#impCal').onclick = () => importScheduleModal(isAdmin);

  document.querySelectorAll('[data-ev]').forEach((el) => {
    el.onclick = () => {
      const e = items.find((x) => x.id === el.dataset.ev);
      if (e) eventModal(e, data);
    };
  });

  const box = $('#taskBox');
  box.innerHTML = tlist.length ? `<div class="tasklist">${tlist.map((t) => `
    <div class="task ${t.status === 'done' ? 'done' : ''}">
      <div class="check" data-task="${esc(t.id)}">✓</div>
      <div style="flex:1">
        <div class="t-title">${esc(t.title)}</div>
        <div class="t-meta">
          <span class="badge ${t.priority === 'high' ? 'danger' : ''}">${t.priority === 'high' ? '优先' : '常规'}</span>
          <span>${esc(t.owner_name || '')}</span>
          ${t.due_date ? `<span>截止 ${esc(t.due_date)}</span>` : ''}
          ${t.created_by !== t.owner_id ? '<span>由他人指派</span>' : ''}
        </div>
      </div>
    </div>`).join('')}</div>` : '<p class="muted small">没有未完成的任务。</p>';
  box.querySelectorAll('[data-task]').forEach((el) => {
    el.onclick = async () => {
      try { await api(`/api/schedule/tasks/${el.dataset.task}/toggle`, { method: 'POST' }); pageSchedule(); }
      catch (e) { toast(e.message, true); }
    };
  });
}

function eventModal(ev, meta) {
  const isNew = !ev;
  const isShared = !!ev && ev.visibility === 'company';
  const editable = isNew || (ev.editable && !isShared);
  const start = ev ? (ev.starts_at || '').slice(0, 16) : `${fmtDay(new Date())}T10:00`;
  const end = ev ? (ev.ends_at || '').slice(0, 16) : `${fmtDay(new Date())}T11:00`;
  const heading = isNew ? '新建个人日程' : (isShared ? '共享日程' : '个人日程');

  openModal(`
    <div class="modal-h"><h3>${heading}</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      ${isShared ? '<div class="hint" style="margin-bottom:12px"><b>共享日程：</b>由管理员在管理后台通过 Excel 批量导入，全体成员可见，成员只能查看。需要调整请联系管理员。</div>' : ''}
      ${!isShared && !editable ? '<div class="hint" style="margin-bottom:12px">这条日程由他人创建，你只能查看。</div>' : ''}
      <label class="field"><span>标题</span><input id="eTitle" value="${esc(ev ? ev.title : '')}" ${editable ? '' : 'disabled'}></label>
      <div class="form-grid">
        <label class="field"><span>开始</span><input id="eStart" type="datetime-local" value="${esc(start)}" ${editable ? '' : 'disabled'}></label>
        <label class="field"><span>结束</span><input id="eEnd" type="datetime-local" value="${esc(end)}" ${editable ? '' : 'disabled'}></label>
        <label class="field"><span>全天</span>
          <select id="eAllDay" ${editable ? '' : 'disabled'}>
            <option value="0" ${!ev || !ev.all_day ? 'selected' : ''}>否</option>
            <option value="1" ${ev && ev.all_day ? 'selected' : ''}>是（全天）</option>
          </select>
        </label>
        <label class="field"><span>类型</span>
          <select id="eCat" ${editable ? '' : 'disabled'}>
            ${Object.entries(CAT_LABEL).map(([v, l]) => `<option value="${v}" ${ev && ev.category === v ? 'selected' : ''}>${l}</option>`).join('')}
          </select>
        </label>
        <label class="field full"><span>地点</span><input id="eLoc" value="${esc(ev ? ev.location : '')}" ${editable ? '' : 'disabled'}></label>
        <label class="field full"><span>备注</span><textarea id="eNote" ${editable ? '' : 'disabled'}>${esc(ev ? ev.note : '')}</textarea></label>
      </div>
      ${isNew ? '<div class="hint" style="margin-top:12px"><b>隐私说明：</b>个人日程只有你自己能看到；需要全体成员看到的共享日程，由管理员在「管理后台 → 共享日程」用 Excel 批量导入。</div>' : ''}
    </div>
    <div class="modal-f">
      ${!isNew && editable ? '<button class="btn danger" id="eDel">删除</button>' : ''}
      <button class="btn ghost" data-close>${editable ? '取消' : '关闭'}</button>
      ${editable ? `<button class="btn primary" id="eSave">${isNew ? '创建' : '保存'}</button>` : ''}
    </div>`);

  if (!editable) return;
  const payload = () => ({
    title: $('#eTitle').value.trim(),
    starts_at: $('#eStart').value + ':00',
    ends_at: $('#eEnd').value + ':00',
    all_day: $('#eAllDay').value === '1',
    category: $('#eCat').value,
    location: $('#eLoc').value.trim(),
    note: $('#eNote').value.trim(),
  });
  $('#eSave').onclick = async () => {
    const p = payload();
    if (!p.title) return toast('请填写标题', true);
    if (p.starts_at.length < 19 || p.ends_at.length < 19) return toast('请填写开始与结束时间', true);
    if (p.ends_at <= p.starts_at) return toast('结束时间必须晚于开始时间', true);
    try {
      if (isNew) await api('/api/schedule/events', { method: 'POST', body: p });
      else await api(`/api/schedule/events/${ev.id}`, { method: 'PUT', body: { ...p, visibility: 'self' } });
      closeModal(); toast(isNew ? '已创建个人日程' : '已保存'); pageSchedule();
    } catch (e) { toast(e.message, true); }
  };
  const del = $('#eDel');
  if (del) del.onclick = async () => {
    if (!confirm('删除这条日程？')) return;
    try { await api(`/api/schedule/events/${ev.id}`, { method: 'DELETE' }); closeModal(); toast('已删除'); pageSchedule(); }
    catch (e) { toast(e.message, true); }
  };
}

function taskModal(meta) {
  const canAssign = meta.can_assign;
  openModal(`
    <div class="modal-h"><h3>新建任务</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <label class="field"><span>任务</span><input id="tTitle" placeholder="如：准备教育金对比表"></label>
      <div class="form-grid">
        <label class="field"><span>负责人</span>
          <select id="tOwner" ${canAssign ? '' : 'disabled'}>
            ${(meta.people || []).map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('')}
          </select>
        </label>
        <label class="field"><span>截止日</span><input id="tDue" type="date" value="${fmtDay(addDays(new Date(), 2))}"></label>
        <label class="field"><span>优先级</span><select id="tPri">
          <option value="normal">常规</option><option value="high">优先</option><option value="low">稍后</option>
        </select></label>
      </div>
      <label class="field"><span>备注</span><input id="tNote" placeholder="可选"></label>
    </div>
    <div class="modal-f"><button class="btn ghost" data-close>取消</button>
      <button class="btn primary" id="tSave">创建</button></div>`);
  $('#tSave').onclick = async () => {
    try {
      await api('/api/schedule/tasks', {
        method: 'POST',
        body: {
          title: $('#tTitle').value, owner_id: $('#tOwner').value,
          due_date: $('#tDue').value, priority: $('#tPri').value, note: $('#tNote').value,
        },
      });
      closeModal(); toast('已创建'); pageSchedule();
    } catch (e) { toast(e.message, true); }
  };
}

/* ---------------- 复制 / 下载 小工具 ---------------- */
// HTTP 站点里 navigator.clipboard 不可用，必须保留 execCommand 兜底
async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (e) { /* 走下方兜底 */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
    document.body.appendChild(ta);
    ta.focus(); ta.select(); ta.setSelectionRange(0, text.length);
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch (e) { return false; }
}

async function downloadBlob(url, filename) {
  const blob = await api(url, { blob: true });
  const u = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = u; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(u), 1500);
}

/* ---------------- 手机日历订阅（只读 ICS 链接） ---------------- */
function calShareText(url) {
  return '【云舟 AI 工作站 · 日程订阅】\n'
    + '这是我的日程订阅链接（只读，自动同步共享日程与我的个人日程）：\n'
    + url + '\n'
    + '添加方法：\n'
    + '· iPhone：设置 → 日历 → 账户 → 添加账户 → 其他 → 添加已订阅的日历 → 粘贴链接\n'
    + '· Android：日历 App / Google 日历 → 设置或订阅管理 → 通过网址订阅 → 粘贴链接\n'
    + '· Outlook：添加日历 → 从 Web 订阅 → 粘贴链接\n'
    + '链接相当于密码，请勿转发到群里。';
}

async function calendarSyncModal() {
  let d;
  try { d = await api('/api/schedule/calendar-link'); } catch (e) { toast(e.message, true); return; }
  const canShare = typeof navigator.share === 'function';
  openModal(`
    <div class="modal-h"><h3>手机日历订阅</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <div class="hint" style="margin-bottom:12px">添加后，手机自带日历会<b>自动刷新</b>「共享日程 + 我的个人日程」。单向只读：在手机上修改日程不会写回本系统。<b>链接相当于密码，请勿发到群里。</b></div>
      <div class="field" style="margin-top:0"><span>我的专属订阅链接（只属于你本人）</span>
        <div class="linkbox">
          <input id="calUrl" readonly value="${esc(d.url)}">
          <button class="btn primary sm" id="calCopy" style="white-space:nowrap">复制链接</button>
        </div>
      </div>
      <div class="row wrap" style="gap:8px;margin-top:10px">
        <button class="btn sm" id="calCopyWechat">复制分享说明（发微信）</button>
        ${canShare ? '<button class="btn sm" id="calShare">系统分享…</button>' : ''}
        <button class="btn sm" id="calDown">下载 .ics 文件</button>
        <div class="spacer"></div>
        <button class="btn sm danger" id="calReset">重置链接</button>
      </div>
      <div class="tiny muted" id="calCounts" style="margin-top:8px;line-height:1.7">当前链接包含：共享日程 ${d.shared || 0} 项、我的个人日程 ${d.personal || 0} 项。<br>在电脑上点「复制链接」后，打开微信粘贴发给「文件传输助手」或对方，在手机上点开 / 长按复制链接，再按下方步骤添加即可。</div>
      <div class="sync-cols">
        <div class="sync-col"><b>iPhone 自带日历</b><ol><li>设置 → 日历 → 账户</li><li>添加账户 → 其他</li><li>添加已订阅的日历</li><li>粘贴链接 → 下一步 → 存储</li></ol></div>
        <div class="sync-col"><b>Android 手机</b><ol><li>Google 日历：网页版「其他日历 +」→ 通过网址添加</li><li>华为 / 小米 / OPPO 等：日历 → 设置 / 订阅管理 → 添加订阅 → 粘贴链接</li></ol></div>
        <div class="sync-col"><b>Outlook / 电脑日历</b><ol><li>添加日历 → 从 Web 订阅</li><li>粘贴链接 → 导入</li></ol></div>
      </div>
    </div>`);
  const input = $('#calUrl');
  let url = d.url;
  input.onclick = () => input.select();
  $('#calCopy').onclick = async () => {
    const ok = await copyText(url);
    if (ok) { input.select(); toast('已复制订阅链接，去微信粘贴发送即可'); }
    else { input.focus(); input.select(); toast('复制失败：请按 Ctrl+C（手机长按）复制选中的链接', true); }
  };
  $('#calCopyWechat').onclick = async () => {
    const ok = await copyText(calShareText(url));
    if (ok) toast('已复制分享说明，去微信粘贴发送即可');
    else { input.focus(); input.select(); toast('复制失败：请手动选中链接复制', true); }
  };
  const sh = $('#calShare');
  if (sh) sh.onclick = async () => {
    try { await navigator.share({ title: '云舟日程订阅', text: calShareText(url), url }); } catch (e) { /* 用户取消分享 */ }
  };
  $('#calDown').onclick = async () => {
    try { await downloadBlob('/api/schedule/export.ics', '云舟日程.ics'); toast('已下载 .ics，可发送到手机打开导入'); }
    catch (e) { toast(e.message, true); }
  };
  $('#calReset').onclick = async () => {
    if (!confirm('重置后旧链接立即失效，手机日历里已添加的订阅需要删掉并重新添加。确定重置？')) return;
    try {
      const nd = await api('/api/schedule/calendar-link/reset', { method: 'POST' });
      url = nd.url; input.value = url;
      $('#calCounts').innerHTML = `当前链接包含：共享日程 ${nd.shared || 0} 项、我的个人日程 ${nd.personal || 0} 项。<br>旧链接已失效，请重新复制新链接并重新添加到手机日历。`;
      toast('已重置，请重新复制新链接');
    } catch (e) { toast(e.message, true); }
  };
}

/* ---------------- Excel 批量导入（个人日程 / 管理员共享日程） ---------------- */
function importResultHtml(r, label = '') {
  const skipped = r.skipped || [];
  return `<div class="imp-res">
    <div class="row wrap" style="gap:8px">
      <span class="badge ok">成功导入 ${r.added} 条${label}</span>
      ${r.replaced ? `<span class="badge">已清空旧的导入日程 ${r.replaced} 条</span>` : ''}
      ${skipped.length ? `<span class="badge danger">跳过 ${skipped.length} 行</span>` : ''}
      <span class="tiny muted">文件共识别 ${(r.total || 0)} 行数据</span>
    </div>
    ${skipped.length ? `<table class="tbl" style="margin-top:10px"><thead><tr><th style="width:120px">Excel 行号</th><th>跳过原因</th></tr></thead><tbody>${skipped.map((s) => `<tr><td class="tiny">第 ${esc(s.row)} 行</td><td class="tiny">${esc(s.reason)}</td></tr>`).join('')}</tbody></table>` : ''}
  </div>`;
}

function importScheduleModal(isAdmin) {
  const block = (kind, title, desc, tplText, replaceText, btnLabel) => `
    <div class="import-opt" data-kind="${kind}">
      <h4>${title}</h4>
      <div class="tiny muted" style="line-height:1.7">${desc}</div>
      <div class="row wrap" style="gap:10px;margin:10px 0">
        <button class="btn sm ghost" data-tpl="${kind}">${tplText}</button>
        <label class="row" style="gap:6px;font-size:12.5px;color:var(--ink-2)"><input type="checkbox" data-replace="${kind}"> ${replaceText}</label>
      </div>
      <div class="drop" data-drop="${kind}">${btnLabel}（.xlsx，≤ 5MB，单次 ≤ 2000 行）<br>
        <span class="tiny muted">列：标题 · 开始时间 · 结束时间 · 全天 · 类型 · 地点 · 备注（建议先下载模板）</span></div>
      <input type="file" accept=".xlsx" hidden data-file="${kind}">
      <div data-res="${kind}" style="margin-top:10px"></div>
    </div>`;
  openModal(`
    <div class="modal-h"><h3>Excel 批量导入日程</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      ${block('personal', '导入为「我的个人日程」',
        '仅你自己可见，导入后可随时修改 / 删除；适合把个人排期、客户回访计划一次导入。',
        '下载个人日程模板', '导入前清空我此前导入的个人日程', '点击选择或拖入 Excel 文件')}
      ${isAdmin ? block('shared', '导入为「共享日程」（仅管理员）',
        '全体成员可见、只读；不影响任何人的个人日程。也可在「管理后台 → 共享日程」查看与删除已导入条目。',
        '下载共享日程模板', '导入前清空此前 Excel 导入的共享日程（覆盖）', '点击选择或拖入 Excel 文件') : ''}
    </div>
    <div class="modal-f"><button class="btn ghost" data-close>关闭</button></div>`, { wide: true });

  const bind = (kind, endpoint, templateUrl, label, tplName) => {
    const drop = document.querySelector(`[data-drop="${kind}"]`);
    const file = document.querySelector(`[data-file="${kind}"]`);
    const res = document.querySelector(`[data-res="${kind}"]`);
    const repl = document.querySelector(`[data-replace="${kind}"]`);
    const tplBtn = document.querySelector(`[data-tpl="${kind}"]`);
    const doImport = async (f) => {
      if (!f) return;
      if (!/\.xlsx$/i.test(f.name)) { toast('仅支持 .xlsx；.xls 请先在 Excel 里另存为 .xlsx', true); return; }
      if (f.size > 5 * 1024 * 1024) { toast('文件超过 5MB，请拆分后再导入', true); return; }
      res.innerHTML = '<div class="empty"><b>正在导入…</b></div>';
      const fd = new FormData();
      fd.append('file', f);
      fd.append('replace', repl.checked ? '1' : '0');
      try {
        const r = await api(endpoint, { method: 'POST', body: fd, raw: true });
        res.innerHTML = importResultHtml(r, label);
        toast(`已导入 ${r.added} 条${label}` + ((r.skipped || []).length ? `，跳过 ${r.skipped.length} 行` : ''));
        if (kind === 'shared') SHARED_LAST_RESULT = r;
        pageSchedule();  // 刷新弹窗后面的日历
      } catch (e) {
        res.innerHTML = `<div class="hint">${esc(e.message)}</div>`;
        toast(e.message, true);
      }
    };
    drop.onclick = () => file.click();
    drop.ondragover = (ev) => { ev.preventDefault(); drop.classList.add('over'); };
    drop.ondragleave = () => drop.classList.remove('over');
    drop.ondrop = (ev) => { ev.preventDefault(); drop.classList.remove('over'); doImport(ev.dataTransfer.files && ev.dataTransfer.files[0]); };
    file.onchange = () => { const f = file.files && file.files[0]; if (f) doImport(f); };
    tplBtn.onclick = async () => {
      try { await downloadBlob(templateUrl, tplName); } catch (e) { toast(e.message, true); }
    };
  };
  bind('personal', '/api/schedule/import', '/api/schedule/template', '个人日程', '个人日程导入模板.xlsx');
  if (isAdmin) bind('shared', '/api/schedule/shared/import', '/api/schedule/shared/template', '共享日程', '共享日程导入模板.xlsx');
}

/* ---------------- 管理后台 ---------------- */
async function pageAdmin(tab = 'overview') {
  if (!can('admin.all') && !can('user.manage')) return errorPage(new Error('无权进入管理后台'));
  // 用户与角色统一放在「系统设置」；旧链接自动跳过去
  if (tab === 'users') { location.hash = '#/system/users'; return; }
  const tabs = [
    ['overview', '概况'],
    ...(can('admin.all') ? [['shared', '共享日程']] : []),
    ['audit', '审计'],
  ];
  $('#page').innerHTML = `
    <div class="tabs">${tabs.map(([k, l]) => `<button class="${k === tab ? 'active' : ''}" data-tab="${k}">${l}</button>`).join('')}</div>
    <div id="adminBody"><div class="empty">加载中…</div></div>`;
  document.querySelectorAll('[data-tab]').forEach((b) => {
    b.onclick = () => { location.hash = `#/admin/${b.dataset.tab}`; };
  });
  const body = $('#adminBody');
  try {
    if (tab === 'shared') return await adminShared(body);
    if (tab === 'audit') return await adminAudit(body);
    await adminOverview(body);
  } catch (e) { body.innerHTML = `<div class="empty"><b>读取失败</b>${esc(e.message)}</div>`; }
}

/* ---------------- 管理后台 · 共享日程（Excel 批量导入） ---------------- */
let SHARED_LAST_RESULT = null;

function sharedWhen(e) {
  const d = (e.starts_at || '').slice(0, 10);
  return `${d} ${e.all_day ? '全天' : fmtTime(e.starts_at) + '–' + fmtTime(e.ends_at)}`;
}

function sharedResultHtml(r) {
  return importResultHtml(r, '共享日程');
}

async function adminShared(body) {
  const d = await api('/api/schedule/shared');
  const items = d.items || [];
  const res = SHARED_LAST_RESULT;
  body.innerHTML = `
    <section class="card" style="margin-bottom:16px">
      <div class="card-h"><h2>批量导入共享日程</h2><span class="sub">Excel 导入后全体成员可见（只读）；不影响成员的个人日程</span>
        <div class="spacer"></div><button class="btn sm" id="sharedCalSync">我的手机日历订阅</button></div>
      <div class="card-b">
        <div class="hint" style="margin-bottom:12px">成员的<b>个人日程</b>由成员本人在「日程任务 → 导入 Excel」导入（仅本人可见）；这里只管理<b>全员可见的共享日程</b>。</div>
        <div class="row wrap" style="gap:14px;margin-bottom:12px">
          <button class="btn sm ghost" id="dlTpl">下载 Excel 模板</button>
          <label class="row" style="gap:6px;font-size:12.5px;color:var(--ink-2)"><input type="checkbox" id="impReplace"> 导入前清空此前 Excel 导入的共享日程（覆盖）</label>
        </div>
        <div class="drop" id="impDrop">点击选择或拖入 Excel 文件（.xlsx，≤ 5MB，单次 ≤ 2000 行）<br>
          <span class="tiny muted">列：标题 · 开始时间 · 结束时间 · 全天 · 类型 · 地点 · 备注（第一行表头；建议先下载模板）</span></div>
        <input type="file" id="impFile" accept=".xlsx" hidden>
        <div id="impResult" style="margin-top:14px">${res ? sharedResultHtml(res) : ''}</div>
      </div>
    </section>

    <section class="card">
      <div class="card-h"><h2>全部共享日程</h2>
        <span class="sub">共 ${items.length} 条${d.batches && d.batches.length ? ` · ${d.batches.length} 个导入批次` : ''}</span></div>
      <div class="card-b tight">
        ${items.length ? `<table class="tbl"><thead><tr><th>时间</th><th>标题</th><th>类型</th><th>地点</th><th>来源</th><th></th></tr></thead>
          <tbody>${items.map((e) => `<tr>
            <td class="tiny" style="white-space:nowrap">${esc(sharedWhen(e))}</td>
            <td><b>${esc(e.title)}</b>${e.note ? `<div class="tiny muted">${esc(e.note)}</div>` : ''}</td>
            <td><span class="badge">${esc(CAT_LABEL[e.category] || e.category || '工作')}</span></td>
            <td class="tiny">${esc(e.location || '—')}</td>
            <td><span class="badge ${e.source === 'import' ? 'navy' : ''}">${e.source === 'import' ? 'Excel 导入' : '早期共享'}</span></td>
            <td style="text-align:right"><button class="btn sm ghost" data-delshared="${esc(e.id)}">删除</button></td>
          </tr>`).join('')}</tbody></table>` : '<div class="empty">还没有共享日程。下载模板填好后，在上方导入即可。</div>'}
      </div>
    </section>`;

  const drop = $('#impDrop'), file = $('#impFile');
  drop.onclick = () => file.click();
  drop.ondragover = (ev) => { ev.preventDefault(); drop.classList.add('over'); };
  drop.ondragleave = () => drop.classList.remove('over');
  drop.ondrop = (ev) => {
    ev.preventDefault(); drop.classList.remove('over');
    const f = ev.dataTransfer.files && ev.dataTransfer.files[0];
    if (f) importSharedFile(f, body);
  };
  file.onchange = () => { const f = file.files && file.files[0]; if (f) importSharedFile(f, body); };

  const shCal = $('#sharedCalSync');
  if (shCal) shCal.onclick = () => calendarSyncModal();
  $('#dlTpl').onclick = async () => {
    try { await downloadBlob('/api/schedule/shared/template', '共享日程导入模板.xlsx'); }
    catch (e) { toast(e.message, true); }
  };
  body.querySelectorAll('[data-delshared]').forEach((btn) => {
    btn.onclick = async () => {
      if (!confirm('删除这条共享日程？全体成员将不再看到它。')) return;
      try {
        await api(`/api/schedule/shared/${btn.dataset.delshared}`, { method: 'DELETE' });
        toast('已删除'); adminShared(body);
      } catch (e) { toast(e.message, true); }
    };
  });
}

async function importSharedFile(file, body) {
  if (!/\.xlsx$/i.test(file.name)) { toast('仅支持 .xlsx；.xls 请先在 Excel 里另存为 .xlsx', true); return; }
  if (file.size > 5 * 1024 * 1024) { toast('文件超过 5MB，请拆分后再导入', true); return; }
  const box = $('#impResult');
  box.innerHTML = '<div class="empty"><b>正在导入…</b></div>';
  const fd = new FormData();
  fd.append('file', file);
  fd.append('replace', $('#impReplace').checked ? '1' : '0');
  try {
    const r = await api('/api/schedule/shared/import', { method: 'POST', body: fd, raw: true });
    SHARED_LAST_RESULT = r;
    toast(`已导入 ${r.added} 条共享日程` + ((r.skipped || []).length ? `，跳过 ${r.skipped.length} 行` : ''));
    await adminShared(body);
  } catch (e) {
    SHARED_LAST_RESULT = null;
    box.innerHTML = `<div class="hint">${esc(e.message)}</div>`;
    toast(e.message, true);
  }
}

/* ---------------- 系统 ---------------- */
//: 这一页是「系统级设置」的容器，以后新功能往后加一项即可，不用再动导航
const SYS_TABS = [
  { id: 'users', label: '用户管理', icon: '◉' },
  { id: 'models', label: '模型与密钥', icon: '◇' },
  { id: 'roles', label: '角色与权限', icon: '⊙' },
  { id: 'about', label: '系统信息', icon: 'ℹ' },
];
const SYS_NEXT = ['通知与告警', '备份与恢复', '登录设备'];

async function pageSystem(tab = 'users') {
  if (!can('admin.all')) return errorPage(new Error('无权进入系统设置'));
  if (!SYS_TABS.some((t) => t.id === tab)) tab = 'users';
  $('#page').innerHTML = `
    <div class="sys-wrap">
      <nav class="sys-nav">
        <div class="grp">系统设置</div>
        ${SYS_TABS.map((t) => `<a class="${t.id === tab ? 'active' : ''}" data-sys="${t.id}">
          <span class="ico">${t.icon}</span><span>${t.label}</span></a>`).join('')}
        <div class="grp">以后放这里</div>
        ${SYS_NEXT.map((n) => `<a class="soon"><span>${esc(n)}</span><em>待开</em></a>`).join('')}
      </nav>
      <div id="sysBody"><div class="empty">加载中…</div></div>
    </div>`;
  document.querySelectorAll('[data-sys]').forEach((a) => {
    a.onclick = () => { location.hash = `#/system/${a.dataset.sys}`; };
  });

  const body = $('#sysBody');
  try {
    if (tab === 'users') return await adminUsers(body);
    if (tab === 'roles') return await adminRoles(body);
    if (tab === 'about') return await sysAbout(body);
    await adminModels(body);
  } catch (e) {
    body.innerHTML = `<div class="empty"><b>读取失败</b>${esc(e.message)}</div>`;
  }
}

async function sysAbout(body) {
  const d = await api('/api/system/info');
  const m = d.model || {};
  const s = d.scheduler || {};
  const kv = (k, v) => `<div class="kv-row"><span class="k">${esc(k)}</span><span class="v">${v}</span></div>`;
  const modelText = m.name
    ? `${esc(m.name)}${m.has_key ? '' : ' <span class="badge warn">未配密钥 · 走本地引擎</span>'}`
    : '<span class="muted">未指定</span>';
  const briefText = s.today_brief
    ? `<span class="badge ok">${esc(intelStatus(s.today_brief))}</span>
       <span class="tiny muted">${esc((s.today_brief_at || '').slice(5, 16).replace('T', ' '))}</span>`
    : '<span class="badge warn">今天还没有</span>';

  body.innerHTML = `
    <div class="admin-grid" style="margin-bottom:16px">
      ${(d.counts || []).map((c) => `<div class="stat"><div class="k">${esc(c.label)}</div>
        <div class="v">${c.n}</div></div>`).join('')}
    </div>
    <div class="sys-cards">
      <section class="card">
        <div class="card-h"><h2>运行</h2><span class="sub">${esc(d.build)}</span></div>
        <div class="card-b">
          ${kv('产品版本', esc(d.product) + ' v' + esc(d.version))}
          ${kv('运行环境', esc(d.env) + (d.local_only ? ' · 强制本地模式' : ''))}
          ${kv('运行时', 'Python ' + esc(d.python) + ' · ' + esc(d.platform))}
          ${kv('已连续运行', esc(d.uptime))}
          ${kv('数据库', esc(d.db_path) + '<br><span class="tiny muted">' + d.db_size_mb + ' MB</span>')}
          ${kv('当前模型', modelText)}
        </div>
      </section>
      <section class="card">
        <div class="card-h"><h2>每日简报</h2><span class="sub">定时出稿</span></div>
        <div class="card-b">
          ${kv('定时任务', s.running
            ? `<span class="badge ok">运行中</span> <span class="tiny muted">每天 ${esc(s.at)}</span>`
            : '<span class="badge warn">未运行</span>')}
          ${kv('今日稿件', briefText)}
          <div class="hint" style="margin-top:14px">
            采集走不通时不会打扰使用：失败原因只写进通道状态，页面照常显示当天简报。
          </div>
        </div>
      </section>
    </div>`;
}

async function adminOverview(body) {
  const [o, calls] = await Promise.all([api('/api/admin/overview'), api('/api/admin/llm-calls')]);
  body.innerHTML = `
    <div class="admin-grid" style="margin-bottom:16px">
      ${[['账号', o.users, '个'], ['资料', o.docs, '篇'], ['索引', o.chunks, '段'],
         ['方案', o.proposals, '份'], ['简报', o.briefs, '篇'], ['AI 调用', o.ai_calls, '次']]
        .map(([k, v, u]) => `<div class="stat"><div class="k">${k}</div><div class="v">${v}<small>${u}</small></div></div>`).join('')}
    </div>
    <section class="card" style="margin-bottom:16px">
      <div class="card-h"><h2>日程管理</h2><span class="sub">共享日程批量导入 · 手机日历订阅</span></div>
      <div class="card-b">
        <div class="row wrap" style="gap:10px">
          <button class="btn primary sm" id="admGoShared">批量导入共享日程（Excel）</button>
          <button class="btn sm" id="admCalSync">我的手机日历订阅链接</button>
          <a class="btn sm ghost" href="#/schedule">去日程任务页</a>
        </div>
        <div class="tiny muted" style="margin-top:8px;line-height:1.7">共享日程导入后全体成员可见（只读）；成员的个人日程由成员本人在「日程任务 → 导入 Excel」导入，仅本人可见。每个成员都可在「日程任务 → 手机日历订阅」获取自己的订阅链接。</div>
      </div>
    </section>
    <section class="card">
      <div class="card-h"><h2>最近的模型调用</h2><span class="sub">累计 ¥${o.ai_cost || 0}</span></div>
      <div class="card-b tight">
        ${(calls.items || []).length ? `<table class="tbl"><thead><tr><th>时间</th><th>来源</th><th>模型</th><th>状态</th><th>耗时</th><th>费用</th></tr></thead>
          <tbody>${calls.items.slice(0, 12).map((c) => `<tr>
            <td class="tiny">${esc(fmtDateTime(c.created_at))}</td>
            <td class="tiny">${esc(c.source || c.task_type)}</td>
            <td class="tiny">${esc(c.model)}</td>
            <td><span class="badge ${c.status === 'ok' ? 'ok' : ''}">${esc(c.status)}</span></td>
            <td class="tiny">${esc(c.latency_ms)} ms</td>
            <td class="tiny">¥${esc(c.cost_cny || 0)}</td>
          </tr>`).join('')}</tbody></table>` : '<div class="empty">还没有调用记录。未配置密钥时，所有请求走本地引擎。</div>'}
      </div>
    </section>`;
  $('#admGoShared').onclick = () => { location.hash = '#/admin/shared'; };
  $('#admCalSync').onclick = () => calendarSyncModal();
}

// 新增用户弹窗：系统设置 → 用户管理 使用
function openUserCreateModal(roles, onDone) {
  const roleOptions = roles.map((r) => `<option value="${esc(r.code)}" ${r.code === 'advisor' ? 'selected' : ''}>${esc(r.name)}</option>`).join('');
  openModal(`
    <div class="modal-h"><h3>新增用户</h3><button class="x" data-close>×</button></div>
    <div class="modal-b">
      <div class="form-grid">
        <label class="field"><span>姓名 <em class="req">*</em></span><input id="uName" placeholder="真实姓名" autocomplete="off"></label>
        <label class="field"><span>登录账号 <em class="req">*</em></span><input id="uAccount" placeholder="字母开头，如 ChenWei 或 chenwei" autocomplete="off"></label>
        <label class="field"><span>职务</span><input id="uTitle" placeholder="如：业务经理"></label>
        <label class="field"><span>角色</span><select id="uRole">${roleOptions}</select></label>
        <label class="field full"><span>初始密码（至少 6 位）</span><input id="uPass" value="123456"></label>
      </div>
      <div class="form-err" id="uErr" hidden></div>
      <p class="form-note" style="margin-top:10px">创建后把「账号 + 初始密码」发给本人；登录后可在右上角自行修改密码。</p>
    </div>
    <div class="modal-f"><button class="btn ghost" data-close>取消</button>
      <button class="btn primary" id="uOk">创建</button></div>`);
  const err = $('#uErr');
  const fail = (msg) => { err.textContent = msg; err.hidden = false; };
  $('#uOk').onclick = async () => {
    err.hidden = true;
    const name = ($('#uName').value || '').trim();
    const account = ($('#uAccount').value || '').trim();
    const title = ($('#uTitle').value || '').trim();
    const pw = $('#uPass').value || '';
    if (!name) return fail('请填写姓名');
    if (!/^[A-Za-z][A-Za-z0-9._-]{1,29}$/.test(account)) return fail('账号需以字母开头、2–30 位，可用大小写字母、数字、点、下划线或短横线');
    if (pw.length < 6) return fail('初始密码至少 6 位');
    const btn = $('#uOk');
    btn.disabled = true; btn.textContent = '创建中…';
    try {
      await api('/api/admin/users', { method: 'POST', body: {
        name, account, title, role_code: $('#uRole').value, password: pw,
      } });
      closeModal();
      toast(`已创建 ${name}（账号 ${account}，初始密码 ${pw}）`);
      if (onDone) onDone();
    } catch (e) {
      btn.disabled = false; btn.textContent = '创建';
      fail(e.message || '创建失败，请稍后再试');
    }
  };
}

async function adminUsers(body) {
  const d = await api('/api/admin/users');
  const roleSelect = (selected) => d.roles
    .map((r) => `<option value="${esc(r.code)}" ${r.code === selected ? 'selected' : ''}>${esc(r.name)}</option>`)
    .join('');

  body.innerHTML = `
    <div class="row" style="margin-bottom:12px">
      <p class="muted small">角色决定他能看到什么；停用后立即无法登录。</p>
      <div class="spacer"></div><button class="btn primary sm" id="addUser">＋ 新建账号</button>
    </div>
    <section class="card"><div class="card-b tight">
      <table class="tbl"><thead><tr><th>姓名</th><th>账号</th><th>职务</th><th>角色</th><th>状态</th><th></th></tr></thead>
      <tbody>${d.items.map((u) => `<tr>
        <td><b>${esc(u.name)}</b></td><td class="tiny muted">${esc(u.account)}</td>
        <td class="tiny">${esc(u.title || '—')}</td>
        <td><span class="badge navy">${esc(u.role_name)}</span></td>
        <td><span class="badge ${u.status === 'active' ? 'ok' : 'danger'}">${u.status === 'active' ? '启用' : '停用'}</span></td>
        <td style="text-align:right"><button class="btn sm ghost" data-edit="${esc(u.id)}">调整</button></td>
      </tr>`).join('')}</tbody></table>
    </div></section>`;

  $('#addUser').onclick = () => openUserCreateModal(d.roles, () => adminUsers(body));

  document.querySelectorAll('[data-edit]').forEach((b) => {
    b.onclick = () => {
      const u = d.items.find((x) => x.id === b.dataset.edit);
      if (!u) return;
      openModal(`
        <div class="modal-h"><h3>调整 ${esc(u.name)}</h3><button class="x" data-close>×</button></div>
        <div class="modal-b">
          <label class="field"><span>角色</span><select id="xRole">${roleSelect(u.role_code)}</select></label>
          <label class="field"><span>状态</span><select id="xStatus">
            <option value="active" ${u.status === 'active' ? 'selected' : ''}>启用</option>
            <option value="disabled" ${u.status !== 'active' ? 'selected' : ''}>停用</option>
          </select></label>
          <label class="field"><span>重置密码（留空不改）</span><input id="xPass" placeholder="新密码"></label>
        </div>
        <div class="modal-f"><button class="btn ghost" data-close>取消</button>
          <button class="btn primary" id="xOk">保存</button></div>`);
      $('#xOk').onclick = async () => {
        try {
          await api(`/api/admin/users/${u.id}`, { method: 'PATCH', body: {
            role_code: $('#xRole').value, status: $('#xStatus').value,
            password: $('#xPass').value || null,
          } });
          closeModal(); toast('已保存'); adminUsers(body);
        } catch (e) { toast(e.message, true); }
      };
    };
  });
}

async function adminRoles(body) {
  const d = await api('/api/admin/roles');
  body.innerHTML = `
    <p class="muted small" style="margin-bottom:12px">勾选即生效。管理员角色固定为全部权限，避免把自己锁在门外。</p>
    <div class="admin-grid" style="grid-template-columns:repeat(auto-fit,minmax(400px,1fr))">${d.items.map((r) => `
      <section class="card model-card">
        <div class="top"><div><h3>${esc(r.name)}</h3><div class="prov">${esc(r.note || '')}</div></div>
          <span class="badge ${r.code === 'admin' ? 'gold' : 'navy'}">${r.code}</span></div>
        <div class="perm-grid">
          ${d.catalog.map((c) => `<label class="perm"><input type="checkbox" value="${esc(c.perm)}"
            ${r.perms.includes('*') || r.perms.includes(c.perm) ? 'checked' : ''}
            ${r.code === 'admin' ? 'disabled' : ''}><span>${esc(c.group)}<br><span class="tiny muted">${esc(c.note)}</span></span></label>`).join('')}
        </div>
        ${r.code !== 'admin' ? `<button class="btn sm primary" style="margin-top:12px" data-role="${esc(r.code)}">保存权限</button>` : ''}
      </section>`).join('')}</div>`;

  document.querySelectorAll('[data-role]').forEach((btn) => {
    btn.onclick = async () => {
      const card = btn.closest('.model-card');
      const perms = [...card.querySelectorAll('input[type=checkbox]:checked')].map((i) => i.value);
      try { await api(`/api/admin/roles/${btn.dataset.role}`, { method: 'PUT', body: { perms } });
        toast('权限已更新'); adminRoles(body);
      } catch (e) { toast(e.message, true); }
    };
  });
}

async function adminModels(body) {
  const d = await api('/api/models');
  const byProvider = {};
  (d.models || []).forEach((m) => { (byProvider[m.provider] = byProvider[m.provider] || []).push(m); });
  const order = ['deepseek', 'gemini', 'openai'].filter((p) => byProvider[p]);
  const label = (p) => d.provider_labels[p] || p;
  const def = (d.models || []).find((m) => m.is_default);

  body.innerHTML = `
    <div class="hint" style="margin-bottom:14px">
      <b>密钥只写不读。</b>每个供应商填一次，它名下所有型号共用这把密钥。
      点型号左边的圆点切换默认模型，立刻生效——问答、方案、简报都由它出稿。
      不配密钥也能用，只是所有生成都走本地规则引擎。当前默认：
      <b>${esc(def ? def.name : '未指定')}</b>${d.local_only ? '（服务端强制本地模式）' : ''}。
    </div>
    <div class="admin-grid" style="grid-template-columns:repeat(auto-fit,minmax(318px,1fr))">
      ${order.map((p) => {
        const st = (d.providers || {})[p] || {};
        const list = byProvider[p];
        const cur = list.find((m) => m.is_default);
        return `
        <section class="card model-card">
          <div class="top">
            <div>
              <h3>${esc(label(p))}</h3>
              <div class="prov">${list.length} 个型号${cur ? ' · 当前默认 ' + esc(cur.model_id) : ''}</div>
            </div>
            <span class="badge ${st.has_key ? 'ok' : 'warn'}">${st.has_key ? '已配密钥' : '未配密钥'}</span>
          </div>
          <div class="key-row">
            <input class="input" id="pk_${esc(p)}" type="password" autocomplete="off"
              placeholder="${st.has_key ? '已保存 ' + esc(st.key_masked) + '（重新填写可覆盖）' : '填写 ' + esc(label(p)) + ' 的 API Key'}">
            <button class="btn sm primary" data-keysave="${esc(p)}">保存</button>
          </div>
          <div style="margin-top:14px">
            ${list.map((m) => `
              <div class="row" style="align-items:flex-start;gap:9px;padding:10px 0;border-top:1px solid var(--line-2)">
                <input type="radio" name="def_${esc(p)}" value="${esc(m.id)}" ${m.is_default ? 'checked' : ''}
                  ${st.has_key ? '' : 'disabled'}
                  style="margin-top:3px" title="${st.has_key ? '设为默认模型' : '先填该供应商的密钥，否则选了也不会生效'}">
                <div style="flex:1;min-width:0">
                  <div style="font-size:12.5px;font-weight:600">${esc(m.model_id)}</div>
                  <div class="tiny muted">¥${m.price_in} / ¥${m.price_out} 每百万 token · ${esc(m.note || '')}</div>
                </div>
                <button class="btn sm ghost" data-test="${esc(m.id)}">测试</button>
              </div>`).join('')}
            ${st.has_key ? '' : '<div class="tiny muted" style="padding-top:8px">填好密钥后才能设为默认——没有密钥的型号选了也只会走本地引擎。</div>'}
          </div>
        </section>`;
      }).join('')}
    </div>`;

  // 保存密钥：一个供应商一次，写到它名下所有型号
  document.querySelectorAll('[data-keysave]').forEach((b) => {
    b.onclick = async () => {
      const p = b.dataset.keysave;
      const input = $('#pk_' + p);
      const key = input.value.trim();
      if (!key) { toast('请先填写密钥', true); return; }
      b.disabled = true; b.textContent = '保存中…';
      try {
        const r = await api(`/api/models/providers/${p}/key`, { method: 'PUT', body: { api_key: key } });
        toast(`${label(p)} 密钥已保存（覆盖 ${r.models} 个型号）`);
        adminModels(body);
      } catch (e) { toast(e.message, true); b.disabled = false; b.textContent = '保存'; }
    };
  });

  // 单选即设默认：勾上就立刻生效，不需要再点一次「保存」
  document.querySelectorAll('input[name^="def_"]').forEach((r) => {
    r.onchange = async () => {
      try {
        await api(`/api/models/${r.value}/default`, { method: 'POST' });
        toast('默认模型已切换');
        adminModels(body);
      } catch (e) { toast(e.message, true); }
    };
  });

  document.querySelectorAll('[data-test]').forEach((b) => {
    b.onclick = async () => {
      b.disabled = true; b.textContent = '测试中…';
      try {
        const r = await api(`/api/models/${b.dataset.test}/test`, { method: 'POST' });
        toast(r.ok ? `连通正常（${r.latency_ms} ms）` : `失败：${r.error || r.status}`, !r.ok);
      } catch (e) { toast(e.message, true); }
      b.disabled = false; b.textContent = '测试';
    };
  });
}

async function adminAudit(body) {
  const d = await api('/api/admin/audit');
  body.innerHTML = `
    <p class="muted small" style="margin-bottom:12px">登录、知识检索、方案生成与复核、日程跨人查看都会留痕。</p>
    <section class="card"><div class="card-b tight">
      <table class="tbl"><thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>风险</th></tr></thead>
      <tbody>${d.items.map((r) => `<tr>
        <td class="tiny">${esc(fmtDateTime(r.created_at))}</td>
        <td class="tiny">${esc(r.actor_name)}</td>
        <td class="tiny"><b>${esc(r.action)}</b></td>
        <td class="tiny muted">${esc(r.resource_type)} ${esc((r.detail && (r.detail.title || r.detail.q || '')) || '')}</td>
        <td><span class="badge ${r.risk === 'high' ? 'danger' : (r.risk === 'medium' ? 'warn' : '')}">${esc(r.risk)}</span></td>
      </tr>`).join('')}</tbody></table>
    </div></section>`;
}

/* ---------------- 通用 ---------------- */
function statusLabel(s) {
  return { draft: '草稿', review: '待复核', approved: '已通过', archived: '已归档' }[s] || s;
}
async function loadChannels() {
  const chBox = $('#chBox');
  if (!chBox) return;
  let d;
  try { d = await api('/api/intel/items?limit=40'); } catch (e) { chBox.innerHTML = '<p class="muted small">读取失败</p>'; return; }

  const chs = d.channels || [];
  chBox.innerHTML = chs.map((c) => {
    const bad = !!c.last_error;
    const transport = { api: 'API', rss: 'RSS', html: '网页', email: '邮件', manual: '人工' }[c.transport] || c.transport;
    return `<div class="doc-item" style="padding:8px 0;align-items:flex-start">
      <div style="flex:1;min-width:0">
        <div style="font-size:12.5px;font-weight:600">${esc(c.source_name)}
          <span class="badge" style="margin-left:4px">T${c.tier} · ${esc(transport)}</span></div>
        ${bad
          ? `<div class="tiny" style="color:var(--danger);word-break:break-all">${esc(c.last_error)}</div>`
          : `<div class="tiny muted">最近成功 ${esc((c.last_ok_at || '').slice(5, 16).replace('T', ' ')) || '—'} · 累计 ${c.item_count || 0} 条</div>`}
      </div>
      <span class="badge ${bad ? 'danger' : 'ok'}">${bad ? '缺口' : '正常'}</span>
    </div>`;
  }).join('') || '<p class="muted small">尚未初始化通道。</p>';

  const items = d.items || [];
  const cnt = $('#itemCount');
  if (cnt) cnt.textContent = `${items.length} 条${d.hidden ? ` · 折叠例行公告 ${d.hidden} 条` : ''}`;
  const itemBox = $('#itemBox');
  if (itemBox) {
    itemBox.innerHTML = items.map((it) => `
      <div class="doc-item" style="padding:8px 0;align-items:flex-start">
        <div style="flex:1;min-width:0">
          <a href="${esc(it.url)}" target="_blank" rel="noopener"
             style="font-size:12.5px;font-weight:600;display:block;overflow-wrap:anywhere">${esc(it.title)}</a>
          <div class="tiny muted">${esc(it.published_at || '日期未标注')} · ${esc(it.source_name)}</div>
          ${it.summary ? `<div class="tiny" style="margin-top:3px">${esc(it.summary).slice(0, 160)}</div>` : ''}
        </div>
        <span class="badge ${it.tier === 1 ? 'navy' : ''}">T${it.tier}</span>
      </div>`).join('') || '<p class="muted small">还没有采集到条目，点「采集一次」。</p>';
  }
}

function intelStatus(s) {
  return { draft: '草稿', approved: '已审', published: '已发布', archived: '已归档' }[s] || s;
}
function errorPage(e) {
  // 上一次点击留下的请求晚到失败时，不要把用户已经切过去的页面覆盖成「出错了」
  if (e && e.routeSeq !== undefined && e.routeSeq !== ROUTE_SEQ) return;
  const msg = (e && e.message) ? e.message : '请求失败，请稍后重试';
  $('#page').innerHTML = `<div class="empty"><b>出错了</b>${esc(msg)}</div>`;
}

/* ---------------- 启动 ---------------- */
function wireUserMenu() {
  const chip = $('#userChip');
  const menu = $('#userMenu');
  const toggle = (open) => {
    menu.hidden = !open;
    chip.setAttribute('aria-expanded', open ? 'true' : 'false');
  };
  toggle(false);
  chip.onclick = (e) => {
    if (e.target.closest('.user-menu')) return;      // 点菜单里的按钮不重开
    toggle(menu.hidden);
  };
  chip.onkeydown = (e) => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(menu.hidden); }
  };
  menu.querySelectorAll('[data-act]').forEach((b) => {
    b.onclick = () => {
      toggle(false);
      if (b.dataset.act === 'password') selfPasswordModal();
      else logout();
    };
  });
  // 点别处收起
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#userChip')) toggle(false);
  });
}

function boot() {
  S.booted = true;
  syncMobileClass();
  KB_CACHE = null;            // 换账号/重新登录：资料目录缓存作废
  $('#login').hidden = true;
  $('#app').hidden = false;
  $('#userName').textContent = S.user.name;
  // 角色名与职位可能重复（如「秘书」+「秘书（助理）」）：互相包含时只留更完整的那个
  const roleName = String(S.user.role_name || '').trim();
  const userTitle = String(S.user.title || '').trim();
  let roleText = roleName;
  if (userTitle && userTitle !== roleName) {
    const dup = (userTitle.includes(roleName) || roleName.includes(userTitle));
    roleText = dup ? (userTitle.length >= roleName.length ? userTitle : roleName)
      : (roleName ? roleName + ' · ' + userTitle : userTitle);
  } else if (!roleText) {
    roleText = userTitle;
  }
  $('#userRole').textContent = roleText;
  $('#userAvatar').textContent = S.user.name.slice(0, 1);
  $('#todayChip').textContent = `${fmtDateCN(fmtDay(new Date()))} 周${WEEK[new Date().getDay()]}`;
  wireUserMenu();
  const rt = S.runtime || {};
  $('#runtime').innerHTML = `模型：<b>${rt.llm === 'real' ? esc(rt.llm_name || '已接入') : '本地引擎'}</b><br>文档 <b>${rt.docs || 0}</b> 篇 · 前端 v${APP_VER}`;
  if (!location.hash) location.hash = '#/workbench';
  route();
}

async function init() {
  // 支持用 ?token=… 直接打开某个视角（便于演示与排查），不改变正常登录流程
  const params = new URLSearchParams(location.search);
  const urlToken = params.get('token');
  if (params.get('ask')) sessionStorage.setItem('pendingAsk', params.get('ask'));
  if (urlToken) {
    S.token = urlToken;
    localStorage.setItem('ws_token', urlToken);
  }
  syncMobileClass();
  const onViewportChange = () => { syncMobileClass(); if (S.user) route(); };
  if (MOBILE_MQ.addEventListener) MOBILE_MQ.addEventListener('change', onViewportChange);
  else if (MOBILE_MQ.addListener) MOBILE_MQ.addListener(onViewportChange);
  await loadMeta();
  initLang();
  $('#loginBtn').onclick = login;
  $('#password').addEventListener('keydown', (e) => { if (e.key === 'Enter') login(); });
  $('#logoutBtn').onclick = logout;
  window.addEventListener('hashchange', route);

  if (S.token) {
    try {
      const r = await api('/api/auth/me');
      S.user = r.user; S.runtime = r.runtime || {};
      return boot();
    } catch (e) { S.token = ''; localStorage.removeItem('ws_token'); }
  }
  showLogin();
}

init();
