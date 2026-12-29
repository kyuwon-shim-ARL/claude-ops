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

  function disable(button, disabled, box) {
    // At a page or zoom limit, keep the next key in the document. Browsers
    // otherwise drop focus to the dashboard when a focused button disables.
    if (disabled && document.activeElement === button) box.focus({preventScroll:true});
    button.disabled = disabled;
  }

  function pager(bar, previous, following) {
    const pager = document.createElement('div');
    pager.className = 'ar-pager';
    const prev = button('‹', '이전 페이지', 'page-prev', previous);
    const next = button('›', '다음 페이지', 'page-next', following);
    prev.title += ' (← / Page Up)';
    next.title += ' (→ / Page Down)';
    prev.setAttribute('aria-keyshortcuts', 'ArrowLeft PageUp');
    next.setAttribute('aria-keyshortcuts', 'ArrowRight PageDown');
    pager.append(prev, next);
    bar.append(pager);
    return {pager, prev, next};
  }

  function pages(bar, page, total, navigate) {
    const {prev, next} = pager(bar, () => navigate({page:page-1}, 'page-prev'),
      () => navigate({page:page+1}, 'page-next'));
    const input = document.createElement('input');
    input.setAttribute('aria-label', 'PDF 페이지');
    input.type = 'number';
    input.inputMode = 'numeric';
    input.min = 1;
    input.max = total;
    input.value = page;
    input.dataset.page = '';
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
    next.before(input, '/ ' + total);
  }

  function documentKey(e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.keyCode === 229 ||
        e.target.closest('input, select, textarea, [contenteditable]')) return;
    if (e.key !== ' ') return e.key;
    if (!e.target.closest('button')) return e.shiftKey ? 'PageUp' : 'PageDown';
  }

  function html(box, frame, port) {
    const bar = document.createElement('div');
    bar.className = 'ar-document-tools ar-html-tools';
    bar.hidden = true;
    const pages = pager(bar, () => port.postMessage('PageUp'), () => port.postMessage('PageDown'));
    const counter = document.createElement('span');
    counter.setAttribute('aria-live', 'polite');
    pages.next.before(counter);
    pages.pager.hidden = true;
    const tools = document.createElement('div');
    tools.className = 'ar-magnify';
    const minus = button('−', '축소', 'zoom-out', () => zoom('-'));
    const reset = button('100%', '원래 배율로 돌아가기 (0)', 'zoom-fit', () => zoom('0'));
    const plus = button('+', '확대', 'zoom-in', () => zoom('+'));
    tools.append(minus, reset, plus);
    bar.append(tools);
    let level = 0;
    function paint() {
      // Resize the isolated viewport to let responsive layouts reflow.
      // Leave the report's styles and script state alone.
      const scale = bar.hidden ? 1 : 1.2 ** level;
      frame.style.width = frame.style.height = 100 / scale + '%';
      frame.style.transform = 'scale(' + scale + ')';
      reset.textContent = Math.round(100 * scale) + '%';
      disable(minus, level <= -4, box);
      disable(plus, level >= 6, box);
    }
    function zoom(key) {
      if (!['+', '=', '-', '0'].includes(key)) return false;
      level = key === '0' ? 0 : Math.min(6, Math.max(-4, level + (key === '-' ? -1 : 1)));
      paint();
      return true;
    }
    function keydown(e) {
      const key = documentKey(e);
      if (zoom(key)) e.preventDefault();
      else if (['ArrowLeft', 'ArrowRight', 'PageDown', 'PageUp', 'Home', 'End'].includes(key)) {
        e.preventDefault();
        port.postMessage(key);
      }
    }
    function update({page, total}) {
      disable(pages.prev, page <= 1, box);
      disable(pages.next, page >= total, box);
      pages.pager.hidden = total <= 1;
      const label = page + ' / ' + total;
      if (counter.textContent !== label) counter.textContent = label;
    }
    return {bar, box, keydown, zoom, update, expand(on) {
      if (on === !bar.hidden) return;
      bar.hidden = !on;
      paint();
      port.postMessage(on);
    }};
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

  // The page is one picture. Its links are areas on top, as fractions of it.
  function hotspots(img, links, open) {
    const layer = document.createElement('div');
    layer.className = 'ar-links';
    for (const [x, y, width, height, target] of links) {
      const label = typeof target === 'number' ? target + '쪽으로 이동' : target;
      const spot = button('', label, 'pdf-link', () => open(target));
      Object.assign(spot.style, {left:x*100+'%', top:y*100+'%', width:width*100+'%', height:height*100+'%'});
      layer.append(spot);
    }
    img.after(layer);
    return {
      place() {
        for (const [side, value] of [['left', img.offsetLeft], ['top', img.offsetTop],
          ['width', img.offsetWidth], ['height', img.offsetHeight]]) layer.style[side] = value + 'px';
      },
      at(x, y) {
        return [...layer.children].find(spot => {
          const r = spot.getBoundingClientRect();
          return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
        });
      },
    };
  }

  function image(box, img, {pin, signal, position, total, navigate, links = [], openLink}) {
    const page = position.page || 1;
    const bar = document.createElement('div');
    bar.className = 'ar-document-tools';
    if (total) pages(bar, page, total, navigate);
    const tools = document.createElement('div');
    tools.className = 'ar-magnify';
    const stage = document.createElement('div');
    stage.className = 'ar-stage';
    img.title = '클릭해서 확대 · 드래그로 이동 · 두 손가락 또는 Ctrl + 휠로 크기 조절'
      + (total > 1 ? ' · 좌우로 밀어 페이지 이동' : '');
    stage.append(img);
    box.append(stage);
    box.classList.add('ar-image');
    box.before(bar);
    const spots = links.length ? hotspots(img, links, openLink) : null;
    let scale = 1, fit = 1, width = 1, fitted = true, expanded = false;
    const pointers = new Map();
    const value = document.createElement('span');
    value.setAttribute('aria-live', 'polite');
    const minus = button('−', '축소', 'zoom-out', () => zoom(scale/1.35));
    const plus = button('+', '확대', 'zoom-in', () => zoom(scale*1.35));
    const actual = button('1:1', '원본 크기', 'zoom-actual', () => zoom(1));
    const reset = button('맞춤', '화면에 맞추기', 'zoom-fit', () => zoom('fit'));
    const wide = button('너비', '너비에 맞추기', 'zoom-width', () => zoom('width'));
    reset.title += ' (0)';
    wide.title += ' (W)';
    tools.append(minus, value, plus, actual, reset);
    if (total) tools.append(wide);
    bar.append(tools);

    function paint(next) {
      const requested = next === 'fit' ? fit : next === 'width' ? width : next;
      const maxSide = Math.max(img.naturalWidth, img.naturalHeight);
      const low = Math.min(1, fit/4);
      const high = Math.max(fit, Math.min(32000/maxSide, Math.max(8, fit*12)));
      scale = Math.min(high, Math.max(low, requested));
      fitted = Math.abs(scale-fit) < .00001;
      img.classList.toggle('ar-zoom', !fitted);
      img.style.width = img.naturalWidth * scale + 'px';
      img.style.height = img.naturalHeight * scale + 'px';
      spots?.place();
      value.textContent = Math.round(scale*100) + '%';
      disable(minus, scale <= low, box);
      disable(plus, scale >= high, box);
      reset.setAttribute('aria-pressed', String(next === 'fit'));
      wide.setAttribute('aria-pressed', String(next === 'width'));
      actual.setAttribute('aria-pressed', String(next === 1));
    }
    // Keep the source pixel under the pointer stationary, even when an
    // image changes from centred to scrollable on just one axis.
    function zoom(next, x, y) {
      if (!img.naturalWidth) return;
      pin();
      const area = box.getBoundingClientRect();
      x = x ?? area.left + box.clientWidth/2;
      y = y ?? area.top + box.clientHeight/2;
      if (next === 'width' && fitted) y = area.top;
      const before = img.getBoundingClientRect();
      const u = (x - before.left) / before.width, v = (y - before.top) / before.height;
      paint(next);
      // Page changes replace the DOM. Keep the user's choice with this
      // document and leave the split pane's zoom independent of full view.
      position[expanded ? 'viewerZoom' : 'zoom'] = typeof next === 'number' ? scale : next;
      const after = img.getBoundingClientRect();
      box.scrollLeft += after.left + u * after.width - x;
      box.scrollTop += after.top + v * after.height - y;
    }
    function resize() {
      if (!img.naturalWidth || !box.clientWidth || !box.clientHeight) return;
      width = box.clientWidth/img.naturalWidth;
      fit = Math.min(width, box.clientHeight/img.naturalHeight);
      const initial = expanded && img.naturalHeight > img.naturalWidth ? 'width' : 'fit';
      paint(expanded ? position.viewerZoom ?? initial : position.zoom ?? 'fit');
    }
    const observer = new ResizeObserver(resize);
    observer.observe(box);
    signal.addEventListener('abort', () => observer.disconnect(), {once:true});
    img.addEventListener('load', resize, {once:true});
    resize();

    let moved = false, swipe = null;
    // A finger turns the page only where a sideways drag has nothing left to
    // scroll: the page fits, or it was already at that edge when touched.
    function slide(e) {
      const dx = e.clientX - swipe.x, dy = e.clientY - swipe.y;
      if (!swipe.axis && Math.hypot(dx, dy) > 10) swipe.axis = Math.abs(dx) > Math.abs(dy)*1.3 ? 'x' : 'y';
      const step = dx < 0 ? 1 : -1;
      const free = swipe.axis === 'x' && (dx < 0 ? swipe.right : swipe.left);
      const there = page+step >= 1 && page+step <= total;
      stage.style.transform = free ? 'translateX(' + dx*(there ? 1 : .2) + 'px)' : '';
      const quick = Math.abs(dx) / Math.max(1, e.timeStamp - swipe.time) > .5;
      return free && there && Math.abs(dx) > (quick ? 30 : Math.min(120, box.clientWidth*.25)) ? step : 0;
    }
    function endSwipe() {
      swipe = null;
      stage.style.transform = '';
    }
    function distance() {
      const [a,b] = pointers.values();
      return a && b ? Math.hypot(a.x-b.x, a.y-b.y) : 0;
    }
    box.onpointerdown = e => {
      if (e.button !== 0 || pointers.size >= 2) return;
      if (!pointers.size) moved = false;
      else moved = true;
      if (pointers.size) endSwipe();
      else if (total > 1 && e.pointerType === 'touch') {
        swipe = {x:e.clientX, y:e.clientY, time:e.timeStamp, left:box.scrollLeft <= 1,
          right:box.scrollLeft >= box.scrollWidth - box.clientWidth - 1};
      }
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
        if (swipe) slide(e);
        if (swipe?.axis === 'x') box.scrollBy(-dx, 0);
        else box.scrollBy(-dx, -dy);
      }
    };
    box.onpointerup = e => {
      if (!pointers.delete(e.pointerId)) return;
      const step = swipe && moved ? slide(e) : 0;
      endSwipe();
      if (step) navigate({page:page+step}, 'viewport');
      if (moved) return;
      const spot = spots?.at(e.clientX, e.clientY);
      if (spot) return spot.click();
      zoom(fitted ? fit*2 : 'fit', e.clientX, e.clientY);
    };
    box.onpointercancel = box.onlostpointercapture = e => { if (pointers.delete(e.pointerId)) endSwipe(); };
    box.addEventListener('wheel', e => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      zoom(scale*Math.exp(Math.min(1, -e.deltaY*.008)), e.clientX, e.clientY);
    }, {passive:false});
    function keydown(e) {
      const key = documentKey(e);
      if (!key) return;
      const action = ({'+':plus, '=':plus, '-':minus, '0':reset, '1':actual,
        'w':total && wide, 'W':total && wide})[key];
      if (action) { e.preventDefault(); action.click(); return; }
      if (!total) return;
      const destination = {ArrowLeft:page-1, PageUp:page-1, ArrowRight:page+1, PageDown:page+1,
        Home:1, End:total}[key];
      if (destination === undefined) return;
      e.preventDefault();
      if (destination !== page && destination >= 1 && destination <= total) {
        navigate({page:destination}, 'viewport');
      }
    }
    box.onkeydown = keydown;
    return {bar, box, keydown, expand(on) {
      if (on === expanded) return;
      expanded = on;
      resize();
    }};
  }
  window.ctbDocumentView = {html, image, worksheet};
})();
