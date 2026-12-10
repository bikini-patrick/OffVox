const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict");
const source=fs.readFileSync("web/chat.js","utf8");
function span(a,b){return source.slice(source.indexOf(a),source.indexOf(b,source.indexOf(a)))}
const elements={},cancelled=[],messages=[],requests=[];
function node(){
    return {textContent:"",children:[],scrollTop:0,scrollHeight:20,clientHeight:20,
        append(...items){this.children.push(...items);this.textContent+=items.filter(i=>typeof i==="string").join("")},
        remove(){this.removed=true},setAttribute(){},getAttribute(){return "false"},scrollIntoView(){},focus(){},
        content:{cloneNode(){return node()}}};
}
const ctx=vm.createContext({
    window:{},document:{createElement:node,createTextNode:s=>s},$:id=>elements[id]??=node(),
    crypto:{randomUUID:()=>String(requests.length)},chatPanel:{contains:()=>false},chatInput:{...node(),value:"问题一"},
    api:()=>({stream_chat:(token,ai,history)=>new Promise(resolve=>requests.push({token,history,resolve})),
        cancel_job:async id=>cancelled.push(id)}),
    addMessage(role,text){messages.push([role,text]);return node()},syncChatModel(){},modelIssue(){},
    chatHistory:[],chatVersion:0,chatBusy:false,settings:()=>({ai:{provider:"demo"}}),serviceRevision:0,
    waitForKey:async()=>{},updateServiceStatus(){},visionSelect:{value:"demo"},chatConnected:false,
    resizeChatInput(){},refreshChatContext(){},exitDialog:{open:false}
});
vm.runInContext(span("let liveChat=","function clearChatSession")+span("async function sendChat","function setChatLayout"),ctx);
(async()=>{
    const first=ctx.sendChat();await Promise.resolve();await new Promise(setImmediate);
    assert.equal(elements.chatStop.hidden,false);
    ctx.window.chatDelta("0","部分");
    ctx.stopChat();
    assert.deepEqual(cancelled,["0"]);
    assert.equal(ctx.chatBusy,false);
    ctx.chatInput.value="问题二";
    const second=ctx.sendChat();await new Promise(setImmediate);
    assert.equal(requests[1].history.length,0);
    ctx.window.chatDelta("0","过期");
    requests[0].resolve("忽略");await first;
    assert.equal(ctx.chatBusy,true);
    ctx.window.chatDelta("1","新的");
    requests[1].resolve("新的回复");await second;
    assert.equal(ctx.chatHistory.length,2);
    assert.equal(ctx.chatHistory[1].content,"新的回复");
    assert.equal(elements.chatStop.hidden,true);
    assert.deepEqual(messages.filter(m=>m[0]==="assistant").map(m=>m[1]),["部分","新的回复"]);
    console.log("Stream interruption, partial text, history and stale response isolation PASS");
})().catch(e=>{console.error(e);process.exitCode=1});
