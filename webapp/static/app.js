const $=(s,r=document)=>r.querySelector(s);const $$=(s,r=document)=>[...r.querySelectorAll(s)];
function showDialog(dialog, pointer) {
  dialog.classList.toggle('pointer-open', pointer);
  dialog.showModal();
}
const confirmation = $('#confirm-action');
let pendingConfirmation;
let approvedForm;
$$('form[data-confirm]').forEach(form => {
  let pointer = false;
  form.addEventListener('click', event => { pointer = event.detail > 0; });
  form.addEventListener('keydown', () => { pointer = false; });
  form.addEventListener('submit', event => {
    if (approvedForm === form) return;
    if (!confirmation?.showModal || !form.requestSubmit) {
      if (!confirm(form.dataset.confirm)) event.preventDefault();
      return;
    }
    event.preventDefault();
    if (confirmation.open) return;
    pendingConfirmation = { form, submitter: event.submitter };
    confirmation.returnValue = '';
    $('#confirm-message').textContent = form.dataset.confirm;
    showDialog(confirmation, pointer);
    pointer = false;
  });
});
confirmation?.addEventListener('close', () => {
  const request = pendingConfirmation;
  pendingConfirmation = null;
  if (confirmation.returnValue !== 'apply' || !request) return;
  approvedForm = request.form;
  try {
    request.form.requestSubmit(request.submitter || undefined);
  } finally {
    approvedForm = null;
  }
});
$$('[data-dialog-open]').forEach(button => button.addEventListener('click', event => {
  showDialog(document.getElementById(button.dataset.dialogOpen), event.detail > 0);
}));
$$('[data-dialog-close]').forEach(b=>b.addEventListener('click',()=>b.closest('dialog').close()));
$$('[data-reset-user]').forEach(b=>b.addEventListener('click',event=>{const d=$('#reset-password');$('#reset-name').textContent=b.dataset.resetName;$('#reset-form').action=`/admin/users/${b.dataset.resetUser}/reset-password`;showDialog(d,event.detail > 0)}));

