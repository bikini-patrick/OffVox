"use strict";
const $ = id => document.getElementById(id);
const player = $("player"), narration = new Audio(), music = new Audio(), audition = new Audio();
const template = $("mediaTemplate").content.firstElementChild.cloneNode(true);
const roles = ["自然","激动","温柔","严肃"];
const entries = new Map(), pending = new Map(), savedKeys = new Set();
const visionSelect=$("visionProvider"),ttsSelect=$("ttsProvider"),modelPreset=$("visionPreset");
const modelField=$("visionModel"),visionKey=$("clearVisionKeyField"),ttsKey=$("ttsKeyBox").querySelector("input");
const [separation,generate,muteSource] = $("tabPanel-voice").querySelectorAll('[type=checkbox]');
const [fontSize,noteSize,burn,backdrop] = $("tabPanel-subtitle").querySelectorAll("input");
const [resolution,container] = $("exportModal").querySelectorAll("select");
const endpoint=modelField.cloneNode();
endpoint.hidden=false;endpoint.removeAttribute("aria-describedby");endpoint.placeholder="API 地址"; endpoint.value=""; endpoint.setAttribute("aria-label","API 地址");
endpoint.id="visionEndpoint";
const addressField=document.createElement("div");
addressField.className="audit-field";
const addressLabel=document.createElement("label");
addressLabel.htmlFor=endpoint.id;addressLabel.textContent="接口地址 (Base URL)";
addressField.append(addressLabel,endpoint);modelField.parentElement.after(addressField);
let config, activeMedia=null, reference=null, bgm=null, track=null, revision=0, epoch=0;
let natural=false, duck=false, musicVolume=.2, voiceMuted=false, solo=false, hideSubs=false;
let position=[.5,.92], outputDir="", dirty=false, lastDraft="", exportJob=null, lastView=0, nextId=1;
const multiSelection=new Set();
let selectingCues=false, selectionAnchor=null;
let defaultSettings;
let draftInFlight=false;
const api=()=>window.pywebview.api;
const escapeHtml=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
window.addEventListener("unhandledrejection",e=>{showToast(e.reason?.message||String(e.reason),"warn");e.preventDefault()});
function markDirty(){
    if(!activeMedia && !entries.size)return;
    if(!dirty&&window.pywebview?.api)api().set_dirty(true);
    dirty=true;
    const dot=$("projectTitle").nextElementSibling;
    dot.title="有未保存的更改";dot.classList.replace("bg-emerald-500","bg-amber-400");
}
let savedTimer;
function savedIndicator(){
    const label=document.querySelector('button[onclick="saveProject(false)"] span');
    clearTimeout(savedTimer);label.textContent="✓ 已保存";label.style.color="#6ee7b7";
    savedTimer=setTimeout(()=>{label.textContent="保存";label.style.color=""},2000);
}
function markSaved(caption){
    if(caption!=="草稿已保存")api().set_dirty(false);
    const dot=$("projectTitle").nextElementSibling;
    dot.title=caption==="草稿已保存"&&dirty?"草稿已保存，项目有未保存的更改":caption;
    if(caption!=="草稿已保存"||!dirty)dot.classList.replace("bg-amber-400","bg-emerald-500");
}
let lastAudition=null;
function dropTrack(item){
    const old=item.track;
    item.track=null;
    if(old)releaseMedia([old]);
}
function changed(){
    scheduleCuePlan();
    if(activeMedia){
        activeMedia.editVersion=(activeMedia.editVersion||0)+1;
        dropTrack(activeMedia);
    }
    revision++;markDirty();track=null;narration.pause();narration.removeAttribute("src");
    drawPeaks();syncSound();
}
function opts(select,values){select.replaceChildren(...Object.entries(values).map(([label,value])=>new Option(label,value)))}
let serviceRevision=0, visionResult="", chatConnected=false;
function updateServiceStatus(){
    const provider=visionSelect.value;
    const offline=provider==="本地离线";
    const configured=provider==="本地视觉模型"||savedKeys.has(provider)||config.envVision?.includes(provider);
    const initial=offline?"离线":configured?"未测试":"待配置密钥";
    $("visionStatus").textContent=visionResult||initial;
    const online=chatConnected||visionResult==="视觉已验证";
    $("chatOnline").textContent=online?"已连接":initial;
    $("chatOnline").classList.toggle("offline",!online);
}
function invalidateService(){
    serviceRevision++;visionResult="";chatConnected=false;updateServiceStatus();
}
// Only list models compatible with the current non-streaming chat adapter.
// Keep the original input as the single model ID used by settings and chat.
const directVideoModel=()=>visionSelect.value==="Qwen API"&&/^qwen(?:[234](?:[.]\d+)?-vl|3[.][5678]|4-max|-vl)/i.test(modelField.value.trim());
const visionModels={
    "Qwen API":["qwen3.8-flash","qwen3.7-plus","qwen3.8-max","qwen4-max","qwen3-vl-flash","qwen3-vl-plus"],
    "DeepSeek API":["deepseek-flash"],
    "OpenAI API":["gpt-5.4-mini","gpt-5.4","gpt-4.1-mini"],
    "Gemini API":["gemini-3.8-flash","gemini-3.6-flash","gemini-3.5-flash-lite"],
    "本地视觉模型":["qwen2.5vl","qwen3-vl"]
};
const manualModels=new Map();
function modelIssue(visual=true){
    const provider=visionSelect.value,id=modelField.value.trim().toLowerCase();
    if(provider==="本地离线")return "请先选择视觉模型服务。";
    if(!id)return "请选择模型或手动输入模型名称。";
    if(/(?:^|[-_.])realtime(?:[-_.]|$)|^gemini-.*-live(?:-|$)/.test(id))
        return "实时模型不支持当前接口，请选择列表中的非实时模型。";
    if(/^(?:qwen3(?:\.5)?-omni-(?:plus|flash))(?:-|$)/.test(id))
        return "该 Omni 模型要求流式输出，请选择列表中的视觉模型。";
    if(/(?:^|[-_.])(?:tts|asr|embedding|embeddings|transcribe|whisper|rerank)(?:[-_.]|$)/.test(id)||/^(gpt-image-|dall-e-|gemini-.*-image(?:-|$))/.test(id))
        return "这是语音、向量或图像生成模型，请选择可看图并返回文字的模型。";
    const owner=Object.keys(visionModels).find(name=>visionModels[name].includes(id));
    if(owner && owner!==provider && provider!=="本地视觉模型"){
        try{
            const host=new URL(endpoint.value.trim()).hostname;
            if(["api.openai.com","api.deepseek.com","generativelanguage.googleapis.com","dashscope.aliyuncs.com"].includes(host)||host.endsWith(".maas.aliyuncs.com"))
                return "该预设属于 "+owner+"，请核对推理服务和模型名称。";
        }catch{/* The API adapter validates the endpoint when testing. */}
    }
    if(!visual)return "";
    if(id==="deepseek-v4-pro"||/^(gpt-3\.5-turbo|gpt-4-turbo-preview|gpt-4|o3-mini|o1-mini)$/.test(id))
        return "该模型不支持图片输入，请改选视觉模型。";
    return "";
}
function updateModelHint(){
    const provider=visionSelect.value,offline=provider==="本地离线",hint=$("visionHint");
    const issue=offline?"":modelIssue();
    const custom=modelPreset.value==="custom";
    const video=directVideoModel();
    const mode=video?"自动模式优先发送无声视频片段":"自动模式发送拼图或高清关键帧";
    hint.textContent=issue||(offline?"离线模式不调用视觉模型。":mode+"。"+(custom?"自定义模型请先测试视觉能力。":provider==="本地视觉模型"?"请确认本机已安装该模型。":""));
    hint.classList.toggle("invalid",!!issue);
    modelField.setAttribute("aria-invalid",String(!!issue));
}
function loadModelChoices(provider,model){
    const choices=visionModels[provider]||[],offline=provider==="本地离线";
    modelPreset.replaceChildren();
    if(offline)modelPreset.add(new Option("无需模型",""));
    else{
        for(const id of choices)modelPreset.add(new Option(id,id));
        modelPreset.add(new Option("手动输入模型名称…","custom"));
    }
    modelPreset.disabled=offline;
    modelField.value=offline?"":model.trim();
    modelPreset.value=offline?"":choices.includes(modelField.value)?modelField.value:"custom";
    modelField.hidden=modelPreset.value!=="custom";
    if(!modelField.hidden)manualModels.set(provider,modelField.value);
    updateModelHint();
}
modelPreset.onchange=()=>{
    const manual=modelPreset.value==="custom";
    modelField.hidden=!manual;
    modelField.value=manual?(manualModels.get(visionSelect.value)||""):modelPreset.value;
    modelField.dispatchEvent(new Event("input"));
    if(modelField.value)modelField.dispatchEvent(new Event("change"));
    if(manual){modelField.focus();modelField.select()}
};
function providerChanged(ai){
    const provider=visionSelect.value,v=config.vision[provider],pref=config.visionPreferences?.[provider];
    endpoint.value=pref?.base_url||v.base_url;
    loadModelChoices(provider,ai?.model||pref?.model||visionModels[provider]?.[0]||v.model);
    visionKey.disabled=provider==="本地离线";
    renderKey(visionSelect,visionKey);invalidateService();clearFeedback("test");
}
let preferenceWrite=Promise.resolve();
function rememberVision(){
    const ai=settings().ai;
    if(!ai.model&&ai.provider!=="本地离线")return;
    config.visionPreferences[ai.provider]={model:ai.model,base_url:ai.base_url};
    defaultSettings.ai={...ai};
    preferenceWrite=preferenceWrite.then(()=>api().save_vision_preference(ai.provider,ai.model,ai.base_url))
        .catch(()=>showToast("推理服务设置未能保存","warn"));
}
function voiceOptions(){
    const provider=ttsSelect.value;
    opts($("voiceSelect"),config.voices[provider]);
    ttsKey.disabled=[config.edgeTts,config.localTts,config.cloneTts].includes(ttsSelect.value);
    $("localTtsInfo").hidden=ttsSelect.value!==config.localTts;
    $("ttsKeyBox").hidden=ttsKey.disabled;
    renderKey(ttsSelect,ttsKey);
    $("timelineVoiceLabel").textContent=$("voiceSelect").selectedOptions[0]?.text||"";
}
const keyWrites=new Map();
async function waitForKey(provider){
    await keyWrites.get(provider);
}
async function waitForTaskKey(kind,extra){
    if(["test","captions","translate","polish"].includes(kind))return waitForKey(visionSelect.value);
    if(kind==="clone"&&extra.mode==="cloud")return waitForKey(config.cloudCloneTts);
    if(["track","preview","retake","export"].includes(kind))return waitForKey(ttsSelect.value);
}
function renderKey(select,field){
    const saved=savedKeys.has(select.value);
    field.value="";
    field.placeholder=field.disabled?"当前服务无需密钥":saved?"已在本机保存 · 输入可替换":"输入 API Key，离开输入框后保存";
    $(field===visionKey?"clearVisionKey":"clearTtsKey").hidden=!saved;
}
function writeKey(select,field,value){
    const provider=select.value;
    if(select===visionSelect)invalidateService();
    const write=Promise.resolve(keyWrites.get(provider)).catch(()=>{}).then(async()=>{
        await api().set_key(provider,value);
        if(value)savedKeys.add(provider);else savedKeys.delete(provider);
        updateServiceStatus();
        if(select.value===provider && field.value.trim()===value)renderKey(select,field);
    });
    keyWrites.set(provider,write);
    write.then(()=>{
        if(keyWrites.get(provider)===write){
            keyWrites.delete(provider);
            scheduleCuePlan(true);
        }
    },()=>{
        if(keyWrites.get(provider)!==write)return;
        if(select.value===provider && field.value.trim()===value)field.value="";
        showToast("密钥未能保存，请重新输入。","warn","test");
    });

}
function normalize(rows){
    return rows.map(row=>({...row,id:nextId++,start:Number(row.start),end:Number(row.end),text:String(row.text||""),
        en:row.translation||row.en||"",roleIdx:Math.max(0,roles.indexOf(row.role))}));
}
function serialize(rows=subtitles){
    return rows.map(s=>({start:s.start,end:s.end,text:s.text,translation:s.en||"",spoken:s.spoken||"",
        role:roles[s.roleIdx||0],voice:s.voice||"",voice_provider:s.voice_provider||"",note:s.note||"",autoEnd:s.autoEnd??null}));
}
function settings(){
    const val=(id,unit)=>{const n=Number($(id).value);return (n>=0?"+":"")+n+unit};
    return {ai:{provider:visionSelect.value,model:modelField.value.trim(),base_url:endpoint.value.trim()},
        tts:{provider:ttsSelect.value,voice:$("voiceSelect").value,rate:val("rateSlider","%"),volume:val("volSlider","%"),pitch:val("pitchSlider","Hz")},
        audio:{generate_voiceover:generate.checked,mute_original:muteSource.checked,background_volume:musicVolume},
        subtitles:{burn:burn.checked,size:+fontSize.value,annotation_size:+noteSize.value,position},
        studio:{narration:{...narrationPrefs},pronunciations:{...pronunciations},resolution:resolution.value,container:container.value,natural,duck,backdrop:backdrop.checked,snap:snapEnabled,zoom:zoomLevel}};
}
function restoreVoice(tts){
    const provider=tts.provider==="本地 TTS（OpenAI 兼容）"?config.localTts:tts.provider;
    ttsSelect.value=config.tts.includes(provider)?provider:config.edgeTts;voiceOptions();
    if(tts.voice && provider!==config.localTts){if(!Array.from($("voiceSelect").options).some(o=>o.value===tts.voice))$("voiceSelect").add(new Option(tts.voice,tts.voice));$("voiceSelect").value=tts.voice}
    for(const [id,value,suffix] of [["rate",tts.rate??10,"%"],["vol",tts.volume??0,"%"],["pitch",tts.pitch??0,"Hz"]]){
        $(id+"Slider").value=parseInt(value,10);updateSliderLabel(id,$(id+"Slider").value,suffix);
    }
    $("timelineVoiceLabel").textContent=$("voiceSelect").selectedOptions[0]?.text||"";
}
function restoreOptions(doc){
    const {ai={},tts={},audio={},studio={},subtitles:style={}}=doc;
    visionSelect.value=Object.hasOwn(config.vision,ai.provider)?ai.provider:defaultSettings.ai.provider;
    providerChanged(ai);
    narrationPrefs={...narrationDefaults,...studio.narration};
    pronunciations={...(studio.pronunciations||{})};
    restoreVoice(tts);
    generate.checked=audio.generate_voiceover??true;muteSource.checked=audio.mute_original??false;musicVolume=audio.background_volume??.2;
    duck=!!studio.duck;backdrop.checked=studio.backdrop??true;burn.checked=style.burn??true;
    fontSize.value=style.size??42;noteSize.value=style.annotation_size??30;position=style.position||[.5,.92];
    updateSubtitleFontSize(fontSize.value);$("noteSizeVal").textContent=noteSize.value+" px";
    $("liveSubtitleText").classList.toggle("bg-black/65",backdrop.checked);
    setAlignMode(document.querySelectorAll(".align-btn")[studio.natural?1:0]);
    if(snapEnabled!==(studio.snap??true))toggleSnap();
    zoomLevel=studio.zoom||100;$("zoomLabel").textContent=zoomLevel+"%";
    resolution.value=studio.resolution||"1080p";container.value=studio.container||"MP4";
}
function renderLibrary(){
    const list=$("mediaList");list.replaceChildren();$("mediaCount").textContent=entries.size+" 项";
    if(!entries.size)list.innerHTML='<div class="media-empty"><strong>尚未导入视频素材</strong><small>点击上方或拖入本地视频</small></div>';
    for(const item of entries.values()){
        const card=template.cloneNode(true), labels=card.querySelector("[data-media-labels]").children;
        labels[0].textContent=item.name;const details=(item.details||"").replace(/\s+/g," ").trim().replace(/(\d+(?:\.\d+)?)\s*fps/i,(_,fps)=>Math.round(Number(fps))+"fps");
        labels[1].textContent=details||(item.hasAudio?"包含原声":"无声视频");
        labels[1].title=labels[1].textContent;
        if(item.poster){card.firstElementChild.style.backgroundImage="url("+item.poster+")";card.firstElementChild.style.backgroundSize="cover"}
        card.querySelector("span").textContent=formatShortTime(item.duration);
        card.classList.toggle("border-blue-500/35",item===activeMedia);
        card.onclick=()=>activate(item);
        const remove=card.querySelector("[data-remove-media]");
        remove.setAttribute("aria-label","移除 "+item.name);
        remove.onclick=event=>{
            event.stopPropagation();
            removeMedia(item);
        };
        list.append(card);
    }
    lucide.createIcons();
}
function releaseMedia(items){
    if(!items.length)return;
    const assets=list=>list.flatMap(m=>[m,m.track,m.bgm]).filter(Boolean);
    const keep=assets([...entries.values()]);
    const urls=a=>[a.url,a.poster,a.proxy].filter(Boolean);
    const used=new Set(keep.flatMap(urls)),ids=new Set(keep.map(a=>a.id));
    const removed=assets(items);
    api().release_media(removed.map(a=>a.id).filter(id=>id&&!ids.has(id)),
        removed.flatMap(urls).filter(url=>!used.has(url))).catch(()=>{});
}
async function removeMedia(item){
    if(!entries.has(item.id))return;
    const current=item===activeMedia;
    const cues=current?subtitles:item.cues;
    if(cues?.length&&!await studioConfirm({title:"移除视频素材？",desc:"移除「"+item.name+"」及其 "+cues.length+" 条脚本。磁盘上的视频文件会保留。",okText:"移除素材",danger:true}))return;
    const items=Array.from(entries.values()), index=items.indexOf(item);
    entries.delete(item.id);
    if(current){
        activate(items[index+1]||items[index-1]||null);
    }else{
        markDirty();
        renderLibrary();
    }
    releaseMedia([item]);
    showToast("已从项目中移除「"+item.name+"」");
}
function activate(item){
    if(item && item===activeMedia)return;
    clearChatSession();
    for(const kind of ["captions","captionReview","polish","translate","track","preview","strip","separate","proxy","music_proxy","export"])clearFeedback(kind);
    if(activeMedia){
        Object.assign(activeMedia,{cues:subtitles,track,undoStack,redoStack,tts:settings().tts,natural});
    }
    player.pause();audition.pause();narration.pause();resetCueSelection();
    revision++;markDirty();activeMedia=item;
    $("videoSubtitleOverlay").classList.toggle("draggable-subtitle",!!item);
    undoStack=item?.undoStack||[];redoStack=item?.redoStack||[];updateUndoRedoUI();
    if(item?.tts){
        restoreVoice(item.tts);
        natural=item.natural;
        setAlignMode(document.querySelectorAll(".align-btn")[natural?1:0]);
    }
    track=item?.track||null;
    if(track)narration.src=track.url;
    else{narration.removeAttribute("src");narration.load()}
    drawPeaks();
    subtitles=item?.cues||[];TOTAL_DURATION=item?.duration||0;currentTime=0;noteEl.textContent="";activeSubId=subtitles[0]?.id||0;
    bgm=item?.bgm||null;separation.checked=!!item?.separated;setMusic();
    if(item){player.src=item.proxy||item.url}else{player.removeAttribute("src");player.load()}
    $("emptyStage").classList.toggle("hidden",!!item);
    $("endTime").textContent=formatTimecode(TOTAL_DURATION);
    renderLibrary();refreshCues();updateRuler();syncPlaybackUI();taskStatus();
}
function refreshCues(){
    isBilingual=subtitles.some(s=>s.en);
    $("bilingualBadge").classList.toggle("hidden",!isBilingual);renderSubtitles();
}
function addMedia(items){
    for(const item of items){item.cues=normalize(item.cues||[]);entries.set(item.id,item)}
    if(items.length)activate(items.find(m=>m.active)||items[0]);
}
function projectData(){
    if(activeMedia)activeMedia.cues=subtitles;
    return {...settings(),output_directory:outputDir,active:activeMedia?.id,bgm:bgm?.id,
        eraseByMedia:Object.fromEntries(Array.from(entries).filter(([,m])=>m.erasure).map(([id,m])=>[id,m.erasure])),
        musicByMedia:Object.fromEntries(Array.from(entries,([id,m])=>[id,{bgm:m.bgm?.id,separated:!!m.separated}])),
        media:Object.fromEntries(Array.from(entries,([id,m])=>[id,serialize(m.cues)]))};
}
async function saveProject(draft){
    const data=projectData(), signature=JSON.stringify(data);
    if(draft&&(draftInFlight||(!entries.size&&!dirty)||lastDraft===signature))return;
    let name;
    if(draft)draftInFlight=true;
    try{name=await api().save_project(data,draft);clearFeedback("save")}catch(error){showToast(error.message||String(error),"warn","save",()=>saveProject(draft));return}finally{if(draft)draftInFlight=false}
    if(!name)return;
    if(draft){lastDraft=signature;markSaved("草稿已保存");return}
    $("projectTitle").textContent=name;
    if(signature===JSON.stringify(projectData())){
        dirty=false;markSaved("项目已保存");savedIndicator();return true;
    }
}
function reset(){
    clearChatSession();epoch++;activate(null);const previous=[...entries.values()];entries.clear();releaseMedia(previous);renderLibrary();restoreOptions(defaultSettings);lastDraft="";dirty=false;
    outputDir="";$("projectTitle").textContent="未命名项目";markSaved("新项目");
}
async function newProject(){if(!dirty||await studioConfirm({title:"新建项目？",desc:"当前未保存的更改将被放弃。",okText:"新建项目",danger:true}))reset()}
async function openProject(draft){
    if(dirty&&!await studioConfirm({title:"打开项目？",desc:"当前工作区将被替换，未保存的更改将丢失。",okText:"继续打开",danger:true}))return;
    await job("open",token=>api().open_project(token,draft),result=>{
        reset();restoreOptions(result.project);addMedia(result.media);bgm=activeMedia?.bgm||result.bgm;
        if(activeMedia)activeMedia.bgm=bgm;setMusic();outputDir=result.project.output_directory||"";
        $("projectTitle").textContent=result.name;dirty=false;markSaved("项目已打开");
    },false);
}
// Feedback stays in the layout so it never covers transport or synthesis controls.
const feedbackSlots = new Map();
function slotFor(kind){
    if(kind==="novel" && document.querySelector(".novel-editor"))return document.querySelector(".novel-editor .inline-feedback");
    if(kind.startsWith("erase_"))return document.querySelector(".erase-dialog .inline-feedback")||$("scriptFeedback");
    if(kind==="clone")return $("cloneFeedback");
    const locations={
        voices:["button[onclick*=\"runAction('voices')\"]",1],strip:["button[onclick*=\"runAction('strip')\"]",1],
        retake:["#changedSynthBtn",1],test:["button[onclick*=\"runAction('test')\"]",1],track:["#batchSynthBtn",0],
        preview:["#previewVoiceBtn",1],separate:["#separate",2],clone:["#cloneVoiceName",1],
        import:["#dropZone",0],export:["#exportProgressWrap",0],
    };
    if(!locations[kind])return $("scriptFeedback");
    if(!feedbackSlots.has(kind)){
        const [selector,levels]=locations[kind];let anchor=document.querySelector(selector);
        if(!anchor)return $("scriptFeedback");
        for(let i=0;i<levels;i++)anchor=anchor.parentElement;
        const slot=document.createElement("div");slot.className="inline-feedback";slot.setAttribute("aria-live","polite");
        anchor.after(slot);feedbackSlots.set(kind,slot);
    }
    return feedbackSlots.get(kind);
}
function showToast(message,type="info",kind="general",retry=null){
    const dialog=document.querySelector(".studio-dialog:modal")||document.querySelector("dialog[open]");
    let slot=slotFor(kind);
    if(dialog&&kind==="general"){
        slot=dialog.querySelector(".inline-feedback");
        if(!slot){slot=document.createElement("div");slot.className="inline-feedback";slot.setAttribute("aria-live","polite");dialog.append(slot)}
    }
    slot.querySelectorAll("[data-feedback]").forEach(node=>{if(node.dataset.feedback===kind)node.remove()});
    const line=document.createElement("div");line.dataset.feedback=kind;line.className=type;
    line.textContent=(type==="success"?"✓ ":"")+message;
    if(retry){
        const button=document.createElement("button");button.type="button";button.textContent="重试";
        button.onclick=()=>{line.remove();retry()};line.append(button);
    }
    slot.append(line);
    if(type!=="warn")setTimeout(()=>line.remove(),type==="success"?2000:3000);
}
function clearFeedback(kind){
    document.querySelectorAll("[data-feedback]").forEach(n=>{if(n.dataset.feedback===kind)n.remove()});
}
function captionTask(){
    return Array.from(pending.values()).find(job=>job.kind==="captions");
}
$("pauseCaption").onclick=async()=>{
    const ctx=captionTask();
    if(!ctx||ctx.stopping)return;
    const paused=!ctx.paused;
    $("pauseCaption").disabled=true;
    try{
        if(await api().pause_captions(ctx.token,paused))ctx.paused=paused;
    }finally{taskStatus()}
};
$("cancelCaption").onclick=async()=>{
    const ctx=captionTask();
    if(!ctx||ctx.stopping)return;
    ctx.stopping=true;taskStatus();
    try{await api().cancel_job(ctx.token)}
    catch(error){ctx.stopping=false;taskStatus();showToast(error.message,"warn","captions")}
};
function taskStatus(){
    if(exitDialog.open)queueMicrotask(refreshExitDialog);
    const jobs=Array.from(pending.values()).filter(ctx=>ctx.epoch===epoch&&(!ctx.guard||ctx.media===activeMedia?.id));
    const caption=captionTask();
    $("captionControls").hidden=!caption;
    if(caption){
        $("pauseCaption").textContent=caption.paused?"继续":"暂停";
        $("pauseCaption").disabled=$("cancelCaption").disabled=!caption.started||!!caption.stopping;
        if(!jobs.includes(caption))jobs.push(caption);
    }
    const ctx=caption||jobs.at(-1),node=$("scriptStatus");
    const message=ctx?"◌ "+ctx.statusText+(ctx.percent==null?"":" · "+Math.round(ctx.percent)+"%"):"";
    node.textContent=caption?.stopping?"正在取消解析…":caption?.paused?"已暂停 · "+message:message;
    node.title=jobs.map(job=>job.statusText).join("\n");
}
function job(kind,start,done,guard=true,finish=()=>{},retry=null){
    const token=crypto.randomUUID();
    const ctx={kind,token,epoch,revision,media:activeMedia?.id,done,guard,finish,retry,statusText:taskLabels[kind]||({import:"导入视频",open:"打开项目"})[kind]||kind};
    if(activeMedia && ["captions","polish","translate","track","retake"].includes(kind)){
        ctx.owner=activeMedia;
        ctx.editVersion=activeMedia.editVersion||0;
    }
    pending.set(token,ctx);clearFeedback(kind);taskStatus();
    return Promise.resolve().then(()=>start(token)).then(result=>{
        if(!result){pending.delete(token);finish();taskStatus()}
        else if(kind==="captions"){ctx.started=true;taskStatus()}
        return result;
    }).catch(error=>{pending.delete(token);finish();taskStatus();showToast(error.message||String(error),"warn",kind,retry)});
}
window.studioEvent=e=>{
    if(e.kind==="sampleDrop"){
        if($("cloneDrop").hidden || $("cloneDrop").disabled || $("cloneModal").classList.contains("hidden"))return;
        if(e.status==="done")setReference(e.result);else $("cloneProgress").textContent=e.message;
        return;
    }
    if(e.kind==="drop"&&e.status==="done"){addMedia(e.result);return}
    if(e.kind==="drop"&&e.status==="error"){showToast(e.message,"warn","import",importVideos);return}
    const ctx=pending.get(e.job);if(!ctx)return;
    if(e.status==="progress"){
        if(ctx.kind==="novel" && $("novelStatus"))$("novelStatus").textContent=e.message+" · "+Math.round(e.percent||0)+"%";
        if(e.message)ctx.statusText=e.message;
        if(e.percent!=null)ctx.percent=e.percent;
        taskStatus();
        if(e.kind.startsWith("erase_")){
            const status=document.querySelector(".erase-dialog output");
            if(status)status.textContent=e.message+(e.percent==null?"":" · "+Math.round(e.percent)+"%");
        }
        if(e.kind==="clone"&&e.message)$("cloneProgress").textContent=e.message;
        if(e.kind==="export"){
            if(e.percent!=null){const p=Math.round(e.percent);$("exportPercent").textContent=p+"%";$("exportBar").style.width=p+"%"}
            if(e.message)$("exportProgressWrap").firstElementChild.firstElementChild.textContent=e.message;
        }
        return;
    }
    pending.delete(e.job);ctx.finish();taskStatus();
    if(ctx.epoch!==epoch)return;
    if(ctx.owner){
        const item=ctx.owner;
        if(entries.get(item.id)!==item || (item.editVersion||0)!==ctx.editVersion)return;
        if(item!==activeMedia){
            if(e.status==="done"){
                if(ctx.kind==="track"){applyMeasuredTiming(item.cues,e.result);dropTrack(item);item.track=e.result}
                else if(ctx.kind==="retake")dropTrack(item);
                else{
                    item.undoStack=[...(item.undoStack||[]),JSON.stringify(item.cues)].slice(-25);
                    item.redoStack=[];
                    item.cues=normalize(e.result);
                    item.editVersion=ctx.editVersion+1;
                    dropTrack(item);
                    markDirty();
                }
                showToast(item.name+" · "+taskLabels[ctx.kind]+"已完成","success",ctx.kind);
            }else showToast(item.name+" · "+(e.message||"任务已停止"),e.status==="cancelled"?"info":"warn",ctx.kind);
            return;
        }
    }else if((ctx.kind==="proxy"&&ctx.media!==activeMedia?.id) || (ctx.guard&&(ctx.media!==activeMedia?.id||ctx.revision!==revision)))return;
    if(ctx.kind==="test"&&ctx.serviceRevision!==serviceRevision)return;
    if(e.status!=="done"){
        if(ctx.kind==="proxy"&&activeMedia)activeMedia.converting=false;
        if(ctx.kind==="captions"&&e.status==="cancelled"){
            showToast("解析已取消。再次生成时自动续接已保存的片段。","info","captions");return;
        }
        showToast(e.message||"任务失败",e.status==="cancelled"?"info":"warn",ctx.kind,e.status==="cancelled"?null:ctx.retry);
        return;
    }
    try{ctx.done(e.result)}catch(error){showToast(error.message,"warn",ctx.kind,ctx.retry)}
};
async function importVideos(){
    await job("import",token=>api().import_videos(token),addMedia,false,()=>{},importVideos);
}
async function importSubs(){
    if(!activeMedia)return showToast("请先导入视频","warn");
    const rows=await api().subtitles("import");
    if(rows){saveHistory();resetCueSelection();subtitles=normalize(rows);refreshCues()}
}
async function exportSRT(){const path=await api().subtitles("export",serialize());if(path)showToast("字幕已保存："+path,"success")}
const taskLabels={novel:"小说配音",erase_preview:"预览字幕擦除效果",erase_video:"擦除画面字幕",retake:"重配本句",test:"测试视觉服务",voices:"刷新在线音色",captions:"分析视频画面",polish:"润色脚本",translate:"翻译脚本",preview:"生成试听",track:"合成全片配音",export:"导出视频",separate:"提取原片伴奏",clone:"克隆音色",proxy:"转换预览格式",music_proxy:"转换配乐预览格式",strip:"移除内封字幕"};
async function runAction(kind,extra={}){
    if(["test","captions","polish","translate"].includes(kind)){
        const issue=modelIssue(kind==="test"||kind==="captions");
        if(issue){
            switchInspectorTab("engine");
            (modelPreset.disabled?visionSelect:modelField.hidden?modelPreset:modelField).focus();
            return showToast(issue,"warn","test");
        }
    }
    if(!activeMedia&&!["test","voices","clone","preview"].includes(kind))return showToast("请先导入视频","warn",kind);
    if(Array.from(pending.values()).some(x=>x.kind===kind))return showToast("该任务正在执行");
    if((["track","translate","polish"].includes(kind)||(kind==="export"&&generate.checked&&!bgm&&!activeMedia?.separated&&!activeMedia?.erasure))&&!subtitles.length)return showToast("请先添加脚本","warn",kind);
    const requestedMedia=activeMedia;
    try{await waitForTaskKey(kind,extra)}catch(error){showToast(error.message||String(error),"warn",kind,()=>runAction(kind,extra));return}
    if(requestedMedia!==activeMedia)return;
    const data={...settings(),output_directory:outputDir,mediaId:activeMedia?.id,rows:serialize(),erasure:activeMedia?.erasure||null,bgm:bgm?.id,separated:!!activeMedia?.separated,...extra};
    if(["captions","test","voices","proxy","music_proxy","separate","strip","clone"].includes(kind))data.rows=[];
    const btn={track:$("batchSynthBtn"),preview:$("previewVoiceBtn"),captions:$("aiMenuBtn"),export:$("startExportBtn")}[kind];
    if(btn)btn.disabled=true;
    if(kind==="export")$("exportProgressWrap").classList.remove("hidden");
    const retry=()=>runAction(kind,extra);
    const serviceAtStart=serviceRevision;
    return job(kind,token=>{
        if(kind==="test"){
            pending.get(token).serviceRevision=serviceAtStart;
            visionResult="测试中";updateServiceStatus();
        }
        if(kind==="retake"){pending.get(token).cueId=extra.cueId;paintCuePlan()}
        if(kind==="export")exportJob=token;
        return api().task(kind,token,data);
    },result=>{
        if(["translate","polish","captions"].includes(kind)){
            saveHistory();resetCueSelection();subtitles=normalize(result);refreshCues();
            const review=kind==="captions"?result.flatMap((row,i)=>row.reviewLimit==null?[]:[i+1]):[];
            const warning=kind==="captions"&&result[0]?.captionWarning;
            if(warning)showToast(warning,"warn","captionReview");
            if(review.length){
                const ids=review.slice(0,5).join("、")+(review.length>5?" 等":"");
                showToast("已生成 "+result.length+" 条字幕，第 "+ids+" 条可能读得过快，请在配音前精简。","warn",kind);
            }else showToast(({captions:"字幕已生成",polish:"脚本已润色",translate:"翻译已完成"})[kind],"success",kind);
        }
        if(kind==="preview"||kind==="retake"){
            if(kind==="retake"){player.pause();changed();seekTime(extra.cueStart||0)}
            if(lastAudition)releaseMedia([lastAudition]);lastAudition=result;
            audition.src=result.url;audition.play();scheduleCuePlan(true);
        }
        if(kind==="track"){applyMeasuredTiming(subtitles,result);dropTrack(activeMedia);activeMedia.track=track=result;narration.src=result.url;drawPeaks();syncSound();scheduleCuePlan(true);
            if(extra.reviewStart!==undefined){
                if(!isAiAudioMode)toggleAudioCompare();
                seekTime(Math.max(0,extra.reviewStart-1));player.play().catch(()=>{});
            }
            if(result.overrun>0){
                showToast("配音超出视频 "+result.overrun.toFixed(1)+" 秒，片尾会被截断。请提高语速、精简台词或选择按字幕时长对齐。","warn","track");
                return;
            }
            const fast=result.fast||[],adjusted=result.adjusted?.length||0;
            const message=adjusted?"已按实测时长延长 "+adjusted+" 条字幕":"配音已就绪，可播放试听";
            showToast(message+(fast.length?"。第 "+fast.slice(0,5).join("、")+(fast.length>5?" 等":"")+" 条仍偏快，建议精简。":""),fast.length?"warn":"success","track")}
        if(kind==="test"&&serviceAtStart===serviceRevision){
            visionResult="视觉已验证";updateServiceStatus();showToast(result,"success","test");
        }
        if(kind==="proxy"){activeMedia.proxy=result;player.src=result}
        if(kind==="music_proxy"&&bgm?.id===data.bgm){bgm.proxy=result;music.src=result;syncSound(true)}
        if(kind==="voices"){config.voices[config.edgeTts]={...config.voices[config.edgeTts],...result};voiceOptions();showToast("已刷新","success","voices")}
        if(kind==="export"){
            closeExportModal();
            if(result.overrun)showToast("视频已导出，片尾有 "+result.overrun.toFixed(1)+" 秒配音超出视频长度。请提高语速或选择按字幕时长对齐后重新导出。","warn","export");
            else showToast("已导出："+result,"success");
        }
        if(kind==="separate"){activeMedia.muteBeforeSeparation=muteSource.checked;bgm=result;activeMedia.bgm=result;activeMedia.separated=true;separation.checked=true;muteSource.checked=true;setMusic();markDirty();showToast("已分离并载入伴奏，可播放试听或导出视频","success","separate")}
        if(kind==="strip")addMedia([result]);
        if(kind==="clone"){
            if(result.provider===config.cloneTts)config.cloneInstalled=true;
            config.voices[result.provider][result.name]=result.voice;ttsSelect.value=result.provider;voiceOptions();
            $("voiceSelect").value=result.voice;$("timelineVoiceLabel").textContent=result.name;changed();
            closeCloneModal();showToast("克隆音色已保存，可点击试听","success");
        }
    },!["export","test","voices","clone","proxy"].includes(kind),()=>{
        if(kind==="test"&&serviceAtStart===serviceRevision&&visionResult==="测试中"){
            visionResult="未通过";updateServiceStatus();
        }
        if(btn)btn.disabled=false;
        if(kind==="retake")paintCuePlan();
        if(kind==="clone"){$("cloneProgress").textContent="";updateCloneForm(false)}
        if(["preview","retake","track","export"].includes(kind))scheduleCuePlan(true);
        if(kind==="export")exportJob=null;
        if(kind==="separate")separation.checked=!!activeMedia?.separated;
    },retry);
}
function applyMeasuredTiming(rows,result){
    if(!result.adjusted?.length)return;
    for(const [i,end] of result.adjusted){
        if(rows[i]?.autoEnd!=null)rows[i].end=end;
    }
    if(rows===subtitles)refreshCues();
    markDirty();
}
const narrationDefaults={style:"智能匹配",density:"自然",mode:"自动",custom:""};
let narrationPrefs={...narrationDefaults};
function aiGenerateSubtitles(){
    if(!activeMedia)return showToast("请先导入视频","warn");
    if(captionTask())return showToast("已有视频正在解析");
    if(modelIssue())return runAction("captions");
    const owner=activeMedia;
    const {d,body,button}=panel(subtitles.length?"重新生成内容字幕":"AI 生成内容字幕","sparkles");
    d.classList.add("narration-dialog");
    const styles=["智能匹配","自然口播","纪录片解说","旅行风景","软件操作教程","产品介绍","科普解说","短视频口播","第一人称讲述","自定义提示词"];
    body.innerHTML='<div class="narr-source"><span></span><small></small></div>'+
        '<label class="audit-field">旁白风格<select id="narrStyle"></select></label>'+
        '<label class="audit-field" id="narrPromptBox" hidden>自定义提示词<textarea id="narrPrompt" rows="4" maxlength="800" placeholder="例如：像教朋友一样讲清操作目的，等网页加载时留白。"></textarea></label>'+
        '<fieldset><legend>旁白密度</legend><div class="narr-density"></div><small id="narrDensityHelp"></small></fieldset>'+
        '<label class="audit-field">画面分析方式<select id="narrMode"><option value="自动">自动选择</option><option>高清关键帧</option><option>时间码拼图</option></select></label>'+
        '<small id="narrModeHelp"></small><div class="narr-confirm"></div>';
    body.querySelector(".narr-source span").textContent=owner.name;
    body.querySelector(".narr-source small").textContent=modelField.value;
    const style=$("narrStyle"),prompt=$("narrPrompt"),mode=$("narrMode");
    for(const name of styles)style.add(new Option(name,name));
    style.value=styles.includes(narrationPrefs.style)?narrationPrefs.style:styles[0];
    prompt.value=narrationPrefs.custom||"";
    mode.value=narrationPrefs.mode;if(!mode.value)mode.value="自动";
    const densities={"精简":"只讲关键变化，给画面留出更多空白。","自然":"把相关画面串成完整的口播，重复操作和等待时留白。","详细":"保留更多操作和细节，仍按朗读时长控制字数。"};
    for(const name of Object.keys(densities)){
        const label=document.createElement("label"),input=document.createElement("input");
        input.type="radio";input.name="narrDensity";input.value=name;
        input.checked=name===(Object.hasOwn(densities,narrationPrefs.density)?narrationPrefs.density:"自然");
        label.append(input,document.createTextNode(name));body.querySelector(".narr-density").append(label);
    }
    const density=()=>body.querySelector('input[name="narrDensity"]:checked').value;
    function explain(){
        $("narrPromptBox").hidden=style.value!=="自定义提示词";
        $("narrDensityHelp").textContent=densities[density()];
        const video=directVideoModel();
        $("narrModeHelp").textContent=mode.value==="时间码拼图"?"每张拼图最多 9 帧，适合风景或连续动作。小字较多时建议改用高清关键帧。":
            mode.value==="高清关键帧"?"逐张保留细节，分批发送，适合录屏、网页或有文字的画面。":
            video?"分段发送压缩后的无声视频，极短片段使用关键帧。":"根据题材和画面选择拼图或高清关键帧，教程优先保留文字细节。";
    }
    body.onchange=explain;explain();
    body.querySelector(".narr-confirm").textContent=subtitles.length?"生成成功后替换当前字幕，可撤销。":"先看完整段视频，再挑重点讲，不必每个画面都配字幕。";
    button("取消",()=>d.close());
    button("开始生成",()=>{
        if(owner!==activeMedia){d.close();return}
        const custom=style.value==="自定义提示词"?prompt.value.trim():"";
        if(style.value==="自定义提示词"&&!custom){prompt.focus();prompt.setCustomValidity("请填写旁白要求");prompt.reportValidity();return}
        narrationPrefs={style:style.value,density:density(),mode:mode.value,custom};
        d.close();clearFeedback("captionReview");
        runAction("captions",{narration:{...narrationPrefs}});
    });
    prompt.oninput=()=>prompt.setCustomValidity("");
}
function aiTranslateSubtitles(){runAction("translate")}
function aiPolishSubtitles(){runAction("polish")}
function previewVoiceSound(id){
    const row=subtitles.find(s=>s.id===(id||activeSubId))||subtitles[0];
    runAction("preview",{rows:row?serialize([row]):[{start:0,end:60,text:"你好，这是一段配音试听。"}]});
}
let pronunciations={};
let planTimer, planVersion=0, lastPlan="", readyCues=new Map();
function paintCuePlan(){
    const missing=subtitles.filter(s=>readyCues.get(s.id)===false);
    const btn=$("changedSynthBtn");
    btn.disabled=!missing.length;
    btn.querySelector("span").textContent=missing.length?"重配改动的 "+missing.length+" 句":"重配改动句";
    const retake=Array.from(pending.values()).find(x=>x.kind==="retake" && x.media===activeMedia?.id && x.epoch===epoch);
    for(const group of document.querySelectorAll("[data-take-id]")){
        const id=Number(group.dataset.takeId),ready=readyCues.get(id);
        const state=retake?.cueId===id?"loading":ready===true?"done":ready===false?"dirty":"unknown";
        group.dataset.state=state;
        group.querySelector(".cue-label").textContent=state==="loading"?"合成中":state==="done"?"已配":"待检查";
        group.querySelector(".cue-retake").disabled=state==="loading";
    }
}
function scheduleCuePlan(force=false){
    if(!config)return;
    if(force)lastPlan=null;
    const version=++planVersion;
    clearTimeout(planTimer);
    planTimer=setTimeout(async()=>{
        const rows=serialize(),ids=subtitles.map(s=>s.id),{tts,studio}=settings();
        const signature=JSON.stringify([activeMedia?.id,ids,rows,tts,studio.pronunciations]);
        if(!force&&signature===lastPlan){paintCuePlan();return}
        try{
            const valid=rows.map((r,i)=>r.text.trim()&&r.end>r.start?i:-1).filter(i=>i>=0);
            const flags=valid.length?await api().cue_plan({rows:valid.map(i=>rows[i]),tts,studio}):[];
            if(version!==planVersion)return;
            lastPlan=signature;readyCues=new Map(valid.map((i,j)=>[ids[i],flags[j]]));
        }catch{if(version!==planVersion)return;lastPlan="";readyCues.clear()}
        paintCuePlan();
    },160);
}
function retakeCue(id){
    const row=subtitles.find(s=>s.id===id);
    if(row)runAction("retake",{rows:serialize([row]),cueStart:row.start,cueId:id});
}
function synthesizeChanged(){
    const first=subtitles.find(s=>readyCues.get(s.id)===false);
    if(first)runAction("track",{reviewStart:first.start});
}
function invalidateOtherTracks(){
    for(const item of entries.values()){
        if(item===activeMedia)continue;
        dropTrack(item);
        item.editVersion=(item.editVersion||0)+1;
    }
}
function editDictionary(){
    const {d,body,button}=panel("项目发音词典","book-open");
    const label=document.createElement("label");
    label.className="audit-field";label.textContent="每行填写一组「原词=读音」。单句纠音优先。";
    const input=document.createElement("textarea");
    input.className="dict-text";input.rows=8;input.placeholder="UI=优艾";
    input.value=Object.entries(pronunciations).map(([word,reading])=>word+"="+reading).join("\n");
    label.append(input);body.append(label);
    button("保存",()=>{
        const entries=Object.create(null);
        for(const line of input.value.split(/\r?\n/)){
            if(!line.trim())continue;
            const pos=line.indexOf("="),word=line.slice(0,pos).trim(),reading=line.slice(pos+1).trim();
            if(pos<1||!word||!reading||Object.hasOwn(entries,word)){
                input.setCustomValidity("请检查重复词条或缺少原词、读音的行");input.reportValidity();return;
            }
            entries[word]=reading;
        }
        pronunciations=entries;
        invalidateOtherTracks();changed();d.close();
    });
    input.oninput=()=>input.setCustomValidity("");
    button("取消",()=>d.close());
}
function batchSynthesizeAll(){runAction("track")}
function startExport(){runAction("export")}
const sampleAudio=new Audio();
function cloneTime(sec){
    const ticks=Math.floor(Math.max(0,sec||0)*10);
    return String(Math.floor(ticks/600)).padStart(2,"0")+":"+String(Math.floor(ticks/10)%60).padStart(2,"0")+"."+ticks%10;
}
function plotCloneWave(canvas,values,color){
    const ctx=canvas.getContext("2d"),w=canvas.width,h=canvas.height;
    ctx.clearRect(0,0,w,h);
    const step=w/values.length;
    values.forEach((v,i)=>{const size=Math.max(2,Math.sqrt(v)*h);
        ctx.fillStyle=color;ctx.fillRect(i*step,(h-size)/2,Math.max(1,step-1),size)});
}
function stopSamplePlayback(){
    sampleAudio.pause();sampleAudio.removeAttribute("src");sampleAudio.load();
}
function setReference(sample){
    stopSamplePlayback();reference=sample;
    $("sampleCard").hidden=!sample;$("cloneProgress").textContent="";
    if(!sample)return;
    $("sampleCaption").textContent=sample.name;
    $("sampleDuration").textContent=cloneTime(sample.duration);
    const good=sample.duration>=2 && sample.duration<=30;
    $("sampleGrade").textContent=good?"时长极佳":sample.duration<2?"不足 2 秒":"超过 30 秒";
    $("sampleGrade").classList.toggle("vc-good",good);
    plotCloneWave($("sampleWave"),sample.peaks||[],"#60a5fa");
}
async function selectSample(){
    if($("cloneDrop").disabled)return;
    try{const sample=await api().choose_audio("sample");if(sample)setReference(sample)}
    catch(error){$("cloneProgress").textContent=error.message||String(error)}
}
$("cloneDrop").onclick=selectSample;
$("sampleRemove").onclick=()=>setReference(null);
function playbackIcon(){
    const playing=!sampleAudio.paused;
    $("samplePlay").setAttribute("aria-label",playing?"暂停试听":"播放参考音频");
    $("samplePlay").innerHTML=playing?'<i data-lucide="pause"></i>':'<i data-lucide="play"></i>';
    lucide.createIcons();
}
sampleAudio.onplay=sampleAudio.onpause=sampleAudio.onended=playbackIcon;
$("samplePlay").onclick=async()=>{
    const sample=reference,seq=recordSeq;
    if(!sample || cloneRecording || recordWaiting)return;
    if(!sampleAudio.paused){sampleAudio.pause();return}
    try{
        if(!sampleAudio.getAttribute("src"))sampleAudio.src=sample.preview||sample.url;
        try{await sampleAudio.play()}
        catch(error){
            if(error.name!=="NotSupportedError" || sample.preview)throw error;
            sample.preview=await api().sample_preview(sample.id);
            if(reference!==sample || seq!==recordSeq || $("cloneModal").classList.contains("hidden"))return;
            sampleAudio.src=sample.preview;await sampleAudio.play();
        }
    }catch(error){if(error.name!=="AbortError")$("cloneProgress").textContent="无法试听："+(error.message||error)}
};
function cloneSource(upload){
    $("micPane").hidden=upload;$("cloneDrop").hidden=!upload;
    $("micTab").setAttribute("aria-pressed",!upload);$("fileTab").setAttribute("aria-pressed",upload);
}
$("micTab").onclick=()=>cloneSource(false);$("fileTab").onclick=()=>cloneSource(true);
const clonePrompts=[$("cloneExample").textContent,"打开视频，跟着画面一步一步操作，就能完成今天的练习。","清晨的阳光穿过窗帘，桌上的咖啡还冒着热气。"];
let promptIndex=0;
$("nextExample").onclick=()=>{$("cloneExample").textContent=clonePrompts[++promptIndex%clonePrompts.length]};
function updateCloneForm(working=Array.from(pending.values()).some(x=>x.kind==="clone")){
    const local=$("cloneMethod").value==="local",locked=working||cloneRecording||recordWaiting;
    $("cloneTextBox").hidden=!local;
    $("cloneBadge").textContent=local?(config.cloneInstalled?"本地已就绪":"待下载模型"):"阿里云";
    $("cloneBadge").classList.toggle("vc-good",local&&config.cloneInstalled);
    $("cloneHint").textContent=local?"音频仅留存本机处理，支持 2~30 秒清晰干声。":"创建音色时，参考录音的前 30 秒将上传到阿里云。";
    $("cloneFootHint").textContent=local?(config.cloneInstalled?"本机处理":"首次下载约 156 MiB"):"使用阿里云克隆服务";
    $("startCloneBtn").querySelector("span").textContent=working?"正在创建…":local&&!config.cloneInstalled?"下载模型并创建音色":"创建克隆音色";
    $("startCloneBtn").setAttribute("aria-busy",working);
    for(const id of ["startCloneBtn","cloneMethod","cloneMic","micTab","fileTab","cloneDrop","nextExample","sampleRemove","samplePlay"])$(id).disabled=locked;
    $("cloneRecord").disabled=working||recordWaiting;
    $("cloneRecord").dataset.active=cloneRecording;
    $("micWave").querySelector("span").hidden=cloneRecording;
    $("micWave").querySelector("canvas").hidden=!cloneRecording;
}
document.addEventListener("keydown",event=>{
    if(!$("exitConfirmDialog").open&&!$("cloneModal").classList.contains("hidden")){
        if(event.key==="Escape"){event.preventDefault();closeCloneModal()}
        if(event.key==="Escape")event.stopImmediatePropagation();
    }
},true);
$("cloneModal").addEventListener("keydown",event=>event.stopPropagation());
let cloneRecording=false,recordWaiting=false,recordSeq=0,micTimer;
async function loadMicrophones(){
    const select=$("cloneMic"),previous=select.value;
    try{
        const devices=await api().microphone_devices();
        select.replaceChildren(new Option("系统默认麦克风",""),...devices.map(d=>new Option(d.name,String(d.id))));
        if(devices.some(d=>String(d.id)===previous))select.value=previous;
    }catch{$("cloneProgress").textContent="无法列出麦克风，请检查 Windows 输入设备设置。"}
}
async function stopCloneRecording(discard=false){
    if(!cloneRecording||recordWaiting)return;
    const seq=recordSeq;
    clearInterval(micTimer);recordWaiting=true;updateCloneForm();
    try{
        const sample=await api().finish_microphone(discard);
        if(!discard && seq===recordSeq && sample){
            setReference(sample);
            if($("cloneMethod").value==="local"&&!cloneTranscript.value.trim())$("cloneProgress").textContent="照读了推荐台词？点「填入示范稿」即可。";
        }
    }catch(error){if(seq===recordSeq)$("cloneProgress").textContent=error.message||String(error)}
    finally{
        cloneRecording=false;recordWaiting=false;$("cloneRecord").textContent="开始录制参考音";updateCloneForm();
    }
}
function cancelCloneRecording(){
    recordSeq++;stopCloneRecording(true);
}
$("cloneRecord").onclick=async()=>{
    if(recordWaiting)return;
    if(cloneRecording){await stopCloneRecording();return}
    const seq=++recordSeq;
    stopSamplePlayback();$("micClock").textContent="00:00.0";
    recordWaiting=true;updateCloneForm();
    $("cloneProgress").textContent="正在打开麦克风…";
    try{
        const device=$("cloneMic").value;
        const name=await api().start_microphone(device===""?null:Number(device));
        if(seq!==recordSeq){await api().finish_microphone(true);return}
        cloneRecording=true;$("cloneRecord").textContent="停止并使用录音";
        $("cloneProgress").textContent="正在录音 · "+name;
        const start=performance.now(),levels=Array(30).fill(0);
        let polling=false;
        function tick(){
            const elapsed=(performance.now()-start)/1000;
            $("micClock").textContent=cloneTime(Math.min(30,elapsed));
            if(elapsed>=30){stopCloneRecording();return}
            if(polling)return;
            polling=true;
            api().microphone_level().then(level=>{
                if(seq!==recordSeq || !cloneRecording)return;
                levels.shift();levels.push(level);plotCloneWave($("micWave").querySelector("canvas"),levels,"#fb7185");
            }).catch(()=>{}).finally(()=>polling=false);
        }
        tick();micTimer=setInterval(tick,100);
    }catch(error){if(seq===recordSeq)$("cloneProgress").textContent=error.message||String(error)}
    finally{recordWaiting=false;updateCloneForm()}
};
const cloneTranscript=$("cloneTranscript");
cloneTranscript.addEventListener("input",()=>{
    $("cloneTextError").hidden=true;
    cloneTranscript.removeAttribute("aria-invalid");
});
$("useCloneExample").onclick=()=>{
    cloneTranscript.value=$("cloneExample").textContent;
    cloneTranscript.dispatchEvent(new Event("input"));
    cloneTranscript.focus();
};
function startVoiceClone(){
    const mode=$("cloneMethod").value, transcript=$("cloneTranscript").value.trim();
    if(!reference)return showToast("请选择或录制参考人声","warn","clone");
    if(mode==="local"&&!transcript){
        $("cloneTextError").hidden=false;
        cloneTranscript.setAttribute("aria-invalid","true");
        cloneTranscript.focus();
        return;
    }
    updateCloneForm(true);$("cloneProgress").textContent="正在准备音色…";
    runAction("clone",{mode,transcript:mode==="local"?transcript:"",sampleId:reference.id,name:$("cloneVoiceName").value||"专属音色"})
        .finally(()=>updateCloneForm());
}
function separateMusic(box){
    if(box.checked){box.checked=false;runAction("separate")}
    else if(activeMedia?.separated){activeMedia.separated=false;muteSource.checked=activeMedia.muteBeforeSeparation??false;activeMedia.bgm=null;bgm=null;setMusic();markDirty()}
}
function setMusic(){music.pause();if(bgm)music.src=bgm.proxy||bgm.url;else{music.removeAttribute("src");music.load()}music.loop=true;syncSound()}
function drawPeaks(){
    const svg=$("audioWaveformSvg");svg.replaceChildren();
    const empty=!activeMedia||!track?.peaks?.length;
    $("audioWaveContainer").classList.toggle("wave-empty",empty);
    if(empty)return;
    const path=document.createElementNS("http://www.w3.org/2000/svg","path");
    path.setAttribute("d",track.peaks.map((p,i)=>"M"+(400*i/track.peaks.length)+" "+(20-p*20)+"v"+(40*p)).join(" "));
    path.setAttribute("stroke","currentColor");svg.append(path);
}
function syncSound(force=false){
    player.muted=isAiAudioMode&&(solo||muteSource.checked);
    player.volume=isAiAudioMode&&(track||bgm) ? .18:1;
    music.volume=musicVolume;
    for(const [audio,enabled,loop] of [[narration,track&&!voiceMuted&&isAiAudioMode,false],[music,bgm&&!solo&&isAiAudioMode,true]]){
        if(!enabled||player.paused){audio.pause();continue}
        const t=loop&&Number.isFinite(audio.duration)?player.currentTime%audio.duration:player.currentTime;
        if(Number.isFinite(t)&&(force||Math.abs(audio.currentTime-t)>.28))audio.currentTime=t;
        if(audio.paused)audio.play().catch(()=>{});
    }
    if(duck&&track?.peaks?.length&&!voiceMuted&&isAiAudioMode){
        const i=Math.min(track.peaks.length-1,Math.floor(player.currentTime/Math.max(.01,TOTAL_DURATION)*track.peaks.length));
        if(track.peaks[i]>.025)music.volume=musicVolume*.25;
    }
}
function togglePlay(){if(!activeMedia)return showToast("请先导入视频");if(player.paused)player.play().catch(e=>showToast(e.message,"warn"));else player.pause()}
function seekTime(sec){if(activeMedia){player.currentTime=Math.max(0,Math.min(TOTAL_DURATION,sec));currentTime=player.currentTime;syncPlaybackUI();syncSound(true)}}
function viewSpan(){return Math.max(.001,TOTAL_DURATION*100/zoomLevel)}
function viewStart(){const span=viewSpan();return Math.max(0,Math.min(TOTAL_DURATION-span,Math.floor(currentTime/span)*span))}
function updateRuler(){const marks=$("timelineRuler").querySelectorAll("span");marks.forEach((m,i)=>m.textContent=formatShortTime(viewStart()+viewSpan()*i/Math.max(1,marks.length-1)))}
function zoomTimeline(delta){zoomLevel=Math.max(100,Math.min(400,zoomLevel+delta));$("zoomLabel").textContent=zoomLevel+"%";updateRuler();refreshCues();updatePlayheadUI()}
function handleTimelineClick(e){
    const rect=e.currentTarget.getBoundingClientRect();
    let t=viewStart()+(e.clientX-rect.left)/rect.width*viewSpan();
    if(snapEnabled)for(const s of subtitles){for(const p of [s.start,s.end])if(Math.abs(p-t)<6*viewSpan()/rect.width)t=p}
    seekTime(t);
}
function toggleTrackMute(btn,name){
    if(name==="字幕轨"){hideSubs=!hideSubs;$("videoSubtitleOverlay").classList.toggle("hidden",hideSubs||!burn.checked)}
    else voiceMuted=!voiceMuted;
    btn.classList.toggle("text-rose-300",name==="字幕轨"?hideSubs:voiceMuted);syncSound();
}
function toggleTrackSolo(btn){solo=!solo;btn.classList.toggle("text-amber-300",solo);syncSound()}
const exitDialog=$("exitConfirmDialog");
const exitPrimary=exitDialog.querySelector(".exit-primary");
const exitDiscard=exitDialog.querySelector(".exit-discard");
const exitCancel=exitDialog.querySelector(".exit-cancel");
let exitSaving=false, exitClosing=false;

