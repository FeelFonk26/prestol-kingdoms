// Server-authoritative integration client. No legacy database connector.
let state;
let busy = false;
let pending = null;
let signedIn = false;
let refreshing = false;
let needsRefresh = false;
let lastShieldMinute = null;
let issuedLinkCode = null;
let registrationRef = null;
let existingChoice = false;
let safeChatLink = false;
let nextOpponentCursor = null;
const el = id => document.getElementById(id);
let noticeTimer;
let lastDailyCountdownMinute=null;
let profileAvatarUrl = null;
let profileAvatarAccount = null;
let profileAvatarBlobUrl = null;
let dialogReturnFocus = null;

function safePhotoUrl(value) {
  if (typeof value !== 'string' || value.length > 2048) return null;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : null;
  } catch (_) { return null; }
}

function showDialog(id, trigger) {
  const dialog = el(id);
  if (!signedIn || !dialog) return;
  dialogReturnFocus = trigger || null;
  dialog.hidden = false;
  dialog.querySelector?.('button')?.focus?.();
}

function hideDialog(id) {
  if (id === 'wheel-overlay' && wheelAnimating) return;
  const dialog = el(id);
  if (!dialog) return;
  dialog.hidden = true;
  dialogReturnFocus?.focus?.();
  dialogReturnFocus = null;
}

async function loadProfileAvatar(platform, externalId, accountId) {
  let photo = null;
  if (platform === 'vk' && window.vkBridge?.send) {
    try {
      const vk = await window.vkBridge.send('VKWebAppGetUserInfo');
      if (Number.isSafeInteger(Number(externalId)) && Number(vk?.id) === Number(externalId)) {
        photo = safePhotoUrl(vk.photo_200 || vk.photo_max_orig || vk.photo_100);
      }
    } catch (_) { /* VK portrait permission is optional. */ }
  }
  if (!photo && platform === 'telegram') {
    const tg = window.Telegram?.WebApp?.initDataUnsafe?.user;
    if (tg && Number(tg.id) === Number(externalId))
      photo = safePhotoUrl(tg.photo_url);
  }
  if (!photo && typeof PrestolAuth.avatar === 'function') {
    try {
      const blob = await PrestolAuth.avatar();
      if (blob && typeof URL !== 'undefined' && URL.createObjectURL) {
        photo = URL.createObjectURL(blob);
        if (accountId !== profileAvatarAccount) {
          URL.revokeObjectURL?.(photo);
          return;
        }
        profileAvatarBlobUrl = photo;
      }
    } catch (_) { /* Portrait failures never prevent gameplay. */ }
  }
  if (accountId !== profileAvatarAccount) return;
  if (photo) {
    profileAvatarUrl = photo;
    if (state) { state.user.photo_url = photo; renderUserProfile(); }
  }
}

function celebrate() {
  if (typeof document.createElement !== 'function' || !document.body) return;
  if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
  const layer = document.createElement('div');
  layer.setAttribute('aria-hidden','true');
  layer.style.cssText='position:fixed;inset:0;pointer-events:none;z-index:10000;overflow:hidden';
  document.body.append(layer);
  for(let i=0;i<48;i++){
    const piece=document.createElement('span');
    piece.style.cssText='position:absolute;left:50%;top:30%;width:8px;height:12px;border-radius:2px;background:'+['#ffc83d','#57c785','#a78bfa','#60a5fa','#ff758f'][i%5];
    layer.append(piece);
    const angle=Math.random()*Math.PI*2, distance=80+Math.random()*180;
    piece.animate?.([{transform:'translate(0,0)',opacity:1},{transform:'translate('+Math.cos(angle)*distance+'px,'+(Math.sin(angle)*distance+180)+'px) rotate(540deg)',opacity:0}],{duration:900+Math.random()*500,fill:'forwards'});
  }
  setTimeout(()=>layer.remove(),1600);
}
function localizeActionMessage(message, action, ok) {
  const original = String(message || '');
  const missingGold = original.match(/Need\\s+([\\d,]+)\\s*(?:🪙\\s*)?(?:Gold Coins|gold coins|gold)\\s+to\\s+upgrade\\s+(?:HQ|Headquarters)/i);
  if (missingGold) return '❌ Для улучшения цитадели нужно ' + Number(missingGold[1].replace(/,/g, '')).toLocaleString('ru-RU') + ' золота.';
  if (action === 'upgrade_hq' && ok) return '🏰 Цитадель улучшена! Уровень крепости повышен.';
  if (action === 'claim_daily' && ok) return '🎁 Ежедневная награда получена!';
  if (action === 'claim_daily' && !ok && /already|claimed|24 hour|come back/i.test(original)) return '⏳ Награда уже получена. Возвращайся завтра!';
  return original;
}
function notice(message) {
  // Errors during sign-in remain visible on the entry screen, while actions
  // in the loaded kingdom use an always-visible status line above the game.
  const entry = el('status');
  const game = el('game-status');
  if (entry) entry.textContent = message;
  if (game) {
    game.textContent = message;
    if (typeof clearTimeout === 'function') clearTimeout(noticeTimer);
    if (message && typeof setTimeout === 'function') noticeTimer = setTimeout(() => { game.textContent = ''; }, 4200);
  }
}
function showKingdom(ready) {
  el('auth-panel').hidden = ready;
  el('game-toolbar').hidden = !ready;
  el('main-content').hidden = !ready;
  el('game-nav').hidden = !ready;
  if (el('quick-actions')) el('quick-actions').hidden = !ready;
  if (!ready) for (const id of ['guide-overlay','wheel-overlay','streak-overlay']) {
    if (el(id)) el(id).hidden = true;
  }
}
function renderUserProfile() {
  const nameEl = document.getElementById('user-name');
  if (nameEl) nameEl.innerText = state.user.name || 'Воин';

  const avatarInitial = document.getElementById('user-avatar');
  const avatarImg = document.getElementById('user-avatar-img');

  if (state.user.photo_url && avatarImg) {
    avatarImg.onerror = () => {
      if (avatarImg.src === state.user.photo_url) {
        avatarImg.style.display = 'none';
        if (avatarInitial) avatarInitial.style.display = 'flex';
      }
    };
    avatarImg.src = state.user.photo_url;
    avatarImg.style.display = 'block';
    if (avatarInitial) avatarInitial.style.display = 'none';
  } else if (avatarInitial) {
    avatarInitial.innerText = state.user.name ? state.user.name.charAt(0).toUpperCase() : '👑';
    avatarInitial.style.display = 'flex';
    if (avatarImg) avatarImg.style.display = 'none';
  }

  // VIP Badge vs FREE Badge
  const vipBadge = document.getElementById('vip-badge');
  const freeBadge = document.getElementById('free-badge');
  if (state.user.is_vip) {
    if (vipBadge) vipBadge.style.display = 'inline-flex';
    if (freeBadge) freeBadge.style.display = 'none';
  } else {
    if (vipBadge) vipBadge.style.display = 'none';
    if (freeBadge) freeBadge.style.display = 'inline-flex';
  }

  const rankEl = document.getElementById('empire-rank');
  if (rankEl) {
    rankEl.innerText = `Крепость • ур. ${state.base.hq_level}`;
  }

  // Live Currency Chips
  const goldVal = document.getElementById('gold-val');
  if (goldVal) goldVal.innerText = (state.user.gold || 0).toLocaleString('ru-RU');

  const diamondVal = document.getElementById('diamond-val');
  if (diamondVal) diamondVal.innerText = (state.user.diamonds || 0).toLocaleString('ru-RU');
}

