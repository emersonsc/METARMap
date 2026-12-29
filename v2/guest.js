"use strict";
const $=id=>document.getElementById(id);
const labels={VFR:"VFR",MVFR:"MVFR",IFR:"IFR",LIFR:"LIFR",PARTIAL:"Partial",STALE:"Stale",UNKNOWN:"No data"};
const categories=Object.keys(labels);
const rgb=c=>"rgb("+c.join(",")+")";
const wrap=(lon,around)=>around+((lon-around+180)%360+360)%360-180;
const base=$("base"),overlay=$("markers"),bctx=base.getContext("2d"),ctx=overlay.getContext("2d");
let state=null,geometry=null,basemapFailed=false,connected=false,selected="",filter="",syncTime=0,prevFrame=-1,forceFrame=true,zoom=1,centerLat=0,centerLon=0,bounds=null,points=[],drag=null,fitKey="";
const radarOverlay=new RadarOverlay({canvas:$("radarLayer"),controls:$("radarControls"),toggle:$("radarShow"),
 opacity:$("radarOpacity"),loop:$("radarLoop"),status:$("radarStatus"),projection:(w,h)=>bounds?projection(w,h):null,
 fetchFrame:async(generation,stamp)=>"/api/radar/frame/"+generation+"/"+stamp,visible:()=>true});
const sectionalOverlay=new SectionalOverlay({canvas:$("sectionalLayer"),select:$("mapBackground"),status:$("sectionalStatus"),
 projection:(w,h)=>bounds?projection(w,h):null,visible:()=>true});
