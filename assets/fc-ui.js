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
      .fc-menu-item{display:flex;width:100%;text-align:left;border:0;background:none;
      padding:15px 2px;font-size:16px;border-bottom:1px solid var(--line);cursor:pointer;min-height:52px}`;
    wrap.appendChild(st); document.body.appendChild(wrap);
    $('.fc-mask', wrap).onclick = closeSheet;
    return $('.fc-panel', wrap);
  }
  function closeSheet(){ const s = $('#fc-sheet'); if (s) s.remove(); }
  function init({ onRefresh, settings = [], statusHTML = '' } = {}){
    // ··· 菜单: 刷新/设置/状态详情收进来, 页眉只留 Logo+标题+···
    const more = $('.fc-more');
    if (more) more.onclick = () => {
      const p = sheet('更多', `
        <button class="fc-menu-item" id="fc-m-refresh">刷新数据</button>
        <button class="fc-menu-item" id="fc-m-settings">通知设置</button>
        <div style="padding:14px 2px;color:var(--ink-2);font-size:14px">${typeof statusHTML === 'function' ? statusHTML() : statusHTML}</div>`);
      $('#fc-m-refresh', p).onclick = () => { closeSheet(); onRefresh && onRefresh(); };
      $('#fc-m-settings', p).onclick = () => openSettings(settings);
    };
    pullToRefresh(onRefresh);
  }
  async function openSettings(settings){
    const rows = settings.map(s => `
      <div class="fc-row"><div class="grow">${s.label}</div>
      <label class="fc-switch"><input type="checkbox" data-key="${s.key}"><i></i></label></div>`).join('');
    const p = sheet('通知设置', rows || '<p>暂无可设置项</p>');
    for (const s of settings){
      const input = p.querySelector(`input[data-key="${s.key}"]`);
      input.disabled = true;
      try { input.checked = !!(await s.get()); } catch(e){ /* 读不到就保持禁用, 不装假开关 */ continue; }
      input.disabled = false;
      input.onchange = async () => {
        input.disabled = true;
        try { await s.set(input.checked); }
        catch(e){ input.checked = !input.checked; alert('保存失败, 已恢复原设置'); }
        input.disabled = false;
      };
    }
  }
  function pullToRefresh(onRefresh){
    let y0 = null;
    addEventListener('touchstart', e => { if (scrollY === 0) y0 = e.touches[0].clientY; }, {passive:true});
    addEventListener('touchend', e => {
      if (y0 !== null && e.changedTouches[0].clientY - y0 > 80 && onRefresh) onRefresh();
      y0 = null;
    }, {passive:true});
  }
  return { init, sheet, closeSheet, openSettings };
})();