// 9. RENDER CITADEL & FORTRESS (EXACT ELEMENT IDS)
function renderCitadel() {
  const hqPill = document.getElementById('hq-level-pill');
  if (hqPill) {
    hqPill.innerHTML = `<img src="assets/hq_palace.png" class="clay-badge-mini" alt="Цитадель" /> ЦИТАДЕЛЬ • УР. ${state.base.hq_level}`;
  }

  state.base.shield_active = Boolean(state.base.shield_until && state.base.shield_until > Date.now());
  if (state.base.shield_until) {
    const isStillActive = state.base.shield_until > Date.now();
    state.base.shield_active = isStillActive;
    if (!isStillActive) {
      state.base.shield_until = null;
    }
  }

  let shieldRemStr = '';
  if (state.base.shield_active && state.base.shield_until) {
    const diffMs = state.base.shield_until - Date.now();
    const hrs = Math.floor(diffMs / 3600000);
    const mins = Math.floor((diffMs % 3600000) / 60000);
    shieldRemStr = hrs > 0 ? `${hrs}ч ${mins}м` : `${mins}м`;
  }

  const shieldPill = document.getElementById('shield-status-pill');
  if (shieldPill) {
    if (state.base.shield_active) {
      shieldPill.innerHTML = `<img src="assets/shield.png" class="clay-badge-mini" alt="Щит" /> ЩИТ АКТИВЕН (${shieldRemStr || 'действует'})`;
      shieldPill.className = 'shield-status-pill shielded';
    } else {
      shieldPill.innerHTML = `<span class="exposed-beacon"></span> БЕЗ ЗАЩИТЫ`;
      shieldPill.className = 'shield-status-pill exposed';
    }
  }

  // Wall Integrity
  const wallHpStats = document.getElementById('wall-hp-stats');
  const wallPct = Math.min(100, Math.max(0, Math.round(((state.base.wall_hp || 0) / (state.base.max_wall_hp || 500)) * 100)));
  if (wallHpStats) {
    wallHpStats.innerText = `${(state.base.wall_hp || 0).toLocaleString('ru-RU')} / ${(state.base.max_wall_hp || 500).toLocaleString('ru-RU')} (${wallPct}%)`;
  }

  const wallThumb = document.getElementById('wall-hp-thumb');
  if (wallThumb) {
    wallThumb.style.width = `${wallPct}%`;
    if (wallPct < 30) wallThumb.style.background = '#ef4444';
    else if (wallPct < 70) wallThumb.style.background = '#f59e0b';
    else wallThumb.style.background = 'linear-gradient(90deg, #10b981, #34d399)';
  }

  // Gold Mine
  const mineLvl = document.getElementById('mine-level-num');
  if (mineLvl) mineLvl.innerText = state.base.collector_level;

  const mineSpeed = document.getElementById('mine-speed-num');
  if (mineSpeed) {
    let rate = state.base.collector_level * 5;
    if (state.user.is_vip) rate = Math.floor(rate * 1.5);
    mineSpeed.innerText = rate;
  }

  // Mine Upgrade Cost
  const costMineUp = document.getElementById('cost-mine-up');
  if (costMineUp) costMineUp.innerText = (state.base.collector_level * 1000).toLocaleString('ru-RU');

  // Headquarters (HQ) Card
  const cardHqLvl = document.getElementById('card-hq-lvl');
  if (cardHqLvl) cardHqLvl.innerText = state.base.hq_level;

  const costHqUp = document.getElementById('cost-hq-up');
  if (costHqUp) costHqUp.innerText = (state.base.hq_level * 1500).toLocaleString('ru-RU');

  // Wall Card
  const cardWallLvl = document.getElementById('card-wall-lvl');
  if (cardWallLvl) cardWallLvl.innerText = state.base.wall_level;

  const costWallUp = document.getElementById('cost-wall-up');
  if (costWallUp) costWallUp.innerText = (state.base.wall_level * 1000).toLocaleString('ru-RU');

  // Wall Repair Status
  const repairLabel = document.getElementById('repair-btn-label');
  const repairTag = document.getElementById('repair-cost-tag');
  const costRepair = document.getElementById('cost-wall-repair');
  const btnRepair = document.getElementById('btn-repair-wall');
  const missingHp = Math.max(0, state.base.max_wall_hp - state.base.wall_hp);

  if (missingHp === 0) {
    if (repairLabel) repairLabel.innerText = 'Стена цела на 100% ✓';
    if (repairTag) repairTag.style.display = 'none';
    if (btnRepair) {
      btnRepair.style.borderColor = 'rgba(16, 185, 129, 0.4)';
      btnRepair.style.color = '#34d399';
    }
  } else {
    const repairCost = Math.floor(missingHp * 0.5);
    if (repairLabel) repairLabel.innerText = 'Починить';
    if (repairTag) repairTag.style.display = 'inline-flex';
    if (costRepair) costRepair.innerText = repairCost.toLocaleString('ru-RU');
    if (btnRepair) {
      btnRepair.style.borderColor = 'rgba(251, 191, 36, 0.3)';
      btnRepair.style.color = '#fbbf24';
    }
  }

  // Turret Card
  const cardTurretLvl = document.getElementById('card-turret-lvl');
  if (cardTurretLvl) cardTurretLvl.innerText = state.base.turret_level;

  const statTurretPwr = document.getElementById('stat-turret-pwr');
  if (statTurretPwr) statTurretPwr.innerText = state.base.defense_power;

  const costTurretUp = document.getElementById('cost-turret-up');
  if (costTurretUp) costTurretUp.innerText = (state.base.turret_level * 1200).toLocaleString('ru-RU');

  // Divine Shield Button
  const btnShield = document.getElementById('btn-activate-shield');
  if (btnShield) {
    if (state.base.shield_active) {
      btnShield.innerHTML = `<img src="assets/shield.png" class="clay-diamond-micro" alt="Щит" /> Щит активен (${shieldRemStr || 'действует'})`;
      btnShield.disabled = true;
    } else {
      btnShield.innerHTML = '10 <img src="assets/diamond.png" class="clay-diamond-micro" alt="Алмаз" /> Активировать щит';
      btnShield.disabled = false;
    }
  }

  // Citadel Vulnerability & Threat Radar Alert
  const threatBox = document.getElementById('citadel-threat-box');
  const threatIcon = document.getElementById('threat-icon');
  const threatLabel = document.getElementById('threat-label');
  const threatDesc = document.getElementById('threat-desc');
  const threatAtRisk = document.getElementById('threat-at-risk');

  if (threatBox) {
    if (state.base.shield_active) {
      threatBox.className = 'citadel-threat-alert shielded-safe';
      if (threatIcon) threatIcon.innerText = '🛡️';
      if (threatLabel) threatLabel.innerText = `УГРОЗА: ПОД ЗАЩИТОЙ (${shieldRemStr || 'активен'})`;
      if (threatDesc) {
        threatDesc.innerHTML = `Защитный щит активен (осталось ${shieldRemStr}). <strong>0 🪙 под угрозой</strong>. Соперники не могут напасть на цитадель!`;
      }
    } else {
      const atRisk = Math.floor((state.user.gold || 0) * 0.70);
      threatBox.className = 'citadel-threat-alert';
      if (threatIcon) threatIcon.innerText = '⚠️';
      if (threatLabel) threatLabel.innerText = 'УГРОЗА: КРЕПОСТЬ БЕЗ ЗАЩИТЫ';
      if (threatDesc) {
        threatDesc.innerHTML = `Враги могут забрать до <strong id="threat-at-risk">${atRisk.toLocaleString('ru-RU')} 🪙</strong>. Как минимум 30% золота останется у тебя. Активируй щит (10 💎) или укрепи стены!`;
      }
      if (threatAtRisk) {
        threatAtRisk.innerText = `${atRisk.toLocaleString('ru-RU')} 🪙`;
      }
    }
  }
}

