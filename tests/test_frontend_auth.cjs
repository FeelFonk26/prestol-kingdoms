// Lightweight integration tests for signed platform identity selection.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../webapp/platform-auth.js'), 'utf8');

function client(platform, reply = { token: 'server-session', account_id: 'character-one' }, status = 200) {
  const calls = [];
  let ready = 0, bridge = 0;
  const window = platform === 'telegram'
    ? { Telegram: { WebApp: { initData: 'verified-by-server', ready: () => { ready++; } } } }
    : platform === 'vk'
    ? { vkBridge: { send: async method => { assert.equal(method, 'VKWebAppInit'); bridge++; } } }
    : {};
  const sandbox = {
    window, URLSearchParams,
    location: { search: platform === 'vk'
      ? '?vk_app_id=54935736&vk_user_id=123&vk_ts=123&sign=from-vk' : '' },
    fetch: async (url, init) => {
      calls.push({url, ...init});
      return {ok: status >= 200 && status < 300, status,
        json: async () => reply};
    },
  };
  vm.runInNewContext(source, sandbox);
  return { auth: sandbox.window.PrestolAuth, calls,
    get ready() { return ready; }, get bridge() { return bridge; } };
}

async function run() {
  const freshTG = client('telegram', {recognized: false});
  assert.equal((await freshTG.auth.status()).recognized, false);
  assert.equal(freshTG.calls[0].url, '/api/auth/status');
  assert.equal(JSON.parse(freshTG.calls[0].body).platform, 'telegram');
  assert.equal(freshTG.calls[0].headers.Authorization, undefined);

  const returningVK = client('vk', {recognized: true});
  assert.equal((await returningVK.auth.status()).recognized, true);
  assert.equal(returningVK.bridge, 1);
  assert.equal(JSON.parse(returningVK.calls[0].body).platform, 'vk');

  const tg = client('telegram');
  assert.equal(await tg.auth.login(), 'character-one');
  assert.equal(tg.ready, 1);
  assert.equal(tg.calls[0].url, '/api/auth/telegram');
  assert.deepEqual(JSON.parse(tg.calls[0].body),
    {initData: 'verified-by-server'});
  assert.equal(await tg.auth.me().then(x => x.account_id), 'character-one');
  assert.equal(tg.calls[1].headers.Authorization, 'Bearer server-session');
  await tg.auth.action('train_troops', {troop_type: 'infantry', amount: 10}, 'same-request');
  assert.equal(tg.calls[2].url, '/api/player/action');
  assert.equal(JSON.parse(tg.calls[2].body).request_id, 'same-request');
  assert.equal(JSON.parse(tg.calls[2].body).amount, 10);
  assert.equal(tg.calls[2].credentials, 'omit');
  assert.equal(tg.calls[2].cache, 'no-store');

  const vk = client('vk');
  await vk.auth.login();
  assert.equal(vk.bridge, 1);
  assert.equal(vk.calls[0].url, '/api/auth/vk');
  assert.equal(JSON.parse(vk.calls[0].body).launch_params,
    '?vk_app_id=54935736&vk_user_id=123&vk_ts=123&sign=from-vk');

  const conflict = client('telegram', {error: 'account_conflict'}, 409);
  await assert.rejects(() => conflict.auth.login('link'), /персонажей/);

  const mismatchedSignature = client('vk', {
    error: 'authentication_failed', reason: 'vk_signature_invalid'
  }, 401);
  await assert.rejects(() => mismatchedSignature.auth.status(), /Защищённый ключ/);
  const stale = client('vk', {
    error: 'authentication_failed', reason: 'vk_launch_expired'
  }, 401);
  await assert.rejects(() => stale.auth.status(), /устарел/);
  const noTs = client('vk', {
    error: 'authentication_failed', reason: 'vk_timestamp_missing'
  }, 401);
  await assert.rejects(() => noTs.auth.login(), /метку времени/);

  const unregistered = client('vk', {error: 'registration_required'}, 409);
  await assert.rejects(() => unregistered.auth.login(), /Сначала создай/);
  const requiringChat = client('telegram', {error: 'chat_link_required'}, 409);
  await assert.rejects(() => requiringChat.auth.login(), /личных сообщениях/);

  const invalid = client('anonymous');
  await assert.rejects(() => invalid.auth.login(), /Telegram или ВКонтакте/);
  assert.equal(invalid.calls.length, 0);

  const exit = client('telegram', { token: 'server-session', account_id: 'character-one' });
  await exit.auth.login();
  // Logout clears in-memory bearer token even if the server reply has a body.
  await exit.auth.logout();
  assert.equal(exit.calls.at(-1).url, '/api/auth/logout');
  await assert.rejects(() => exit.auth.profile(), /Необходимо войти/);
  console.log('Frontend platform authentication tests passed.');
}
run().catch(error => { console.error(error); process.exitCode = 1; });

// Chat-first Mini App parity: both platforms share the same safe onboarding UI.
const sharedHTML=fs.readFileSync(path.join(__dirname,'../webapp/shared-game.html'),'utf8');
const sharedJS=fs.readFileSync(path.join(__dirname,'../webapp/shared-game.js'),'utf8');
assert.match(sharedHTML,/id="retry-auth"/);
assert.match(sharedHTML,/id="chat-link"/);
assert.match(sharedHTML,/id="game-nav" hidden/);
assert.match(sharedJS,/identity.platform==='vk'/);
assert.match(sharedJS,/el\('retry-auth'\).onclick=checkAccess/);
assert.match(sharedJS,/PrestolAuth.status\(\)/);

assert.match(sharedHTML,/id="connected-platforms" hidden/);
assert.match(sharedJS,/connectedAccounts:p.connected_accounts/);
assert.match(sharedJS,/linked.telegram && linked.vk/);