function exitTasks(){
    const labels=Array.from(pending.values(),job=>job.statusText+
        (job.percent==null?"":" · "+Math.round(job.percent)+"%"));
    if(typeof chatBusy!=="undefined"&&chatBusy)labels.push("AI 助手正在生成回复");
    return labels;
}
function refreshExitDialog(){
    if(!exitDialog.open||exitSaving||exitClosing)return;
    const tasks=exitTasks(),busy=tasks.length>0;
    if(!busy&&!dirty){exitDialog.close();return}
    const mode=busy?"busy":"dirty",switched=exitDialog.dataset.mode!==mode;
    exitDialog.dataset.mode=mode;
    $("exitHeading").textContent=busy?"后台任务正在运行，确定退出？":"退出前是否保存更改？";
    $("exitDetail").textContent=busy?tasks.join("\n"):
        "项目「"+$("projectTitle").textContent.trim()+"」有未保存的编辑内容，直接退出可能会丢失最近修改。";
    exitDiscard.textContent=busy?"仍要强制退出":"不保存退出";
    exitPrimary.textContent=busy?"继续等待":"保存并退出";
    exitCancel.hidden=busy;
    if(switched){$("exitSaveStatus").textContent="";exitPrimary.focus()}
}
async function finishExit(){
    if(exitClosing)return;
    exitClosing=true;
    try{await api().force_close_window()}
    catch(error){exitClosing=false;showToast(error.message||String(error),"warn");refreshExitDialog()}
}
window.requestAppExit=function(){
    if(exitSaving||exitClosing)return;
    if(!dirty&&!exitTasks().length){finishExit();return}
    if(!exitDialog.open){
        exitDialog.dataset.mode="";$("exitSaveStatus").textContent="";exitDialog.showModal();
    }
    refreshExitDialog();
};
exitDialog.querySelector(".exit-x").onclick=exitCancel.onclick=()=>exitDialog.close();
exitDiscard.onclick=finishExit;
exitDialog.addEventListener("cancel",e=>{if(exitSaving||exitClosing)e.preventDefault()});
exitPrimary.onclick=async()=>{
    if(exitSaving||exitClosing)return;
    if(exitDialog.dataset.mode==="busy"){exitDialog.close();return}
    exitSaving=true;
    const buttons=exitDialog.querySelectorAll("button");
    buttons.forEach(button=>button.disabled=true);
    $("exitSaveStatus").textContent="正在保存项目…";
    try{
        const saved=await saveProject(false);
        if(saved&&!dirty&&!exitTasks().length){await finishExit();return}
        $("exitSaveStatus").textContent=saved?"请等待当前任务完成。":"项目尚未保存。";
    }finally{
        exitSaving=false;buttons.forEach(button=>button.disabled=false);
        refreshExitDialog();if(exitDialog.open&&!exitClosing)exitPrimary.focus();
    }
};
function fullscreenVideo(){if(document.fullscreenElement)document.exitFullscreen();else $("videoPlayerFrame").requestFullscreen()}
function insertPause(id){
    const s=subtitles.find(x=>x.id===id);saveHistory();s.spoken=(s.spoken||s.text)+"[停顿]";editCue(id);
}
function insertPronunciation(id){editCue(id)}
function panel(title,icon){
    const d=document.createElement("dialog");
    d.className="studio-dialog";d.setAttribute("aria-label",title);
    d.innerHTML='<header><i></i><h2></h2><button type="button" aria-label="关闭"><i data-lucide="x"></i></button></header><div class="dialog-body"></div><footer></footer>';
    d.querySelector("header>i").dataset.lucide=icon;
    d.querySelector("h2").textContent=title;
    d.querySelector("header button").onclick=()=>d.close();
    const body=d.querySelector(".dialog-body"),footer=d.querySelector("footer");
    function field(caption,value,type="text",container=body){
        const label=document.createElement("label");label.className="audit-field";label.textContent=caption;
        const input=document.createElement(type==="textarea"?"textarea":"input");
        if(type!=="textarea")input.type=type;
        input.value=value;label.append(input);container.append(label);return input;
    }
    function button(name,fn){
        const b=document.createElement("button");b.type="button";b.textContent=name;b.onclick=fn;
        if(name==="取消")footer.prepend(b);else{b.className="dialog-primary";footer.append(b)}
        return b;
    }
    d.addEventListener("close",()=>d.remove(),{once:true});
    document.body.append(d);lucide.createIcons();d.showModal();return {d,body,field,button};
}
function studioConfirm({title,desc,okText="确认",danger=false}){
    const {d,body,button}=panel(title,"triangle-alert");
    const p=document.createElement("p");p.textContent=desc;body.append(p);
    const cancel=button("取消",()=>d.close());
    button(okText,()=>d.close("ok")).classList.toggle("dialog-danger",danger);
    cancel.focus();
    return new Promise(resolve=>d.addEventListener("close",()=>resolve(d.returnValue==="ok"),{once:true}));
}
function editCue(id){
    const s=subtitles.find(x=>x.id===id);if(!s)return;
    const {d,body,field,button}=panel("编辑脚本片段","captions");
    const grid=document.createElement("div");grid.className="dialog-times";body.append(grid);
    const start=field("开始（秒）",s.start,"number",grid),end=field("结束（秒）",s.end,"number",grid);
    start.step=end.step="0.01";
    const spoken=field("发音文本",s.spoken||s.text,"textarea");
    const hint=document.createElement("small");hint.textContent="[停顿] 表示 0.5 秒";spoken.before(hint);
    const note=field("画面注释",s.note||""),translation=field("英文字幕",s.en||"");
    const select=$("voiceSelect").cloneNode(true);select.removeAttribute("id");select.removeAttribute("onchange");
    select.prepend(new Option("跟随全局音色",""));select.value=s.voice||"";
    const label=document.createElement("label");label.className="audit-field";label.textContent="单句专属音色";label.append(select);body.append(label);
    button("保存",()=>{if(!(+start.value>=0&&+end.value>+start.value&&+end.value<=TOTAL_DURATION+.1))return showToast("请检查时间范围","warn");
        saveHistory();if(s.start!==+start.value||s.end!==+end.value)s.autoEnd=null;Object.assign(s,{start:+start.value,end:+end.value,spoken:spoken.value===s.text?"":spoken.value,note:note.value,en:translation.value,voice:select.value,voice_provider:ttsSelect.value});subtitles.sort((a,b)=>a.start-b.start);refreshCues();d.close()});
    button("取消",()=>d.close());
}
function openEraseDialog(){
    if(!activeMedia || player.readyState<2)return showToast("请先导入视频，等待画面加载后再框选字幕","warn");
    player.pause();
    const media=activeMedia, mediaId=media.id, start=player.currentTime;
    const {d,body,button}=panel("擦除画面字幕","scan-line");
    d.classList.add("erase-dialog");
    body.innerHTML='<label class="audit-field">擦除方式<select class="erase-mode"><option value="fast">快速擦除 · 简单背景</option><option value="vsr_fast">VSR AI 修复 · 速度优先</option><option value="vsr">VSR AI 修复 · 逐帧</option></select></label><p class="erase-help">在当前画面拖动框住字幕。快速擦除使用选区周围的像素补全背景。</p><div class="erase-stage"><canvas></canvas><span class="erase-region" hidden></span></div><video class="erase-result" controls playsinline hidden></video><output aria-live="polite"></output><div class="inline-feedback"></div>';
    const stage=body.querySelector(".erase-stage"),canvas=stage.querySelector("canvas"),box=stage.querySelector("span");
    const result=body.querySelector("video"),status=body.querySelector("output");
    const scale=Math.min(1,1000/player.videoWidth,620/player.videoHeight);
    canvas.width=Math.max(1,Math.round(player.videoWidth*scale));canvas.height=Math.max(1,Math.round(player.videoHeight*scale));
    canvas.getContext("2d").drawImage(player,0,0,canvas.width,canvas.height);
    let anchor=null, region=null, running=null;
    function point(event){
        const r=canvas.getBoundingClientRect();
        return [Math.max(0,Math.min(1,(event.clientX-r.left)/r.width)),Math.max(0,Math.min(1,(event.clientY-r.top)/r.height))];
    }
    function draw(event){
        const [x,y]=point(event),[a,b]=anchor;
        region=[Math.min(a,x),Math.min(b,y),Math.max(a,x),Math.max(b,y)];
        paintRegion();
    }
    function paintRegion(){
        const [l,t,r,f]=region;
        Object.assign(box.style,{left:l*100+"%",top:t*100+"%",width:(r-l)*100+"%",height:(f-t)*100+"%"});
        box.hidden=false;
    }
    stage.onpointerdown=e=>{
        if(running||!e.isPrimary||e.button!==0)return;
        anchor=point(e);stage.setPointerCapture(e.pointerId);draw(e);status.textContent="";
    };
    stage.onpointermove=e=>{if(anchor&&e.isPrimary)draw(e)};
    stage.onpointerup=e=>{
        if(!anchor||!e.isPrimary)return;
        draw(e);anchor=null;
        if((region[2]-region[0])*canvas.width<2||(region[3]-region[1])*canvas.height<2){
            region=null;box.hidden=true;status.textContent="请拖动鼠标框出字幕区域。";
        }
    };
    stage.onpointercancel=()=>{anchor=null;region=null;box.hidden=true};
    const back=button("重新框选",()=>{
        result.pause();result.removeAttribute("src");result.load();result.hidden=true;stage.hidden=false;back.hidden=true;
        status.textContent="可在原画面重新框选。";
    });
    back.hidden=true;
    const mode=body.querySelector(".erase-mode");
    mode.onchange=()=>{
        if(!result.hidden)back.click();
        body.querySelector(".erase-help").textContent=mode.value==="vsr_fast"
            ?"CPU 每秒最多修复 6 帧，适合背景变化较慢的镜头。快速运动时可切换逐帧模式。"
            :mode.value==="vsr"
            ?"框住字幕，VSR 会参考相邻帧修复选区。CPU 处理较慢，建议先预览 5 秒。"
            :"在当前画面拖动框住字幕。快速擦除使用选区周围的像素补全背景。";
    };
    if(media.erasure){
        region=[...media.erasure.region];mode.value=media.erasure.mode;mode.onchange();paintRegion();
    }
    function previewErasure(){
        if(!region)return showToast("请先拖动框选要擦除的字幕","warn");
        if(running)return;
        const kind="erase_preview";
        const data={mediaId,region:[...region],start,mode:mode.value};
        result.pause();
        clear.disabled=mode.disabled=test.disabled=save.disabled=back.disabled=true;
        status.textContent="正在生成预览…";
        job(kind,token=>{
            running=token;
            return api().task(kind,token,data);
        },asset=>{
            result.src=asset;result.hidden=false;stage.hidden=true;back.hidden=false;
            status.textContent="擦除效果预览";result.play().catch(()=>{});
        },true,()=>{
            running=null;clear.disabled=mode.disabled=test.disabled=save.disabled=back.disabled=false;status.textContent="";
        });
    }
    const clear=button("取消此素材的擦除",()=>{
        delete media.erasure;markDirty();d.close();showToast("已取消导出时擦除字幕");
    });
    clear.hidden=!media.erasure;
    clear.classList.remove("dialog-primary");
    const test=button("预览 5 秒",previewErasure);
    test.classList.remove("dialog-primary");
    const save=button("应用到导出",()=>{
        if(!region)return showToast("请先拖动框选要擦除的字幕","warn");
        media.erasure={mode:mode.value,region:[...region]};markDirty();d.close();
        showToast("已应用到当前素材，导出视频时会先擦除旧字幕。","success");
    });
    function dismiss(){
        if(running){api().cancel_job(running);status.textContent="正在取消…"}else d.close();
    }
    d.querySelector("header button").onclick=dismiss;
    d.addEventListener("cancel",e=>{e.preventDefault();dismiss()});
    button("取消",dismiss);
    d.addEventListener("close",()=>{result.pause();result.removeAttribute("src");result.load()},{once:true});
}