const settingsLinks = $$('.settings-jumps a');
if (settingsLinks.length) {
  function updateSectionLinks() {
    for (const link of settingsLinks) {
      if (link.hash === location.hash) link.setAttribute('aria-current', 'location');
      else link.removeAttribute('aria-current');
    }
  }
  window.addEventListener('hashchange', updateSectionLinks);
  updateSectionLinks();
}
const answerSettings = $('[data-answer-settings]');
if (answerSettings) {
  const mode = $('[name="tiku.service_mode"]', answerSettings);
  const sync = () => {
    const provider = $(`[name="tiku_${mode.value}_provider"]`, answerSettings);
    const names = provider?.value.split(',').map(name => name.trim()) ?? [];
    for (const panel of $$('[data-answer-mode], [data-answer-provider]', answerSettings)) {
      const {answerMode, answerProvider} = panel.dataset;
      panel.hidden = answerMode
        ? !answerMode.split(' ').includes(mode.value)
        : !answerProvider.split(' ').some(name => names.includes(name));
      for (const input of $$('input, select', panel)) input.disabled = panel.hidden;
    }
  };
  answerSettings.addEventListener('change', sync);
  sync();
}
const updatesForm = $('#check-updates');
const updateDialog = $('#software-update');
if (updateDialog) {
  const title = $('#software-update-title');
  const message = $('#software-update-message');
  const notes = $('#software-update-notes');
  const install = $('#software-update-install');
  const about = $('#software-update-about');
  const close = $('#software-update-close');
  const checkButton = updatesForm?.querySelector('button');
  const aboutInstall = $('#about-install-update');
  const aboutResult = $('#update-result');
  const download = $('#download-update');
  const canInstall = () => Boolean(candidate?.managed && updateDialog.dataset.install);
  const format = item => `${item.tag} · Build ${item.build}`;
  let candidate, checking = false, installing = false;

  function remember(key, value) {
    try {
      if (value !== undefined) localStorage.setItem(key, value);
      return localStorage.getItem(key);
    } catch (_) { return null; }
  }

  async function json(url, options = {}) {
    const response = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(12000), ...options });
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw new Error('暂时无法连接，请稍后重试。');
    }
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || '暂时无法连接，请稍后重试。');
    return body;
  }

  function show(heading, text, options = {}) {
    title.textContent = heading;
    message.textContent = text;
    notes.hidden = options.notes === undefined;
    notes.textContent = options.notes || '此版本没有填写发布说明。';
    about.hidden = !options.about;
    install.hidden = !options.install;
    if (!updateDialog.open) {
      if (document.querySelector('dialog[open]')) return false;
      updateDialog.showModal();
    }
    return true;
  }

  function showCandidate() {
    return show('发现新版本', format(candidate), { install: canInstall(), about: !canInstall() });
  }

  async function check(automatic) {
    if (checking || installing) return;
    checking = true;
    if (checkButton) checkButton.disabled = true;
    if (!automatic && aboutResult) aboutResult.textContent = '正在检查…';
    try {
      candidate = await json(updateDialog.dataset.check, {
        method: 'POST', headers: { 'X-CSRF-Token': updateDialog.dataset.csrf },
      });
      if (aboutResult) aboutResult.textContent = candidate.available ? `可更新至 ${format(candidate)}` : '当前已是最新构建。';
      if (aboutInstall) aboutInstall.hidden = !candidate.available || !canInstall();
      if (download) download.hidden = !candidate.available;
      if (automatic && candidate.available && remember('update:offered') !== format(candidate) && showCandidate()) {
        remember('update:offered', format(candidate));
      }
    } catch (error) {
      if (!automatic && aboutResult) aboutResult.textContent = '检查失败，请稍后重试。';
    } finally {
      checking = false;
      if (checkButton) checkButton.disabled = false;
    }
  }

  function installed(data) {
    if (data.state !== 'installed' || !data.id || remember('update:seen') === data.id) return false;
    if (!show('更新日志', format(data), { notes: data.notes || '' })) return false;
    remember('update:seen', data.id);
    return true;
  }

  async function poll(id) {
    const deadline = Date.now() + 9 * 60 * 1000;
    while (Date.now() < deadline) {
      try {
        const data = await json(updateDialog.dataset.status);
        if (data.id === id && data.state === 'installed') {
          location.replace(updateDialog.dataset.about);
          return;
        }
        if (data.id === id && data.state === 'failed') {
          show('更新未完成', data.error || '未安装新版，请查看服务日志。', { install: canInstall(), about: true });
          return;
        }
        if (data.id === id && data.state === 'installing') message.textContent = '正在安装并重启服务…';
      } catch (_) { /* The server is briefly unavailable during restart. */ }
      await new Promise(resolve => setTimeout(resolve, 1800));
    }
    show('等待更新结果', '未能确认安装结果。请稍后刷新页面或查看服务日志。');
  }

  updatesForm?.addEventListener('submit', event => { event.preventDefault(); check(false); });
  aboutInstall?.addEventListener('click', showCandidate);
  updateDialog.addEventListener('cancel', event => { if (installing) event.preventDefault(); });
  install.addEventListener('click', async () => {
    if (installing || !canInstall()) return;
    installing = true;
    close.disabled = true;
    show('正在更新', '正在下载并校验更新包…');
    try {
      const data = await json(updateDialog.dataset.install, {
        method: 'POST',
        headers: { 'X-CSRF-Token': updateDialog.dataset.csrf },
        body: new URLSearchParams({ tag: candidate.tag, build: candidate.build }),
      });
      await poll(data.id);
    } catch (error) {
      show('更新未开始', error.message, { install: canInstall() });
    } finally {
      installing = false;
      close.disabled = false;
    }
  });
  const automaticCheck = async () => {
    if (document.visibilityState !== 'visible' || installing || updateDialog.open) return;
    try {
      if (installed(await json(updateDialog.dataset.status))) return;
    } catch (_) { /* Avoid interrupting users when offline. */ }
    await check(true);
  };
  window.setTimeout(automaticCheck, 1200);
  window.setInterval(automaticCheck, 30 * 60 * 1000);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') automaticCheck();
  });
}

