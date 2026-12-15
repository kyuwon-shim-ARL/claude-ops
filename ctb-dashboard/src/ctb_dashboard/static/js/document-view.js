/* Local image/PDF viewport and worksheet navigation. Each comparison has
 * its own position. A repaint releases all observers and image URLs. */
(function () {
  'use strict';
  function button(label, title, attribute, action) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = label;
    b.title = title;
    b.setAttribute('aria-label', title);
    b.setAttribute('data-' + attribute, '');
    b.onclick = action;
    return b;
  }

  function pages(bar, page, total, navigate) {
    const pager = document.createElement('div');
    pager.className = 'ar-pager';
    const input = document.createElement('input');
    input.setAttribute('aria-label', 'PDF 페이지');
    input.type = 'number';
    input.inputMode = 'numeric';
    input.min = 1;
    input.max = total;
    input.value = page;
    input.dataset.page = '';
    const prev = button('‹', '이전 페이지', 'page-prev', () => navigate({page:page-1}, 'page-prev'));
    const next = button('›', '다음 페이지', 'page-next', () => navigate({page:page+1}, 'page-next'));
    prev.disabled = page <= 1;
    next.disabled = page >= total;
    function go() {
      const value = Math.max(1, Math.min(total, Math.round(input.valueAsNumber) || page));
      input.value = value;
      if (value !== page) navigate({page:value}, 'page');
    }
    input.onchange = go;
    input.onkeydown = e => {
      if (e.key === 'Enter') { e.preventDefault(); go(); }
    };
    pager.append(prev, input, '/ ' + total, next);
    bar.append(pager);
  }

  function worksheet(box, data, navigate) {
    const bar = document.createElement('div');
    bar.className = 'ar-document-tools';
    const select = document.createElement('select');
    select.dataset.sheet = '';
    select.setAttribute('aria-label', 'Excel 시트');
    data.sheets.forEach(name => select.add(new Option(name, name)));
    select.value = data.sheet;
    select.onchange = () => navigate({sheet:select.value}, 'sheet');
    const meta = document.createElement('span');
    meta.textContent = data.height.toLocaleString() + '행 × ' + data.width.toLocaleString() + '열 · 저장값';
    meta.title = '파일에 저장된 값만 표시합니다. 계산 결과가 저장되지 않은 수식은 빈칸으로 보일 수 있습니다.';
    bar.append(select, meta);
    box.before(bar);
  }

  function image(box, img, {pin, signal, page, total, navigate}) {
    const bar = document.createElement('div');
    bar.className = 'ar-document-tools';
    if (total) pages(bar, page, total, navigate);
    const tools = document.createElement('div');
    tools.className = 'ar-magnify';
    const stage = document.createElement('div');
    stage.className = 'ar-stage';
    img.title = '클릭해서 확대 · 드래그로 이동 · 두 손가락 또는 Ctrl + 휠로 크기 조절';
    stage.append(img);
    box.append(stage);
    box.classList.add('ar-image');
    box.before(bar);
    let scale = 1, fit = 1, fitted = true;
    const pointers = new Map();
    const value = document.createElement('span');
    value.setAttribute('aria-live', 'polite');
    const minus = button('−', '축소', 'zoom-out', () => zoom(scale/1.35));
    const plus = button('+', '확대', 'zoom-in', () => zoom(scale*1.35));
    const actual = button('1:1', '원본 크기', 'zoom-actual', () => zoom(1));
    const reset = button('맞춤', '화면에 맞추기', 'zoom-fit', () => zoom(fit));
    tools.append(minus, value, plus, actual, reset);
    bar.append(tools);

    function paint(next) {
      const maxSide = Math.max(img.naturalWidth, img.naturalHeight);
      const low = Math.min(1, fit/4);
      const high = Math.max(fit, Math.min(32000/maxSide, Math.max(8, fit*12)));
      scale = Math.min(high, Math.max(low, next));
      fitted = Math.abs(scale-fit) < .00001;
      img.classList.toggle('ar-zoom', !fitted);
      img.style.width = img.naturalWidth * scale + 'px';
      img.style.height = img.naturalHeight * scale + 'px';
      value.textContent = Math.round(scale*100) + '%';
      minus.disabled = scale <= low;
      plus.disabled = scale >= high;
      reset.setAttribute('aria-pressed', String(fitted));
      actual.setAttribute('aria-pressed', String(!fitted && Math.abs(1-scale)<.00001));
    }
    // Keep the source pixel under the pointer stationary, even when an
    // image changes from centred to scrollable on just one axis.
    function zoom(next, x, y) {
      if (!img.naturalWidth) return;
      pin();
      const area = box.getBoundingClientRect();
      x = x ?? area.left + box.clientWidth/2;
      y = y ?? area.top + box.clientHeight/2;
      const before = img.getBoundingClientRect();
      const u = (x - before.left) / before.width, v = (y - before.top) / before.height;
      paint(next);
      const after = img.getBoundingClientRect();
      box.scrollLeft += after.left + u * after.width - x;
      box.scrollTop += after.top + v * after.height - y;
    }
    function resize() {
      if (!img.naturalWidth || !box.clientWidth || !box.clientHeight) return;
      fit = Math.min(box.clientWidth/img.naturalWidth, box.clientHeight/img.naturalHeight);
      paint(fitted ? fit : scale);
    }
    const observer = new ResizeObserver(resize);
    observer.observe(box);
    signal.addEventListener('abort', () => observer.disconnect(), {once:true});
    img.addEventListener('load', resize, {once:true});
    resize();

    let moved = false;
    function distance() {
      const [a,b] = pointers.values();
      return a && b ? Math.hypot(a.x-b.x, a.y-b.y) : 0;
    }
    box.onpointerdown = e => {
      if (e.button !== 0 || pointers.size >= 2) return;
      if (!pointers.size) moved = false;
      else moved = true;
      pointers.set(e.pointerId, {x:e.clientX, y:e.clientY, startX:e.clientX, startY:e.clientY});
      box.setPointerCapture(e.pointerId);
      box.focus({preventScroll:true});
    };
    box.onpointermove = e => {
      const p = pointers.get(e.pointerId);
      if (!p) return;
      const old = distance();
      const dx = e.clientX-p.x, dy = e.clientY-p.y;
      if (Math.hypot(e.clientX-p.startX, e.clientY-p.startY) > 4) moved = true;
      p.x = e.clientX;
      p.y = e.clientY;
      if (old > 1) {
        const [a,b] = pointers.values();
        zoom(scale*distance()/old, (a.x+b.x)/2, (a.y+b.y)/2);
      } else if (moved) {
        box.scrollBy(-dx, -dy);
      }
    };
    box.onpointerup = e => {
      if (!pointers.delete(e.pointerId) || moved) return;
      zoom(fitted ? fit*2 : fit, e.clientX, e.clientY);
    };
    box.onpointercancel = box.onlostpointercapture = e => pointers.delete(e.pointerId);
    box.addEventListener('wheel', e => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      zoom(scale*Math.exp(Math.min(1, -e.deltaY*.008)), e.clientX, e.clientY);
    }, {passive:false});
    box.onkeydown = e => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const action = ({'+':plus, '=':plus, '-':minus, '0':reset, '1':actual})[e.key];
      if (action) { e.preventDefault(); action.click(); }
    };
  }
  window.ctbDocumentView = {image, worksheet};
})();
