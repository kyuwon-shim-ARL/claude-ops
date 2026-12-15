"""The "마지막 답변 복사" button: clipboard gets text/html AND text/plain.

Runs the real JS. Two paths: ClipboardItem (write called synchronously inside
the click so iOS keeps the gesture, the blobs are promises of the fetch) and,
where that API is missing (plain http), a one-shot copy event that sets both
formats without putting the HTML into the page. A failed fallback keeps the
fetched answer so the second tap copies synchronously."""

from test_strip_context_gauge_js import _run

_PRE = """
  var ANSWER = {agent:'claude', markdown:'| a |\\n|---|\\n| 1 |', html:'<table><tr><td>1</td></tr></table>',
                streaming:false, source:'s.jsonl'};
  var fetches = [];
  global.fetch = function (url) {
    fetches.push(url);
    return Promise.resolve({ok:true, status:200, json:function(){ return Promise.resolve(global.REPLY || ANSWER); }});
  };
  document.createTextNode = function (t) { return {textContent:t, nodeType:3}; };
  document.createElementNS = function (n, t) { return new El(t); };
  c._els().status = new El('div');
  c._state.session = 'claude_a';
  function toast() {
    var kids = c._els().status.children;
    var t = kids.filter(function (k) { return k.nodeType === 3; }).map(function (k) { return k.textContent; });
    return t.length ? t[t.length - 1] : '';
  }
  function blobText(b) { return typeof b.text === 'function' ? b.text() : Promise.resolve(b._t); }
  global.Blob = function (parts, o) { this._t = parts.join(''); this.type = o.type; };
  global.Blob.prototype.text = function () { return Promise.resolve(this._t); };
  var tick = function () { return new Promise(function (r) { setTimeout(r, 20); }); };
"""

_CLIPBOARD_ITEM = """
  var written = [];
  global.ClipboardItem = function (m) { this.m = m; };
  window.ClipboardItem = global.ClipboardItem;
  global.navigator = { clipboard: { write: function (items) { written.push(items);
    return Promise.all(Object.keys(items[0].m).map(function (k) { return items[0].m[k]; })).then(function () {}); } } };
"""


def test_clipboarditem_path_writes_before_fetch_resolves_with_both_types():
    body = _PRE + _CLIPBOARD_ITEM + """
      c._copyAnswer();
      var sync = written.length;                       // inside the click, before any await
      var item = written[0][0];
      var types = Object.keys(item.m).sort();
      Promise.all([item.m['text/html'], item.m['text/plain']]).then(function (b) {
        return tick().then(function () {
          process.stdout.write(JSON.stringify({sync: sync, types: types,
            html: b[0]._t, htmlType: b[0].type, plain: b[1]._t, plainType: b[1].type,
            url: fetches[0], toast: toast()}));
        });
      });
    """
    out = _run(body)
    assert out["sync"] == 1
    assert out["types"] == ["text/html", "text/plain"]
    assert out["html"] == "<table><tr><td>1</td></tr></table>" and out["htmlType"] == "text/html"
    assert out["plain"].startswith("| a |") and out["plainType"] == "text/plain"
    assert out["url"] == "/api/sessions/claude_a/answer"
    assert out["toast"] == "복사됨 (표 1개)"


def test_streaming_answer_gets_its_own_toast():
    body = _PRE + _CLIPBOARD_ITEM + """
      global.REPLY = {markdown:'x', html:'<p>x</p>', streaming:true};
      c._copyAnswer();
      tick().then(function () { process.stdout.write(JSON.stringify(toast())); });
    """
    assert _run(body) == "작성 중인 답변 — 지금까지 내용 복사됨"


def test_server_error_text_is_the_toast_and_nothing_is_cached():
    body = _PRE + _CLIPBOARD_ITEM + """
      global.fetch = function () { return Promise.resolve({ok:false, status:404,
        json:function(){ return Promise.resolve({error:'기록 없음'}); }}); };
      c._copyAnswer();
      tick().then(function () {
        process.stdout.write(JSON.stringify({toast: toast(), cache: c._answerCache()}));
      });
    """
    out = _run(body)
    assert out == {"toast": "기록 없음", "cache": None}


_NO_ITEM = """
  global.navigator = {};
  window.ClipboardItem = undefined;
  var copied = [], listeners = [];
  document.addEventListener = function (t, f) { listeners.push([t, f]); };
  document.removeEventListener = function (t, f) {
    listeners = listeners.filter(function (l) { return l[1] !== f; });
  };
  var EXEC_OK = true, setData = {};
  document.execCommand = function (cmd) {
    if (cmd !== 'copy') return false;
    var ls = listeners.filter(function (l) { return l[0] === 'copy'; });
    var prevented = false;
    ls.forEach(function (l) {
      l[1]({clipboardData: {setData: function (t, v) { setData[t] = v; }},
            preventDefault: function () { prevented = true; }});
    });
    return EXEC_OK && prevented;
  };
"""


