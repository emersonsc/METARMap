"use strict";
// Run with: node --test tests/test_portal_session.js
const {test}=require("node:test");
const assert=require("node:assert/strict");
const PortalSession=require("../portal_session.js");
const reply=(status,data)=>({status,ok:status>=200&&status<300,json:async()=>data});
const expired=()=>reply(403,{error:"expired",code:"session_expired"});
function server(){
 let token="old",calls=[];
 async function fetcher(path,opts){
  calls.push([path,opts]);
  if(path==="/api/session")return reply(200,{token});
  if(opts.headers["X-Setup-Token"]!==token)return expired();
  return reply(200,{ok:true});
 }
 return {fetcher,calls,restart:()=>{token="new"}};
}
test("board state automatically renews and retries after restart",async()=>{
 const s=server(),client=new PortalSession("old",s.fetcher);s.restart();
 assert.deepEqual(await client.post("board/state"),{ok:true});
 assert.deepEqual(s.calls.map(c=>c[0]),["/api/board/state","/api/session","/api/board/state"]);
 assert.equal(s.calls[1][1].cache,"no-store");
 assert.equal(s.calls[2][1].headers["X-Setup-Token"],"new");
 await client.post("board/screen");
 assert.equal(s.calls.length,4);
});
test("save, stop and weather check are never automatically replayed",async()=>{
 for(const route of ["save","board/stop","check/start","check/status","import"]){
  const s=server(),client=new PortalSession("old",s.fetcher);s.restart();
  await assert.rejects(client.post(route),e=>e.reason==="session_renewed");
  assert.deepEqual(s.calls.map(c=>c[0]),["/api/"+route,"/api/session"]);
  assert.equal(client.token,"new");
  assert.deepEqual(await client.post(route),{ok:true}); // deliberate retry
 }
});
test("post is retried only once when renewed token is also rejected",async()=>{
 const calls=[],client=new PortalSession("old",async(path)=>{
  calls.push(path);return path==="/api/session"?reply(200,{token:"new"}):expired();
 });
 await assert.rejects(client.post("board/state"),e=>e.reason==="session_expired");
 assert.deepEqual(calls,["/api/board/state","/api/session","/api/board/state"]);
});
test("forbidden host does not trigger renewal",async()=>{
 const calls=[],client=new PortalSession("old",async(path)=>{
  calls.push(path);return reply(403,{error:"Local host only",code:"invalid_host"});
 });
 await assert.rejects(client.post("board/state"),e=>e.reason==="invalid_host");
 assert.deepEqual(calls,["/api/board/state"]);
});
test("concurrent reads share one renewal",async()=>{
 const s=server(),client=new PortalSession("old",s.fetcher);s.restart();
 const result=await Promise.all([client.post("board/state"),client.post("board/screen")]);
 assert.deepEqual(result,[{ok:true},{ok:true}]);
 assert.equal(s.calls.filter(c=>c[0]==="/api/session").length,1);
});
