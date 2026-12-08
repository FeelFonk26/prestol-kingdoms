// Lightweight integration tests for signed platform identity selection.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../webapp/platform-auth.js'), 'utf8');

function client(platform, reply = { token: 'server-session', account_id: 'character-one' }, status = 200, hash = '', sdkData = 'verified-by-server', serverDate = null) {
  const calls = [];
  let ready = 0, bridge = 0;
  const window = platform === 'telegram'
    ? { Telegram: { WebApp: { initData: sdkData, ready: () => { ready++; } } } }
    : platform === 'vk'
    ? { vkBridge: { send: async method => { assert.equal(method, 'VKWebAppInit'); bridge++; } } }
    : {};
  const sandbox = {
    window, URLSearchParams,
    location: {
      search: platform === 'vk'
        ? '?vk_app_id=54935736&vk_user_id=123&vk_ts=123&sign=from-vk' : '',
      hash,
    },
    fetch: async (url, init) => {
      calls.push({url, ...init});
      return {ok: status >= 200 && status < 300, status,
        headers: {get: name => name === 'Date' ? serverDate : null},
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

  // The official Telegram Mini App launch fragment remains signed even if
  // telegram-web-app.js could not load in the mobile webview.
  const signedFragment = '#tgWebAppData=' +
    encodeURIComponent('auth_date=1775000000&hash=server-check-required&user=%7B%22id%22%3A123%7D');
  const fallbackTG = client('anonymous', {recognized: true}, 200, signedFragment);
  assert.equal((await fallbackTG.auth.status()).recognized, true);
  assert.equal(JSON.parse(fallbackTG.calls[0].body).platform, 'telegram');
  assert.match(JSON.parse(fallbackTG.calls[0].body).initData, /hash=server-check-required/);
  const fallbackLogin = client('anonymous', undefined, 200, signedFragment);
  assert.equal(await fallbackLogin.auth.login(), 'character-one');
  assert.equal(fallbackLogin.calls[0].url, '/api/auth/telegram');

  // Telegram sometimes reuses a yesterday-old SDK initData even though the
  // official URL fragment contains a fresh signed launch for the SAME player.
  const now = Math.floor(Date.now() / 1000);
  const signedLaunch = (authDate, uid = 456, hash = 'test-hash') =>
    new URLSearchParams({auth_date: String(authDate), user: JSON.stringify({id:uid}), hash}).toString();
  const oldSDK = signedLaunch(now - 50 * 3600);
  const freshURL = signedLaunch(now - 45);
  const revived = client('telegram', {recognized:true}, 200,
    '#tgWebAppData=' + encodeURIComponent(freshURL), oldSDK);
  assert.equal((await revived.auth.status()).recognized, true);
  assert.equal(JSON.parse(revived.calls[0].body).initData, freshURL);
  assert.equal(revived.ready, 1);
  const reopenedLogin = client('telegram', undefined, 200,
    '#tgWebAppData=' + encodeURIComponent(freshURL), oldSDK);
  await reopenedLogin.auth.login();
  assert.equal(JSON.parse(reopenedLogin.calls[0].body).initData, freshURL);

  const newerSDK = signedLaunch(now - 30);
  const olderURL = signedLaunch(now - 4 * 3600);
  const freshSDK = client('telegram', {recognized:true}, 200,
    '#tgWebAppData=' + encodeURIComponent(olderURL), newerSDK);
  await freshSDK.auth.status();
  assert.equal(JSON.parse(freshSDK.calls[0].body).initData, newerSDK);

  // Never substitute initData for another user, or an unsigned fragment.
  const differentUser = client('telegram', {recognized:true}, 200,
    '#tgWebAppData=' + encodeURIComponent(signedLaunch(now, 777)), oldSDK);
  await differentUser.auth.status();
  assert.equal(JSON.parse(differentUser.calls[0].body).initData, oldSDK);
  const unsignedURL = client('telegram', {recognized:true}, 200,
    '#tgWebAppData=' + encodeURIComponent(signedLaunch(now, 456, '')), oldSDK);
  await unsignedURL.auth.status();
  assert.equal(JSON.parse(unsignedURL.calls[0].body).initData, oldSDK);

  // If Telegram sent old data through ALL channels, provide safe ages and
  // a server/device clock hint, never a raw signed string or identity.
  const serverSkew = client('telegram', {
    error: 'authentication_failed', reason: 'telegram_clock_skew'
  }, 401);
  await assert.rejects(() => serverSkew.auth.status(), /времени|часов сервера/);

  const staleOnly = client('telegram', {
    error: 'authentication_failed', reason: 'telegram_launch_expired'
  }, 401, '', signedLaunch(now - 49 * 3600),
    new Date(Date.now() + 61 * 60 * 1000).toUTCString());
  await assert.rejects(() => staleOnly.auth.status(), error => {
    assert.match(error.message, /SDK: 49 ч\./);
    assert.match(error.message, /часы сервера отличаются/);
    assert.doesNotMatch(error.message, /user%3D|test-hash|456/);
    return true;
  });

  const unsignedFragment = client('anonymous', undefined, 200, '#tgWebAppStartParam=123');
  await assert.rejects(() => unsignedFragment.auth.login(), /Telegram или ВКонтакте/);
  assert.equal(unsignedFragment.calls.length, 0);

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
  await tg.auth.action('buy_vip', {plan_key:'7d'}, 'vip-request-id');
  assert.deepEqual(JSON.parse(tg.calls[3].body),
    {plan_key:'7d',action:'buy_vip',request_id:'vip-request-id'});
  await tg.auth.action('raid', {target_account_id:'opaque-target'}, 'raid-request-id');
  assert.deepEqual(JSON.parse(tg.calls[4].body),
    {target_account_id:'opaque-target',action:'raid',request_id:'raid-request-id'});
  await tg.auth.opponents();
  assert.equal(tg.calls[5].url, '/api/player/opponents');
  assert.equal(tg.calls[5].headers.Authorization, 'Bearer server-session');
  await tg.auth.battleHistory();
  assert.equal(tg.calls[6].url, '/api/player/battles');
  assert.equal(tg.calls[6].headers.Authorization, 'Bearer server-session');
  await tg.auth.opponents('a'.repeat(36));
  assert.equal(tg.calls[7].url, '/api/player/opponents?after=' + 'a'.repeat(36));
  assert.equal(tg.calls[7].headers.Authorization, 'Bearer server-session');
  await tg.auth.leaderboard('army');
  assert.equal(tg.calls[8].url, '/api/player/leaderboard?mode=army');
  assert.equal(tg.calls[8].headers.Authorization, 'Bearer server-session');
  await tg.auth.market();
  assert.equal(tg.calls[9].url, '/api/player/market');
  assert.equal(tg.calls[9].headers.Authorization, 'Bearer server-session');
  await tg.auth.action('market_buy', {listing_id:7}, 'market-request-id');
  assert.deepEqual(JSON.parse(tg.calls[10].body),
    {listing_id:7,action:'market_buy',request_id:'market-request-id'});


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

  const newTG = client('telegram', {name:'Князь Алексей', reference:'f'.repeat(24)});
  assert.equal((await newTG.auth.registerPreview('Князь Алексей')).name, 'Князь Алексей');
  assert.equal(newTG.calls[0].url, '/api/auth/register/preview');
  assert.equal(newTG.calls[0].headers.Authorization, undefined);
  assert.equal(JSON.parse(newTG.calls[0].body).platform, 'telegram');
  assert.equal(JSON.parse(newTG.calls[0].body).name, 'Князь Алексей');

  const newVK = client('vk', {name:'Король Филипп',reference:'e'.repeat(24)});
  await newVK.auth.registerPreview('Король Филипп');
  assert.equal(newVK.calls[0].url, '/api/auth/register/preview');
  assert.equal(JSON.parse(newVK.calls[0].body).platform, 'vk');
  assert.equal(newVK.bridge, 1);

  const confirmed = client('telegram', {token:'issued-session',account_id:'signed-account',name:'Князь Алексей'});
  assert.equal((await confirmed.auth.registerConfirm('f'.repeat(24))).account_id, 'signed-account');
  assert.equal(confirmed.calls[0].url, '/api/auth/register/confirm');
  assert.equal(JSON.parse(confirmed.calls[0].body).reference, 'f'.repeat(24));
  await confirmed.auth.profile();
  assert.equal(confirmed.calls[1].headers.Authorization, 'Bearer issued-session');
  const cancelled = client('vk');
  await cancelled.auth.registerCancel('d'.repeat(24));
  assert.equal(cancelled.calls[0].url, '/api/auth/register/cancel');
  assert.equal(cancelled.calls[0].headers.Authorization, undefined);
  assert.equal(JSON.parse(cancelled.calls[0].body).reference, 'd'.repeat(24));
  await assert.rejects(() => confirmed.auth.registerConfirm('stale'), /Подтверждение устарело/);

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

assert.match(sharedHTML,/id="start-registration"/);
assert.match(sharedHTML,/id="character-name"/);
assert.match(sharedHTML,/id="registration-confirm"/);
assert.match(sharedJS,/PrestolAuth.registerPreview/);
assert.match(sharedJS,/PrestolAuth.registerConfirm/);
const rewards = fs.readFileSync(path.join(__dirname, '../webapp/components/rewards-ru.html'), 'utf8');
assert.match(sharedHTML,/data-tab="tab-rewards"/);
assert.match(sharedJS,/'rewards','raids','market','world'\].map/);
assert.match(sharedJS,/PrestolAuth.action/);
assert.match(sharedJS,/act\('claim_daily'\)/);
assert.match(sharedJS,/act\('buy_vip',\{plan_key:plan\}\)/);
assert.match(sharedJS,/p.daily_claimed_at/);
assert.match(sharedJS,/p.membership_expires_at/);
assert.match(rewards,/id="btn-daily"/);
assert.match(rewards,/id="btn-vip-2d"/);
assert.match(rewards,/id="btn-vip-7d"/);
assert.match(rewards,/id="btn-vip-28d"/);


const marketHTML = fs.readFileSync(path.join(__dirname, '../webapp/components/market-ru.html'), 'utf8');
assert.match(sharedHTML,/data-tab="tab-market"/);
assert.match(sharedJS,/PrestolAuth.market\(\)/);
assert.match(sharedJS,/act\('market_sell', \{item_type, price, currency\}\)/);
assert.match(sharedJS,/market_cancel/);
assert.match(sharedJS,/market_buy/);
assert.match(marketHTML,/id="market-listings"/);
assert.match(marketHTML,/id="btn-market-sell"/);
assert.match(marketHTML,/id="market-inventory"/);

const raids = fs.readFileSync(path.join(__dirname, '../webapp/components/raids-ru.html'), 'utf8');
assert.match(sharedHTML,/data-tab="tab-raids"/);
assert.match(sharedJS,/'raids','market','world'\].map/);
assert.match(sharedJS,/PrestolAuth.opponents\(cursor\)/);
assert.match(sharedJS,/PrestolAuth.battleHistory\(\)/);
assert.match(sharedJS,/act\('raid', \{target_account_id:target.account_id\}\)/);
assert.match(sharedJS,/renderRaidStatus\(\)/);
assert.match(raids,/id="raid-targets"/);
assert.match(raids,/id="raid-history"/);
assert.match(raids,/id="raid-report"/);
assert.match(raids,/id="btn-recharge-horn"/);

assert.match(raids,/id="btn-more-opponents"/);
assert.match(sharedJS,/nextOpponentCursor/);

assert.match(raids,/id="rank-gold"/);
assert.match(raids,/id="rank-army"/);
assert.match(raids,/id="rank-castle"/);
assert.match(sharedJS,/PrestolAuth.leaderboard\(mode\)/);
