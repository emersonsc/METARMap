const test=require("node:test");
const assert=require("node:assert/strict");
const {sectionalPlan,tileLatitude,windBarbSpec,paintSectionalTile}=require("../map_layers.js");
const makeProjection=(lon,lat,scale,w,h)=>{
 const cos=Math.max(.2,Math.cos(lat*Math.PI/180));
 return {scale,cos,x:x=>w/2+(x-lon)*scale*cos,y:y=>h/2-(y-lat)*scale};
};
test("wind barbs use sustained speed, nearest five knots, and wind-from direction",()=>{
 assert.deepEqual(windBarbSpec(5,"270","VFR"),{degrees:270,flags:0,full:0,half:true});
 assert.deepEqual(windBarbSpec(17,"090","IFR"),{degrees:90,flags:0,full:1,half:true});
 assert.deepEqual(windBarbSpec(64,"360","MVFR"),{degrees:360,flags:1,full:1,half:true});
 assert.deepEqual(windBarbSpec(2,"120","PARTIAL"),{light:true,degrees:120});
 assert.deepEqual(windBarbSpec(0,null,"VFR"),{calm:true});
 assert.deepEqual(windBarbSpec(9,"VRB","PARTIAL"),{variable:true});
 for(const [wind,dir,cat] of [[20,"270","STALE"],[15,"90","UNKNOWN"],[null,"90","VFR"],[10,"—","VFR"],[10,720,"VFR"],[-3,90,"VFR"]])assert.equal(windBarbSpec(wind,dir,cat),null);
});
test("sectional tile plan covers Great Lakes, with bounded official tile URLs",()=>{
 const p=makeProjection(-85,44,75,1000,650),tiles=sectionalPlan(p,1000,650);
 assert.ok(tiles.length>0&&tiles.length<=256);
 assert.ok(tiles.every(t=>t.n===256&&t.key.startsWith("8/"))); // Never request unsupported zoom 6 or 7.
 assert.ok(tiles.every(t=>/^https:\/\/tiles\.arcgis\.com\/tiles\/ssFJjBXIUyZDrSYZ\/arcgis\/rest\/services\/VFR_Sectional\/MapServer\/tile\/\d+\/\d+\/\d+$/.test(t.url)));
 const left=Math.min(...tiles.map(t=>p.x(t.x*360/t.n-180)));
 const right=Math.max(...tiles.map(t=>p.x((t.x+1)*360/t.n-180)));
 const top=Math.min(...tiles.map(t=>p.y(tileLatitude(t.y,t.n))));
 const bottom=Math.max(...tiles.map(t=>p.y(tileLatitude(t.y+1,t.n))));
 assert.ok(left<=0&&right>=1000&&top<=0&&bottom>=650);
});
test("date line wrapping uses the original projected position and wrapped tile URL",()=>{
 const p=makeProjection(179,40,120,1000,650),tiles=sectionalPlan(p,1000,650);
 assert.ok(tiles.some(t=>t.x>=t.n));
 for(const t of tiles)assert.equal(Number(t.key.split("/")[2]),(t.x%t.n+t.n)%t.n);
});
test("global scope avoids oversized tile loads",()=>{
 const p=makeProjection(0,0,2,1000,650);
 assert.deepEqual(sectionalPlan(p,1000,650),[]);
});
test("tile painting matches projection at both vertical tile edges",()=>{
 const p=makeProjection(-85,44,75,1000,650),t=sectionalPlan(p,1000,650)[0],calls=[];
 paintSectionalTile({drawImage:(...args)=>calls.push(args)},{naturalWidth:256,naturalHeight:256},t,p);
 assert.equal(calls.length,32);
 assert.equal(calls[0][5],p.x(t.x*360/t.n-180));
 assert.equal(calls[0][6],p.y(tileLatitude(t.y,t.n)));
 const last=calls.at(-1);assert.ok(Math.abs(last[6]+last[8]-.2-p.y(tileLatitude(t.y+1,t.n)))<1e-8);
});

test("typical overview is populated at the FAA minimum LOD even when the natural zoom is lower",()=>{
 const w=1026,h=652,p=makeProjection(-85.7,44.6,72,w,h),tiles=sectionalPlan(p,w,h);
 assert.ok(tiles.length>64&&tiles.length<=256);
 assert.ok(tiles.every(t=>t.key.startsWith("8/")));
});
test("detailed views cannot request a level above the FAA published maximum",()=>{
 const tiles=sectionalPlan(makeProjection(-85,44,10000,1000,650),1000,650);
 assert.ok(tiles.length>0);
 assert.ok(tiles.every(t=>t.key.startsWith("12/")));
});
