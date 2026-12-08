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
    if (!response.ok) {
      let code, reason;
      try {
        const data = await response.json();
        code = data.error;
        reason = data.reason;
      } catch (_) {}
      const reasons = {
        telegram_signature_invalid: 'Подпись Telegram не совпала. Открой игру заново через кнопку «👑 Играть» именно в @PrestolKingdomsBot. Если ошибка повторится, проверьте токен этого бота на API.',
        telegram_launch_expired: 'Данные входа Telegram старше суток. Полностью закрой Mini App, вернись в @PrestolKingdomsBot и открой «👑 Играть» → «🎮 Открыть королевство» снова.',
        telegram_clock_skew: 'Подпись Telegram относится к будущему больше чем на 5 минут относительно часов сервера. Проверь синхронизацию часов VPS и телефона; не создавай второго персонажа.',
        telegram_launch_invalid: 'Telegram не передал корректные данные входа. Открой Mini App через кнопку бота, не через обычный браузер.',
        vk_signature_invalid: 'Подпись ВК не совпала. Проверьте, что на сервере сохранён именно «Защищённый ключ» этого VK Mini App, а не сервисный ключ. Не присылайте ключ в чат.',
        vk_app_mismatch: 'ВК запустил приложение с другим ID. Откройте правильное приложение и проверьте его адрес для разработки.',
        vk_timestamp_missing: 'ВК не передал обязательную метку времени подписанного запуска. Закройте Mini App и откройте его через приложение ВКонтакте.',
        vk_launch_expired: 'Подписанный запуск ВК устарел. Полностью закройте Mini App и откройте снова по ссылке ВКонтакте.',
        vk_clock_skew: 'Время VK и сервера слишком различается. Проверьте синхронизацию часов сервера.',
        vk_launch_invalid: 'ВК передал неполные параметры запуска. Откройте игру непосредственно из приложения ВКонтакте.'
      };
      const messages = {
        account_conflict: 'Оба аккаунта уже содержат разных персонажей. Автоматическая привязка без потери прогресса пока недоступна. Ни один персонаж не изменён.',
        registration_required: 'Сначала создай персонажа или привяжи существующий аккаунт.',
        registration_rejected: 'Не удалось создать персонажа. Проверь имя и подтверждение, затем попробуй снова.',
        chat_link_required: 'Для привязки нужно подтвердить персонажа в личных сообщениях второго бота.',
        link_failed: 'Код привязки недействителен, уже использован или истёк. Создайте новый код на исходной платформе.',
        authentication_failed: 'Не удалось подтвердить вход. Закройте приложение и откройте его заново.',
        vk_unavailable: 'Авторизация ВКонтакте ещё не настроена на сервере.',
        unauthorized: 'Сессия истекла. Закройте приложение и войдите заново.',
        transaction_backend_required: 'Игровые действия недоступны: сервер базы данных не готов.',
        action_rejected: 'Действие отклонено сервером. Проверьте ресурсы и попробуйте снова.',
      };
      const error = new Error(reasons[reason] || messages[code] || 'Ошибка сервера: ' + response.status);
      error.status = response.status;
      error.code = code;
      error.reason = reason;
      if (reason === 'telegram_launch_expired') {
        error.message += ' ' + telegramLaunchDiagnostics(response.headers?.get?.('Date'));
      }
      throw error;
    }
    return response.status === 204 ? null : response.json();
  }
  // Identity probe validates the platform signature server-side. It is
  // intentionally read-only so a first-time visitor can enter a linking
  // code before we create any character.
  // The Telegram client passes signed launch data in the URL fragment.
  // When telegram-web-app.js is blocked or unavailable in the mobile WebView,
  // read that original signed value directly. Never trust initDataUnsafe, a
  // user ID or a custom URL parameter without a server-validated HMAC.
  // The SDK may retain yesterday's initData when Android reuses a WebView,
  // while Telegram supplies fresh signed tgWebAppData for this launch in the
  // URL fragment. Never accept an unsigned user ID as authentication.
  function telegramLaunchSources() {
    const sources = [];
    function add(label, data) {
      if (typeof data !== 'string' || !data || data.length > 16384) return;
      const params = new URLSearchParams(data);
      const rawDate = params.get('auth_date');
      const authDate = /^\d{1,12}$/.test(rawDate || '') ? Number(rawDate) : 0;
      const hash = params.get('hash');
      // The SDK's value is still returned to the backend for verification even
      // if fields are malformed. Never repair or rewrite the signed payload.
      let claimedUserId = null;
      try {
        const user = JSON.parse(params.get('user') || '{}');
        if (typeof user.id === 'number' && Number.isSafeInteger(user.id) && user.id > 0) {
          claimedUserId = String(user.id);
        }
      } catch (_) {}
      sources.push({label, data, authDate, claimedUserId, hasHash: Boolean(hash)});
    }
    const app = window.Telegram?.WebApp;
    add('SDK', app?.initData);
    for (const [label, fragment] of [
      ['URL', location.hash?.slice(1)], ['URL query', location.search?.slice(1)]
    ]) {
      if (!fragment) continue;
      const raw = new URLSearchParams(fragment).get('tgWebAppData');
      if (raw) add(label, raw);
    }
    return sources;
  }

  function telegramLaunchData() {
    const sources = telegramLaunchSources();
    const sdk = sources.find(item => item.label === 'SDK');
    const url = sources.find(item => item.label === 'URL') ||
      sources.find(item => item.label === 'URL query');
    const app = window.Telegram?.WebApp;
    app?.ready?.();
    if (sdk && url && sdk.data !== url.data) {
      // Pick fresh signed launch bytes only when the *claimed* identity agrees.
      // The server still verifies Telegram's HMAC for the selected candidate.
      // A pasted URL for a different account can never displace the SDK.
      if (sdk.hasHash && url.hasHash && sdk.claimedUserId &&
          sdk.claimedUserId === url.claimedUserId &&
          url.authDate > sdk.authDate) {
        return url.data;
      }
    }
    return sdk?.data || url?.data || null;
  }

  function telegramLaunchDiagnostics(serverDate) {
    // Do not reveal signed payloads, user IDs, hashes, bot tokens or URLs.
    const sources = telegramLaunchSources();
    const now = Date.now() / 1000;
    const age = source => {
      if (!source.authDate) return 'дата не найдена';
      const minutes = Math.floor((now - source.authDate) / 60);
      if (minutes < -5) return 'дата в будущем';
      if (minutes < 60) return Math.max(0, minutes) + ' мин.';
      return Math.floor(minutes / 60) + ' ч.';
    };
    const parts = sources.map(source => source.label + ': ' + age(source));
    if (serverDate) {
      const serverMs = Date.parse(serverDate);
      if (Number.isFinite(serverMs)) {
        const diff = Math.round((serverMs - Date.now()) / 60000);
        if (Math.abs(diff) > 5) parts.push('часы сервера отличаются на ' + diff + ' мин.');
      }
    }
    return parts.length ? 'Диагностика (без личных данных): ' + parts.join('; ') + '.' :
      'Диагностика: данные Telegram отсутствуют.';
  }
  async function status() {
    const initData = telegramLaunchData();
    const query = new URLSearchParams(location.search);
    if (query.has('vk_app_id') && query.has('sign')) {
      const bridge = window.vkBridge;
      if (!bridge?.send) throw new Error('VK Bridge недоступен');
      await bridge.send('VKWebAppInit');
      return request('status', {platform:'vk', launch_params:location.search});
    }
    if (initData) {
      return request('status', {platform:'telegram', initData});
    }
    throw new Error('Откройте игру через Telegram или ВКонтакте');
  }

  async function login() {
    const initData = telegramLaunchData();
    const query = new URLSearchParams(location.search);
    let result;
    if (query.has('vk_app_id') && query.has('sign')) {
      const bridge = window.vkBridge;
      if (!bridge?.send) throw new Error('VK Bridge недоступен');
      await bridge.send('VKWebAppInit');
      result = await request('vk', {launch_params: location.search});
    } else if (initData) {
      result = await request('telegram', {initData});
    } else {
      throw new Error('Откройте игру через Telegram или ВКонтакте');
    }
    token = result.token;
    account = result.account_id;
    return account;
  }

  async function registrationCredentials() {
    const initData = telegramLaunchData();
    const query = new URLSearchParams(location.search);
    if (query.has('vk_app_id') && query.has('sign')) {
      if (!window.vkBridge?.send) throw new Error('ВКонтакте недоступен');
      await window.vkBridge.send('VKWebAppInit');
      return {platform:'vk', launch_params:location.search};
    }
    if (initData) {
      return {platform:'telegram', initData};
    }
    throw new Error('Откройте игру через Telegram или ВКонтакте');
  }

  async function registerPreview(name) {
    if (typeof name !== 'string') throw new Error('Введи имя персонажа');
    return request('register/preview', {...await registrationCredentials(), name});
  }

  async function registerConfirm(reference) {
    if (typeof reference !== 'string' || !/^[0-9a-f]{24}$/.test(reference)) {
      throw new Error('Подтверждение устарело, выбери имя снова');
    }
    const result = await request('register/confirm', {
      ...await registrationCredentials(), reference
    });
    token = result.token;
    account = result.account_id;
    return result;
  }
  return Object.freeze({
    login,
    status,
    registerPreview,
    registerConfirm,
    registerCancel: async (reference) => request('register/cancel', {...await registrationCredentials(), reference}),
    profile: () => request('profile', undefined, true, 'player'),
    avatar: async () => {
      if (!token) throw new Error('Необходимо войти в игру');
      // The bearer token is sent only to our own API. Never expose the
      // Telegram Bot API file URL (which contains a server secret).
      const response = await fetch('/api/player/avatar', {
        method:'GET', headers:{Authorization:'Bearer '+token},
        credentials:'omit', cache:'no-store'
      });
      if (response.status === 204) return null;
      if (!response.ok) throw new Error('Аватар пока недоступен');
      return response.blob();
    },
    market: () => request('market', undefined, true, 'player'),
    world: () => request('world', undefined, true, 'player'),
    action: (action, args, request_id) => {
      if (!request_id) throw new Error('Необходим идентификатор операции');
      // The server validates the arguments per action. Never discard the
      // VIP plan or PvP target: otherwise the UI looks like it bought/raided
      // but the backend rejects the incomplete payload.
      return request('action', {...(args || {}), action, request_id}, true, 'player');
    },
    opponents: (after = null) => request('opponents' +
      (after ? '?after=' + encodeURIComponent(after) : ''),
      undefined, true, 'player'),
    battleHistory: () => request('battles', undefined, true, 'player'),
    leaderboard: (mode = "gold") => request("leaderboard?mode=" + encodeURIComponent(mode), undefined, true, "player"),
    me: () => request('me', undefined, true),
    createLink: () => request('link', {}, true),
    logout: async () => {
      try { await request('logout', {}, true); }
      finally { token = null; account = null; }
    }
  });
})();
