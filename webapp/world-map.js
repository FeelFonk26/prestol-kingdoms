/* Read-only world-map beta: geographical coordinates, not game ownership. */
(function (root) {
  'use strict';
  const VIEW_WIDTH = 900;
  const VIEW_HEIGHT = 600;
  const BOUNDS = Object.freeze({west:19,east:61,south:43,north:66});
  const cities = Object.freeze([
    {id:'novgorod',name:'Великий Новгород',lon:31.275,lat:58.521,major:true},
    {id:'pskov',name:'Псков',lon:28.34,lat:57.82},
    {id:'smolensk',name:'Смоленск',lon:32.045,lat:54.782,major:true},
    {id:'polotsk',name:'Полоцк',lon:28.77,lat:55.485},
    {id:'tver',name:'Тверь',lon:35.9,lat:56.86},
    {id:'moscow',name:'Москва',lon:37.618,lat:55.752},
    {id:'vladimir',name:'Владимир',lon:40.406,lat:56.129,major:true},
    {id:'ryazan',name:'Рязань',lon:39.74,lat:54.62,major:true},
    {id:'chernigov',name:'Чернигов',lon:31.29,lat:51.498},
    {id:'kiev',name:'Киев',lon:30.523,lat:50.45,major:true},
  ]);
  const clamp = (value,min,max) => Math.min(max,Math.max(min,value));
  function project(lon,lat) {
    return {
      x:(lon-BOUNDS.west)/(BOUNDS.east-BOUNDS.west)*VIEW_WIDTH,
      y:(BOUNDS.north-lat)/(BOUNDS.north-BOUNDS.south)*VIEW_HEIGHT
    };
  }
  function panWithinBounds(x,y,scale) {
    return {
      x:clamp(x,VIEW_WIDTH*(1-scale),0),
      y:clamp(y,VIEW_HEIGHT*(1-scale),0)
    };
  }
  function createSvg(tag,attrs) {
    const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
    for(const [name,value] of Object.entries(attrs||{}))node.setAttribute(name,String(value));
    return node;
  }
  function mount(payload) {
    if(typeof document==='undefined')return false;
    // The map's territory and membership state always comes from the signed
    // canonical API. Static geography is never used as proof of ownership.
    const all=payload?.provinces;
    if(!Array.isArray(all) || !Array.isArray(payload.kingdoms) ||
       all.length===0 || all.length>50) return false;
    const ids=new Set();
    const major=new Set(['novgorod','smolensk','vladimir','ryazan','kiev']);
    const cities=all.map(p=>{
      if(!p || typeof p.id!=='string' || !/^[a-z0-9_-]{1,32}$/.test(p.id) ||
         ids.has(p.id) || typeof p.name!=='string' ||
         p.name.length<2 || p.name.length>96 ||
         typeof p.lon!=='number' || typeof p.lat!=='number' ||
         !Number.isFinite(p.lon) || !Number.isFinite(p.lat) ||
         p.lon<BOUNDS.west || p.lon>BOUNDS.east ||
         p.lat<BOUNDS.south || p.lat>BOUNDS.north) {
        throw new Error('Некорректные данные географии');
      }
      ids.add(p.id);
      return {...p,major:major.has(p.id)};
    });
    const kingdoms=new Map(payload.kingdoms.filter(k=>k &&
      typeof k.id==='string' && typeof k.name==='string' &&
      k.name.length>0 && k.name.length<=96).map(k=>[k.id,k.name]));
    const rootEl=document.getElementById('tab-world');
    if(!rootEl || rootEl.dataset.worldReady==='1')return false;
    const svg=document.getElementById('world-map');
    const stage=document.getElementById('world-map-stage');
    const layer=document.getElementById('world-city-layer');
    const list=document.getElementById('world-city-buttons');
    const label=document.getElementById('world-selected-name');
    const description=document.getElementById('world-selected-description');
    if(!svg||!stage||!layer||!list||!label||!description)return false;
    rootEl.dataset.worldReady='1';
    let scale=1,tx=0,ty=0;
    let selected=null;
    const marks=new Map(),buttons=new Map(),pointers=new Map();
    function paint() {
      const pan=panWithinBounds(tx,ty,scale);
      tx=pan.x;ty=pan.y;
      stage.setAttribute('transform',
        'translate('+tx.toFixed(2)+' '+ty.toFixed(2)+') scale('+scale.toFixed(3)+')');
    }
    function zoomAt(factor,centerX=VIEW_WIDTH/2,centerY=VIEW_HEIGHT/2){
      const next=clamp(scale*factor,1,3.2);
      tx=centerX-(centerX-tx)*(next/scale);
      ty=centerY-(centerY-ty)*(next/scale);
      scale=next;
      paint();
    }
    function selectCity(id){
      const city=cities.find(item=>item.id===id);
      if(!city)return false;
      selected=id;
      label.textContent=city.name;
      const owner=city.owner_kingdom_id && kingdoms.get(city.owner_kingdom_id);
      description.textContent=owner
        ? 'Государство: '+owner+'. Маршруты и военные действия пока не активны.'
        : 'Принадлежность ещё не определена. Захваты и походы пока недоступны.';
      marks.forEach((g,key)=>{
        g.classList.toggle('selected',key===id);
        g.setAttribute('aria-pressed',String(key===id));
      });
      buttons.forEach((b,key)=>b.setAttribute('aria-pressed',String(key===id)));
      return true;
    }
    for(const city of cities){
      const {x,y}=project(city.lon,city.lat);
      const mark=createSvg('g',{
        class:'world-city'+(city.major?' world-city-major':''),
        transform:'translate('+x.toFixed(1)+' '+y.toFixed(1)+')',
        role:'button',tabindex:'0','aria-label':'Показать город '+city.name,
        'aria-pressed':'false','data-world-city':city.id
      });
      mark.append(createSvg('circle',{r:city.major?11:8,class:'world-city-halo'}));
      mark.append(createSvg('circle',{r:city.major?5.5:4,class:'world-city-dot'}));
      if(city.major){
        const text=createSvg('text',{x:14,y:-12,class:'world-city-name'});
        text.textContent=city.name;
        mark.append(text);
      }
      mark.addEventListener('click',event=>{event.stopPropagation();selectCity(city.id);});
      mark.addEventListener('keydown',event=>{
        if(event.key==='Enter'||event.key===' '){event.preventDefault();selectCity(city.id);}
      });
      layer.append(mark);
      marks.set(city.id,mark);
      const button=document.createElement('button');
      button.type='button';
      button.className='world-town-button';
      button.textContent=city.name;
      button.setAttribute('aria-pressed','false');
      button.addEventListener('click',()=>{
        selectCity(city.id);
        const point=project(city.lon,city.lat);
        const next=Math.max(1.8,scale);
        tx=VIEW_WIDTH/2-point.x*next;ty=VIEW_HEIGHT/2-point.y*next;
        scale=next;paint();
      });
      list.append(button);buttons.set(city.id,button);
    }
    const inc=document.getElementById('world-zoom-in');
    const dec=document.getElementById('world-zoom-out');
    const reset=document.getElementById('world-reset');
    inc.addEventListener('click',()=>zoomAt(1.28));
    dec.addEventListener('click',()=>zoomAt(1/1.28));
    reset.addEventListener('click',()=>{scale=1;tx=0;ty=0;paint();});
    function toWorldDelta(event,deltaX,deltaY){
      const rect=svg.getBoundingClientRect();
      return {
        x:deltaX*VIEW_WIDTH/(rect.width||VIEW_WIDTH),
        y:deltaY*VIEW_HEIGHT/(rect.height||VIEW_HEIGHT)
      };
    }
    svg.addEventListener('wheel',event=>{
      event.preventDefault();
      const rect=svg.getBoundingClientRect();
      const pointX=(event.clientX-rect.left)*VIEW_WIDTH/(rect.width||VIEW_WIDTH);
      const pointY=(event.clientY-rect.top)*VIEW_HEIGHT/(rect.height||VIEW_HEIGHT);
      zoomAt(event.deltaY<0?1.12:1/1.12,pointX,pointY);
    },{passive:false});
    svg.addEventListener('pointerdown',event=>{
      if(event.target.closest?.('[data-world-city]'))return;
      pointers.set(event.pointerId,{x:event.clientX,y:event.clientY});
      svg.setPointerCapture?.(event.pointerId);
    });
    svg.addEventListener('pointermove',event=>{
      const previous=pointers.get(event.pointerId);
      if(!previous)return;
      if(pointers.size===1){
        const d=toWorldDelta(event,event.clientX-previous.x,event.clientY-previous.y);
        tx+=d.x;ty+=d.y;paint();
      }else if(pointers.size===2){
        const other=[...pointers.entries()].find(([id])=>id!==event.pointerId);
        if(other){
          const oldDistance=Math.hypot(previous.x-other[1].x,previous.y-other[1].y);
          const newDistance=Math.hypot(event.clientX-other[1].x,event.clientY-other[1].y);
          if(oldDistance>10)zoomAt(newDistance/oldDistance);
        }
      }
      pointers.set(event.pointerId,{x:event.clientX,y:event.clientY});
    });
    const release=event=>pointers.delete(event.pointerId);
    svg.addEventListener('pointerup',release);
    svg.addEventListener('pointercancel',release);
    svg.addEventListener('lostpointercapture',release);
    paint();
    return true;
  }
  const api=Object.freeze({mount,cities,project,panWithinBounds});
  if(typeof module!=='undefined'&&module.exports)module.exports=api;
  if(root)root.PrestolWorldMap=api;
})(typeof window==='undefined'?globalThis:window);