// 10. RENDER ARMY & BARRACKS (EXACT ELEMENT IDS)
function renderArmy() {
  const totalTroops = (state.army.infantry || 0) + (state.army.archers || 0) + (state.army.siege || 0);
  const totalPower = ((state.army.infantry || 0) * 5) + ((state.army.archers || 0) * 12) + ((state.army.siege || 0) * 50);

  const totalTroopsEl = document.getElementById('total-troops-num');
  if (totalTroopsEl) totalTroopsEl.innerText = totalTroops.toLocaleString('ru-RU');

  const totalPowerEl = document.getElementById('total-power-num');
  if (totalPowerEl) totalPowerEl.innerText = totalPower.toLocaleString('ru-RU');

  const barracksLvlEl = document.getElementById('barracks-lvl-num');
  if (barracksLvlEl) barracksLvlEl.innerText = `Ур. ${state.army.barracks_level}`;

  const maxCap = state.army.barracks_level * 150;
  const capPct = Math.min(100, Math.max(0, Math.round((totalTroops / maxCap) * 100)));
  const capacityMeter = document.getElementById('capacity-meter');
  if (capacityMeter) capacityMeter.innerText = `${totalTroops.toLocaleString('ru-RU')} / ${maxCap.toLocaleString('ru-RU')} (${capPct}%)`;

  const capThumb = document.getElementById('capacity-bar-thumb');
  if (capThumb) {
    capThumb.style.width = `${capPct}%`;
    if (capPct >= 95) capThumb.style.background = '#ef4444';
    else if (capPct >= 75) capThumb.style.background = '#f59e0b';
    else capThumb.style.background = 'linear-gradient(90deg, #6366f1, #8b5cf6)';
  }

  const ownedInf = document.getElementById('owned-infantry');
  if (ownedInf) ownedInf.innerText = (state.army.infantry || 0).toLocaleString('ru-RU');

  const ownedArch = document.getElementById('owned-archers');
  if (ownedArch) ownedArch.innerText = (state.army.archers || 0).toLocaleString('ru-RU');

  const ownedSiege = document.getElementById('owned-siege');
  if (ownedSiege) ownedSiege.innerText = (state.army.siege || 0).toLocaleString('ru-RU');

  const nextCap = document.getElementById('next-barracks-limit');
  if (nextCap) nextCap.innerText = ((state.army.barracks_level + 1) * 150).toLocaleString('ru-RU');

  const costBarracks = document.getElementById('cost-barracks-up');
  if (costBarracks) costBarracks.innerText = (state.army.barracks_level * 2000).toLocaleString('ru-RU');
}



