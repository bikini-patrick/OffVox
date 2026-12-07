const assert=require("node:assert/strict"),vm=require("node:vm"),fs=require("node:fs");
const source=fs.readFileSync("web/studio.js","utf8").split("async function startUpdates()")[1];
async function test(){
 let timers=[],dialogs=[],calls=0,tasks=[],result={error:"offline"},badge={},prefs={version:"1.2.10",auto:true};
 const api={update_ready:async()=>prefs,update_check:async()=>{calls++;return result},update_preferences:async()=>{}};
 const ctx={api:()=>api,$:()=>badge,setTimeout:(fn,ms)=>timers.push({fn,ms}),clearTimeout:()=>{},
 setInterval:(fn,ms)=>timers.push({fn,ms}),exitTasks:()=>tasks,draftInFlight:false,
 document:{querySelector:()=>null,createElement:()=>({style:{},append(){}})},
 panel:()=>{const d={close(){this.onclose()}},buttons={};dialogs.push(buttons);
 return {d,button:(name,fn)=>{buttons[name]=fn;return {}},body:{append(){}}}}};
 await vm.runInNewContext("async function startUpdates()"+source+"\nstartUpdates()",ctx);
 const run=ms=>timers.splice(timers.findIndex(x=>x.ms===ms),1)[0].fn();
 await run(5000);
 for(let i=0;i<3;i++)await run(60000);
 assert.equal(calls,4);assert.equal(timers.length,1);
 result={version:"1.3.0",size:100,notes:""};tasks=["task"];
 await run(21600000);assert.equal(dialogs.length,0);tasks=[];await run(1500);
 dialogs[0]["稍后提醒"]();assert.equal(prefs.skip,undefined);
 await badge.onclick();await dialogs[1]["跳过此版本"]();assert.equal(prefs.skip,"1.3.0");
 prefs.auto=false;await badge.onclick();assert.equal(dialogs.length,3);
 console.log("Schedule, deferred prompt, later, skip and manual override PASS");
}
test().catch(e=>{console.error(e);process.exitCode=1});