function musicDialog(){
    const {d,body,button}=panel("背景音乐设置","music");
    body.innerHTML='<div class="music-card"><i data-lucide="music-2"></i><strong></strong><button type="button">更换</button><button type="button">清除</button></div><label class="audit-field">背景音乐音量 <output></output><input type="range" min="0" max="100" class="studio-slider"></label><label class="music-switch">旁白出现时压低背景音乐<input type="checkbox" role="switch"></label>';
    let chosen=bgm;
    const card=body.querySelector(".music-card"),[choose,clear]=card.querySelectorAll("button");
    const refresh=()=>{card.querySelector("strong").textContent=chosen?.name||"未选择背景音乐";clear.disabled=!chosen};
    refresh();choose.onclick=async()=>{const item=await api().choose_audio("bgm");if(item){chosen=item;refresh()}};
    clear.onclick=()=>{chosen=null;refresh()};
    const gain=body.querySelector("[type=range]"),toggle=body.querySelector("[type=checkbox]");
    gain.value=Math.round(musicVolume*100);toggle.checked=duck;
    const originalVolume=musicVolume,originalDuck=duck;
    gain.oninput=()=>{musicVolume=+gain.value/100;body.querySelector("output").textContent=gain.value+"%";syncSound()};
    toggle.onchange=()=>{duck=toggle.checked;syncSound()};gain.oninput();
    d.addEventListener("close",()=>{
        if(d.returnValue!=="save"){musicVolume=originalVolume;duck=originalDuck;syncSound()}
    },{once:true});
    button("取消",()=>d.close());button("完成",()=>{
        if(activeMedia?.separated && chosen?.id!==bgm?.id){activeMedia.separated=false;separation.checked=false;muteSource.checked=activeMedia.muteBeforeSeparation??false}
        bgm=chosen;if(activeMedia)activeMedia.bgm=chosen;musicVolume=+gain.value/100;duck=toggle.checked;
        setMusic();syncSound();markDirty();d.close("save");
    });lucide.createIcons();
}
function playIcon(){const b=$("playPauseBtn");b.replaceChildren();const i=document.createElement("i");i.dataset.lucide=player.paused?"play":"pause";i.className="w-4 h-4 fill-current";b.append(i);lucide.createIcons();syncSound(true)}
player.addEventListener("play",playIcon);player.addEventListener("pause",playIcon);
player.addEventListener("seeked",()=>syncSound(true));
player.addEventListener("timeupdate",()=>{currentTime=player.currentTime;syncPlaybackUI();syncSound();
    if(lastView!==viewStart()){lastView=viewStart();refreshCues();updateRuler()}
    $("liveNote").textContent=subtitles.find(s=>currentTime>=s.start&&currentTime<s.end)?.note||"";
});
player.addEventListener("error",()=>{if(!activeMedia)return;if(!activeMedia.proxy&&!activeMedia.converting){activeMedia.converting=true;runAction("proxy")}else showToast("该素材的预览解码失败","warn")});
const captionPlane=$("captionPlane");
const noteEl=document.createElement("span");noteEl.id="liveNote";captionPlane.append(noteEl);
noteSize.addEventListener("input",subtitlePlacement);
function bindControlSettings(){
    for(const [select,field,callback] of [[visionSelect,visionKey,providerChanged],[ttsSelect,ttsKey,voiceOptions]]){
        select.onchange=()=>{callback();if(select===visionSelect)rememberVision();else changed()};
        field.onchange=()=>{if(field.value.trim())writeKey(select,field,field.value.trim())};
        field.onkeydown=e=>{if(e.key==="Enter")field.blur()};
        $(field===visionKey?"clearVisionKey":"clearTtsKey").onclick=()=>{field.value="";writeKey(select,field,"")};
    }
    $("rateSlider").addEventListener("input",applyManualRate);
    document.querySelectorAll("#tabPanel-voice input:not(#rateSlider),#voiceSelect").forEach(el=>el.addEventListener("change",()=>{
        if(![generate,muteSource,separation].includes(el))changed();else syncSound();
    }));
    for(const el of [modelField,endpoint]){
        el.addEventListener("input",()=>{
            if(el===modelField&&!modelField.hidden)manualModels.set(visionSelect.value,modelField.value.trim());
            updateModelHint();clearFeedback("test");invalidateService();
        });
        el.addEventListener("change",rememberVision);
    }
}
function cacheSize(n){
    return n>=1024**3?(n/1024**3).toFixed(2)+" GB":(n/1024**2).toFixed(1)+" MB";
}
async function refreshCacheUsage(clear=false){
    const btn=$("cacheClear"),label=$("cacheUsage");
    if(btn.disabled)return;
    btn.disabled=true;
    try{
        const stats=await (clear?api().clear_cache():api().cache_usage());
        label.textContent=(clear?"已清理 "+cacheSize(stats.freed)+" · ":"")+"已用 "+cacheSize(stats.size)+" / 1 GB · 优先保留最近使用的配音"+(stats.skipped?"，部分文件正在使用":"");
        if(clear)scheduleCuePlan(true);
    }catch(e){label.textContent=e.message||"暂时无法读取缓存"}
    finally{btn.disabled=false}
}
$("cacheClear").onclick=async()=>{
    if(await studioConfirm({title:"清理配音缓存？",desc:"清理后，重新配音可能需要再次调用在线服务。不会删除项目、原片、已导出音频、音色或密钥。",okText:"清理缓存"}))refreshCacheUsage(true);
};
async function initializeWorkspace(){
    config=await api().bootstrap();studioTheme.restore(config.theme);config.savedKeys.forEach(p=>savedKeys.add(p));opts(visionSelect,Object.fromEntries(Object.keys(config.vision).map(x=>[x,x])));
    visionSelect.value=config.selectedVision;
    opts(ttsSelect,Object.fromEntries(config.tts.map(x=>[x,x])));ttsSelect.value=config.edgeTts;providerChanged();voiceOptions();
    for(const [i,v] of ["1080p","2160p","720p"].entries())resolution.options[i].value=v;
    resolution.add(new Option("原始分辨率","原始"));container.options[0].value="MP4";container.options[1].value="MOV";
    if(config.voiceWarning)showToast("云端音色配置损坏，本次已跳过加载，原文件已保留。","warn");
    bindControlSettings();defaultSettings=settings();renderLibrary();drawPeaks();updateRuler();refreshCues();
    $("browseExport").onclick=async()=>{
        const chosen=await api().choose_directory();
        if(chosen){outputDir=chosen;$("exportPath").value=chosen;markDirty()}
    };

    $("startExportBtn").previousElementSibling.onclick=()=>{if(exportJob)api().cancel_job(exportJob);else closeExportModal()};
    $("projectTitle").parentElement.title="恢复自动保存的草稿";
    setInterval(()=>saveProject(true).catch(e=>showToast(e.message,"warn")),20000);
    document.addEventListener("change",e=>{if(activeMedia&&e.target!==$("batchRole")&&e.target.matches("input:not([type=password]),select"))markDirty()});
    wireScrubbing();document.body.dataset.ready="true";
}
function playLaunchIntro(){
    const intro=$("launchIntro"),brand=$("launchBrand"),veil=$("launchVeil"),word=$("launchWord");
    if(matchMedia("(prefers-reduced-motion: reduce)").matches){
        intro.hidden=true;return Promise.resolve();
    }
    const bars=[...$("launchIcon").children];
    const clamp=v=>Math.max(0,Math.min(1,v));
    const ease=v=>{v=clamp(v);return v*v*(3-2*v)};
    return new Promise(resolve=>{
        let start;
        function paint(now){
            start??=now;
            const t=now-start,move=ease((t-620)/490),enter=ease(t/180);
            const target=$("brandIcon").getBoundingClientRect();
            const x=(innerWidth-brand.offsetWidth)/2,y=(innerHeight-64)/2;
            brand.style.transform=`translate(${x+(target.left-x)*move}px,${y+(target.top-y)*move}px) scale(${(.96+.04*enter)*(1-.5*move)})`;
            brand.style.opacity=(.15+.85*enter)*(1-ease((t-965)/170));
            word.style.opacity=ease((t-65)/210);
            veil.style.opacity=1-ease((t-680)/460);
            bars.forEach((bar,i)=>{bar.style.transform=`scaleY(${.65+.35*enter+.36*Math.sin(Math.PI*clamp((t-45*i)/340))})`});
            if(t<1150)requestAnimationFrame(paint);
            else {intro.hidden=true;resolve()}
        }
        requestAnimationFrame(paint);
    });
}
window.addEventListener("pywebviewready",async()=>{
    const header=document.querySelector("header");
    const projectControls=[header.nextElementSibling,header.firstElementChild,
        ...header.querySelectorAll("button")].filter(
            el=>el.id!=="retryStartup"&&!el.closest('[aria-label="窗口控制"]'));
    projectControls.forEach(el=>el.inert=true);
    document.body.setAttribute("aria-busy","true");
    $("startupStatus").hidden=false;
    $("launchIntro").hidden=matchMedia("(prefers-reduced-motion: reduce)").matches;
    await api().show_workspace();
    const introDone=playLaunchIntro();
    try {
        await Promise.all([initializeWorkspace(),introDone]);
        $("startupStatus").hidden=true;
        document.body.removeAttribute("aria-busy");
        projectControls.forEach(el=>el.inert=false);
        startUpdates().catch(()=>{});
    } catch(error) {
        $("startupStatus").textContent="工作区加载失败";
        $("startupStatus").title=error.message||String(error);
        $("retryStartup").hidden=false;
    }
}, {once:true});


