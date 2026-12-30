/* Zeto 金融情报：每日精髓提炼 + 模板海报导出（零依赖，浏览器端完成） */
(function (global) {
  'use strict';

  const LOGO_SRC = 'logo.png?v=4.8.1';
  let logoDataUri = '';
  // SVG foreignObject 渲染 PNG 时不加载外链图片，海报内嵌 data URI 保证预览/PNG/HTML 一致
  async function ensureLogo() {
    if (logoDataUri) return logoDataUri;
    try {
      const r = await fetch(LOGO_SRC);
      if (!r.ok) return '';
      const blob = await r.blob();
      logoDataUri = await new Promise((resolve, reject) => {
        const fr = new FileReader();
        fr.onload = () => resolve(fr.result);
        fr.onerror = reject;
        fr.readAsDataURL(blob);
      });
    } catch (_) { logoDataUri = ''; }
    return logoDataUri;
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
  }

  // 去掉 Markdown 强调和链接，只留可读文字，不引入任何新事实
  function plain(s) {
    return String(s || '')
      .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
      .replace(/\*\*|__|`|~~/g, '')
      .replace(/^[#>\-\s]+/gm, '')
      .replace(/\s+/g, ' ')
      .trim();
  }

  function cut(s, n) {
    const t = plain(s);
    return t.length > n ? t.slice(0, n).replace(/[，、,；;：:\s]+$/, '') + '…' : t;
  }

  function fmtDot(iso) {
    return /^\d{4}-\d{2}-\d{2}$/.test(iso || '') ? iso.replace(/-/g, '.') : '';
  }

  function shiftISO(iso, days) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(iso || '')) return '';
    const d = new Date(iso + 'T00:00:00');
    d.setDate(d.getDate() + days);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  }

  function isoWeek(iso) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(iso || '')) return { start: '', end: '' };
    const d = new Date(iso + 'T00:00:00');
    const wd = (d.getDay() + 6) % 7; // 周一 = 0
    return { start: shiftISO(iso, -wd), end: shiftISO(iso, 6 - wd) };
  }

  // 把简报 Markdown 拆成「板块 → 条目（事实 / 原文链接 / 对团队意味着什么）」
  function parseBrief(md, fallbackDate) {
    const src = String(md || '').replace(/\r\n/g, '\n');
    const titleMatch = src.match(/^#\s+(.+)$/m);
    const dateMatch = (titleMatch ? titleMatch[1] : src).match(/(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日/);
    const dateISO = dateMatch
      ? `${dateMatch[1]}-${String(dateMatch[2]).padStart(2, '0')}-${String(dateMatch[3]).padStart(2, '0')}`
      : (fallbackDate || '');

    const sections = [];
    let cur = null, last = null;
    src.split(/\n\s*\n/).forEach((block) => {
      const b = block.trim();
      if (!b) return;
      const h = b.match(/^##\s+(.+)$/);
      if (h) {
        cur = { name: plain(h[1]), items: [] };
        sections.push(cur);
        last = null;
        return;
      }
      if (!cur) return;
      const lines = b.split('\n').map((x) => x.trim()).filter(Boolean);
      // 「对团队意味着什么」可能紧跟事实，也可能空一行另起一段，两种情况都要挂到上一条
      const whyIdx = lines.findIndex((l) => /^\*{0,2}\s*(?:对团队意味着什么|关键信号)\s*[：:]/.test(l));
      let why = '';
      if (whyIdx >= 0) {
        why = plain(lines[whyIdx].replace(/^\*{0,2}\s*(?:对团队意味着什么|关键信号)\s*[：:]\s*\*{0,2}/, ''));
        if (whyIdx === 0 && last) { last.why = why; return; }
        lines.splice(whyIdx, 1);
      }
      const fact = lines.join(' ');
      if (!fact || /^#/.test(fact)) return;
      const links = [];
      fact.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, label, url) => { links.push({ label, url }); return ''; });
      const text = plain(fact);
      const firstSentence = (text.split(/[。！？]/)[0] || text).trim();
      last = {
        title: cut(firstSentence || text, 46),
        body: cut(text, 190),
        why,
        links,
        section: cur.name,
      };
      cur.items.push(last);
    });
    return { dateISO, title: titleMatch ? plain(titleMatch[1]) : '', sections,
             items: sections.reduce((a, s) => a.concat(s.items), []) };
  }

  // 每日精髓提炼：逐条取「对团队意味着什么」的首句，不改写、不补事实
  function highlightsOf(parsed, limit) {
    return parsed.items.filter((it) => it.why).slice(0, limit || 5).map((it) => ({
      title: it.title,
      why: cut(it.why.split(/[。！？]/)[0] || it.why, 72),
    }));
  }

  function highlightsHtml(parsed) {
    const list = highlightsOf(parsed, 5);
    if (!list.length) return '';
    return `
      <section class="intel-digest">
        <div class="intel-digest-h"><span class="intel-digest-star">★</span> 每日精髓提炼
          <span class="tiny muted">从本期「关键信号」自动提炼，仅供内部参考</span>
        </div>
        <ol class="intel-digest-list">${list.map((h) => `
          <li><b>${esc(h.title)}</b><span>${esc(h.why)}</span></li>`).join('')}
        </ol>
      </section>`;
  }

  function weekRange(iso) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(iso || '')) return { start: '', end: '' };
    const d = new Date(iso + 'T00:00:00');
    const wd = (d.getDay() + 6) % 7; // 周一 = 0
    const m = new Date(d); m.setDate(d.getDate() - wd);
    const s = new Date(m); s.setDate(m.getDate() + 6);
    const f = (x) => `${x.getFullYear()}.${String(x.getMonth() + 1).padStart(2, '0')}.${String(x.getDate()).padStart(2, '0')}`;
    return { start: f(m), end: f(s) };
  }

  const BARS = [28, 40, 34, 52, 44, 62, 48, 70, 56, 82, 64, 90, 72, 58, 78, 46, 66, 38, 54, 30, 44, 60, 36, 50];

  // 海报 HTML：按导出文档 20261230 调整 logo 放大、去掉 logo 旁 Zeto 字样、解读标签改「关键信号」、支持时间范围与精简版
  function posterHtml(parsed, briefTitle, opts) {
    const o = opts || {};
    const all = o.items || parsed.items || [];
    const limit = o.limit === 'all' ? 999 : (Number(o.limit) || 4);
    const compact = o.compact !== false;
    const items = all.slice(0, limit);
    const hi = highlightsOf({ items }, 4);
    let datePill = '';
    if (o.from) {
      datePill = o.from === o.to ? fmtDot(o.from) : `${fmtDot(o.from)} — ${fmtDot(o.to || o.from)}`;
    } else {
      const range = weekRange(parsed.dateISO);
      datePill = range.start && range.end ? `${range.start} — ${range.end}` : (parsed.dateISO || '');
    }
    const tag = esc((briefTitle || '').replace(/^.*?·\s*/, '').slice(0, 24)) || '港险与市场';
    return `
<div class="zposter" xmlns="http://www.w3.org/1999/xhtml">
  <style>
    .zposter{width:750px;box-sizing:border-box;background:#e9f8f4;padding:22px 20px 26px;
      font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;color:#0c3a38}
    .zp-head{position:relative;overflow:hidden;background:#fff;border-radius:14px;padding:18px 22px 16px;
      box-shadow:0 2px 10px rgba(11,120,100,.09)}
    .zp-top{display:flex;align-items:center;justify-content:space-between;position:relative;z-index:2}
    .zp-mark{display:inline-flex;align-items:center;gap:7px;font-weight:800;font-size:20px;letter-spacing:-.5px;color:#0e9e8c}
    .zp-mark .zp-logo{height:44px;width:auto;display:block;flex:none}
    .zp-mark i{display:inline-block;width:8px;height:8px;border-radius:2px;background:#0e9e8c;transform:rotate(45deg)}
    .zp-org{font-size:13px;color:#5b8780;text-align:right;line-height:1.5}
    .zp-title{position:relative;z-index:2;margin:14px 0 6px;font-size:30px;font-weight:800;letter-spacing:.5px;color:#0b3c3a}
    .zp-title em{font-style:normal;color:#0e9e8c}
    .zp-slogan{position:relative;z-index:2;font-size:13px;color:#6a9690;letter-spacing:2px}
    .zp-pill{position:relative;z-index:2;display:inline-block;margin-top:10px;padding:5px 14px;border-radius:999px;
      background:linear-gradient(90deg,#0f9e8c,#2fa36b);color:#fff;font-size:13px;font-weight:700;letter-spacing:.5px}
    .zp-bars{position:absolute;left:0;right:0;bottom:0;height:74px;display:flex;align-items:flex-end;gap:6px;
      padding:0 16px;opacity:.26;z-index:1}
    .zp-bars span{flex:1;background:linear-gradient(180deg,#22b8a2,#b9efe0);border-radius:3px 3px 0 0}
    .zp-tags{position:relative;z-index:2;margin-top:10px;font-size:12px;color:#7aa6a0;letter-spacing:3px}
    .zp-card{background:#fff;border-radius:14px;margin-top:14px;padding:16px 20px;box-shadow:0 2px 10px rgba(11,120,100,.07)}
    .zp-row{display:flex;gap:14px}
    .zp-num{font-size:24px;font-weight:800;color:#0e9e8c;line-height:1.1;font-style:italic;min-width:42px}
    .zp-body{flex:1;min-width:0}
    .zp-card h3{margin:0 0 6px;font-size:17px;font-weight:700;line-height:1.45;color:#0c3a38}
    .zp-card p{margin:0;font-size:13px;line-height:1.7;color:#416460}
    .zp-why{margin-top:10px;padding:9px 12px;border-left:3px solid #14a58f;background:#e4f6ef;border-radius:0 8px 8px 0;
      font-size:12.5px;line-height:1.65;color:#26564f}
    .zp-why b{color:#0c9585;font-weight:700}
    .zp-sum{background:linear-gradient(135deg,#0b6560,#12a385);color:#fff;border-radius:14px;margin-top:14px;padding:18px 22px}
    .zp-sum h3{margin:0 0 10px;font-size:17px;font-weight:800;color:#fff}
    .zp-sum ol{margin:0;padding-left:20px}
    .zp-sum li{font-size:13px;line-height:1.7;margin-bottom:6px;color:#e3f9f1}
    .zp-foot{margin-top:14px;text-align:center;font-size:11px;line-height:1.7;color:#73a09a}
    .zp-empty{padding:60px 20px;text-align:center;color:#73a09a;font-size:14px}
  </style>
  <div class="zp-head">
    <div class="zp-top"><div class="zp-mark">${logoDataUri ? `<img class="zp-logo" src="${logoDataUri}" alt="Zeto">` : '<i></i>'}</div>
      <div class="zp-org">洞察全球变化 · 把握财富未来<br>Zeto工作智能体</div></div>
    <div class="zp-title"><em>Zeto</em>时事资讯周报</div>
    <div class="zp-slogan">监管 · 金融 · 科技</div>
    <div class="zp-pill">${esc(datePill)}</div>
    <div class="zp-bars">${BARS.map((h) => `<span style="height:${h}%"></span>`).join('')}</div>
    <div class="zp-tags">${tag}</div>
  </div>
  ${items.length ? items.map((it, i) => `
  <div class="zp-card"><div class="zp-row">
    <div class="zp-num">${String(i + 1).padStart(2, '0')}</div>
    <div class="zp-body">
      <h3>${esc(it.title)}</h3>
      ${(!compact && it.body && it.body !== it.title) ? `<p>${esc(it.body)}</p>` : ''}
      ${it.why ? `<div class="zp-why"><b>关键信号：</b>${esc(cut(it.why, 150))}</div>` : ''}
    </div>
  </div></div>`).join('') : '<div class="zp-empty">所选时间范围内暂无简报内容</div>'}
  ${hi.length ? `
  <div class="zp-sum"><h3>★ 本期观点</h3><ol>
    ${hi.map((h) => `<li>${esc(h.why)}</li>`).join('')}
  </ol></div>` : ''}
  <div class="zp-foot">内容由 Zeto工作智能体 依据官方公开信息整理<br>仅供内部参考，不构成投资建议或产品推荐</div>
</div>`;
  }

  // 按所选时间范围拉取多期简报并合并条目（同一条目的日期取其所属简报日期）
  async function loadRangeItems(from, to) {
    if (!from || !to) return [];
    const list = await api('/api/intel/briefs');
    const briefs = (list.items || []).filter((b) => b.brief_date && b.brief_date >= from && b.brief_date <= to);
    briefs.sort((a, b) => String(b.brief_date).localeCompare(String(a.brief_date)));
    const details = await Promise.all(briefs.map(async (b) => {
      try {
        const d = await api('/api/intel/briefs/' + encodeURIComponent(b.id));
        return parseBrief(d.content_md || '', b.brief_date).items.map((it) => Object.assign({}, it, {
          date: b.brief_date,
          briefTitle: d.title || b.title || '',
        }));
      } catch (_) { return []; }
    }));
    return details.reduce((a, x) => a.concat(x), []);
  }

  function downloadBlob(blob, name) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name.replace(/[\\/:*?"<>|]/g, '-');
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }

  // 用 SVG foreignObject 把海报 DOM 渲染到 Canvas，导出可直接分享的 PNG
  function posterToPng(node, scale) {
    return new Promise((resolve, reject) => {
      const h = Math.ceil(node.offsetHeight);
      // 序列化时去掉预览缩放，否则导出的 PNG 下半部分会留大片空白
      const clone = node.cloneNode(true);
      clone.style.transform = '';
      clone.style.transformOrigin = '';
      const html = new XMLSerializer().serializeToString(clone);
      const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="750" height="${h}">`
        + `<foreignObject width="750" height="${h}">${html}</foreignObject></svg>`;
      // 用 data URL 而非 Blob URL：Blob 源在 Chrome 下会让 foreignObject 画布被判为跨域污染
      const url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
      const img = new Image();
      img.onload = () => {
        const c = document.createElement('canvas');
        c.width = Math.round(750 * (scale || 2));
        c.height = Math.round(h * (scale || 2));
        const ctx = c.getContext('2d');
        ctx.fillStyle = '#e9f8f4';
        ctx.fillRect(0, 0, c.width, c.height);
        ctx.scale(scale || 2, scale || 2);
        ctx.drawImage(img, 0, 0, 750, h);
        c.toBlob((blob) => blob ? resolve(blob) : reject(new Error('PNG 生成失败')), 'image/png');
      };
      img.onerror = () => reject(new Error('海报渲染失败'));
      img.src = url;
    });
  }

  async function openExportModal(brief) {
    await ensureLogo();
    const parsed = parseBrief(brief.content_md || '');
    const today = new Date();
    const todayISO = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`;
    const wk = isoWeek(parsed.dateISO || todayISO);
    const defFrom = wk.start || todayISO;
    const defTo = wk.end || todayISO;
    openModal(`
      <div class="modal-h"><h3>导出海报 · Zeto 模板</h3><button class="x" data-close>×</button></div>
      <div class="zp-tools">
        <label>时间范围 <input type="date" id="zpFrom" value="${defFrom}"></label>
        <span class="sep">至</span>
        <label><input type="date" id="zpTo" value="${defTo}"></label>
        <label>条数 <select id="zpLimit">
          <option value="3">3 条</option><option value="4" selected>4 条</option>
          <option value="6">6 条</option><option value="12">12 条</option><option value="all">全部</option>
        </select></label>
        <label class="zp-check"><input type="checkbox" id="zpCompact" checked> 精简朋友圈版（标题＋关键信号）</label>
      </div>
      <div class="modal-b zp-modal-b"><div class="zp-preview" id="zpPreview"></div></div>
      <div class="modal-f zp-modal-f">
        <button class="btn ghost" id="zpMd">导出 Markdown</button>
        <button class="btn ghost" id="zpHtml">下载 HTML</button>
        <button class="btn primary" id="zpPng">下载 PNG 海报</button>
      </div>`);
    // 预览按弹窗宽度等比缩放，保持 750px 设计稿不被挤变形
    const box = $('#zpPreview');
    const fit = () => {
      const node = box.querySelector('.zposter');
      if (!node) return;
      const w = Math.min(360, Math.max(260, box.clientWidth - 4));
      node.style.transformOrigin = 'top left';
      node.style.transform = `scale(${w / 750})`;
      box.style.height = Math.ceil(node.offsetHeight * (w / 750)) + 'px';
    };
    let html = '';
    let baseName = 'Zeto时事资讯周报';
    let state = { items: [], opts: {} };
    let seq = 0;
    const render = async () => {
      const my = ++seq;
      let from = $('#zpFrom').value;
      let to = $('#zpTo').value;
      if (from && to && from > to) { const t = from; from = to; to = t; $('#zpFrom').value = from; $('#zpTo').value = to; }
      const opts = { from, to, limit: $('#zpLimit').value, compact: $('#zpCompact').checked };
      box.innerHTML = '<div class="zp-loading">正在按所选时间整理内容…</div>';
      try {
        const items = await loadRangeItems(from, to);
        if (my !== seq) return;
        state = { items, opts };
        html = posterHtml({ dateISO: from, title: brief.title || '' }, brief.title || '', Object.assign({}, opts, { items }));
        baseName = `Zeto时事资讯周报-${from === to ? from : (from + '_' + to)}`;
        box.innerHTML = html;
        fit();
      } catch (e) {
        if (my !== seq) return;
        box.innerHTML = `<div class="zp-empty">内容加载失败：${esc(e.message || '请稍后重试')}</div>`;
      }
    };
    ['#zpFrom', '#zpTo', '#zpLimit', '#zpCompact'].forEach((s) => {
      $(s).addEventListener('change', render);
    });
    window.addEventListener('resize', fit, { once: true });
    render();
    $('#zpPng').onclick = async () => {
      const node = box.querySelector('.zposter');
      if (!node) { toast('请等待内容加载完成', true); return; }
      const btn = $('#zpPng');
      btn.disabled = true; btn.textContent = '生成中…';
      try {
        const blob = await posterToPng(node, 2);
        downloadBlob(blob, baseName + '.png');
        toast('海报已导出');
      } catch (e) { toast(e.message || '导出失败', true); }
      btn.disabled = false; btn.textContent = '下载 PNG 海报';
    };
    $('#zpHtml').onclick = () => {
      if (!html) { toast('请等待内容加载完成', true); return; }
      const doc = '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
        + '<meta name="viewport" content="width=device-width,initial-scale=1">'
        + '<title>' + esc(baseName) + '</title></head><body style="margin:0;background:#e9f8f4">'
        + html + '</body></html>';
      downloadBlob(new Blob([doc], { type: 'text/html;charset=utf-8' }), baseName + '.html');
      toast('HTML 海报已下载');
    };
    $('#zpMd').onclick = () => {
      const limit = state.opts.limit === 'all' ? 999 : (Number(state.opts.limit) || 4);
      const list = state.items.slice(0, limit);
      const pill = state.opts.from
        ? (state.opts.from === state.opts.to ? fmtDot(state.opts.from) : `${fmtDot(state.opts.from)} — ${fmtDot(state.opts.to || state.opts.from)}`)
        : (parsed.dateISO || '');
      const md = `# Zeto时事资讯周报（${pill}）\n\n` + (list.length
        ? list.map((it, i) => `## ${String(i + 1).padStart(2, '0')} ${it.title}\n\n${it.why ? `关键信号：${it.why}` : it.body}`).join('\n\n')
        : '所选时间范围内暂无简报内容') + '\n\n内容由 Zeto工作智能体 依据官方公开信息整理，仅供内部参考。\n';
      downloadMd(baseName + '.md', md);
    };
  }

  global.ZetoPoster = { parseBrief, highlightsOf, highlightsHtml, posterHtml, loadRangeItems, openExportModal };
})(window);
