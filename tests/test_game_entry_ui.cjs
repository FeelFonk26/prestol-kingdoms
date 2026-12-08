// Exercise the actual Mini App bootstrap with a minimal DOM and mocked API.
// No browser account, network, real player ID or database is involved.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, '../webapp/shared-game.html'), 'utf8');
const source = fs.readFileSync(path.join(__dirname, '../webapp/shared-game.js'), 'utf8');
const rewardsHtml = fs.readFileSync(path.join(__dirname, '../webapp/components/rewards-ru.html'), 'utf8');

function gameFixture({recognized = true, profileFailure = false, expiredAuth = false, platform = "telegram", photoUrl = null, claimedDaily = false, wheelCooldownMs = null, worldFailure = false} = {}) {
  let virtualNow = Date.now();
  class MockDate extends Date { static now() { return virtualNow; } }
  const tags = [...html.matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g), ...rewardsHtml.matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)];
  const elements = new Map(tags.map(match => [match[1], {
    id: match[1], hidden: /\bhidden(?:\s|>|=)/.test(match[0]),
    disabled: false, style: {}, dataset: {}, textContent: '',
    addEventListener: () => {}, replaceChildren: () => {},
    append: () => {}, classList: {toggle: () => {}},
    click() {
      if (this.disabled) return Promise.resolve();
      if (this.onclick) {
        const call = Promise.resolve(this.onclick());
        tasks.push(call);
        return call;
      }
    },
  }]));
  const listeners = {};
  const tasks = [];
  const intervals = [];
  const document = {
    getElementById: id => elements.get(id) || null,
    querySelectorAll: () => [],
    addEventListener: (name, fn) => {listeners[name] = fn;},
    hidden: false,
  };
  const p = {
    account_id: 'one-canonical-character',
    platform, platform_external_id: 4321,
    name: 'Князь',
    gold: 1530, diamonds: 25, is_vip: false,
    daily_claimed_at:claimedDaily ? new Date().toISOString() : null,
    wheel_last_free_spin_at: wheelCooldownMs === null ? null
      : new Date(virtualNow - (86400000 - wheelCooldownMs)).toISOString(),
    raid_horns: 3, connected_accounts: {telegram:true, vk:true},
    inventory: [], base: {
      hq_level: 1, collector_level: 1, wall_level: 1,
      wall_hp: 500, max_wall_hp: 500, defense_turret_level: 1,
      defense_power: 100, shield_until: null,
    },
    army: {infantry_count: 10, archer_count: 5, siege_count: 0, barracks_level: 1},
  };
  const calls = [];
  const closeCalls = [];
  const PrestolAuth = {
    status: async () => {
      if (expiredAuth) {
        const error = new Error('Telegram подписал данные больше суток назад');
        error.reason = 'telegram_launch_expired';
        throw error;
      }
      return {recognized, platform:'telegram', chat_url:'https://t.me/PrestolKingdomsBot'};
    },
    login: async () => {calls.push('login'); return p.account_id;},
    profile: async () => {
      calls.push('profile');
      if (profileFailure) throw new Error('API temporarily unreachable');
      return p;
    },
    market: async () => ({inventory: [],item_types:{},listings:[]}),
    world: async () => ({region:'eastern_europe', phase:'geographic_beta',
      kingdoms:[], provinces:[{id:'novgorod',name:'Великий Новгород',lat:58.521,lon:31.275,owner_kingdom_id:null}]}),
    opponents: async () => ({opponents:[],next_after:null}),
    leaderboard: async () => ({players:[]}),
    battleHistory: async () => ({battles:[]}),
    action: async (action) => {
      calls.push('action:' + action);
      if (action !== 'claim_daily') throw new Error('Unexpected game transaction');
      if (p.daily_claimed_at && Date.now() - Date.parse(p.daily_claimed_at) < 86400000)
        return {ok:false,message:'Награда будет доступна позже'};
      p.gold += 500;
      p.daily_claimed_at = new Date().toISOString();
      p.next_streak_day = 2;
      return {ok:true,message:'День 1: получено 500 золота',gold:p.gold,diamonds:p.diamonds};
    },
  };
  const fetch = async (url) => worldFailure && url === 'components/world-ru.html'
    ? {ok:false, text:async () => ''}
    : {ok:true, text:async () => '<section></section>'};
  vm.runInNewContext(source, {
    document, window: {confirm: () => true, Telegram: {WebApp: {close: () => closeCalls.push(true),
      initDataUnsafe: {user:{id:4321,photo_url:platform === 'telegram' ? photoUrl : null}}}},
      vkBridge: {send: async () => ({id:4321,photo_200:platform === 'vk' ? photoUrl : null})},
      PrestolWorldMap: {mount: result => result?.provinces?.length>0},
    }, PrestolAuth, fetch,
    setInterval: fn => {intervals.push(fn);}, Date: MockDate,
    crypto: {randomUUID:()=>'test-id'}, navigator:{}, URL,
    console,
  }, {filename:'shared-game.js'});
  return {
    calls, tasks, elements, closeCalls,
    advance(ms) { virtualNow += ms; for (const fn of intervals) fn(); },
    async open() {
      listeners.DOMContentLoaded();
      // Entry probe runs asynchronously and presses the hidden login button.
      await new Promise(resolve => setImmediate(resolve));
      await Promise.all(tasks);
    },
    get(id) {return elements.get(id);},
  };
}