// ASS defines the type size by the font's full vertical metrics on a 1080-high canvas.
const captionMetrics=document.createElement("canvas").getContext("2d");
function assEmRatio(weight){
    captionMetrics.font=weight+' 256px "Microsoft YaHei UI"';
    const m=captionMetrics.measureText("字幕Ag");
    return 256/(m.fontBoundingBoxAscent+m.fontBoundingBoxDescent);
}
const captionRatio=assEmRatio(400),noteRatio=assEmRatio(700);
function subtitlePlacement(){
    const boxW=player.clientWidth,boxH=player.clientHeight;
    if(!boxW||!boxH)return;
    const aspect=player.videoWidth&&player.videoHeight?player.videoWidth/player.videoHeight:boxW/boxH;
    const w=Math.min(boxW,boxH*aspect),h=Math.min(boxH,boxW/aspect),scale=h/1080;
    Object.assign(captionPlane.style,{left:(player.offsetLeft+(boxW-w)/2)+"px",top:(player.offsetTop+(boxH-h)/2)+"px",width:w+"px",height:h+"px"});
    captionPlane.style.setProperty("--sub-em",fontSize.value*scale*captionRatio+"px");
    captionPlane.style.setProperty("--translation-em",noteSize.value*scale*captionRatio+"px");
    captionPlane.style.setProperty("--translation-line",noteSize.value*scale+"px");
    captionPlane.style.setProperty("--sub-line",fontSize.value*scale+"px");
    Object.assign(noteEl.style,{fontSize:noteSize.value*scale*noteRatio+"px",lineHeight:noteSize.value*scale+"px",left:(70/1920*100)+"%",top:(52/1080*100)+"%"});
    const overlay=$("videoSubtitleOverlay");
    overlay.style.left=position[0]*100+"%";overlay.style.top=position[1]*100+"%";
}
new ResizeObserver(subtitlePlacement).observe(player);
player.addEventListener("loadedmetadata",subtitlePlacement);
player.addEventListener("resize",subtitlePlacement);
const overlay=$("videoSubtitleOverlay");
overlay.addEventListener("pointerdown",e=>{if(activeMedia)overlay.setPointerCapture(e.pointerId)});
overlay.addEventListener("pointermove",e=>{
    if(!overlay.hasPointerCapture(e.pointerId))return;
    const r=captionPlane.getBoundingClientRect();
    position=[Math.max(.04,Math.min(.96,(e.clientX-r.left)/r.width)),Math.max(.1,Math.min(.96,(e.clientY-r.top)/r.height))];
    markDirty();subtitlePlacement();
});
overlay.addEventListener("pointerup",e=>{if(overlay.hasPointerCapture(e.pointerId))overlay.releasePointerCapture(e.pointerId)});

