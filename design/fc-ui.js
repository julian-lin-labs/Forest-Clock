/* Forest Clock UI 脚本 v2 — ···菜单 / 设置面板 / 下拉刷新
   用法: 页面引入后调用 FCUI.init({onRefresh, settings:[{key,label,get,set}]})
   settings 的 get/set 必须接真实后端接口, 禁止假开关 */
window.FCUI = (() => {
  const $ = (s, r=document) => r.querySelector(s);
  function sheet(title, bodyHTML){
    closeSheet();
    const wrap = document.createElement('div');
    wrap.id = 'fc-sheet';
    wrap.innerHTML = `<div class="fc-mask"></div>
      <div class="fc-panel" role="dialog" aria-label="${title}">
        <div class="fc-grab"></div><h3>${title}</h3>${bodyHTML}</div>`;
    const st = document.createElement('style');
    st.textContent = `.fc-mask{position:fixed;inset:0;background:rgba(19,23,34,.4);z-index:40}
      .fc-panel{position:fixed;left:0;right:0;bottom:0;z-index:41;background:#fff;
      border-radius:20px 20px 0 0;padding:8px 20px calc(20px + env(safe-area-inset-bottom));
      max-height:82vh;overflow:auto;animation:fcup .25s ease}
      @keyframes fcup{from{transform:translateY(40px);opacity:.6}}
      .fc-grab{width:36px;height:5px;border-radius:3px;background:#d9dade;margin:6px auto 12px}
      .fc-panel h3{margin:0 0 8px;font-size:17px}
      .fc-menu-item{display:flex;justify-content:space-between;align-items:center;width:100%;text-align:left;border:0;background:none;
      padding:15px 2px;font-size:16px;border-bottom:1px solid var(--line);cursor:pointer;min-height:52px;color:var(--ink)}
      .fc-menu-item span{color:var(--ink-2)}
      .fc-group{font-size:13px;color:var(--ink-2);margin:18px 0 2px}`;
    wrap.appendChild(st); document.body.appendChild(wrap);
    $('.fc-mask', wrap).onclick = closeSheet;
    return $('.fc-panel', wrap);
  }
  function closeSheet(){ const s = $('#fc-sheet'); if (s) s.remove(); }
  function init({ onRefresh, settings = [], statusHTML = '', statusShort = '', onWhaleManage, onChain, onAccount, onStatus } = {}){
    // ··· 菜单（原型第二版扩容）: 刷新/通知设置/巨鲸管理/链上地址/模拟账户/运行状态, 页眉只留 Logo+标题+···
    const more = $('.fc-more');
    if (more) more.onclick = () => {
      const shortTxt = typeof statusShort === 'function' ? statusShort() : statusShort;
      const p = sheet('更多', `
        <button class="fc-menu-item" id="fc-m-settings">通知设置<span>›</span></button>
        <button class="fc-menu-item" id="fc-m-whale">巨鲸管理<span>关注 · 门槛 · 移除 ›</span></button>
        <button class="fc-menu-item" id="fc-m-chain">链上地址<span>›</span></button>
        <button class="fc-menu-item" id="fc-m-account">模拟账户<span>重置本金 ›</span></button>
        <button class="fc-menu-item" id="fc-m-status">运行状态<span>${shortTxt} ›</span></button>
        <div style="display:none">${typeof statusHTML === 'function' ? statusHTML() : statusHTML}</div>`);
      $('#fc-m-settings', p).onclick = () => openSettings(settings);
      const go = (id, fn) => { const el = $('#'+id, p); if (el) el.onclick = () => { closeSheet(); fn && fn(); }; };
      go('fc-m-whale', onWhaleManage);
      go('fc-m-chain', onChain);
      go('fc-m-account', onAccount);
      go('fc-m-status', onStatus);
    };
    pullToRefresh(onRefresh);
  }
  const swRow = s => `
      <div class="fc-row"><div class="grow">${s.label}</div>
      <label class="fc-switch"><input type="checkbox" data-key="${s.key}"><i></i></label></div>`;
  async function wireSwitches(p, defs){
    for (const s of defs){
      const input = p.querySelector(`input[data-key="${s.key}"]`);
      if (!input) continue;
      input.disabled = true;
      try { input.checked = !!(await s.get()); } catch(e){ /* 读不到就保持禁用, 不装假开关 */ continue; }
      input.disabled = false;
      input.onchange = async () => {
        input.disabled = true;
        try { await s.set(input.checked); }
        catch(e){ input.checked = !input.checked; toast('保存失败，已恢复原设置'); }
        input.disabled = false;
      };
      const row = input.closest('.fc-row');
      if (row) row.onclick = e => { if (!e.target.closest('.fc-switch')) input.click(); };
    }
  }
  async function openSettings(settings){
    // 原型第二版: 行情提醒一组开关 + 每只巨鲸单独设置（点进去再设电报/邮件/整点汇报）
    const typed = settings.filter(s => !s.whale);
    const byWhale = {};
    for (const s of settings.filter(s => s.whale)) (byWhale[s.whale] ||= []).push(s);
    const whaleRows = Object.entries(byWhale).map(([name]) =>
      `<button class="fc-menu-item" data-whale="${name}">${name}<span>电报 · 邮件 · 整点汇报 ›</span></button>`).join('');
    const p = sheet('通知设置',
      `<div class="fc-group">行情提醒</div>` + typed.map(swRow).join('') +
      (whaleRows ? `<div class="fc-group">每只巨鲸单独设置</div>` + whaleRows : ''));
    await wireSwitches(p, typed);
    p.querySelectorAll('[data-whale]').forEach(btn => btn.onclick = () => openWhaleSettings(btn.dataset.whale, byWhale[btn.dataset.whale], settings));
  }
  async function openWhaleSettings(name, defs, all){
    const p = sheet(name + '通知',
      `<button class="fc-menu-item" id="fc-back">‹ 返回通知设置</button>` + defs.map(swRow).join(''));
    $('#fc-back', p).onclick = () => openSettings(all);
    await wireSwitches(p, defs);
  }
  function toast(msg){
    const t = document.createElement('div');
    t.className = 'fc-toast'; t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(() => t.remove(), 2000);
  }
  function pullToRefresh(onRefresh){
    // iOS 规范（原型第二版修订）: 下拉刷新是唯一刷新方式——跟手位移+阻尼, 过阈值松手触发, 菊花转圈, 完成后回弹
    const ptr = document.createElement('div');
    ptr.innerHTML = '<div class="ptr-spin"></div>';
    ptr.style.cssText = 'position:fixed;top:0;left:0;right:0;height:0;overflow:hidden;display:grid;place-items:center;z-index:25;pointer-events:none';
    const stl = document.createElement('style');
    stl.textContent = '.ptr-spin{width:22px;height:22px;border-radius:50%;border:2.5px solid var(--bd);border-top-color:var(--brand);opacity:0}.ptr-spin.go{animation:ptrspin .7s linear infinite;opacity:1}@keyframes ptrspin{to{transform:rotate(360deg)}}';
    document.head.appendChild(stl);
    document.body.appendChild(ptr);
    let y0 = null, pulling = false;
    addEventListener('touchstart', e => { if (scrollY === 0) { y0 = e.touches[0].clientY; pulling = true; } }, {passive:true});
    addEventListener('touchmove', e => {
      if (!pulling) return;
      const d = e.touches[0].clientY - y0;
      if (d > 0) {
        ptr.style.height = Math.min(d * 0.45, 64) + 'px';
        ptr.firstChild.style.opacity = Math.min(d / 90, 1);
        ptr.firstChild.style.transform = 'rotate(' + d * 2.2 + 'deg)';
      }
    }, {passive:true});
    addEventListener('touchend', e => {
      if (!pulling) return;
      pulling = false;
      const d = e.changedTouches[0].clientY - y0;
      if (d > 90 && onRefresh) {
        ptr.style.height = '52px'; ptr.firstChild.classList.add('go');
        const done = Promise.resolve().then(() => onRefresh()).catch(() => {});
        const collapse = () => { ptr.style.height = '0'; ptr.firstChild.classList.remove('go'); };
        done.then(() => setTimeout(collapse, 300));
        setTimeout(collapse, 4000);
      } else ptr.style.height = '0';
      y0 = null;
    }, {passive:true});
  }
  return { init, sheet, closeSheet, openSettings, toast };
})();
