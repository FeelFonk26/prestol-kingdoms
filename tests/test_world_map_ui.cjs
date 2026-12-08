/* Real world-map code under a tiny DOM stub; no platform or credentials. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const World=require('../webapp/world-map.js');
const html=fs.readFileSync(path.join(__dirname,'../webapp/shared-game.html'),'utf8');
const component=fs.readFileSync(path.join(__dirname,'../webapp/components/world-ru.html'),'utf8');
const css=fs.readFileSync(path.join(__dirname,'../webapp/world-map.css'),'utf8');
const source=fs.readFileSync(path.join(__dirname,'../webapp/shared-game.js'),'utf8');

assert.match(html,/data-tab="tab-world"/);
assert.match(html,/src="world-map.js"/);
assert.match(html,/href="world-map.css"/);
assert.match(source,/\['citadel','barracks','rewards','raids','market','world'\]/);
assert.match(source,/PrestolWorldMap\?\.mount/);
assert.match(component,/id="world-map-stage"/);
assert.match(component,/id="world-city-layer"/);
assert.match(component,/Границы государств/);
assert.match(css,/#world-map\{[^}]*touch-action:none/);
assert.ok(World.cities.length >= 8);
assert.equal(new Set(World.cities.map(city=>city.id)).size,World.cities.length);
for(const city of World.cities){
  const pos=World.project(city.lon,city.lat);
  assert.ok(pos.x>0&&pos.x<900);
  assert.ok(pos.y>0&&pos.y<600);
  assert.match(city.name,/^[А-ЯЁ]/);
}
assert.deepEqual(World.panWithinBounds(50,-800,2),{x:0,y:-600});
assert.deepEqual(World.panWithinBounds(-800,100,2),{x:-800,y:0});

function element(name,id){
  const o={
    id,name,attrs:{},events:{},children:[],dataset:{},textContent:'',
    setAttribute(k,v){this.attrs[k]=String(v);},
    getAttribute(k){return this.attrs[k];},
    addEventListener(event,fn){this.events[event]=fn;},
    append(...items){this.children.push(...items);},
    getBoundingClientRect(){return {width:450,height:300,left:0,top:0};},
    classList:{toggle(){return false;}},
    setPointerCapture(){},
  };
  return o;
}
const names=['tab-world','world-map','world-map-stage','world-city-layer',
  'world-city-buttons','world-selected-name','world-selected-description',
  'world-zoom-in','world-zoom-out','world-reset'];
const elements=new Map(names.map(id=>[id,element('div',id)]));
const oldDoc=global.document;
global.document={
  getElementById:id=>elements.get(id)||null,
  createElementNS:(_ns,tag)=>element(tag),
  createElement:tag=>element(tag),
};
const serverWorld={
  region:'eastern_europe',phase:'geographic_beta',
  kingdoms:[],
  provinces:World.cities.map(city=>({
    id:city.id,name:city.name,lat:city.lat,lon:city.lon,owner_kingdom_id:null
  })),
};
try{
  assert.equal(World.mount(serverWorld),true,'First server-fed mount must wire up the world map');
  assert.equal(World.mount(serverWorld),false,'Repeated boot cannot bind duplicate handlers');
  const list=elements.get('world-city-buttons');
  assert.equal(list.children.length,World.cities.length);
  const marker=elements.get('world-city-layer').children[0];
  assert.equal(marker.attrs['aria-pressed'],'false');
  list.children[0].events.click();
  assert.equal(elements.get('world-selected-name').textContent,World.cities[0].name);
  assert.equal(marker.attrs['aria-pressed'],'true');
  assert.equal(list.children[0].attrs['aria-pressed'],'true');
  assert.match(elements.get('world-selected-description').textContent,/Принадлежность ещё не определена/);
  const stage=elements.get('world-map-stage');
  assert.match(stage.attrs.transform,/scale\(1\.800\)/);
  elements.get('world-zoom-in').events.click();
  assert.match(stage.attrs.transform,/scale\(2\.304\)/);
  elements.get('world-reset').events.click();
  assert.equal(stage.attrs.transform,'translate(0.00 0.00) scale(1.000)');
  elements.get('world-zoom-in').events.click();
  const svg=elements.get('world-map');
  svg.events.pointerdown({pointerId:5,clientX:100,clientY:100,
    target:{closest:()=>null}});
  svg.events.pointermove({pointerId:5,clientX:85,clientY:78});
  assert.notEqual(stage.attrs.transform,'translate(0.00 0.00) scale(1.280)');
  svg.events.pointerup({pointerId:5});
  elements.get('world-reset').events.click();
  assert.equal(stage.attrs.transform,'translate(0.00 0.00) scale(1.000)');
}finally{
  global.document=oldDoc;
}
console.log('Interactive world map geometry and controls passed.');
