"use strict";
// Browser-only optional map layers. No chart requests are made by the Pi.
const SECTIONAL_URL="https://tiles.arcgis.com/tiles/ssFJjBXIUyZDrSYZ/arcgis/rest/services/VFR_Sectional/MapServer/tile";
const MERCATOR_LIMIT=85.05112878;
// FAA's tile cache advertises resolutions 0–23, but its published
// minimum and maximum populated levels are 8 and 12. Requests for level
// 7 and below return 404. Allow downscaled level-8 tiles on regional views.
const SECTIONAL_MIN_LOD=8, SECTIONAL_MAX_LOD=12;
const SECTIONAL_TILE_BUDGET=256, SECTIONAL_CACHE_BUDGET=320;
function sectionalPlan(p,w,h){
 const px=p.scale*p.cos;
 if(!Number.isFinite(px)||px<=0||w<=0||h<=0)return [];
 const preferred=Math.max(SECTIONAL_MIN_LOD,Math.min(SECTIONAL_MAX_LOD,Math.round(Math.log2(px*360/256))));
 const west=-p.x(0)/px,east=(w-p.x(0))/px;
 const north=Math.min(MERCATOR_LIMIT,p.y(0)/p.scale),south=Math.max(-MERCATOR_LIMIT,(p.y(0)-h)/p.scale);
 if(south>=north)return [];
 for(let z=preferred;z>=SECTIONAL_MIN_LOD;z--){
  const n=2**z,ty=lat=>(1-Math.asinh(Math.tan(lat*Math.PI/180))/Math.PI)*n/2;
  const x0=Math.floor((west+180)*n/360),x1=Math.ceil((east+180)*n/360)-1;
  const y0=Math.max(0,Math.floor(ty(north))),y1=Math.min(n-1,Math.ceil(ty(south))-1);
  if((x1-x0+1)*(y1-y0+1)>SECTIONAL_TILE_BUDGET)continue;
  const plan=[];
  for(let y=y0;y<=y1;y++)for(let x=x0;x<=x1;x++){
   const wrapped=(x%n+n)%n,key=z+"/"+y+"/"+wrapped;
   plan.push({x,y,n,key,url:SECTIONAL_URL+"/"+key});
  }
  // Prioritize the tiles around the current center, then fill the edges.
  const cx=(x0+x1)/2,cy=(y0+y1)/2;
  plan.sort((a,b)=>((a.x-cx)**2+(a.y-cy)**2)-((b.x-cx)**2+(b.y-cy)**2));
  return plan;
 }
 return [];
}
function tileLatitude(y,n){return Math.atan(Math.sinh(Math.PI*(1-2*y/n)))*180/Math.PI}
function paintSectionalTile(ctx,img,t,p){
 const left=p.x(t.x*360/t.n-180),right=p.x((t.x+1)*360/t.n-180);
 // Reproject each narrow horizontal strip from Web Mercator to the map's
 // existing latitude-linear projection. Markers and radar retain alignment.
 const strips=32,iw=img.naturalWidth,ih=img.naturalHeight;
 for(let i=0;i<strips;i++){
  const top=p.y(tileLatitude(t.y+i/strips,t.n)),bottom=p.y(tileLatitude(t.y+(i+1)/strips,t.n));
  ctx.drawImage(img,0,i*ih/strips,iw,ih/strips,left,top,right-left,bottom-top+.2);
 }
}
class SectionalOverlay{
 constructor({canvas,select,status,projection,visible}){
  Object.assign(this,{canvas,select,status,projection,visible});
  this.cache=new Map();this.pending=0;this.plan=[];this.timer=null;this.paintQueued=false;
 }
 draw(){
  clearTimeout(this.timer);
  const w=this.canvas.clientWidth,h=this.canvas.clientHeight;
  this.plan=[];this.p=null;
  this.status.hidden=this.select.value!=="sectional";
  if(this.status.hidden||!this.visible()||!w||!h){
   this.canvas.getContext("2d").clearRect(0,0,this.canvas.width,this.canvas.height);return;
  }
  const p=this.projection(w,h);
  if(!p){this.status.textContent="FAA sectional · waiting for station locations";return}
  this.p=p;this.plan=sectionalPlan(p,w,h);
  const ratio=Math.min(2,window.devicePixelRatio||1);
  if(this.canvas.width!==Math.round(w*ratio)||this.canvas.height!==Math.round(h*ratio)){
   this.canvas.width=Math.round(w*ratio);this.canvas.height=Math.round(h*ratio);
  }
  this.canvas.getContext("2d").setTransform(ratio,0,0,ratio,0,0);
  this.paint();
  // Debounce pan and zoom. Bound simultaneous requests and retained images.
  this.timer=setTimeout(()=>this.pump(),180);
 }
 paint(){
  const ctx=this.canvas.getContext("2d");
  ctx.clearRect(0,0,this.canvas.clientWidth,this.canvas.clientHeight);
  if(!this.p||this.select.value!=="sectional"||!this.visible())return;
  let loaded=0,failed=0;
  for(const t of this.plan){
   const entry=this.cache.get(t.key);
   if(entry?.image){paintSectionalTile(ctx,entry.image,t,this.p);loaded++}
   else if(entry?.failed)failed++;
  }
  const total=this.plan.length;
  this.status.textContent="FAA sectional · "+(!total?"Zoom in for chart coverage":loaded===total?"Tiles loaded":failed===total?"Chart tiles unavailable; basic map shown":failed+loaded===total?loaded+"/"+total+" tiles loaded; basic map under missing tiles":"Loading "+loaded+"/"+total+" chart tiles…")+" · Coverage varies · Not for navigation";
 }
 queuePaint(){
  if(this.paintQueued)return;
  this.paintQueued=true;
  requestAnimationFrame(()=>{this.paintQueued=false;this.paint()});
 }
 pump(){
  if(!this.p||this.select.value!=="sectional"||!this.visible())return;
  for(const t of this.plan){
   if(this.pending>=6)break;
   const old=this.cache.get(t.key);
   if(old&&(old.image||old.pending||(old.failed&&Date.now()-old.failed<60000)))continue;
   const img=new Image();img.referrerPolicy="no-referrer";
   const entry={pending:true};this.cache.set(t.key,entry);this.pending++;
   const done=success=>{
    entry.pending=false;this.pending--;
    if(success)entry.image=img;else entry.failed=Date.now();
    const active=new Set(this.plan.map(tile=>tile.key));
    for(const [key,item] of this.cache){
     if(this.cache.size<=SECTIONAL_CACHE_BUDGET)break;
     if(!item.pending&&!active.has(key))this.cache.delete(key);
    }
    this.queuePaint();this.pump();
   };
   img.onload=()=>done(true);img.onerror=()=>done(false);img.src=t.url;
  }
 }
}
function windBarbSpec(wind,direction,category){
 if(category==="STALE"||category==="UNKNOWN"||wind==null||typeof wind!=="number"||!Number.isFinite(wind)||wind<0||wind>250)return null;
 const speed=Math.round(wind/5)*5;
 if(wind===0)return {calm:true};
 if(String(direction).toUpperCase()==="VRB")return {variable:true};
 if(direction==null||!/^\d{1,3}$/.test(String(direction)))return null;
 const degrees=Number(direction);if(degrees>360)return null;
 if(!speed)return {light:true,degrees};
 return {degrees,flags:Math.floor(speed/50),full:Math.floor(speed%50/10),half:speed%10===5};
}
function drawWindBarb(ctx,x,y,station){
 const s=windBarbSpec(station.wind,station.direction,station.category);if(!s)return;
 ctx.save();ctx.translate(x,y);ctx.lineCap="round";ctx.lineJoin="round";
 if(s.variable){
  ctx.font="bold 10px system-ui";ctx.textAlign="center";ctx.strokeStyle="#101820";ctx.lineWidth=3;ctx.strokeText("VRB",0,-10);ctx.fillStyle="#fff";ctx.fillText("VRB",0,-10);
 }else{
  ctx.beginPath();
  if(s.calm)ctx.arc(0,0,9,0,2*Math.PI);
  else{
   ctx.rotate(s.degrees*Math.PI/180);
   const length=Math.max(25,(s.flags||0)*8+(s.full||0)*4+(s.half?4:0)+10);
   ctx.moveTo(0,-5);ctx.lineTo(0,-length);
   let tip=-length;
   for(let i=0;i<(s.flags||0);i++){ctx.moveTo(0,tip);ctx.lineTo(10,tip+7);ctx.lineTo(0,tip+7);ctx.closePath();tip+=9}
   for(let i=0;i<(s.full||0);i++){ctx.moveTo(0,tip);ctx.lineTo(10,tip+4);tip+=4}
   if(s.half){if(!s.flags&&!s.full)tip+=4;ctx.moveTo(0,tip);ctx.lineTo(5,tip+2)}
  }
  ctx.strokeStyle="#101820";ctx.lineWidth=3.5;ctx.stroke();
  ctx.strokeStyle="#fff";ctx.lineWidth=1.25;ctx.stroke();
  if(s.flags){ctx.fillStyle="#fff";ctx.fill()}
 }
 ctx.restore();
}
if(typeof module!=="undefined")module.exports={sectionalPlan,tileLatitude,windBarbSpec,paintSectionalTile,SectionalOverlay};