function wireScrubbing(){
    for(const surface of [$("timelineRuler"),$("timelineSubtitleTrack"),$("audioWaveContainer").parentElement]){
        let dragging=false, start=0;
        surface.addEventListener("pointerdown",e=>{start=e.clientX;dragging=false});
        surface.addEventListener("pointermove",e=>{
            if(!(e.buttons&1)||(!dragging&&Math.abs(e.clientX-start)<3))return;
            if(!dragging){surface.setPointerCapture(e.pointerId);dragging=true}
            handleTimelineClick(e);
        });
        surface.addEventListener("pointerup",e=>{
            if(surface.hasPointerCapture(e.pointerId))surface.releasePointerCapture(e.pointerId);
            if(dragging)surface.addEventListener("click",ev=>{ev.preventDefault();ev.stopImmediatePropagation()},{once:true,capture:true});
        });
    }
}

function resetCueSelection(){
    multiSelection.clear();selectionAnchor=null;selectingCues=false;
}
function setCueSelectionMode(enabled){
    resetCueSelection();
    selectingCues=enabled;
    renderSubtitles();
}
function toggleCueSelection(id,range=false){
    const anchor=range?subtitles.findIndex(s=>s.id===selectionAnchor):-1;
    const end=subtitles.findIndex(s=>s.id===id);
    if(end<0)return;
    if(anchor>=0){
        for(let i=Math.min(anchor,end);i<=Math.max(anchor,end);i++)multiSelection.add(subtitles[i].id);
    }else{
        if(multiSelection.has(id))multiSelection.delete(id);else multiSelection.add(id);
        selectionAnchor=id;
    }
    renderSubtitles();
}
function selectAllCues(){
    selectingCues=true;selectionAnchor=null;
    if(multiSelection.size===subtitles.length)multiSelection.clear();
    else for(const s of subtitles)multiSelection.add(s.id);
    renderSubtitles();
}
function updateCueSelectionBar(){
    const count=multiSelection.size;
    if(!subtitles.length)resetCueSelection();
    const open=selectingCues||count>0;
    $("multiSelectBar").hidden=!open;
    $("enterCueSelection").hidden=open||!subtitles.length;
    $("scriptSection").classList.toggle("selecting-cues",open);
    $("batchCount").textContent=count?"已选 "+count+" 条":"点击行号选择";
    $("selectAllCues").textContent=count===subtitles.length?"清空选择":"全选";
    $("batchRole").disabled=$("batchDelete").disabled=!count;
    $("batchRole").value="";
}
function applyBatchRole(value){
    const index=roles.indexOf(value);
    if(index<0||!multiSelection.size)return;
    const changedRows=subtitles.filter(s=>multiSelection.has(s.id)&&(s.roleIdx||0)!==index);
    $("batchRole").value="";
    if(!changedRows.length)return showToast("所选字幕已经是「"+value+"」语气");
    saveHistory();
    for(const row of changedRows){
        row.roleIdx=index;
        readyCues.delete(row.id);
    }
    refreshCues();
    showToast("已将 "+changedRows.length+" 条字幕改为「"+value+"」，可点击「重配改动句」","success");
}
for(const role of roles)$("batchRole").add(new Option(role,role));
async function deleteSelectedCues(){
    const selected=new Set(multiSelection),media=activeMedia;
    if(!selected.size||!await studioConfirm({title:"删除选中字幕？",desc:"将从当前脚本中删除 "+selected.size+" 条字幕。",okText:"删除字幕",danger:true})||media!==activeMedia)return;
    saveHistory();subtitles=subtitles.filter(s=>!selected.has(s.id));resetCueSelection();refreshCues();
}
document.addEventListener("keydown",e=>{
    if(e.key!=="Delete"||!multiSelection.size||e.target.matches("input,textarea,select")||document.querySelector("dialog[open]"))return;
    e.preventDefault();deleteSelectedCues();
});
const splitter=$("scriptSplitter"),scriptSection=$("scriptSection");
function sizeScript(height){
    const available=scriptSection.parentElement.clientHeight-$("timelineSection").offsetHeight-196;
    const size=Math.max(140,Math.min(height,innerHeight*.6,available));
    scriptSection.style.setProperty("--script-height",size+"px");
    splitter.setAttribute("aria-valuenow",Math.round(size));updatePlayheadUI();
}
let splitOrigin=null;
splitter.onpointerdown=e=>{
    if(e.button!==0)return;
    splitOrigin={y:e.clientY,height:scriptSection.offsetHeight};splitter.setPointerCapture(e.pointerId);
};
splitter.onpointermove=e=>{if(splitOrigin)sizeScript(splitOrigin.height+splitOrigin.y-e.clientY)};
splitter.onlostpointercapture=()=>{splitOrigin=null;updatePlayheadUI()};
splitter.onkeydown=e=>{if(["ArrowUp","ArrowDown"].includes(e.key)){e.preventDefault();sizeScript(scriptSection.offsetHeight+(e.key==="ArrowUp"?12:-12))}};
window.addEventListener("resize",()=>{if(scriptSection.style.getPropertyValue("--script-height"))sizeScript(scriptSection.offsetHeight)});
new ResizeObserver(updatePlayheadUI).observe($("timelineRuler"));

