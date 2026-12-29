"use strict";
// Actual received positions only; no extrapolation. Trails are short-lived in this browser.
const aircraftLabels={local:"Personal receiver",lol:"ADSB.lol",exchange:"ADS-B Exchange"};
function aircraftColor(altitude){
 if(altitude==="ground")return "#94a3b8";
 if(altitude==null)return "#e5e7eb";
 if(altitude<5000)return "#facc15";
 if(altitude<15000)return "#fb923c";
 if(altitude<30000)return "#38bdf8";
 return "#c084fc";
}
class AircraftOverlay{
 constructor({controls,toggle,labels,trails,status,selector,detail,redraw}){
  Object.assign(this,{controls,toggle,labels,trails,status,selector,detail,redraw});
  this.data=null;this.points=[];this.history=new Map();this.selected="";this.received=0;
  for(const el of [toggle,labels,trails])el.onchange=()=>{this.redraw();this.describe()};
  selector.onchange=()=>{this.selected=selector.value;this.describe();this.redraw()};
 }
 update(data,connected=true){
  this.data=connected&&data?.enabled?data:null;
  this.received=performance.now();
  this.controls.hidden=!data?.enabled;
  if(!this.data){
   this.points=[];this.history.clear();this.selected="";this.selector.replaceChildren();this.signature="";
   this.status.textContent=connected?"":"Aircraft data offline";this.detail.textContent="";return;
  }
  const now=data.now, list=data.aircraft||[], current=new Set(list.map(a=>a.id));
  for(const id of this.history.keys())if(!current.has(id))this.history.delete(id);
  for(const a of list){
   let track=this.history.get(a.id)||[];
   const last=track.at(-1);
   if(!last||a.observed_at>last.observed_at){
    track.push({lat:a.lat,lon:a.lon,observed_at:a.observed_at});
   }
   track=track.filter(p=>now-p.observed_at<=600).slice(-30);this.history.set(a.id,track);
  }
  if(!current.has(this.selected))this.selected="";
  const options=[["","Select aircraft…"],...list.map(a=>[a.id,(a.callsign||a.registration||a.id.toUpperCase())+" · "+a.id.toUpperCase()]).sort((a,b)=>a[1].localeCompare(b[1]))];
  const sig=JSON.stringify(options);
  if(sig!==this.signature){
   this.signature=sig;this.selector.replaceChildren(...options.map(([value,label])=>{
    const opt=document.createElement("option");opt.value=value;opt.textContent=label;return opt;
   }));
  }
  this.selector.value=this.selected;
  const status=data.sources.map(s=>aircraftLabels[s.source]+" "+s.state+(s.interval>=120?" (slow refresh)":"")).join(" · ");
  this.status.textContent=list.length+" positioned aircraft · "+status+" · Received positions only, not for navigation";
  this.describe();
 }
 describe(){
  const a=this.data?.aircraft.find(a=>a.id===this.selected);
  this.detail.textContent=a&&this.toggle.checked?[
   a.callsign||a.id.toUpperCase(), a.registration||null,a.aircraft_type||null,
   a.altitude==="ground"?"On ground":a.altitude==null?"Altitude unavailable":a.altitude.toLocaleString()+" ft",
   a.speed==null?null:a.speed+" kt",a.track==null?null:a.track+"° track",
   aircraftLabels[a.source],new Date(a.observed_at*1000).toISOString().slice(11,19)+" UTC position"
  ].filter(Boolean).join(" · "):"";
 }
 draw(ctx,p,w,h,wrapLon){
  this.points=[];
  if(!this.data||!this.toggle.checked||!p)return;
  const now=this.data.now+(performance.now()-this.received)/1000;
  const items=this.data.aircraft.filter(a=>now-a.observed_at<=this.data.max_age);
  for(const a of items){
   const x=p.x(wrapLon(a.lon)),y=p.y(a.lat);
   if(x<-15||x>w+15||y<-15||y>h+15)continue;
   this.points.push({a,x,y});
   const active=a.id===this.selected,color=aircraftColor(a.altitude);
   if(this.trails.checked){
    const history=this.history.get(a.id)||[];
    ctx.save();ctx.strokeStyle=color;ctx.globalAlpha=.55;ctx.lineWidth=1.4;ctx.beginPath();
    let previous=null;
    for(const t of history){
     const tx=p.x(wrapLon(t.lon)),ty=p.y(t.lat);
     if(previous&&Math.abs(tx-previous)<w/2)ctx.lineTo(tx,ty);else ctx.moveTo(tx,ty);
     previous=tx;
    }
    ctx.stroke();ctx.restore();
   }
   ctx.save();ctx.translate(x,y);
   if(active){ctx.strokeStyle="#fff";ctx.lineWidth=1.5;ctx.beginPath();ctx.arc(0,0,12,0,2*Math.PI);ctx.stroke()}
   ctx.fillStyle=color;ctx.strokeStyle="#111827";ctx.lineWidth=1.5;ctx.lineJoin="round";
   ctx.beginPath();
   if(a.track==null||a.altitude==="ground"){
    ctx.moveTo(0,-5);ctx.lineTo(5,0);ctx.lineTo(0,5);ctx.lineTo(-5,0);
   }else{
    ctx.rotate(a.track*Math.PI/180);
    // Nose points north at track=0. Wings and tail remain distinct from weather dots.
    ctx.moveTo(0,-9);ctx.lineTo(2,-3);ctx.lineTo(9,2);ctx.lineTo(9,4);ctx.lineTo(2,2);
    ctx.lineTo(2,6);ctx.lineTo(5,9);ctx.lineTo(0,7);ctx.lineTo(-5,9);ctx.lineTo(-2,6);
    ctx.lineTo(-2,2);ctx.lineTo(-9,4);ctx.lineTo(-9,2);ctx.lineTo(-2,-3);
   }
   ctx.closePath();ctx.fill();ctx.stroke();ctx.restore();
   if(active||this.labels.checked){
    const label=a.callsign||a.registration||a.id.toUpperCase();
    ctx.font="bold 10px system-ui";ctx.lineWidth=3;ctx.strokeStyle="#101820";ctx.strokeText(label,x+11,y-5);
    ctx.fillStyle=color;ctx.fillText(label,x+11,y-5);
   }
  }
 }
 pick(x,y){
  if(!this.toggle.checked||!this.data)return false;
  let best=null,dist=10;
  for(const point of this.points){const d=Math.hypot(point.x-x,point.y-y);if(d<dist){best=point;dist=d}}
  if(!best)return false;
  this.selected=best.a.id;this.selector.value=this.selected;this.describe();this.redraw();return true;
 }
}
if(typeof module!=="undefined")module.exports={AircraftOverlay,aircraftColor};