const picker=$('[data-course-picker]');
if(picker){const button=$('#discover-courses'),results=$('#course-results'),input=$('#course-list'),tools=$('.course-tools'),count=$('#course-count'),esc=v=>String(v??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));let courses=[],manualIds=new Set();const selected=()=>new Set(input.value.split(',').map(x=>x.trim()).filter(Boolean));const sync=()=>{const visible=[...$$('input[data-course-id]:checked')].map(x=>x.dataset.courseId);const ids=[...new Set([...manualIds,...visible])];input.value=ids.join(',');count.textContent=`已选择 ${ids.length} 门课程`;};const render=()=>{const ids=selected();manualIds=new Set([...ids].filter(id=>!courses.some(c=>String(c.course_id)===id)));tools.hidden=false;results.innerHTML=courses.length?courses.map(c=>{const id=esc(c.course_id);return `<label class="course-option"><input type="checkbox" data-course-id="${id}" ${ids.has(String(c.course_id))?'checked':''}><span><strong>${esc(c.title||'未命名课程')}</strong><small>${esc(c.teacher||'教师未知')} · 课程 ID ${id} · 班级 ${esc(c.clazz_id||'—')}</small></span></label>`}).join(''):`<span class="muted">没有读取到可用课程。</span>`;$$('input[data-course-id]').forEach(x=>x.addEventListener('change',sync));sync();};button.addEventListener('click',async()=>{button.disabled=true;button.textContent='读取中…';results.setAttribute('aria-busy','true'); tools.hidden=true; results.innerHTML='<span class="loading-course"><i class="loading-indicator" aria-hidden="true"></i>正在读取课程…</span>';try{const form=document.getElementById('config-form');const r=await fetch('/api/courses',{method:'POST',body:new FormData(form),headers:{Accept:'application/json'}});const data=await r.json();if(!r.ok)throw new Error(data.error||'课程读取失败');courses=data.courses||[];render()}catch(e){results.innerHTML=`<span class="inline-error">${esc(e.message)}</span>`}finally{results.removeAttribute('aria-busy');button.disabled=false;button.textContent='获取课程'}});$('#select-all-courses')?.addEventListener('click',()=>{$$('input[data-course-id]').forEach(x=>x.checked=true);manualIds=new Set();sync()});$('#clear-courses')?.addEventListener('click',()=>{$$('input[data-course-id]').forEach(x=>x.checked=false);manualIds=new Set();sync()});}
const box = $('.console-section');
if (box) {
  const log = $('#task-log');
  const status = $('#task-status .status');
  const exitCode = $('#exit-code');
  const summary = $('#log-summary');
  const refreshButton = $('#refresh-log');
  const copyButton = $('#copy-log');
  const feedback = $('#log-feedback');
  const toolbar = $('.console-toolbar', box);
  const labels = { queued: '等待中', running: '运行中', stopping: '停止中', success: '已完成', failed: '异常', stopped: '已停止' };
  const final = new Set(['success', 'failed', 'stopped']);
  let timer;
  let fetching = false;
  let logText = '';

  function setSummary(text, state) {
    if (summary.textContent !== text) summary.textContent = text;
    toolbar.dataset.state = state;
  }

  async function refresh(manual = false) {
    if (fetching) return;
    fetching = true;
    if (manual) {
      refreshButton.disabled = true;
      refreshButton.classList.add('log-refreshing');
    }
    try {
      const response = await fetch(`/api/tasks/${box.dataset.taskId}`, { headers: { Accept: 'application/json' } });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
      logText = typeof data.log === 'string' ? data.log : '';
      const message = logText || '暂无日志';
      copyButton.disabled = !logText || !navigator.clipboard?.writeText;
      if (data.status in labels && status.lastChild.textContent !== labels[data.status]) {
        status.className = `status ${data.status}`;
        status.lastChild.textContent = labels[data.status];
      }
      if (log.textContent !== message) log.textContent = message;
      if (atBottom) log.scrollTop = log.scrollHeight;
      exitCode.textContent = data.exit_code ?? '—';
      $('#task-diagnostic').textContent = data.diagnostic
        ? `${data.diagnostic}${data.pending_chapters ? `（${data.pending_chapters} 个）` : ''}` : '—';
      const finished = final.has(data.status);
      setSummary(finished ? '最近 64 KB · 任务已结束' : '最近 64 KB · 实时更新',
        finished ? 'finished' : 'live');
      if (finished) clearInterval(timer);
    } catch (error) {
      setSummary(`刷新失败（${error.message}）`, 'error');
    } finally {
      fetching = false;
      refreshButton.disabled = false;
      refreshButton.classList.remove('log-refreshing');
    }
  }

  refreshButton.addEventListener('click', () => refresh(true));
  $('#latest-log').addEventListener('click', () => {
    log.scrollTop = log.scrollHeight;
  });
  if (!navigator.clipboard?.writeText) copyButton.title = '当前连接不支持复制';
  copyButton.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(logText);
      feedback.textContent = '已复制日志';
    } catch {
      feedback.textContent = '复制失败，可在日志区手动选择';
    }
  });
  timer = setInterval(refresh, 3000);
  refresh();
}