(async () => {
  assert.match(html, /\[hidden\]\s*\{\s*display:\s*none\s*!important/);

  const loaded = gameFixture();
  await loaded.open();
  assert.deepEqual(loaded.calls, ['login', 'profile']);
  assert.equal(loaded.get('auth-panel').hidden, true,
    'The giant onboarding crown should disappear once logged in');
  assert.equal(loaded.get('game-toolbar').hidden, false);
  assert.equal(loaded.get('main-content').hidden, false);
  assert.equal(loaded.get('game-nav').hidden, false);
  assert.equal(loaded.get('game-status').textContent, '', 'Successful entry must not leave a persistent notice');
  assert.equal(loaded.get('connected-platforms').hidden, false);
  assert.equal(loaded.get('telegram-link-state').textContent, '✓ Привязан');
  assert.equal(loaded.get('vk-link-state').textContent, '✓ Привязан');
  loaded.get('profile-toggle').click();
  assert.equal(loaded.get('account-details').open, true);
  loaded.get('profile-toggle').click();
  assert.equal(loaded.get('account-details').open, false);
  assert.equal(loaded.get('create').hidden, true, 'No duplicate linking action');

  assert.equal(loaded.get('guide-overlay').hidden, true);
  loaded.get('quick-guide').click();
  assert.equal(loaded.get('guide-overlay').hidden, false, 'How to play opens a real modal');
  loaded.get('guide-continue').click();
  assert.equal(loaded.get('guide-overlay').hidden, true, 'The guide has a working CTA');
  loaded.get('quick-guide').click();
  loaded.get('guide-close').click();
  assert.equal(loaded.get('guide-overlay').hidden, true, 'Guide close button works');
  loaded.get('quick-wheel').click();
  assert.equal(loaded.get('wheel-overlay').hidden, false);
  loaded.get('wheel-close').click();
  assert.equal(loaded.get('wheel-overlay').hidden, true);
  assert.match(html, /id="free-badge"[^>]*>ИГРОК</);
  assert.match(html, /grid-template-columns:repeat\(6,minmax\(0,1fr\)\)/);
  assert.match(html, /data-tab="tab-world"/);
  assert.match(source, /PrestolWorldMap\?\.mount\?\.\(worldData\)/);
  assert.match(html, /\.wheel-controls\s*\.btn\s*\{[^}]*white-space:normal/);
  assert.match(html, /\.guide-scroll\s*\{[^}]*overflow-y:auto/);
  assert.match(html, /#game-status:not\(:empty\)\s*\{[^}]*top:calc\(8px/);
  assert.match(html, /#streak-claim:disabled\s*\{[^}]*background:#e9edf4/);

  const claimedStreak = gameFixture({claimedDaily:true});
  await claimedStreak.open();
  assert.equal(claimedStreak.get('quick-daily').disabled, false,
    'A claimed daily reward must not lock the seven-day calendar');
  claimedStreak.get('quick-daily').click();
  assert.equal(claimedStreak.get('streak-overlay').hidden, false);
  assert.equal(claimedStreak.get('streak-claim').disabled, true,
    'Only claiming is cooldown-gated, not viewing prizes');
  assert.match(claimedStreak.get('streak-status').textContent, /Награда уже получена.*через/);
  assert.equal(claimedStreak.get('streak-claim').textContent, '✓ Уже получено сегодня');
  await claimedStreak.get('streak-claim').click();
  assert.equal(claimedStreak.calls.includes('action:claim_daily'), false,
    'A disabled reward must not make an action request');
  claimedStreak.get('streak-close').click();
  claimedStreak.get('btn-daily').click();
  assert.equal(claimedStreak.get('streak-overlay').hidden, false,
    'The rewards tab and home bonus must open the same calendar');
  assert.equal(claimedStreak.get('btn-daily').disabled, false);

  loaded.get('quick-daily').click();
  assert.equal(loaded.get('streak-claim').disabled, false,
    'Unclaimed reward must be enabled');
  await loaded.get('streak-claim').click();
  assert.equal(loaded.calls.filter(value=>value==='action:claim_daily').length, 1);
  assert.equal(loaded.get('streak-claim').disabled, true,
    'Successful claim must immediately start the cooldown');
  assert.match(loaded.get('streak-status').textContent, /Награда уже получена/);
  await loaded.get('streak-claim').click();
  assert.equal(loaded.calls.filter(value=>value==='action:claim_daily').length, 1,
    'A second tap must not award another daily bonus');

  // Mini App wheel timer must tick once a second and never permit a
  // second FREE spin before the server's 24h cooldown has elapsed.
  const freeWheel = gameFixture();
  await freeWheel.open();
  freeWheel.get('quick-wheel').click();
  assert.equal(freeWheel.get('wheel-countdown'), undefined, 'No duplicate countdown above the button');
  assert.equal(freeWheel.get('wheel-free-label').textContent, 'Крутить бесплатно');
  assert.equal(freeWheel.get('wheel-free').disabled, false);
  const cooldownWheel = gameFixture({wheelCooldownMs: 30000});
  await cooldownWheel.open();
  cooldownWheel.get('quick-wheel').click();
  assert.equal(cooldownWheel.get('wheel-countdown'), undefined);
  assert.equal(cooldownWheel.get('wheel-free').disabled, true);
  assert.match(cooldownWheel.get('wheel-free-label').textContent, /Доступно через 00:00:30/);
  cooldownWheel.advance(1000);
  assert.match(cooldownWheel.get('wheel-free-label').textContent, /00:00:29/);
  cooldownWheel.advance(30000);
  assert.equal(cooldownWheel.get('wheel-free').disabled, false);
  assert.equal(cooldownWheel.get('wheel-free-label').textContent, 'Крутить бесплатно');

  const telegramPortrait = gameFixture({photoUrl:'https://cdn.example.com/avatar.jpg'});
  await telegramPortrait.open();
  assert.equal(telegramPortrait.get('user-avatar-img').src, 'https://cdn.example.com/avatar.jpg');
  assert.equal(telegramPortrait.get('user-avatar-img').style.display, 'block');
  const vkPortrait = gameFixture({platform:'vk',photoUrl:'https://vk.example.com/avatar.jpg'});
  await vkPortrait.open();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(vkPortrait.get('user-avatar-img').src, 'https://vk.example.com/avatar.jpg');


  const anonymous = gameFixture({recognized:false});
  await anonymous.open();
  assert.deepEqual(anonymous.calls, []);
  assert.equal(anonymous.get('auth-panel').hidden, false);
  assert.equal(anonymous.get('game-toolbar').hidden, true);
  assert.equal(anonymous.get('main-content').hidden, true);
  assert.equal(anonymous.get('chat-entry').hidden, false);

  const missingMap=gameFixture({worldFailure:true});
  await missingMap.open();
  assert.equal(missingMap.get('main-content').hidden,false,
    'Map outage must not block signed game launch');
  assert.match(missingMap.get('main-content').innerHTML,/Карта временно недоступна/);
  assert.equal(missingMap.get('auth-error').hidden,true,
    'Optional map errors are not authentication errors');

  const failedGame = gameFixture({profileFailure:true});
  await failedGame.open();
  assert.deepEqual(failedGame.calls, ['login', 'profile']);
  assert.equal(failedGame.get('auth-panel').hidden, false);
  assert.equal(failedGame.get('game-toolbar').hidden, true);
  assert.equal(failedGame.get('main-content').hidden, true);
  assert.equal(failedGame.get('auth-error').hidden, false);
  assert.match(failedGame.get('status').textContent, /API temporarily unreachable/);

  const stale = gameFixture({expiredAuth:true});
  await stale.open();
  assert.deepEqual(stale.calls, []);
  assert.equal(stale.get('auth-error').hidden, false);
  assert.equal(stale.get('retry-auth').hidden, true,
    'Repeating the same expired signed data cannot fix the login');
  assert.equal(stale.get('close-stale').hidden, false);
  assert.equal(stale.get('main-content').hidden, true);
  stale.get('close-stale').click();
  assert.equal(stale.closeCalls.length, 1, 'Use the native Telegram WebView close');
  assert.match(stale.get('status').textContent, /больше суток/);

  console.log('Mini App entry-to-kingdom UI tests passed.');
})().catch(error => {console.error(error); process.exitCode = 1;});