const aircraftOverlay=new AircraftOverlay({controls:$("aircraftControls"),toggle:$("aircraftShow"),labels:$("aircraftLabels"),trails:$("aircraftTrails"),status:$("aircraftStatus"),selector:$("aircraftSelect"),detail:$("aircraftDetail"),redraw:()=>{forceFrame=true;animate()}});
$("mapBackground").onchange=()=>{drawBase();animate()};
$("windBarbs").onchange=()=>{$("windBarbKey").hidden=!$("windBarbs").checked;forceFrame=true;animate()};
const reduced=matchMedia("(prefers-reduced-motion: reduce)");
$("animate").checked=!reduced.matches;
const dateText=epoch=>epoch?new Date(epoch*1000).toISOString().replace("T"," ").slice(0,16)+" UTC":"Not yet available";
function ageText(station){return station.observed_at?Math.max(0,Math.floor((state.now-station.observed_at)/60))+" min ago":"No report";}
function node(tag,text,cls){const el=document.createElement(tag);if(text!=null)el.textContent=text;if(cls)el.className=cls;return el}
function dot(color){const el=node("span",null,"dot");el.style.backgroundColor=rgb(color);return el}
function matching(code,s){const q=$("search").value.trim().toLowerCase();return (!filter||s.category===filter)&&(!q||(code+" "+s.name).toLowerCase().includes(q));}
function renderSummary(){
 const stations=Object.values(state.stations);$("total").textContent=stations.length;$("categories").replaceChildren();
 for(const key of categories){
  const b=node("button",null,"category-tile");b.type="button";b.setAttribute("aria-pressed",String(filter===key));b.setAttribute("aria-label","Filter "+labels[key]);
  const label=node("span",null,"category-label");label.append(dot(state.colors[key]),node("span",labels[key]));
  b.append(label,node("strong",stations.filter(s=>s.category===key).length));b.onclick=()=>{filter=filter===key?"":key;renderSummary();renderList();forceFrame=true};$("categories").append(b)
 }
}
function renderList(){
 const items=Object.entries(state.stations).filter(([id,s])=>matching(id,s));
 const list=$("stationList"),scroll=list.scrollTop,focus=list.contains(document.activeElement)?document.activeElement.dataset.code:null;
 list.replaceChildren();
 $("matchCount").textContent=items.length+" of "+Object.keys(state.stations).length+" stations";$("clear").hidden=!filter&&!$("search").value;
 $("filterText").textContent=filter?labels[filter]+" stations":$("search").value.trim()?"Search results":"All mapped stations";
 for(const [id,s] of items){
  const button=node("button",null,"station"+(id===selected?" selected":""));button.type="button";button.dataset.code=id;
  const name=node("span");name.append(node("strong",id),node("small",s.name));
  const category=node("span",labels[s.category],"tag");if(s.wind_alert||s.thunder_alert)category.append(node("small","Alert"));
  button.append(dot(state.colors[s.category]),name,category);button.onclick=()=>select(id);$("stationList").append(button);
 }
 if(!items.length)list.append(node("p","No matching stations.","muted"));
 list.scrollTop=scroll;
 if(focus){const button=Array.from(list.children).find(x=>x.dataset.code===focus);if(button)button.focus({preventScroll:true})}
}
function select(code){if(!state?.stations[code])return;selected=code;for(const b of $("stationList").children)b.classList.toggle("selected",b.dataset.code===selected);renderDetail();forceFrame=true}
function renderDetail(){
 const d=$("detail"),s=state.stations[selected];d.replaceChildren();$("detailTime").textContent=s?ageText(s):"";
 if(!s){d.append(node("p","Select a station to view its latest report.","muted"));return}
 const head=node("div");head.append(node("h3",selected),node("p",s.name,"detail-name"));d.append(head);
 const cat=node("div",null,"detail-category");cat.append(dot(state.colors[s.category]),node("strong",labels[s.category]));d.append(cat);
 const alert=[s.thunder_alert?"Reported thunder":null,s.wind_alert==="high"?"High wind alert":s.wind_alert==="wind"?"Wind alert":null].filter(Boolean);
 if(alert.length)d.append(node("p",alert.join(" · "),"alert-line"));
 if(!s.location)d.append(node("p","Verified geographic coordinates unavailable.","muted"));
 const f=n=>n==null?"—":n;
 const wind=s.wind==null?"—":((s.direction==="VRB"?"VRB":s.direction&&s.direction!=="—"?s.direction+"°":"")+" "+s.wind+" kt").trim();
 const fields=[["Observed",dateText(s.observed_at)],["Wind",wind],["Gust",s.gust==null?"—":s.gust+" kt"],["Visibility",f(s.visibility)],["Temperature",s.temperature==null?"—":s.temperature+" °C"],["Dewpoint",s.dewpoint==null?"—":s.dewpoint+" °C"],["Altimeter",s.altimeter_inhg==null?"—":s.altimeter_inhg.toFixed(2)+" inHg"],["Clouds",(s.clouds||[]).map(([cover,base])=>cover+(base!=null?" "+base+" ft":"")).join(", ")||"—"]];
 const dl=node("dl");for(const [label,value] of fields){const cell=node("div");cell.append(node("dt",label),node("dd",value));dl.append(cell)}d.append(dl);
 if(s.weather)d.append(node("p",s.weather,"muted"));if(s.raw)d.append(node("span","RAW METAR","raw-label"),node("pre",s.raw,"raw"));
}
function viewport(){
 const w=base.clientWidth,h=base.clientHeight;if(!w||!h)return null;
 const ratio=Math.min(devicePixelRatio||1,2),width=Math.round(w*ratio),height=Math.round(h*ratio);
 for(const c of [base,overlay])if(c.width!==width||c.height!==height){c.width=width;c.height=height}
 bctx.setTransform(ratio,0,0,ratio,0,0);ctx.setTransform(ratio,0,0,ratio,0,0);
 return {w,h,ratio};
}
function fitStations(){
 const locs=Object.values(state.stations).map(s=>s.location).filter(Boolean);
 if(!locs.length){centerLon=-95;centerLat=39;bounds={lonSpan:120,latSpan:75};zoom=1;return}
 const lons=locs.map(p=>(p[1]+360)%360).sort((a,b)=>a-b);
 let gap=-1,start=0;for(let i=0;i<lons.length;i++){const next=i===lons.length-1?lons[0]+360:lons[i+1];if(next-lons[i]>gap){gap=next-lons[i];start=next}}
 const span=360-gap;centerLon=wrap(start+span/2,0);
 const lats=locs.map(p=>p[0]);centerLat=(Math.max(...lats)+Math.min(...lats))/2;
 bounds={lonSpan:Math.max(0.6,span*1.2),latSpan:Math.max(.6,(Math.max(...lats)-Math.min(...lats))*1.2)};
 zoom=1;
}
function projection(w,h){
 const cos=Math.max(.2,Math.cos(centerLat*Math.PI/180)),scale=Math.min((w-40)/(bounds.lonSpan*cos),(h-40)/bounds.latSpan)*zoom;
 return {scale,cos,x:lon=>w/2+(lon-centerLon)*scale*cos,y:lat=>h/2-(lat-centerLat)*scale};
}
function paths(layer,p,w,h,polygon){
 const path=new Path2D();
 function ring(coords,shift){
  if(!coords.length)return;
  let lon=wrap(coords[0][0],centerLon)+shift;
  path.moveTo(p.x(lon),p.y(coords[0][1]));
  for(let i=1;i<coords.length;i++){lon=wrap(coords[i][0],lon);path.lineTo(p.x(lon),p.y(coords[i][1]))}
  if(polygon)path.closePath();
 }
 function add(coords){
  if(!coords.length)return;
  // The downloaded vectors are split at the antimeridian; wrap around the map center.
  // Draw only the visible longitude copies so dateline-adjacent boards work too.
  for(const shift of [-360,0,360]){
   const first=wrap(coords[0][0],centerLon)+shift;
   let last=first,min=first,max=first,lo=coords[0][1],hi=lo;
   for(const q of coords){last=wrap(q[0],last);min=Math.min(min,last);max=Math.max(max,last);lo=Math.min(lo,q[1]);hi=Math.max(hi,q[1])}
   if(p.x(max)>=0&&p.x(min)<=w&&p.y(lo)>=0&&p.y(hi)<=h)ring(coords,shift);
  }
 }
 for(const item of layer||[]){
  if(item.type==="Polygon")item.coordinates.forEach(add);
  else if(item.type==="MultiPolygon")item.coordinates.forEach(poly=>poly.forEach(add));
  else if(item.type==="LineString")add(item.coordinates);
  else if(item.type==="MultiLineString")item.coordinates.forEach(add);
 }
 return path;
}
function drawBase(){
 if(!state||!bounds)return;
 const v=viewport();if(!v)return;
 const {w,h}=v,p=projection(w,h);bctx.clearRect(0,0,w,h);bctx.fillStyle="#203d4b";bctx.fillRect(0,0,w,h);
 if(geometry){
  bctx.fillStyle="#344a40";bctx.fill(paths(geometry.land,p,w,h,true),"evenodd");
  bctx.fillStyle="#203d4b";bctx.fill(paths(geometry.lakes,p,w,h,true),"evenodd");
  bctx.strokeStyle="#7b8a75";bctx.lineWidth=.8;bctx.stroke(paths(geometry.regions,p,w,h,false));
  bctx.strokeStyle="#a4aa94";bctx.lineWidth=1.1;bctx.stroke(paths(geometry.borders,p,w,h,false));
 }
 const delta=(Math.min(w,h)/p.scale>25?10:Math.min(w,h)/p.scale>8?2:Math.min(w,h)/p.scale>2?1:.25);
 bctx.strokeStyle="#92a9ae22";bctx.lineWidth=.7;
 for(let lat=Math.ceil(Math.max(-90,centerLat-h/(2*p.scale))/delta)*delta;lat<=Math.min(90,centerLat+h/(2*p.scale));lat+=delta){bctx.beginPath();bctx.moveTo(0,p.y(lat));bctx.lineTo(w,p.y(lat));bctx.stroke()}
 for(let lon=Math.ceil((centerLon-w/(2*p.scale*p.cos))/delta)*delta;lon<=centerLon+w/(2*p.scale*p.cos);lon+=delta){bctx.beginPath();bctx.moveTo(p.x(lon),0);bctx.lineTo(p.x(lon),h);bctx.stroke()}
 points=[];
 for(const [code,station] of Object.entries(state.stations)){
  const loc=station.location;if(!loc)continue;
  const x=p.x(wrap(loc[1],centerLon)),y=p.y(loc[0]);
  if(x>=-15&&x<=w+15&&y>=-15&&y<=h+15)points.push({code,x,y});
 }
 const missing=Object.values(state.stations).filter(s=>!s.location).length;
 $("mapCaption").textContent=(basemapFailed?"Basemap unavailable · Coordinate grid only. ":"Coordinates: AWC · Basemap: Natural Earth. ")+(missing?missing+" station(s) without coordinates; search to see their reports.":"All station coordinates available.")+($("mapBackground").value==="sectional"?" FAA chart tiles may not cover this entire view.":" Not a sectional chart.");
 sectionalOverlay.draw();
 radarOverlay.draw();
 forceFrame=true;
}
function drawFrame(index){
 if(!state||!base.clientWidth)return;const w=base.clientWidth,h=base.clientHeight;ctx.clearRect(0,0,w,h);
 if($("windBarbs").checked)for(const point of points){const s=state.stations[point.code];if(matching(point.code,s))drawWindBarb(ctx,point.x,point.y,s)}
 for(const point of points){
  const s=state.stations[point.code];if(!matching(point.code,s))continue;
  const active=point.code===selected;
  ctx.beginPath();ctx.arc(point.x,point.y,active?7:4.5,0,Math.PI*2);ctx.fillStyle=rgb(s.frames[index]);ctx.fill();ctx.strokeStyle=active?"#f4fff1":"#101820";ctx.lineWidth=active?2:1;ctx.stroke()
 }
 if(bounds)aircraftOverlay.draw(ctx,projection(w,h),w,h,lon=>wrap(lon,centerLon));
 const point=points.find(p=>p.code===selected&&matching(p.code,state.stations[p.code]));
 if(point){ctx.font="bold 13px system-ui";const width=ctx.measureText(point.code).width+14,x=Math.min(w-width-4,Math.max(4,point.x+9)),y=Math.min(h-24,Math.max(4,point.y-27));ctx.fillStyle="#101820e8";ctx.fillRect(x,y,width,23);ctx.fillStyle="#fff";ctx.fillText(point.code,x+7,y+16)}
}
function animate(){
 if(!state||document.hidden)return;const len=state.phase_seconds,elapsed=(state.cycle_offset+(performance.now()-syncTime)/1000)%(3*len),phase=Math.floor(elapsed/len),offset=elapsed-phase*len;
 const idx=!connected||!$("animate").checked?0:phase===0?0:phase===2?3:(offset<.18||(offset>=.5&&offset<.68))?1:2;
 if(idx!==prevFrame||forceFrame){drawFrame(idx);prevFrame=idx;forceFrame=false}
}
$("animate").onchange=()=>{forceFrame=true;animate()};
$("search").oninput=()=>{if(state){renderList();forceFrame=true;animate()}};
$("clear").onclick=()=>{filter="";$("search").value="";renderSummary();renderList();forceFrame=true;animate()};
$("fit").onclick=()=>{if(state){fitStations();drawBase();animate()}};
$("zoomIn").onclick=()=>{if(bounds){zoom=Math.min(zoom*1.35,30);drawBase();animate()}};
$("zoomOut").onclick=()=>{if(bounds){zoom=Math.max(.5,zoom/1.35);drawBase();animate()}};
overlay.addEventListener("pointerdown",e=>{if(!bounds)return;drag={x:e.clientX,y:e.clientY,lon:centerLon,lat:centerLat};overlay.setPointerCapture(e.pointerId)});
overlay.addEventListener("pointermove",e=>{
 if(!drag||!bounds)return;const dx=e.clientX-drag.x,dy=e.clientY-drag.y;if(Math.hypot(dx,dy)<5&&!drag.moved)return;drag.moved=true;
 const p=projection(base.clientWidth,base.clientHeight);centerLon=wrap(drag.lon-dx/(p.scale*p.cos),0);centerLat=Math.min(89,Math.max(-89,drag.lat+dy/p.scale));drawBase();animate();
});
overlay.addEventListener("pointerup",e=>{
 if(!drag)return;if(!drag.moved&&state){const rect=overlay.getBoundingClientRect();let best=null,distance=15;
 if(aircraftOverlay.pick(e.clientX-rect.left,e.clientY-rect.top)){drag=null;return}
 for(const p of points){if(!matching(p.code,state.stations[p.code]))continue;const d=Math.hypot(e.clientX-rect.left-p.x,e.clientY-rect.top-p.y);if(d<distance){best=p;distance=d}}if(best)select(best.code)}drag=null
});
overlay.addEventListener("pointercancel",()=>{drag=null});
new ResizeObserver(()=>{drawBase();animate()}).observe($("map"));
function health(){
 const h=state.weather;let msg=h.state==="ready"?"Weather service connected":h.state==="waiting"?"Waiting for first weather update":h.state==="partial"?"Partial update · retained reports":"Weather update failed · retained reports";
 $("healthText").textContent=msg;$("health").className="health"+(h.state==="ready"?"":" warn");$("lastRefresh").textContent="Last complete retrieval: "+dateText(h.last_complete);
}
async function poll(){
 try{
  const r=await fetch("/api/state",{cache:"no-store",signal:AbortSignal.timeout(8000)});if(!r.ok)throw Error("Guest server unavailable");
  state=await r.json();connected=true;syncTime=performance.now();$("title").textContent=state.title;document.title=state.title+" · Weather map";
  const key=JSON.stringify(Object.entries(state.stations).map(([id,s])=>[id,s.location]));if(key!==fitKey){fitKey=key;fitStations();drawBase()}
  if(!state.stations[selected])selected=Object.keys(state.stations)[0]||"";
  radarOverlay.update(state.radar);
  aircraftOverlay.update(state.aircraft);
  health();renderSummary();renderList();renderDetail();$("mapMessage").hidden=Object.values(state.stations).some(s=>s.location);
  if(!$("mapMessage").hidden)$("mapMessage").textContent="No located stations yet. Check the station list for available reports.";
  const alerts=Object.values(state.stations).filter(s=>s.thunder_alert||s.wind_alert).length;
  const legend=$("alertsLegend");legend.replaceChildren();
  if(state.alert_effects.thunder){const item=node("span",null,"alert-key");item.append(dot(state.colors.THUNDER),node("span","Thunder pulses"));legend.append(item)}
  if(state.alert_effects.wind){const item=node("span",null,"alert-key");item.append(dot(state.colors.HIGH_WIND),node("span","High wind"));legend.append(item,node("span","Wind "+state.alert_effects.wind_effect));}
  legend.append(node("span",alerts+" active alert station"+(alerts===1?"":"s")));
  forceFrame=true;animate();
 }catch(e){
  connected=false;aircraftOverlay.update(state?.aircraft,false);radarOverlay.update(state?.radar,false);$("health").className="health offline";$("healthText").textContent="Guest map offline";
  $("lastRefresh").textContent=state?"Last received snapshot: "+dateText(state.now):"Waiting for connection";
  $("mapMessage").hidden=false;$("mapMessage").textContent=state?"Connection lost · last received snapshot is not live.":"Unable to connect to the guest service. Retrying…";forceFrame=true;animate();
 }finally{setTimeout(poll,document.hidden?30000:state?.aircraft?.enabled?5000:10000)}
}
fetch("/basemap.json").then(r=>{if(!r.ok)throw Error("Basemap unavailable");return r.json()}).then(data=>{geometry=data;drawBase();animate()}).catch(()=>{basemapFailed=true;drawBase();animate()});
setInterval(animate,50);poll();
