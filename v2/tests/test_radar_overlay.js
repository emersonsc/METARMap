"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const RadarOverlay=require("../radar_overlay.js");

function fixture(){
 global.document={hidden:false};
 global.devicePixelRatio=1;
 const draws=[];
 const ctx={setTransform(){},clearRect(){draws.length=0},drawImage(...args){draws.push({args,alpha:this.globalAlpha})}};
 const canvas={clientWidth:400,clientHeight:200,getContext:()=>ctx};
 const controls={},toggle={checked:false},opacity={value:65},loop={checked:false},status={textContent:""};
 const requests=[];
 global.Image=class {set src(url){this.url=url;queueMicrotask(()=>this.onload?.())}};
 const timer=global.setInterval;global.setInterval=()=>0;
 let radar;
 try{radar=new RadarOverlay({canvas,controls,toggle,opacity,loop,status,
  projection:()=>({x:lon=>200+10*(lon+85),y:lat=>100-10*(lat-44)}),
  fetchFrame:async(generation,stamp)=>{requests.push([generation,stamp]);return "cached.png"},
  visible:()=>true})}finally{global.setInterval=timer}
 const latest=Math.floor(Date.now()/1000);
 const metadata={enabled:true,generation:"test",frames:[latest-360,latest],bounds:[-90,40,-80,48],state:"ready",stale_seconds:1200};
 return {radar,controls,toggle,opacity,loop,status,draws,requests,metadata};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));

test("opt-in latest image, opacity, geographic bounds, and visibility",async()=>{
 const f=fixture();f.radar.update(f.metadata);
 assert.equal(f.controls.hidden,false);assert.equal(f.requests.length,0);
 f.toggle.checked=true;f.toggle.onchange();await flush();
 assert.deepEqual(f.requests,[["test",f.metadata.frames.at(-1)]]);
 assert.equal(f.draws.length,1);
 assert.deepEqual(f.draws[0].args.slice(1),[150,60,100,80]);
 assert.equal(f.draws[0].alpha,.65);
 assert.match(f.status.textContent,/UTC/);
 f.opacity.value=30;f.opacity.oninput();assert.equal(f.draws[0].alpha,.3);
 f.toggle.checked=false;f.toggle.onchange();assert.equal(f.draws.length,0);
 f.radar.update({enabled:false});assert.equal(f.controls.hidden,true);
});

test("history loads only for animation; generation change invalidates images",async()=>{
 const f=fixture();f.radar.update(f.metadata);f.toggle.checked=true;f.toggle.onchange();await flush();
 f.loop.checked=true;f.loop.onchange();await flush();
 assert.deepEqual(f.requests.map(x=>x[1]),[f.metadata.frames[1],f.metadata.frames[0]]);
 assert.equal(f.radar.images.size,2);
 f.radar.update({...f.metadata,generation:"new"});
 assert.equal(f.radar.images.size,0);await flush();
 assert.equal(f.requests.at(-1)[0],"new");
});

test("stale and disconnected cache is labeled without fetching new frames",async()=>{
 const f=fixture();f.radar.update(f.metadata);f.toggle.checked=true;f.toggle.onchange();await flush();
 f.radar.update({...f.metadata,stale_seconds:0},false);
 assert.match(f.status.textContent,/STALE/);assert.match(f.status.textContent,/connection lost/);
 assert.equal(f.requests.length,1);
});
