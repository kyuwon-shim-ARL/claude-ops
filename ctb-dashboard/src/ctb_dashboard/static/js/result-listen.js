/* Read only the open result. Text-to-speech needs no transcript lookup.
 * The optional plain-language version is a separate, explicit question. */
(function () {
  'use strict';

  const segmenter = typeof Intl.Segmenter === 'function'
    ? new Intl.Segmenter('ko', {granularity:'sentence'}) : null;

  function sentences(answer) {
    let text = answer.answer;
    if (answer.html) {
      const doc = document.createElement('template');
      doc.innerHTML = answer.html;
      const root = doc.content;
      root.querySelectorAll('script,style,[hidden],[aria-hidden=true]').forEach(n => n.remove());
      root.querySelectorAll('tr').forEach(row => {
        const cells = Array.from(row.cells, cell => cell.textContent.trim() || '빈칸');
        row.replaceWith('\n' + cells.join(', ') + '\n');
      });
      root.querySelectorAll('br,p,li,pre,blockquote,h1,h2,h3,h4,h5,h6').forEach(n => n.after('\n'));
      text = root.textContent.trim() || text;
    }
    const result = [];
    for (const line of text.split(/\r?\n/)) {
      const clean = line.replace(/\s+/g, ' ').trim();
      if (!clean) continue;
      const parts = segmenter ? segmenter.segment(clean) : clean.split(/(?<=[.!?。！？])\s+/);
      for (const part of parts) {
        let s = (part.segment || part).trim();
        // Limit the duration of one utterance, even for long code blocks.
        // Prefer a space and avoid splitting a surrogate pair.
        while (s.length > 160) {
          let end = s.lastIndexOf(' ', 160);
          if (end < 80) end = /[\uD800-\uDBFF]/.test(s[159]) ? 159 : 160;
          result.push(s.slice(0, end));
          s = s.slice(end).trimStart();
        }
        if (s) result.push(s);
      }
    }
    return result;
  }

  window.ctbResultListen = function (reader, consoleView, {request, ask}) {
    const {listen:button, koreanVoices, koVoice, cancelBrief, recording} = consoleView;
    const synth = window.speechSynthesis;
    if (!synth || button.style.display === 'none') return null;
    const panel = reader.querySelector('#ctb-result-listen');
    const get = key => panel.querySelector('[data-voice-' + key + ']');
    const line = get('line'), play = get('play'), rate = get('rate'), step = get('step');
    const settings = get('settings'), voices = get('name'), confirm = get('confirm');
    const provider = panel.querySelector('[data-easy-provider]'), send = panel.querySelector('[data-easy-send]');
    const normalLabel = button.getAttribute('aria-label'), normalTitle = button.title;
    let answer, session, original, simple, track, utterance, replyButton, job, voiceList;
    let single = false;
    const makeTrack = data => ({lines:sentences(data), index:0, done:false});

    function message(text = '') {
      get('notice').textContent = text;
      get('notice').hidden = !text;
    }
    function options(view) {
      settings.hidden = view !== settings;
      confirm.hidden = view !== confirm;
      get('options').setAttribute('aria-expanded', String(!settings.hidden));
      get('easy').setAttribute('aria-expanded', String(!confirm.hidden));
    }
    function refreshVoices() {
      const previous = voices.value;
      voiceList = koreanVoices();
      const local = koVoice(voiceList.filter(v => v.localService !== false));
      const automatic = local ? local.name + ' · 기기' : voiceList.length ? '온라인 음성 선택 필요' : '브라우저 기본';
      voices.replaceChildren(new Option(automatic, ''));
      for (const v of voiceList) {
        if (v !== local) voices.add(new Option(v.name + (v.localService === false ? ' · 온라인' : ' · 기기'),
                                               v.voiceURI || v.name));
      }
      if (previous && [...voices.options].some(o => o.value === previous)) voices.value = previous;
    }
    synth.addEventListener?.('voiceschanged', refreshVoices);
    refreshVoices();

    function paint() {
      if (reader.hidden) return;
      const playing = !!utterance && !replyButton;
      button.toggleAttribute('data-speaking', playing);
      button.toggleAttribute('data-busy', !!job);
      button.setAttribute('aria-expanded', String(!panel.hidden));
      button.setAttribute('aria-label', job ? '쉬운 설명 요청 취소' : playing ? '답변 낭독 일시정지' : '보고 있는 답변 듣기');
      button.title = button.getAttribute('aria-label');
      if (!track) return;
      const n = track.index, total = track.lines.length;
      get('progress').textContent = (track === simple ? '쉬운 설명' : '원문') + ' ' + (n+1) + ' / ' + total;
      line.textContent = track.lines[n];
      line.scrollTop = 0;
      get('prev').disabled = n === 0 || !!job;
      get('next').disabled = n + 1 >= total || !!job;
      get('ask').disabled = !!job;
      get('easy').textContent = job ? '요청 취소' : track === simple ? '원문 듣기' : '쉽게 듣기';
      play.textContent = job ? '취소' : playing ? '일시정지' : track.done ? '처음부터' : '재생';
    }
    function stop() {
      if (job) { job.abort(); job = null; message(); }
      if (replyButton) { replyButton.textContent = '답변 듣기'; replyButton = null; }
      if (utterance) {
        // A cancelled voice may deliver an error or end event much later.
        utterance = null;
        synth.cancel();
      }
    }
    function close() {
      stop();
      panel.hidden = true;
      options();
      message();
      track = original = simple = null;
      line.textContent = get('progress').textContent = '';
      paint();
    }
    function sync(name, data) {
      if (!reader.hidden) cancelBrief();
      if (name !== session || data !== answer) {
        if (track || job || utterance) close();
        session = name;
        answer = data;
      }
      button.disabled = !reader.hidden && !data;
      if (reader.hidden) {
        button.removeAttribute('data-speaking');
        button.removeAttribute('data-busy');
        button.setAttribute('aria-label', normalLabel);
        button.title = normalTitle;
        button.removeAttribute('aria-expanded');
        button.removeAttribute('aria-controls');
      } else {
        button.setAttribute('aria-controls', panel.id);
        paint();
        if (!data) button.title = '완료된 답변이 있을 때 들을 수 있습니다.';
      }
    }

    function speak(source, reply, report = message) {
      cancelBrief();
      stop();
      message();
      if (recording()) { paint(); report('녹음을 마친 뒤 들을 수 있습니다.'); return; }
      const voice = voices.value ? voiceList.find(v => (v.voiceURI || v.name) === voices.value)
        : koVoice(voiceList.filter(v => v.localService !== false));
      if (voiceList.length && !voice) {
        options(settings);
        report(reply ? '결과만 보기의 스피커에서 목소리를 먼저 선택하세요.'
          : '기기 한국어 음성이 없습니다. 온라인 음성을 선택하면 해당 서비스에 읽을 글이 전달됩니다.');
        paint();
        return;
      }
      if (reply) { replyButton = reply; reply.textContent = '낭독 중지'; }
      const fail = () => {
        stop();
        paint();
        report('음성을 재생하지 못했습니다. 목소리를 바꾸거나 다시 재생하세요.');
      };
      function next() {
        const u = utterance = new SpeechSynthesisUtterance(source.lines[source.index]);
        u.lang = 'ko-KR';
        u.rate = Number(rate.value);
        if (voice) u.voice = voice;
        u.onend = () => {
          if (utterance !== u) return;
          utterance = null;
          source.done = source.index + 1 === source.lines.length;
          if (source.done || (!reply && single)) {
            stop();
            paint();
          } else {
            source.index++;
            next();
          }
        };
        u.onerror = () => { if (utterance === u) fail(); };
        paint();
        try { synth.speak(u); } catch (_) { fail(); }
      }
      if (source.done) source.index = 0;
      source.done = false;
      next();
    }
    function toggle() {
      if (!answer) return;
      if (job || (utterance && !replyButton)) { stop(); paint(); return; }
      if (!track) {
        track = original = makeTrack(answer);
        if (!track.lines.length) { close(); return; }
        panel.hidden = false;
      }
      options();
      speak(track);
    }
    function move(direction) {
      track.index += direction;
      track.done = false;
      speak(track);
    }
    get('close').onclick = () => { close(); button.focus({preventScroll:true}); };
    get('prev').onclick = () => move(-1);
    get('next').onclick = () => move(1);
    play.onclick = toggle;
    step.onclick = () => {
      single = !single;
      step.setAttribute('aria-pressed', String(single));
    };
    get('options').onclick = () => options(settings.hidden ? settings : null);
    rate.onchange = voices.onchange = () => {
      get('options').textContent = rate.value + '×';
      if (utterance && !replyButton) speak(track);
    };
    get('ask').onclick = () => {
      stop();
      paint();
      ask((track === simple ? '쉬운 설명 중 · ' : '') + track.lines[track.index]);
    };

    provider.onchange = () => { send.textContent = provider.selectedOptions[0].text + '로 설명 만들기'; };
    get('easy').onclick = () => {
      if (job) { stop(); paint(); return; }
      if (simple) {
        track = track === simple ? original : simple;
        options();
        speak(track);
        return;
      }
      stop();
      paint();
      if (!confirm.hidden) { options(); return; }
      provider.value = session.startsWith('codex_') ? 'codex' : 'claude';
      provider.onchange();
      panel.querySelector('[data-easy-info]').textContent =
        '현재 요청과 답변' + (answer.context?.shortened ? ' 일부' : '') + '을 선택한 AI에 보냅니다. 사용량이 차감될 수 있습니다.';
      options(confirm);
    };
    send.onclick = async () => {
      if (!answer || job || confirm.hidden) return;
      const task = job = new AbortController();
      options();
      paint();
      message('쉬운 설명을 만들고 있습니다…');
      // Start the engine in the user gesture for browsers that require it.
      const prime = new SpeechSynthesisUtterance('.');
      prime.volume = 0;
      try { synth.speak(prime); } catch (_) { /* Report on actual playback. */ }
      try {
        const reply = await request('/' + answer.id + '/question', {
          provider:provider.value, version:answer.version, model:'', excerpt:'', history:[], purpose:'explanation',
          question:'최종 답변의 내용을 듣기 편한 쉬운 한국어로 풀어 주세요. 핵심 결론부터 시작하고 전문 용어는 짧게 설명하세요. ' +
            '수치와 단위, 주의점, 불확실성, 아직 하지 않은 일은 그대로 보존하세요. 표는 말로 풀어 짧은 문장으로만 답하고 새 사실은 추가하지 마세요.',
        }, task);
        if (job !== task) return;
        if (!reply.answer?.trim()) throw new Error('설명이 비어 있습니다.');
        job = null;
        track = simple = makeTrack(reply);
        speak(track);
      } catch (e) {
        if (job !== task) return;
        job = null;
        paint();
        message(e.message);
      }
    };
    function readReply(data, btn, report) {
      if (btn === replyButton) { stop(); paint(); }
      else speak(makeTrack(data), btn, report);
    }
    function pause() { if (utterance || job) { stop(); paint(); } }
    window.addEventListener('pagehide', () => { if (track || utterance) close(); });
    return {sync, toggle, pause, readReply, leaveChat:() => { if (replyButton) pause(); }};
  };
})();