def test_copy_event_fallback_sets_both_types_without_touching_the_dom():
    body = _PRE + _NO_ITEM + """
      var appended = 0;
      document.body.appendChild = function (n) { appended++; return n; };
      c._copyAnswer();
      tick().then(function () {
        process.stdout.write(JSON.stringify({setData: setData, appended: appended,
          left: listeners.filter(function (l) { return l[0] === 'copy'; }).length, toast: toast()}));
      });
    """
    out = _run(body)
    assert out["setData"]["text/html"] == "<table><tr><td>1</td></tr></table>"
    assert out["setData"]["text/plain"].startswith("| a |")
    assert out["appended"] == 0 and out["left"] == 0     # one-shot, nothing inserted
    assert out["toast"] == "복사됨 (표 1개)"


def test_failed_fallback_caches_answer_and_second_tap_copies_synchronously():
    body = _PRE + _NO_ITEM + """
      EXEC_OK = false;
      c._copyAnswer();
      tick().then(function () {
        var firstToast = toast();
        var cached = !!c._answerCache();
        EXEC_OK = true;
        var before = fetches.length;
        c._copyAnswer();                               // second tap: no await anywhere
        process.stdout.write(JSON.stringify({firstToast: firstToast, cached: cached,
          html: setData['text/html'], refetched: fetches.length - before,
          toast: toast(), cacheAfter: c._answerCache()}));
      });
    """
    out = _run(body)
    assert "한 번 더" in out["firstToast"]
    assert out["cached"] is True
    assert out["html"] == "<table><tr><td>1</td></tr></table>"
    assert out["refetched"] == 0
    assert out["toast"] == "복사됨 (표 1개)"
    assert out["cacheAfter"] is None


def test_cache_expires_and_is_per_session():
    body = _PRE + _NO_ITEM + """
      EXEC_OK = false;
      c._copyAnswer();
      tick().then(function () {
        c._state.session = 'claude_b';                 // other session: the cache is not its answer
        var n = fetches.length;
        EXEC_OK = true;
        c._copyAnswer();
        return tick().then(function () {
          process.stdout.write(JSON.stringify({fetched: fetches.length - n, url: fetches[fetches.length - 1]}));
        });
      });
    """
    out = _run(body)
    assert out == {"fetched": 1, "url": "/api/sessions/claude_b/answer"}


def test_button_is_hidden_for_shell_sessions_and_shown_for_agents():
    body = _PRE + """
      c._els().answerBtn = new El('button');
      window.ctbSessionAll = [{name:'zsh_1', shell:true}, {name:'claude_a', shell:false}];
      c._paintAnswerBtn('zsh_1');
      var shell = c._els().answerBtn.style.display;
      c._paintAnswerBtn('claude_a');
      process.stdout.write(JSON.stringify({shell: shell, agent: c._els().answerBtn.style.display}));
    """
    out = _run(body)
    assert out == {"shell": "none", "agent": ""}


def test_delayed_terminal_copy_cannot_offer_the_old_answer_in_another_session():
    body = _PRE + _NO_ITEM + """
      EXEC_OK = false;
      var deliver;
      global.fetch = function () {
        return new Promise(function (resolve) {
          deliver = function () { resolve({ok:true, json:function(){return Promise.resolve(ANSWER);}}); };
        });
      };
      c._copyAnswer();
      c._state.session = 'claude_b';
      deliver();
      tick().then(function () {
        process.stdout.write(JSON.stringify({cache:c._answerCache(), toast:toast(), data:setData}));
      });
    """
    assert _run(body) == {'cache': None, 'toast': '', 'data': {}}


def test_late_response_cannot_replace_the_result_copied_after_it():
    body = _PRE + _NO_ITEM + """
      c._copyAnswer();
      c._els().tail = {inert:true};
      var result = {answer:'화면에 있는 답변', html:'<p>화면에 있는 답변</p>'};
      c._els().results = {visibleAnswer:function(){return result;}};
      c._copyAnswer();
      tick().then(function () { process.stdout.write(JSON.stringify(setData)); });
    """
    assert _run(body)['text/plain'] == '화면에 있는 답변'


def test_rejected_rich_clipboard_constructor_still_copies_the_current_result():
    body = _PRE + _NO_ITEM + """
      window.ClipboardItem = function(){throw Error('unsupported');};
      navigator.clipboard = {write:function(){}};
      c._els().tail = {inert:true};
      c._els().results = {visibleAnswer:function(){return {answer:'화면 그대로', html:'<p>화면 그대로</p>'};}};
      c._copyAnswer();
      process.stdout.write(JSON.stringify(setData));
    """
    assert _run(body)['text/plain'] == '화면 그대로'