const wheelPrizes = [
  ['1 000 🪙','#1e293b'],['10 💎','#0369a1'],['50 ⚔️','#b45309'],['10 🏹','#1e293b'],
  ['5 000 🪙','#d97706'],['2 🛡️','#0284c7'],['25 💎','#1e293b'],['Щит 12 ч','#059669']
];
let wheelRotation = 0;
let wheelAnimating = false;
function drawFortuneWheel() {
  const canvas = el('wheel-canvas');
  const ctx = canvas?.getContext?.('2d');
  if (!ctx) return;
  const c=300, radius=286, arc=Math.PI/4;
  ctx.clearRect(0,0,600,600);
  wheelPrizes.forEach(([label,bg],i)=>{
    const start=-Math.PI/2-arc/2+i*arc;
    ctx.beginPath();ctx.moveTo(c,c);ctx.arc(c,c,radius,start,start+arc);ctx.closePath();
    ctx.fillStyle=bg;ctx.fill();ctx.strokeStyle='#fbbf24';ctx.lineWidth=3;ctx.stroke();
    const angle = start + arc/2;
    ctx.save();ctx.translate(c,c);ctx.rotate(angle);
    // Sectors on the left must not render their labels upside down.
    const leftSide = Math.cos(angle) < 0;
    if (leftSide) ctx.rotate(Math.PI);
    ctx.fillStyle='#fff';ctx.font='bold 24px sans-serif';ctx.textAlign='center';
    ctx.fillText(label,leftSide ? -185 : 185,8);ctx.restore();
  });
  ctx.beginPath();ctx.arc(c,c,radius,0,2*Math.PI);ctx.strokeStyle='#e8a727';ctx.lineWidth=15;ctx.stroke();
  ctx.beginPath();ctx.arc(c,c,35,0,2*Math.PI);ctx.fillStyle='#ffcf4b';ctx.fill();
}
function formatWheelCountdown(milliseconds) {
  const seconds=Math.max(0,Math.ceil(milliseconds/1000));
  const hours=Math.floor(seconds/3600);
  const minutes=Math.floor(seconds%3600/60);
  const rest=seconds%60;
  return [hours,minutes,rest].map(value=>String(value).padStart(2,'0')).join(':');
}
function renderWheel() {
  if(!state)return;
  // The timestamp comes from the server. The clock only counts down locally;
  // the server rechecks the 24-hour eligibility before awarding any prize.
  const last=state.user.wheelLastFreeSpinAt;
  const remaining=Number.isFinite(last) ? Math.max(0,last+86400000-Date.now()) : 0;
  const available=remaining<=0;
  const status=el('quick-wheel-status');
  if(status)status.textContent=available?'Бесплатный шанс':'Бесплатно через '+formatWheelCountdown(remaining);
  const label=el('wheel-free-label');
  if(label)label.textContent=available?'Крутить бесплатно':'Доступно через '+formatWheelCountdown(remaining);
  if(el('wheel-free'))el('wheel-free').disabled=!available||busy||wheelAnimating;
  if(el('wheel-paid'))el('wheel-paid').disabled=state.user.diamonds<5||busy||wheelAnimating;
}
async function spinFortuneWheel(paid) {
  if(busy||refreshing||needsRefresh||wheelAnimating||!state)return;
  if(pending&&pending.key!==JSON.stringify(['spin_wheel',{paid}])){notice('Сначала повтори предыдущую операцию.');return;}
  busy=true;wheelAnimating=true;
  pending||={key:JSON.stringify(['spin_wheel',{paid}]),id:crypto.randomUUID()};
  renderWheel();
  const resultLabel=el('wheel-result');
  if(resultLabel)resultLabel.textContent='Сервер выбирает приз…';
  try{
    const result=await PrestolAuth.action('spin_wheel',{paid},pending.id);
    pending=null;
    if(!result.ok){
      if(resultLabel)resultLabel.textContent=result.message;
      notice(result.message);
      await refresh();
      return;
    }
    if(!Number.isInteger(result.prize_index)||result.prize_index<0||result.prize_index>=8)
      throw new Error('Сервер вернул некорректный приз. Проверь баланс.');
    needsRefresh=true;
    const canvas=el('wheel-canvas');
    const current=((wheelRotation%360)+360)%360;
    const target=(360-result.prize_index*45)%360;
    const offset=(target-current+360)%360;
    wheelRotation+=360*6+offset;
    if(canvas)canvas.style.transform='rotate('+wheelRotation+'deg)';
    if(resultLabel)resultLabel.textContent='🎡 Колесо вращается…';
    await new Promise(resolve=>setTimeout(resolve,4300));
    if(resultLabel)resultLabel.textContent='🏆 '+result.message;
    celebrate();
    await refresh();
    needsRefresh=false;
  }catch(error){
    if(error.status>=400&&error.status<500&&error.status!==408&&error.status!==429)pending=null;
    if(resultLabel)resultLabel.textContent='Не удалось подтвердить вращение: '+error.message;
    notice('Проверь результат перед повторной попыткой: '+error.message);
    if(needsRefresh){try{await refresh();needsRefresh=false;}catch(_error){}}
  }finally{busy=false;wheelAnimating=false;renderWheel();}
}

function formatDailyCountdown(milliseconds) {
  const totalMinutes=Math.max(1,Math.ceil(milliseconds/60000));
  const hours=Math.floor(totalMinutes/60);
  const minutes=totalMinutes%60;
  return hours+' ч '+minutes+' мин';
}

function renderStreak() {
  if(!state)return;
  const elapsed=state.user.dailyClaimedAt?Date.now()-state.user.dailyClaimedAt:Infinity;
  const day=elapsed>48*3600000?1:(state.user.nextStreakDay||1);
  const rewards=[[500,0],[1000,2],[2500,5],[5000,10],[10000,15],[20000,25],[50000,50]];
  const grid=el('streak-grid');
  if(grid && typeof document.createElement === 'function'){
    grid.replaceChildren();
    rewards.forEach(([gold,diamonds],i)=>{
      const card=document.createElement('div');
      card.className='streak-day'+(i+1===day?' active':'');
      card.textContent='День '+(i+1);
      const details=document.createElement('strong');
      details.textContent=gold.toLocaleString('ru-RU')+' 🪙'+(diamonds?' + '+diamonds+' 💎':'')+(i===6?' + 🛡️':'');
      card.append(details);grid.append(card);
    });
  }
  const remainingMs=Math.max(0,86400000-elapsed);
  const ready=remainingMs===0;
  const status=el('streak-status');
  if(status) status.textContent=ready
    ? '🎁 День '+day+' доступен. Забирай награду!'
    : '✓ Награда уже получена. Следующий бонус (день '+day+') через '+formatDailyCountdown(remainingMs)+'.';
  const claim=el('streak-claim');
  if(claim){
    claim.disabled=!ready||busy||needsRefresh;
    claim.textContent=ready?'🎁 Забрать награду':'✓ Уже получено сегодня';
  }
}
function renderRewards() {
  if (!state) return;
  const daily = el('daily-status');
  const button = el('btn-daily');
  const claimed = state.user.dailyClaimedAt;
  const readyAt = claimed ? claimed + 86400000 : 0;
  const ready = Date.now() >= readyAt;
  if (daily) daily.textContent = ready
    ? '🎁 Бонус доступен. Посмотри семь дней наград.'
    : '✓ Бонус дня уже получен. Следующий через '+formatDailyCountdown(readyAt-Date.now())+'.';
  const quick = el('quick-daily');
  if (quick) quick.disabled = false; // Viewing the calendar must work even while claiming or cooling down.
  const quickStatus = el('quick-daily-status');
  if (quickStatus) quickStatus.textContent = ready ? 'День '+(state.user.nextStreakDay||1) : 'Уже получено';
  if (button) button.disabled = false; // Opens the same calendar as the home-screen bonus.
  renderWheel();
  renderStreak();
  const vip = el('vip-status');
  if (vip) {
    const end = state.user.vipExpiresAt;
    vip.textContent = state.user.is_vip
      ? '👑 VIP активен' + (end ? ' до ' + new Date(end).toLocaleString('ru-RU') : '')
      : 'Обычный игрок · подписка необязательна';
  }
}

function renderInventory(items) {
  const list = el('inventory-items');
  const empty = el('inventory-empty');
  if (!list || !empty) return;
  const names = new Map([
    ['SHIELD', 'Щит на 12 часов'],
    ['TROOP_CRATE', 'Ящик с войсками'],
    ['WALL_REPAIR', 'Укрепление стены'],
    ['RESOURCE_PACK', 'Сундук с золотом']
  ]);
  list.replaceChildren();
  list.hidden = items.length === 0;
  empty.hidden = items.length > 0;
  for (const item of items) {
    const row = document.createElement('li');
    row.textContent = (names.get(item.type) || 'Игровой предмет') + ' · доступно: ' + item.available;
    if (item.reserved) row.textContent += ' · на рынке: ' + item.reserved;
    list.append(row);
  }
}