music.addEventListener("error",()=>{
    if(!bgm||bgm.converting||bgm.proxy)return;
    bgm.converting=true;runAction("music_proxy");
});

window.setMaximizeButton = maximized => {
    document.body.classList.toggle("window-maximized",maximized);
    const button = $("maximizeWindow");
    button.title = maximized ? "还原" : "最大化";
    button.setAttribute("aria-label", button.title);
    const icon = document.createElement("i");
    icon.dataset.lucide = maximized ? "copy" : "square";
    icon.className = "w-3.5 h-3.5";
    button.replaceChildren(icon);
    lucide.createIcons();
};

let novelDraft="",novelChapter=0;
function openNovel(){
    player.pause();
    const {d,body,button}=panel("小说配音","book-open");
    d.classList.add("novel-editor");
    body.innerHTML='<div class="novel-line"><button type="button">导入 TXT</button><select aria-label="朗读范围"></select></div><textarea aria-label="小说正文" placeholder="粘贴小说正文，或导入 TXT 文件。自动识别独立成行的章节标题。"></textarea><div class="novel-line"><select aria-label="朗读音色"></select><small></small></div><small>沿用配音面板的语速、音量和音调。在线服务会接收所选正文，请使用有权配音的文本。草稿仅在本次运行中保留。</small><audio hidden controls></audio><output id="novelStatus"></output><div class="inline-feedback"></div>';
    const [range,voice]=body.querySelectorAll("select"),input=body.querySelector("textarea"),load=body.querySelector("button"),audio=body.querySelector("audio"),status=body.querySelector("output");
    const tts=settings().tts;
    opts(voice,config.voices[tts.provider]);voice.value=tts.voice;
    body.querySelector("small").textContent=tts.provider+" · "+tts.rate;
    input.value=novelDraft;
    let starts=[],token,timer;
    function parse(){
        clearTimeout(timer);
        range.replaceChildren(new Option("全文","0"));starts=[0];
        for(const match of input.value.matchAll(/^[ \t]*(?:第[零〇一二三四五六七八九十百千万两\d]+[章回节卷部集]|chapter\s+\d+\b|序章|尾声|番外)[^\n]{0,65}$/gim)){
            range.add(new Option(match[0].trim(),String(starts.length)));starts.push(match.index);
        }
        range.selectedIndex=novelChapter<starts.length?novelChapter:0;
        count();
    }
    function selected(){const i=range.selectedIndex;return i>0?input.value.slice(starts[i],starts[i+1]):input.value}
    function count(){novelChapter=range.selectedIndex;status.textContent=selected().trim().length+" 字 · 试听前 120 字"}
    range.onchange=count;parse();
    input.oninput=()=>{novelChapter=0;clearTimeout(timer);timer=setTimeout(parse,250)};
    load.onclick=async()=>{
        if(input.value.trim()&&!await studioConfirm({title:"替换正文？",desc:"导入文件将替换当前小说草稿。",okText:"继续导入"}))return;
        try{const file=await api().novel_text();if(file){input.value=file.text;novelChapter=0;parse()}}catch(err){status.textContent=err.message}
    };
    const close=d.querySelector("header button"),preview=button("试听",()=>start(true)),save=button("导出 MP3",()=>start(false)),stop=button("取消",()=>api().cancel_job(token));
    stop.hidden=true;
    function busy(on){for(const el of [input,load,range,voice,close,preview,save])el.disabled=on;stop.hidden=!on}
    async function start(short){
        parse();const text=selected().trim();
        if(!text){input.focus();status.textContent="请先输入正文";return}
        audio.pause();audio.hidden=true;busy(true);status.textContent="准备合成…";
        try{await waitForKey(tts.provider)}
        catch{busy(false);status.textContent="密钥未能保存，请重新输入。";return}
        job("novel",id=>{token=id;return api().novel_audio(id,short?text.slice(0,161):text,{...tts,voice:voice.value},short)},result=>{
            if(short){audio.src=result;audio.hidden=false;audio.play().catch(()=>{});status.textContent="试听已就绪"}
            else status.textContent="已保存至 "+result;
        },false,()=>{busy(false);token=null;count()});
    }
    d.oncancel=e=>{if(input.disabled)e.preventDefault()};
    d.onclose=()=>{audio.pause();clearTimeout(timer);novelDraft=input.value};
}

