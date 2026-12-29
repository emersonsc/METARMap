"use strict";
// The local portal issues a fresh token on every process start. Renew a
// stale token without replaying state-changing operations.
class PortalSession {
 constructor(token=null,fetcher=(...args)=>fetch(...args)){this.token=token;this.fetcher=fetcher;this.refreshing=null}
 async decode(response){
  const data=await response.json();
  if(!response.ok){
   const error=Error(data.error||"Local portal request failed");
   error.code=response.status;error.reason=data.code;throw error;
  }
  return data;
 }
 async refresh(){
  if(!this.refreshing){
   this.refreshing=(async()=>{
    const response=await this.fetcher("/api/session",{cache:"no-store"});
    const data=await this.decode(response);
    if(typeof data.token!=="string"||!data.token)throw Error("Invalid local portal session");
    this.token=data.token;
   })().finally(()=>{this.refreshing=null});
  }
  return this.refreshing;
 }
 async send(route,data,token){
  return this.decode(await this.fetcher("/api/"+route,{
   method:"POST",cache:"no-store",
   headers:{"Content-Type":"application/json","X-Setup-Token":token},
   body:JSON.stringify(data)
  }));
 }
 async post(route,data={}){
  if(!this.token)await this.refresh();
  const prior=this.token;
  try{return await this.send(route,data,prior)}
  catch(e){
   if(e.code!==403||e.reason!=="session_expired")throw e;
   // Concurrent requests can share a single token renewal.
   if(this.token===prior)await this.refresh();
   // Only idempotent board reads may be retried automatically. Never
   // automatically repeat a save, stop, import or weather-check start.
   if(route==="board/state"||route==="board/screen"||route==="board/radar/frame"||route==="runtime/health")return this.send(route,data,this.token);
   const error=Error("The local portal session changed. Retry this action.");
   error.code=403;error.reason="session_renewed";throw error;
  }
 }
}
if(typeof module!=="undefined"&&module.exports)module.exports=PortalSession;