const localizedItems = {SHIELD:'🛡️ Защита крепости на 12 часов',TROOP_CRATE:'📦 Сундук с войсками (100–250 воинов)',WALL_REPAIR:'🧱 Укрепление стены (+500 прочности)',RESOURCE_PACK:'💰 Сундук сокровищ (+25 000 золота)'};
const itemLabel = type => localizedItems[type] || 'Игровой предмет';
let marketRefreshing = false;
function renderMarket(market) {
  const listings = el('market-listings');
  const inventory = el('market-inventory');
  const selector = el('market-type');
  if (!listings || !inventory || !selector) return;
  const itemTypes = market.item_types || {};
  const oldSelection = selector.value;
  selector.replaceChildren();
  for (const [type, name] of Object.entries(itemTypes)) {
    const option = document.createElement('option');
    option.value = type;
    option.textContent = itemLabel(type);
    selector.append(option);
  }
  if (Object.hasOwn(itemTypes, oldSelection)) selector.value = oldSelection;
  selector.disabled = Object.keys(itemTypes).length === 0;
  el('btn-market-sell').disabled = selector.disabled;

  inventory.replaceChildren();
  if (!market.inventory.length) {
    const empty = document.createElement('li');
    empty.textContent = 'Предметов пока нет.';
    inventory.append(empty);
  }
  for (const item of market.inventory) {
    const entry = document.createElement('li');
    entry.textContent = itemLabel(item.type) +
      ' · свободно: ' + item.available + ' · на продаже: ' + item.reserved;
    inventory.append(entry);
  }

  listings.replaceChildren();
  if (!market.listings.length) {
    const empty = document.createElement('p');
    empty.textContent = 'Сейчас подтверждённых объявлений нет.';
    listings.append(empty);
  }
  for (const item of market.listings) {
    if (!Number.isInteger(item.id) || item.id <= 0) continue;
    const row = document.createElement('div');
    row.className = 'infra-row-card';
    row.style.marginTop = '10px';
    row.style.padding = '12px';
    const info = document.createElement('p');
    const price = Number(item.price).toLocaleString('ru-RU');
    info.textContent = itemLabel(item.type) +
      ' · ' + price + (item.currency === 'DIAMOND' ? ' 💎' : ' 🪙') +
      ' · продавец: ' + item.seller_name;
    const control = document.createElement('button');
    control.type = 'button';
    control.className = 'btn btn-secondary';
    control.textContent = item.mine ? '↩️ Снять с продажи' : '🛒 Купить';
    control.onclick = () => {
      if (busy || needsRefresh) return;
      const question = item.mine
        ? 'Отменить продажу? Предмет вернётся в доступный инвентарь.'
        : 'Купить предмет за ' + price + (item.currency === 'DIAMOND' ? ' алмазов?' : ' золота?');
      if (window.confirm(question)) {
        act(item.mine ? 'market_cancel' : 'market_buy', {listing_id:item.id});
      }
    };
    row.append(info, control);
    listings.append(row);
  }
  el('market-status').textContent = 'Подтверждённых объявлений: ' + market.listings.length;
}
async function refreshMarket() {
  if (!signedIn || !state || marketRefreshing) return;
  marketRefreshing = true;
  try {
    const result = await PrestolAuth.market();
    renderMarket(result);
  } finally {
    marketRefreshing = false;
  }
}

function renderRaidStatus() {
  if (!state) return;
  const horns = el('raid-horns-status');
  const charge = el('btn-recharge-horn');
  if (horns) horns.textContent = '📯 Боевые рога: ' + state.user.raidHorns + ' / 3';
  if (charge) charge.disabled = state.user.raidHorns >= 3 || state.user.diamonds < 3 || busy;
}

async function refreshRanking(mode = 'gold') {
  const container = el('rankings');
  if (!container) return;
  const result = await PrestolAuth.leaderboard(mode);
  container.replaceChildren();
  for (const player of result.players) {
    const row = document.createElement('p');
    const suffix = mode === 'gold' ? ' 🪙' : mode === 'castle' ? ' ур.' : ' ⚔️ силы';
    row.textContent = player.rank + '. ' + player.name
      + ' — ' + player.score.toLocaleString('ru-RU') + suffix;
    container.append(row);
  }
  if (!result.players.length) container.textContent = 'Пока нет зарегистрированных королевств.';
}

async function refreshRaids(cursor = null) {
  const targets = el('raid-targets');
  const history = el('raid-history');
  if (!targets || !history || !state) return;
  // Use textContent and native buttons: other users' names are untrusted data.
  const [opponents, battles] = await Promise.all([
    PrestolAuth.opponents(cursor), PrestolAuth.battleHistory()
  ]);
  nextOpponentCursor = opponents.next_after || null;
  const nextButton = el("btn-more-opponents");
  if(nextButton) nextButton.hidden = !nextOpponentCursor;
  targets.replaceChildren();
  for (const target of opponents.opponents) {
    const row = document.createElement('div');
    row.className = 'infra-row-card';
    const label = document.createElement('p');
    label.textContent = '🏰 ' + target.name + ' · крепость ур. ' + target.castle_level
      + (target.shielded ? ' · щит активен 🛡️' : '');
    const button = document.createElement('button');
    button.className = 'btn btn-secondary';
    button.type = 'button';
    button.textContent = '⚔️ Напасть (1 📯)';
    button.disabled = Boolean(target.shielded) || state.user.raidHorns < 1;
    button.onclick = () => {
      if (window.confirm('Атаковать крепость «' + target.name
          + '»? Будет потрачен 1 боевой рог.')) {
        act('raid', {target_account_id:target.account_id});
      }
    };
    row.append(label, button);
    targets.append(row);
  }
  if (!opponents.opponents.length) targets.textContent = 'Пока нет доступных королевств.';
  history.replaceChildren();
  for (const battle of battles.battles) {
    const row = document.createElement('p');
    row.textContent = (battle.victory ? '🏆' : '🛡️')
      + ' ' + battle.attacker + ' → ' + battle.defender
      + ' · золото: ' + battle.gold_transferred
      + ' · ' + new Date(battle.occurred_at).toLocaleString('ru-RU');
    history.append(row);
  }
  if (!battles.battles.length) history.textContent = 'История сражений пока пуста.';
}