async function startUpdates(){
    const prefs=await api().update_ready(),badge=$("versionCheck");
    badge.textContent="v"+prefs.version;
    if(prefs.novel&&!novelDraft){
        novelDraft=prefs.novel;
        api().acknowledge_novel(prefs.digest).catch(()=>{});
    }
    if(prefs.failed)showToast("更新失败，已恢复旧版本","warn","update",()=>check(true));
    let checking=false,showing=false,retryTimer,waiting;
    const idle=()=>!exitTasks().length&&!document.querySelector("dialog[open]")&&!draftInFlight;
    const persist=()=>api().update_preferences(prefs.auto,prefs.skip);
    const mb=n=>(n/1048576).toFixed(1)+" MB";
    async function check(manual=false,attempt=0){
        if(checking||showing||(!manual&&!prefs.auto))return;
        clearTimeout(retryTimer);
        clearTimeout(waiting);
        checking=true;
        badge.textContent="检查中…";
        let data;
        try{data=await api().update_check()}catch{data={error:"检查失败，请稍后重试"}}
        checking=false;
        badge.textContent="v"+prefs.version;
        if(data.error&&attempt<3&&prefs.auto)retryTimer=setTimeout(()=>check(false,attempt+1),60000);
        if(manual)display(data);
        else if(data.version&&data.version!==prefs.skip){
            const remind=()=>{
                if(!prefs.auto||prefs.skip===data.version)return;
                if(idle())display(data);
                else waiting=setTimeout(remind,1500);
            };
            remind();
        }
    }
    function display(data){
        showing=true;
        const {d,body,button}=panel(data.version?"发现新版本":"软件更新","refresh-cw");
        const msg=document.createElement("p"),label=document.createElement("label"),box=document.createElement("input");
        msg.style.cssText="white-space:pre-wrap;overflow-wrap:anywhere;max-height:32vh;overflow:auto;line-height:1.75";
        msg.textContent="当前版本 v"+prefs.version+"\n"+(data.error||(data.version?
            "最新版本 v"+data.version+" · "+mb(data.size)+"\n\n"+data.notes+"\n\n更新完成后将自动重启。":"已是最新版本"));
        box.type="checkbox";box.checked=prefs.auto;
        box.onchange=async()=>{prefs.auto=box.checked;await persist()};
        label.append(box," 自动检查更新");body.append(msg,label);
        d.onclose=()=>{showing=false};
        if(!data.version){
            button(data.error?"重试":"完成",()=>{d.close();if(data.error){showing=false;check(true)}});
            return;
        }
        const later=button("稍后提醒",()=>d.close()),skip=button("跳过此版本",async()=>{
            prefs.skip=data.version;await persist();d.close()
        });
        later.className=skip.className="";
        const install=button("立即更新",async()=>{
            if(exitTasks().length){msg.textContent="请等待当前任务完成后再更新";return}
            if(dirty&&!await saveProject(false)){msg.textContent="请先保存项目再更新";return}
            let cancelled=false;
            const cancel=()=>{cancelled=true;api().update_cancel();msg.textContent="正在取消…"};
            d.oncancel=e=>{e.preventDefault();cancel()};
            const close=d.querySelector("header button");
            close.onclick=cancel;later.onclick=cancel;later.textContent="取消下载";
            skip.hidden=true;install.disabled=true;msg.textContent="准备下载…";
            const bar=document.createElement("progress");bar.max=data.size;bar.style.width="100%";body.prepend(bar);
            let timer=setInterval(async()=>{
                const [n,s]=await api().update_progress();
                if(cancelled||!timer)return;
                bar.value=n;msg.textContent=n===data.size?"正在验证更新包…":
                    Math.floor(100*n/data.size)+"% · "+mb(s)+"/s · 剩余 "+mb(data.size-n);
            },500);
            try{
                const error=await api().update_download();
                clearInterval(timer);timer=null;
                if(cancelled){d.close();return}
                if(error){msg.textContent=error;return}
                msg.textContent="校验通过，正在等待空闲并重启…";
                while(!cancelled&&(exitTasks().length||draftInFlight))await new Promise(r=>setTimeout(r,500));
                if(cancelled){d.close();return}
                if(dirty&&!await saveProject(false)){msg.textContent="请先保存项目";return}
                if(!await api().update_install(novelDraft))msg.textContent="请结束录音或后台任务后重试";
            }catch{msg.textContent="无法安装更新，请检查写入权限后重试"}
            finally{
                api().update_discard().catch(()=>{});
                clearInterval(timer);timer=null;bar.remove();d.oncancel=null;
                close.onclick=later.onclick=()=>d.close();later.textContent="稍后提醒";
                install.disabled=false;install.textContent="重试";
            }
        });
    }
    badge.onclick=()=>check(true);
    setTimeout(()=>check(),5000);
    setInterval(()=>check(),21600000);
}
