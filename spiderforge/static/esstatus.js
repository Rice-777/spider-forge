/* ==========================================================================
   ES 状态提示条 —— 四页共用
   --------------------------------------------------------------------------
   后端约定：
     GET /api/health  → 永远 200，body: { app, es: { ok, error, url, cluster, version } }
     其他 /api/*      → ES 不可用时 503 { detail, es }
   所以这里能分清两种故障：
     - 拿不到 200 / 请求失败  → 后端服务没起来
     - 200 但 es.ok = false   → 后端在跑，ES 连不上（最常见）
   ========================================================================== */
(function () {
  'use strict';

  var POLL = 5000;          // 正常时每 5 秒看一次
  var POLL_DOWN = 4000;     // 挂了之后稍微勤一点
  var OK_KEEP = 2200;       // 「已恢复」绿条停留时间

  var bar = null, textEl = null, btn = null;
  var down = false, first = true, timer = null, okTimer = null;
  // 后端配置项 SF_HEALTH_POLL 决定要不要**定时**轮询（默认关）。
  // 关掉时：打开页面探测一次，之后只在接口 503 或点「重试」时再查。
  var autoPoll = false;
  // 上次是因为什么挂的：'backend' = 应用没响应，'es' = 应用在但 ES 连不上。
  // 恢复时的文案要跟它对上，不能一律说「Elasticsearch 已恢复」。
  var downKind = '';

  function build() {
    if (bar || !document.body) return;
    bar = document.createElement('div');
    bar.className = 'es-bar';
    bar.setAttribute('role', 'status');
    bar.innerHTML = '<span class="es-dot"></span><div class="es-text"></div>'
      + '<button type="button">重试</button>';
    document.body.appendChild(bar);
    textEl = bar.querySelector('.es-text');
    btn = bar.querySelector('button');
    btn.addEventListener('click', function () { check(true); });
  }

  function paintDown(title, detail) {
    build();
    // 「已恢复」的绿条自带 2.2s 自动隐藏，故障又来时要先掐掉它，
    // 否则绿条的定时器到点会把刚弹出的故障条一起关掉
    clearTimeout(okTimer);
    bar.classList.remove('ok');
    bar.classList.add('on');
    textEl.innerHTML = '<b>' + title + '</b><small>' + detail + '</small>';
    btn.hidden = false;
    btn.disabled = false;
    btn.textContent = '重试';
  }

  function paintOk(title) {
    build();
    bar.classList.remove('ok');           // 先复位，保证动画重播
    void bar.offsetWidth;
    bar.classList.add('on', 'ok');
    textEl.innerHTML = '<b>' + (title || '已恢复') + '</b>';
    btn.hidden = true;
    clearTimeout(okTimer);
    okTimer = setTimeout(function () {
      bar.classList.remove('on', 'ok');
    }, OK_KEEP);
  }

  function paintChecking() {
    if (btn) { btn.disabled = true; btn.textContent = '检测中…'; }
  }

  function probe() {
    var ctrl = new AbortController();
    var t = setTimeout(function () { ctrl.abort(); }, 5000);
    return fetch('/api/health', { signal: ctrl.signal, cache: 'no-store' })
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      })
      .then(function (data) {
        var es = (data && data.es) || {};
        return {
          reachable: true,
          ok: !!es.ok,
          poll: !!data.health_poll,
          url: es.url || '127.0.0.1:9200',
          error: es.error || '未知原因',
        };
      })
      .catch(function () {
        return { reachable: false, ok: false, url: '', error: '后端服务没有响应' };
      })
      .then(function (r) {
        clearTimeout(t);
        return r;
      });
  }

  function check(manual) {
    if (manual) paintChecking();
    return probe().then(function (r) {
      var wasDown = down;
      down = !r.ok;
      if (r.reachable) autoPoll = !!r.poll;   // 后端说了算：默认 false = 不轮询

      if (r.ok) {
        if (wasDown) {
          // 从挂到活：按「当初怎么挂的」给对应的恢复文案
          paintOk(downKind === 'backend' ? '后端服务已连接' : 'Elasticsearch 已恢复');
          downKind = '';
          try {
            window.dispatchEvent(new CustomEvent('es:restored'));
          } catch (e) { /* ignore */ }
        } else if (first && bar) {
          bar.classList.remove('on');
        }
      } else if (r.reachable) {
        // r.error 里已经带了地址（如「连不上 http://...（服务没启动？）」），别再拼一遍
        downKind = 'es';
        paintDown('无法连接 Elasticsearch',
          r.error + ' · 生成代码 / 运行测试仍可用；ES 起来后自动恢复');
      } else {
        downKind = 'backend';
        // 端口不写死：从 location 取，改 config.PORT 不会让这句提示过期
        paintDown('后端服务无响应',
          '拿不到 /api/health · 检查 ' + (location.port || '5555') + ' 端口上的应用是否还在跑');
      }

      first = false;
      schedule();
      return r;
    });
  }

  function schedule() {
    clearTimeout(timer);
    if (!autoPoll) return;                  // 开关关着就不排下一轮（重试按钮仍可用）
    timer = setTimeout(function () { check(false); }, down ? POLL_DOWN : POLL);
  }

  // 页面里的 api() 收到 503 时可以直接调它，提示条会立刻出现，不用等下一轮轮询
  window.esStatus = {
    check: check,
    isDown: function () { return down; },
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { check(false); });
  } else {
    check(false);
  }
})();