async function refresh() {
  const p = await PrestolAuth.profile();
  state = {connectedAccounts:p.connected_accounts || {}, user:{name:p.name,gold:p.gold,diamonds:p.diamonds,is_vip:p.is_vip,
      dailyClaimedAt:p.daily_claimed_at?Date.parse(p.daily_claimed_at):null,
      nextStreakDay:p.next_streak_day||1,
      wheelLastFreeSpinAt:p.wheel_last_free_spin_at?Date.parse(p.wheel_last_free_spin_at):null,
      raidHorns: Number.isInteger(p.raid_horns) ? p.raid_horns : 0,
      vipExpiresAt:p.membership_expires_at?Date.parse(p.membership_expires_at):null,
      photo_url:profileAvatarUrl},
    base:{...p.base,turret_level:p.base.defense_turret_level,shield_until:Date.parse(p.shield_until)||null,last_collected:Date.parse(p.last_collected_at)||null},
    army:{...p.army,infantry:p.army.infantry_count,archers:p.army.archer_count,siege:p.army.siege_count}};
  const linked = state.connectedAccounts;
  const linkedLabel = el('connected-platforms');
  if (linkedLabel) {
    linkedLabel.hidden = false;
    for (const platform of ['telegram','vk']) {
      const label = el(platform + '-link-state');
      if (label) {
        label.textContent = linked[platform] ? '✓ Привязан' : 'Не привязан';
        label.classList.toggle('linked', Boolean(linked[platform]));
      }
    }
  }
  const linkButton = el('create');
  if (linkButton) {
    linkButton.hidden = Boolean(linked.telegram && linked.vk);
    linkButton.disabled = Boolean(linked.telegram && linked.vk);
    linkButton.textContent = p.platform === 'vk' ? '🔗 Привязать Telegram' : '🔗 Привязать ВКонтакте';
  }
  renderUserProfile(); renderCitadel(); renderArmy(); renderRewards(); renderRaidStatus();
  renderInventory(p.inventory || []);
  tick();
  if (profileAvatarAccount !== p.account_id) {
    profileAvatarAccount = p.account_id;
    if (profileAvatarBlobUrl && typeof URL !== 'undefined') URL.revokeObjectURL?.(profileAvatarBlobUrl);
    profileAvatarBlobUrl = null;
    profileAvatarUrl = null;
    loadProfileAvatar(p.platform, p.platform_external_id, p.account_id)
      .catch(() => {}); // A missing platform photo is not a login failure.
  }
}
async function act(action,args={}) {
  if(busy || refreshing || needsRefresh || !state) return;
  if(pending && JSON.stringify([action,args]) !== pending.key) {
    notice('Сначала повторите предыдущую операцию.'); return;
  }
  busy=true;
  pending ||= {key:JSON.stringify([action,args]),id:crypto.randomUUID()};
  try {
    const result=await PrestolAuth.action(action,args,pending.id);
    pending=null;
    needsRefresh=true;
    notice((result.ok ? '✓ ' : '✕ ') + localizeActionMessage(result.message, action, result.ok));
    if (result.ok && /^(upgrade_|claim_daily|collect_mine|spin_wheel)/.test(action)) celebrate();
    if(action === "raid" && el("raid-report")) el("raid-report").textContent = result.message;
    try {
      await refresh();
      needsRefresh=false;
      if(action === 'raid' || action === 'recharge_horn') {
        try { await refreshRaids(); }
        catch (error) { notice('Битва сохранена, но список соперников пока недоступен.'); }
      }
    } catch (syncError) {
      notice(localizeActionMessage(result.message, action, result.ok)+' — действие обработано, но данные пока не обновились. Новые покупки временно заблокированы.');
    }
    if (action.startsWith('market_')) {
      try { await refreshMarket(); }
      catch (error) { notice('Операция обработана, но рынок не обновился: ' + error.message); }
    }
  } catch(e) {
    if(e.status >= 400 && e.status < 500 && e.status !== 408 && e.status !== 429) pending=null;
    notice('Не удалось завершить запрос: '+e.message);
  }
  finally {busy=false;renderRewards();renderRaidStatus();}
}
window.recruitTroops=(troop_type,amount)=>act('train_troops',{troop_type,amount});

