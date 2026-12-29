const test=require("node:test"), assert=require("node:assert/strict");
const {AircraftOverlay,aircraftColor}=require("../aircraft_overlay.js");
function el(){return {checked:true,hidden:false,value:"",textContent:"",children:[],replaceChildren(...v){this.children=v}}}
global.document={createElement:()=>el()};
const ctx=new Proxy({}, {get(target,k){if(!(k in target))target[k]=()=>{};return target[k]}});
function fixture(){
 const opts=Object.fromEntries(["controls","toggle","labels","trails","status","selector","detail"].map(k=>[k,el()]));
 opts.redraw=()=>{};
 const overlay=new AircraftOverlay(opts);
 return {overlay,opts};
}
const row={id:"abcdef",callsign:"N123AB",lat:44,lon:-84,altitude:12000,track:90,speed:120,observed_at:100,source:"local"};
const data={enabled:true,now:101,max_age:120,aircraft:[row],sources:[{source:"local",state:"ready",interval:5}]};
test("altitude color bins distinguish ground and unknown",()=>{
 assert.equal(aircraftColor("ground"),"#94a3b8");
 assert.equal(aircraftColor(null),"#e5e7eb");
 assert.equal(aircraftColor(3000),"#facc15");
 assert.equal(aircraftColor(12000),"#fb923c");
 assert.equal(aircraftColor(25000),"#38bdf8");
 assert.equal(aircraftColor(35000),"#c084fc");
});
test("draw and pick aircraft; selector and details remain independent of weather stations",()=>{
 const {overlay,opts}=fixture();
 overlay.update(data);assert.equal(opts.controls.hidden,false);
 assert.match(opts.status.textContent,/1 positioned aircraft/);
 overlay.draw(ctx,{x:()=>100,y:()=>100},200,200,x=>x);
 assert.equal(overlay.points.length,1);
 assert.equal(overlay.pick(101,99),true);
 assert.equal(opts.selector.value,"abcdef");
 assert.match(opts.detail.textContent,/N123AB/);
 assert.match(opts.detail.textContent,/12,000 ft/);
 opts.toggle.checked=false;overlay.draw(ctx,{x:()=>100,y:()=>100},200,200,x=>x);
 assert.equal(overlay.points.length,0);assert.equal(overlay.pick(100,100),false);
});
test("duplicate samples do not grow trails, old aircraft expire, offline does not freeze data",()=>{
 const {overlay,opts}=fixture();
 overlay.update(data);overlay.update(data);
 assert.equal(overlay.history.get("abcdef").length,1);
 overlay.update({...data,now:110,aircraft:[{...row,observed_at:109}]});
 assert.equal(overlay.history.get("abcdef").length,2);
 overlay.update({...data,now:230});
 overlay.draw(ctx,{x:()=>100,y:()=>100},200,200,x=>x);
 assert.equal(overlay.points.length,0);
 overlay.update(data,false);assert.equal(overlay.history.size,0);assert.equal(opts.selector.children.length,0);
 overlay.update(data);assert.equal(opts.selector.children.length,2);
});
