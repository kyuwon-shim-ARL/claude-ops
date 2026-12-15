/* The model cannot initiate a transfer. Only the fields reviewed here
 * are sent, once, to the selected live agent. Never fall back to a shell. */
(function () {
  'use strict';
  const control = window.ctbControl;
  window.ctbQuestionHandoff = function (dialog, {sessionCatalog, noteDraft, afterHandoff, onSameSession, lock}) {
    if (!dialog?.showModal) return;
    const get = s => dialog.querySelector(s);
    const session = get('[data-handoff-session]'), scope = get('[data-handoff-scope]');
    const task = get('[data-handoff-task]'), material = get('[data-handoff-material]');
    const status = get('[data-handoff-status]'), confirm = get('[data-handoff-confirm]');
    const cancel = get('[data-handoff-cancel]');
    const agents = () => sessionCatalog().filter(s => !s.shell && /^(codex|claude)_/.test(s.name));
    let source, transcript, target, check, preview, sending = false;
    function message(text) {
      status.textContent = text;
      status.hidden = !text;
    }
    function update() {
      const long = material.value.length > 96000;
      confirm.disabled = sending || !target || !task.value.trim() || !material.value.trim() || long || !!preview;
      cancel.disabled = session.disabled = task.disabled = sending;
      scope.disabled = sending || scope.options.length < 2;
      material.readOnly = sending || !!preview;
      if (target) message(long ? '문답이 너무 깁니다. 필요한 부분만 남겨 주세요.' : '');
    }
    async function api(name, path, data, job) {
      const token = control.token({silent:true});
      if (!token) throw new Error('제어 토큰을 확인하세요.');
      const timer = setTimeout(() => job.abort(), 20000);
      try {
        const response = await fetch(control.api('/api/sessions/' + encodeURIComponent(name) + path), {
          headers:{'X-CTB-Secret':token, 'Content-Type':'application/json'}, cache:'no-store',
          method:data ? 'POST' : 'GET', body:data ? JSON.stringify(data) : undefined, signal:job.signal,
        });
        const result = await response.json().catch(() => ({}));
        if (response.status === 403 && control.token({silent:true}) === token) {
          control.clear();
          lock();
        }
        if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '받을 세션을 확인하세요.');
        return result;
      } catch (e) {
        if (e.name === 'AbortError' || e.name === 'TypeError') {
          throw new Error(data ? '전송 여부를 확인하지 못했습니다. 받을 세션에서 직접 확인하세요.' :
            '세션에 연결하지 못했습니다. 다시 선택하세요.');
        }
        throw e;
      } finally { clearTimeout(timer); }
    }
    async function checkTarget() {
      check?.abort();
      target = null;
      const name = session.value;
      const job = check = new AbortController();
      message('받을 세션을 확인하고 있습니다…');
      update();
      try {
        if (!name) throw new Error('전달할 수 있는 AI 세션이 없습니다.');
        const info = await api(name, '/controls', null, job);
        if (check !== job) return;
        if (!info.target || !name.startsWith(info.provider + '_')) throw new Error('받을 세션을 다시 선택하세요.');
        target = {name, id:info.target};
      } catch (e) {
        if (check === job) message(e.message);
      } finally {
        if (check === job) update();
      }
    }
    async function fill() {
      const job = preview = {};
      material.value = '';
      material.placeholder = '문답을 불러오고 있습니다…';
      update();
      try {
        const text = await transcript(scope.value === 'all' ? 0 : Number(scope.value));
        if (preview === job) material.value = text;
      } catch (e) {
        if (preview === job) material.placeholder = e.message;
      } finally {
        if (preview === job) { preview = null; update(); }
      }
    }
    function open(name, count, read) {
      if (dialog.open || sending) return;
      source = name;
      transcript = read;
      task.value = '';
      session.replaceChildren(...agents().map(s => {
        const agent = s.name.startsWith('codex_') ? 'Codex' : 'Claude';
        const label = s.name.slice(s.name.indexOf('_')+1).replace('_wt_', ' ⎇ ');
        return new Option((s.name === name ? '현재 · ' : '') + label + ' · ' + agent, s.name);
      }));
      session.value = name;
      scope.replaceChildren(new Option('마지막 문답', '1'));
      if (count > 3) scope.add(new Option('최근 문답 3개', '3'));
      if (count > 1) scope.add(new Option('전체 문답 ' + count + '개', 'all'));
      dialog.showModal();
      checkTarget();
      fill();
    }
    function close(force = false) {
      if (!dialog.open) return false;
      if (!sending || force === true) {
        dialog.close();
        check?.abort();
        preview = check = target = transcript = null;
        task.value = material.value = '';
      }
      return true;
    }
    cancel.onclick = () => close();
    dialog.oncancel = e => { e.preventDefault(); close(); };
    session.onchange = checkTarget;
    scope.onchange = fill;
    task.oninput = material.oninput = () => { noteDraft(); update(); };
    confirm.onclick = async () => {
      if (confirm.disabled || !target || sending) return;
      const {name, id} = target;
      if (session.value !== name || !agents().some(s => s.name === name)) {
        target = null;
        message('대상 세션이 변경됐습니다. 받을 세션을 다시 선택하세요.');
        update();
        return;
      }
      const body = {target:id, instruction:task.value.trim(), context:material.value.trim()};
      sending = true;
      update();
      message('전달하는 중…');
      try {
        const result = await api(name, '/handoff', body, new AbortController());
        if (result.status !== 'sent') throw new Error('전송 여부를 대상 세션에서 확인하세요.');
      } catch (e) {
        sending = false;
        if (!dialog.open) return;
        target = null;
        message(e.message);
        update();
        return;
      }
      sending = false;
      if (!dialog.open) return;
      close();
      if (source === name) onSameSession();
      afterHandoff(name);
    };
    return {open, close};
  };
})();
