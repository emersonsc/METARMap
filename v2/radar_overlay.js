"use strict";

/* The same geographic overlay is used by the local simulator and guest map.
 * All downloaded images are already reprojected by the server. */
class RadarOverlay {
 constructor({canvas,controls,toggle,opacity,loop,status,projection,fetchFrame,visible}){
  Object.assign(this,{canvas,controls,toggle,opacity,loop,status,projection,fetchFrame,visible});
  this.images=new Map();this.meta=null;this.pending=null;this.retryAt=0;this.started=performance.now();
  this.online=true;this.current=null;this.failed=false;
  toggle.onchange=()=>{this.started=performance.now();this.tick()};
  loop.onchange=()=>{this.started=performance.now();this.tick()};
  opacity.oninput=()=>this.draw();
  setInterval(()=>this.tick(),1000);
 }
 update(meta,online=true){
  this.online=online;
  if(meta?.generation!==this.meta?.generation){
   this.images.clear();this.pending=null;this.current=null;this.retryAt=0;this.failed=false;
   this.started=performance.now();
  }
  this.meta=meta;
  this.controls.hidden=!meta?.enabled;
  if(!meta?.enabled){this.current=null;this.draw();return}
  for(const key of this.images.keys())if(!meta.frames.includes(key))this.images.delete(key);
  this.tick();
 }
 async load(stamp){
  if(this.pending||performance.now()<this.retryAt)return;
  const generation=this.meta.generation,token={};this.pending=token;
  try{
   const url=await this.fetchFrame(generation,stamp);
   const img=new Image();
   await new Promise((resolve,reject)=>{
    const timeout=setTimeout(()=>{img.onload=img.onerror=null;reject(Error("Radar image timed out"))},10000);
    img.onload=()=>{clearTimeout(timeout);resolve()};
    img.onerror=()=>{clearTimeout(timeout);reject(Error("Radar image unavailable"))};
    img.src=url;
   });
   if(this.meta?.generation===generation&&this.meta.frames.includes(stamp)){
    this.images.set(stamp,img);this.failed=false;
   }
  }catch(e){
   if(this.pending===token){this.retryAt=performance.now()+10000;this.failed=true}
  }finally{
   if(this.pending===token)this.pending=null;
   this.tick(false);
  }
 }
 tick(allowLoad=true){
  if(document.hidden||!this.visible())return;
  if(!this.meta?.enabled||!this.toggle.checked){
   this.current=null;this.status.textContent="";this.draw();return;
  }
  const frames=this.meta.frames,latest=frames.at(-1);
  if(!latest){
   this.current=null;
   this.status.textContent=this.online?(this.meta.state==="loading"?"Loading radar…":"Radar unavailable"):"Radar connection lost";
   this.draw();return;
  }
  // Prioritize latest; retrieve history only when a visitor enables playback.
  if(allowLoad&&this.online){
   const missing=!this.images.has(latest)?latest:(this.loop.checked?frames.find(t=>!this.images.has(t)):undefined);
   if(missing!==undefined)this.load(missing);
  }
  const ready=frames.filter(t=>this.images.has(t));
  const playing=this.loop.checked&&ready.length===frames.length&&ready.length>1;
  const index=playing?Math.min(Math.floor((performance.now()-this.started)/1000)%(ready.length+1),ready.length-1):ready.length-1;
  this.current=ready[index]??null;
  const stale=Date.now()/1000-latest>=this.meta.stale_seconds;
  const issue=!this.online?" · connection lost":this.meta.state!=="ready"?" · update issue":this.failed?" · image request failed":"";
  const stamp=this.current===null?"Loading radar image…":new Date(this.current*1000).toISOString().replace("T"," ").slice(0,16)+" UTC";
  const message=stamp+(stale?" · STALE":"")+issue+
   (this.loop.checked&&!playing&&frames.length>1?" · loading history":"")+
   " · MSC GeoMet / ECCC · precipitation rate (rain scale); outside coverage is not clear weather";
  if(this.status.textContent!==message)this.status.textContent=message;
  this.draw();
 }
 draw(){
  const c=this.canvas,w=c.clientWidth,h=c.clientHeight;if(!w||!h)return;
  const ratio=Math.min(devicePixelRatio||1,2),width=Math.round(w*ratio),height=Math.round(h*ratio);
  if(c.width!==width||c.height!==height){c.width=width;c.height=height}
  const ctx=c.getContext("2d");ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);
  const img=this.images.get(this.current);
  if(!this.meta?.enabled||!this.toggle.checked||!img||!this.meta.bounds)return;
  const p=this.projection(w,h);if(!p)return;
  const [west,south,east,north]=this.meta.bounds;
  ctx.globalAlpha=Number(this.opacity.value)/100;ctx.imageSmoothingEnabled=false;
  for(const shift of [-360,0,360]){
   const x=p.x(west+shift),right=p.x(east+shift),y=p.y(north),bottom=p.y(south);
   if(right>=0&&x<=w&&bottom>=0&&y<=h)ctx.drawImage(img,x,y,right-x,bottom-y);
  }
  ctx.globalAlpha=1;
 }
}
if(typeof module!=="undefined")module.exports=RadarOverlay;
