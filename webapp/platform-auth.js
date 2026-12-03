// Standalone adapter. Do not mount legacy gameplay until server-authoritative APIs exist.
window.PrestolAuth = (() => {
  let token = null;
  let account = null;
  async function request(path, body, authenticated = false, namespace = 'auth') {
    const headers = { Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (authenticated) {
      if (!token) throw new Error('Необходимо войти в игру');
      headers.Authorization = 'Bearer ' + token;
    }
    const response = await fetch('/api/' + namespace + '/' + path, {
      method: body === undefined ? 'GET' : 'POST',
      headers, credentials: 'omit', cache: 'no-store',
      ...(body === undefined ? {} : {body: JSON.stringify(body)})
    });
    if (!response.ok) { const error = new Error('Ошибка сервера: ' + response.status); error.status = response.status; throw error; }
    return response.status === 204 ? null : response.json();
  }
  async function login(linkToken) {
    const tg = window.Telegram?.WebApp;
    const query = new URLSearchParams(location.search);
    let result;
    if (query.has('vk_app_id') && query.has('sign')) {
      const bridge = window.vkBridge;
      if (!bridge?.send) throw new Error('VK Bridge недоступен');
      await bridge.send('VKWebAppInit');
      result = await request('vk', {
        launch_params: location.search,
        ...(linkToken ? {link_token: linkToken} : {})
      });
    } else if (tg?.initData) {
      tg.ready();
      result = await request(linkToken ? 'link/telegram' : 'telegram', {
        initData: tg.initData,
        ...(linkToken ? {link_token: linkToken} : {})
      });
    } else {
      throw new Error('Откройте игру через Telegram или ВКонтакте');
    }
    token = result.token;
    account = result.account_id;
    return account;
  }
  return Object.freeze({
    login,
    profile: () => request('profile', undefined, true, 'player'),
    action: (action, args, request_id) => {
      if (!request_id) throw new Error('Необходим идентификатор операции');
      return request('action', {...(action === 'train_troops' ? {troop_type: args?.troop_type, amount: args?.amount} : {}), action, request_id}, true, 'player');
    },
    me: () => request('me', undefined, true),
    createLink: () => request('link', {}, true),
    logout: async () => {
      try { await request('logout', {}, true); }
      finally { token = null; account = null; }
    }
  });
})();
