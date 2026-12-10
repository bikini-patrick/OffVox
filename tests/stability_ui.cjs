const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict");
const html=fs.readFileSync("shenghua_studio_redesign.html","utf8"),js=fs.readFileSync("web/studio.js","utf8");
function section(data,start,end){
    const i=data.indexOf(start),j=data.indexOf(end,i);
    assert.ok(i>=0&&j>i);
    return data.slice(i,j);
}
for(const part of html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi))new vm.Script(part[1]);
const nodes={},requests=[],savedKeys=new Set();
function get(id){
    return nodes[id]??={dataset:{},classList:{add(){},remove(){}}};
}
const context=vm.createContext({
    activeSubId:1,multiSelection:new Set([1]),currentTime:1,TOTAL_DURATION:3,
    subtitles:[1,2,3].map(id=>({id,start:id-1,end:id})),document:{getElementById:get},
    formatTimecode(){},updateLiveSubtitle(row){context.live=row?.id},updatePlayheadUI(){},
    savedKeys,visionSelect:{value:"A"},visionKey:{value:"test"},$:get,
    api:()=>({async set_key(provider,value){if(value==="test")throw Error("failed")},
        async release_media(ids,urls){requests.push(...ids,...urls)}}),
    invalidateService(){},showToast(){},updateServiceStatus(){},scheduleCuePlan(){},entries:new Map()
});
vm.runInContext(section(html,"function highlightActiveCue","function updatePlayheadUI")+
    section(js,"const keyWrites=","function normalize")+
    section(js,"function releaseMedia","async function removeMedia"),context);
async function main(){
    context.syncPlaybackUI();
    assert.equal(context.live,2);
    assert.equal(get("script-cue-1").dataset.active,"true");
    assert.equal(get("timeline-cue-2").dataset.active,"true");
    context.currentTime=2.5;
    context.syncPlaybackUI();
    assert.equal(get("script-cue-2").dataset.active,"false");
    assert.equal(get("timeline-cue-3").dataset.active,"true");
    context.writeKey(context.visionSelect,context.visionKey,"test");
    await assert.rejects(context.waitForKey("A"));
    await context.waitForKey("B");
    context.writeKey(context.visionSelect,context.visionKey,"retry");
    await context.waitForKey("A");
    assert.ok(savedKeys.has("A"));
    const bgm={id:"music",url:"song"};
    context.entries.set("b",{id:"b",bgm});
    context.releaseMedia([{id:"a",url:"video",poster:"image",bgm}]);
    assert.deepEqual(requests,["a","video","image"]);
    console.log("Inline scripts, cue boundaries, multiselect, credential retry and shared media PASS");
}
main().catch(e=>{console.error(e);process.exitCode=1});
