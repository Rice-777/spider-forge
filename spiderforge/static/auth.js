/* 统一的会话失效处理：任何接口回 401，就跳登录页并记住当前地址。
 *
 * 为什么用包 fetch 而不是在每个页面改 api()：
 * 页面有五个（首页 / 列表 / 编辑 / 详情 / 演示），各自都有 fetch 调用，
 * 有的走 api() 封装、有的是裸 fetch（生成、预览、SSE）。包一层全局的，
 * 新增调用点自动覆盖，不用记着改。
 */
(function () {
  if (window.__sfAuthPatched) return;
  window.__sfAuthPatched = true;

  const raw = window.fetch.bind(window);

  window.fetch = async function (input, init) {
    const res = await raw(input, init);
    if (res.status === 401) {
      const here = location.pathname + location.search;
      // 登录页自己也会 fetch，别让它自己跳自己
      if (!location.pathname.startsWith('/login')) {
        location.href = '/login?next=' + encodeURIComponent(here);
      }
    }
    return res;
  };

  // 退出登录：任何页面只要有 #btnLogout 就生效，不用各写一份 JS。
  // 用 raw 而不是包过的 fetch —— 登出接口永远 200，不必再走 401 跳转那套。
  document.addEventListener('click', async (ev) => {
    const btn = ev.target.closest('#btnLogout');
    if (!btn) return;
    ev.preventDefault();
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      await raw('/api/auth/logout', { method: 'POST', credentials: 'same-origin' });
    } catch (_) { /* 网络断了也照样回登录页，cookie 由服务端/浏览器清 */ }
    location.href = '/login';
  });
})();