// Signed registration is explicit in either Mini App or bot; the status probe
// never creates a player. VK and Telegram render exactly the same game.
let checkingAccess=false;
async function checkAccess(){
  if(checkingAccess||busy)return;
  checkingAccess=true;
  el('retry-auth').disabled=true;
  el('retry-auth').hidden=false;
  el('close-stale').hidden=true;
  try {
    const identity=await PrestolAuth.status();
    if(identity.recognized){
      el('auth-error').hidden=true;
      el('chat-entry').hidden=true;
      el('login').hidden=false;
      notice('Возвращаемся в твоё королевство…');
      el('login').click();
      return;
    }
    el('login').hidden=true;
    el('auth-error').hidden=true;
    el('chat-entry').hidden=false;
    const isVK=identity.platform==='vk';
    el('chat-guidance').textContent=isVK
      ? 'Открой сообщения сообщества «ПРЕСТОЛ» во ВКонтакте, нажми «Начать» и выбери создание или привязку.'
      : 'Открой @PrestolKingdomsBot в Telegram, отправь /start и выбери создание или привязку.';
    const link=el('chat-link');
    const url=identity.chat_url;
    // Keep the link restricted to trusted chat URL schemes and hosts.
    const safe=isVK ? /^https:\/\/vk\.me\/club[1-9][0-9]*$/.test(url||'')
                    : /^https:\/\/t\.me\/[A-Za-z0-9_]{5,32}$/.test(url||'');
    safeChatLink = safe;
    link.hidden=!safe || !existingChoice;
    el('chat-guidance').hidden=!existingChoice;
    if(safe){
      link.href=url;
      link.textContent=isVK?'📲 Открыть сообщения ВКонтакте':'📲 Открыть Telegram-бота';
    }
    notice('Создай персонажа здесь или привяжи существующего героя.');
  }catch(error){
    // A rejected launch is NOT evidence that the player is new. Never offer
    // duplicate-character creation when a signed platform launch fails.
    el('login').hidden=true;
    el('chat-entry').hidden=true;
    el('auth-error').hidden=false;
    el('chat-link').hidden=true;
    safeChatLink=false;
    const expired = error?.reason === 'telegram_launch_expired';
    el('retry-auth').hidden=expired;
    el('close-stale').hidden=!expired;
    notice(error.message);
  }finally{
    checkingAccess=false;
    el('retry-auth').disabled=false;
  }
}
document.addEventListener('DOMContentLoaded',()=>{
  drawFortuneWheel();
  const wheelButton=el('quick-wheel');
  if(wheelButton)wheelButton.onclick=()=>{showDialog('wheel-overlay',wheelButton);renderWheel();};
  if(el('wheel-close'))el('wheel-close').onclick=()=>hideDialog('wheel-overlay');
  if(el('wheel-free'))el('wheel-free').onclick=()=>spinFortuneWheel(false);
  if(el('wheel-paid'))el('wheel-paid').onclick=()=>spinFortuneWheel(true);
  const quickDaily = el('quick-daily');
  if (quickDaily) quickDaily.onclick = () => {showDialog('streak-overlay',quickDaily);renderStreak();};
  if(el('streak-close'))el('streak-close').onclick=()=>hideDialog('streak-overlay');
  if(el('streak-claim'))el('streak-claim').onclick=()=>act('claim_daily');
  const quickGuide = el('quick-guide');
  if (quickGuide) quickGuide.onclick = () => showDialog('guide-overlay',quickGuide);
  if(el('guide-close'))el('guide-close').onclick=()=>hideDialog('guide-overlay');
  if(el('guide-continue'))el('guide-continue').onclick=()=>hideDialog('guide-overlay');
  for (const id of ['wheel-overlay','streak-overlay','guide-overlay']) {
    el(id)?.addEventListener?.('click', event => {
      if (event.target === el(id)) hideDialog(id);
    });
  }
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    for (const id of ['guide-overlay','streak-overlay','wheel-overlay']) {
      if (el(id) && !el(id).hidden) { hideDialog(id); break; }
    }
  });
  const profileToggle = el('profile-toggle');
  if (profileToggle) profileToggle.onclick = () => {
    const details = el('account-details');
    if (!details || !signedIn) return;
    details.open = !details.open;
    profileToggle.setAttribute?.('aria-expanded', String(details.open));
    if (details.open) details.scrollIntoView?.({block:'nearest'});
  };
  el('login').onclick=async()=>{
    if(busy)return;
    busy=true;
    try {
      if(!signedIn){await PrestolAuth.login(); signedIn=true;}
      const parts=await Promise.all(['citadel','barracks','rewards','raids','market','world'].map(async name=>{
        try {
          const r=await fetch('components/'+name+'-ru.html');
          if(!r.ok)throw new Error('Не удалось загрузить интерфейс');
          return await r.text();
        } catch(error) {
          // A missing map cannot block the working shared player economy.
          if(name==='world')return '<section id="tab-world" class="tab-pane"><p>Карта временно недоступна. Остальная игра работает.</p></section>';
          throw error;
        }
      }));
      el('main-content').innerHTML=parts.join('');
      for(const [id,action] of Object.entries({'collect-mine':'collect_mine','upgrade-mine':'upgrade_mine','upgrade-hq':'upgrade_hq','repair-wall':'repair_wall','upgrade-wall':'upgrade_wall','upgrade-turret':'upgrade_turret','activate-shield':'activate_shield','upgrade-barracks':'upgrade_barracks'})){
        const button=el('btn-'+id);if(button)button.onclick=()=>act(action);
      }
      const dailyButton = el('btn-daily');
      if(dailyButton) dailyButton.onclick=()=>{
        showDialog('streak-overlay',dailyButton);
        renderStreak();
      };
      for(const [id,plan,cost] of [['btn-vip-2d','2d',100],['btn-vip-7d','7d',300],['btn-vip-28d','28d',1000]]){
        const button=el(id);
        if(button)button.onclick=()=>{
          if(window.confirm('Подтвердить покупку VIP за '+cost+' игровых алмазов?'))
            act('buy_vip',{plan_key:plan});
        };
      }
      const marketRefreshButton = el('btn-market-refresh');
      if (marketRefreshButton) marketRefreshButton.onclick = async () => {
        if (busy || marketRefreshing) return;
        marketRefreshButton.disabled = true;
        try { await refreshMarket(); }
        catch (error) { notice('Не удалось обновить рынок: ' + error.message); }
        finally { marketRefreshButton.disabled = false; }
      };
      const marketSellButton = el('btn-market-sell');
      if (marketSellButton) marketSellButton.onclick = () => {
        if (busy || needsRefresh) return;
        const item_type = el('market-type').value;
        const currency = el('market-currency').value;
        const raw = el('market-price').value.trim();
        const price = Number(raw);
        if (!/^[0-9]+$/.test(raw) || !Number.isSafeInteger(price) || price < 1 || price > 1000000000) {
          notice('Введите целую цену от 1 до 1 000 000 000.'); return;
        }
        const name = el('market-type').selectedOptions[0]?.textContent || item_type;
        if (window.confirm('Выставить «' + name + '» за ' +
                           price.toLocaleString('ru-RU') +
                           (currency === 'DIAMOND' ? ' алмазов?' : ' золота?'))) {
          act('market_sell', {item_type, price, currency});
        }
      };
      const rechargeButton = el('btn-recharge-horn');
      if(rechargeButton) rechargeButton.onclick = () => {
        if(window.confirm('Восстановить 1 боевой рог за 3 игровых алмаза?'))
          act('recharge_horn');
      };
      const moreButton = el('btn-more-opponents');
      if(moreButton) moreButton.onclick = async () => {
        if(!nextOpponentCursor || busy) return;
        moreButton.disabled = true;
        try { await refreshRaids(nextOpponentCursor); }
        catch(e) { notice('Не удалось загрузить следующую страницу рейдов.'); }
        finally { moreButton.disabled = false; }
      };
      for(const [id,mode] of [['rank-gold','gold'],['rank-army','army'],['rank-castle','castle']]){
        const button=el(id);
        if(button) button.onclick=async()=>{
          if(busy)return;
          button.disabled=true;
          try { await refreshRanking(mode); }
          catch(error){notice('Не удалось получить рейтинг: '+error.message);}
          finally { button.disabled=false; }
        };
      }
      const reloadButton = el('btn-reload-opponents');
      if(reloadButton) reloadButton.onclick = async () => {
        reloadButton.disabled = true;
        try { await refreshRaids(); }
        catch(e) { notice('Не удалось загрузить соперников: ' + e.message); }
        finally { reloadButton.disabled = false; }
      };
      await refresh();
      // Authenticated map state is fetched only with the current canonical
      // account's bearer token. Map outages never prevent normal gameplay.
      try {
        if(typeof PrestolAuth.world !== 'function')throw new Error('Нет API карты');
        const worldData=await PrestolAuth.world();
        if(!window.PrestolWorldMap?.mount?.(worldData))
          throw new Error('Карта не загрузилась');
      } catch(_) {
        const world=el('tab-world');
        if(world)world.textContent='Карта временно недоступна. Остальная игра работает.';
      }
      notice('');
      try { await Promise.all([refreshRaids(), refreshRanking(), refreshMarket()]); }
      catch(e) { notice('Королевство открыто, но рынок, рейтинг или рейды пока недоступны.'); }
      el('login').hidden=true;
      el('chat-entry').hidden=true;
      el('auth-error').hidden=true;
      el('create').hidden=Boolean(state.connectedAccounts.telegram && state.connectedAccounts.vk);
      el('create').disabled=Boolean(state.connectedAccounts.telegram && state.connectedAccounts.vk);
      showKingdom(true);

    }catch(e){
      // A valid login followed by an API/game-loading error is not an invalid
      // platform signature. Reopen the retryable entry screen, never show a
      // partially initialized kingdom or send the player to create a duplicate.
      showKingdom(false);
      el('login').hidden=false;
      el('chat-entry').hidden=true;
      el('auth-error').hidden=false;
      notice(e.message);
    }
    finally{busy=false;}
  };
  // Both signed Mini Apps can create characters; never on mere launch.
  el('start-registration').onclick=()=>{
    existingChoice=false;
    registrationRef=null;
    el('entry-choices').hidden=true;
    el('registration-form').hidden=false;
    el('registration-confirm').hidden=true;
    el('registration-confirm-text').hidden=true;
    el('chat-guidance').hidden=true;
    el('chat-link').hidden=true;
    notice('Введи имя персонажа. Стартовые ресурсы появятся только после подтверждения.');
  };
  el('existing-character').onclick=()=>{
    existingChoice=true;
    el('chat-guidance').hidden=false;
    el('chat-link').hidden=!safeChatLink;
    notice('Открой исходный бот для привязки. Не создавай второго героя.');
  };
  el('registration-cancel').onclick=async()=>{
    if(busy)return;
    const ref=registrationRef;
    registrationRef=null;
    if(ref){
      try{await PrestolAuth.registerCancel(ref);}
      catch(e){notice(e.message);return;}
    }
    el('registration-form').hidden=true;
    el('entry-choices').hidden=false;
    el('registration-confirm').hidden=true;
    el('registration-confirm-text').hidden=true;
    notice('Регистрация отменена, персонаж не создан.');
  };
  el('character-name').addEventListener('input',()=>{
    registrationRef=null;
    el('registration-confirm').hidden=true;
    el('registration-confirm-text').hidden=true;
  });
  el('registration-preview').onclick=async()=>{
    if(busy)return;
    busy=true;
    el('registration-preview').disabled=true;
    try {
      const proposed=await PrestolAuth.registerPreview(el('character-name').value);
      registrationRef=proposed.reference;
      el('registration-confirm-text').textContent='👑 Создать героя «'+proposed.name+'»? Это новый персонаж, не перенос старого прогресса.';
      el('registration-confirm-text').hidden=false;
      el('registration-confirm').hidden=false;
      notice('Подтверди создание или измени имя.');
    }catch(e){registrationRef=null;notice(e.message);}
    finally{busy=false;el('registration-preview').disabled=false;}
  };
  el('registration-confirm').onclick=async()=>{
    if(busy||!registrationRef)return;
    busy=true;
    el('registration-confirm').disabled=true;
    try{
      const created=await PrestolAuth.registerConfirm(registrationRef);
      registrationRef=null;
      signedIn=true;
      el('registration-form').hidden=true;
      notice('👑 Герой '+created.name+' создан. Добро пожаловать!');
    }catch(e){notice(e.message);busy=false;el('registration-confirm').disabled=false;return;}
    busy=false;
    el('registration-confirm').disabled=false;
    el('login').click();
  };
  el('retry-auth').onclick=checkAccess;
  el('close-stale').onclick=()=>{
    // Telegram cannot refresh signed initData inside an existing WebView.
    // Explicitly close it; reopening from the bot can provide a new launch.
    if (typeof window.Telegram?.WebApp?.close === 'function') {
      window.Telegram.WebApp.close();
    } else {
      notice('Закрой окно крестиком наверху и открой игру заново из бота.');
    }
  };
  el('retry-entry').onclick=checkAccess;
  checkAccess();
  el('create').onclick=async()=>{
    try {
      const result = await PrestolAuth.createLink();
      issuedLinkCode = result.link_token;
      if(result.target_platform==='telegram') {
        const url=result.chat_url || 'https://t.me/PrestolKingdomsBot?start=bind_'+encodeURIComponent(issuedLinkCode);
        if(!/^https:\/\/t\.me\/[A-Za-z0-9_]{5,32}\?start=bind_[A-Za-z0-9_-]{43}$/.test(url))
          throw new Error('Некорректная ссылка на Telegram');
        el('open-link').href=url;
        el('open-link').hidden=false;
        el('link-code').hidden=true;
        el('copy-link').hidden=true;
        notice('Нажми «Подтвердить в Telegram». Ссылка одноразовая и действует 5 минут.');
      } else {
        const vkUrl=result.chat_url;
        const direct=typeof vkUrl==='string' && /^https:\/\/vk\.me\/club[1-9][0-9]*\?ref=bind_[A-Za-z0-9_-]{43}$/.test(vkUrl);
        el('open-link').hidden=!direct;
        if(direct){
          el('open-link').href=vkUrl;
          el('open-link').textContent='📲 Открыть сообщения ВКонтакте';
        }
        el('link-code').hidden=false;
        el('link-code').textContent=issuedLinkCode;
        el('copy-link').hidden=false;
        notice(direct
          ? 'Открой сообщения ВК, нажми «Начать» и подтверди героя. Если запрос не появился — отправь код вручную.'
          : 'Отправь код в личные сообщения сообщества ВК, затем подтверди персонажа. Код действует 5 минут.');
      }
    } catch (error) { notice(error.message); }
  };
  el('copy-link').onclick=async()=>{
    if(!issuedLinkCode)return;
    try {
      await navigator.clipboard.writeText(issuedLinkCode);
      notice('Код скопирован. Отправь его в личные сообщения сообщества ВК.');
    } catch (_) {
      notice('Автокопирование недоступно. Выдели код выше и скопируй вручную.');
    }
  };
  document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{
    document.querySelectorAll('.tab-pane').forEach(p=>p.classList.toggle('active',p.id===b.dataset.tab));
    document.querySelectorAll('[data-tab]').forEach(p=>p.classList.toggle('active',p===b));
    if (b.dataset.tab === 'tab-market' && !busy) {
      refreshMarket().catch(error => notice('Не удалось получить рынок: ' + error.message));
    }
  });
});

function tick(){
  if(!state)return;
  // Lightweight one-second UI update; does not redraw the wheel or request
  // state from the API on every tick.
  if(el('wheel-overlay') && !el('wheel-overlay').hidden)renderWheel();
  const minutes=state.base.last_collected ? Math.max(0,Math.min(480,Math.floor((Date.now()-state.base.last_collected)/60000))) : 0;
  const amount=Math.floor(minutes*5*state.base.collector_level*(state.user.is_vip?1.5:1));
  if(el('mine-accumulated-num'))el('mine-accumulated-num').textContent=amount.toLocaleString('ru-RU');
  if(el('btn-collect-mine'))el('btn-collect-mine').disabled=minutes<5 && !pending;
  // Update the countdown while the kingdom stays open. Server decides eligibility.
  const countdownMinute=Math.floor(Date.now()/60000);
  if(countdownMinute!==lastDailyCountdownMinute){
    lastDailyCountdownMinute=countdownMinute;
    renderRewards();
  }
  // Repaint the full fortress only when the shield's displayed minute changes.
  // The original once-per-second repaint replaced image elements unnecessarily.
  const shieldMinute = state.base.shield_until && state.base.shield_until > Date.now()
    ? Math.ceil((state.base.shield_until - Date.now()) / 60000) : 0;
  if (shieldMinute !== lastShieldMinute) {
    lastShieldMinute = shieldMinute;
    renderCitadel();
  }
}
async function syncVisible(){
  if(!state||busy||refreshing||document.hidden)return;
  refreshing=true;
  try{await refresh();needsRefresh=false;}catch(e){notice('Синхронизация недоступна: '+e.message);}
  finally{refreshing=false;}
}
setInterval(tick,1000);
setInterval(syncVisible,25000);
document.addEventListener('visibilitychange',syncVisible);
