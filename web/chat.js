"use strict";
const chatPanel=$("chatPanel"), chatInput=$("chatInput"), replyAudio=new Audio();
let chatHistory=[], chatVersion=0, chatBusy=false, chatModel="", reading=null, voicePrepared=false;

function stopReading(){
    if(reading){
        reading.controller.abort();
        reading.button.lastChild.textContent="朗读回复";
        reading=null;
    }
    replyAudio.pause();replyAudio.removeAttribute("src");replyAudio.load();
}
function readingChunks(text){
    const chunks=[];
    let rest=Array.from(text.trim());
    while(rest.length){
        const limit=chunks.length?90:36;
        let end=Math.min(rest.length,limit);
        if(rest.length>limit){
            const prefix=rest.slice(0,limit).join("");
            const boundary=[...prefix.matchAll(/[。！？!?；;\n]|\.(?=\s)/gu)].pop()
                || [...prefix.matchAll(/[，、,：:\s]/gu)].pop();
            if(boundary)end=Array.from(prefix.slice(0,boundary.index+1)).length;
        }
        const part=rest.splice(0,end).join("").trim();
        if(part)chunks.push(part);
    }
    return chunks;
}
function systemReplyVoice(text){
    const voices=window.speechSynthesis?.getVoices()||[];
    const language=/[\u3400-\u9fff]/u.test(text)?"zh":"en";
    return voices.find(v=>v.localService && v.lang.replace("_","-").toLowerCase()===(language==="zh"?"zh-cn":"en-us"))
        ||voices.find(v=>v.localService && v.lang.toLowerCase().startsWith(language));
}
function speakLocalPart(text,voice,signal,onStart){
    return new Promise((resolve,reject)=>{
        const speech=window.speechSynthesis,part=new SpeechSynthesisUtterance(text);
        part.voice=voice;part.lang=voice.lang;
        let finished=false;
        const finish=(error,cancel=false)=>{
            if(finished)return;
            finished=true;clearTimeout(timer);
            signal.removeEventListener("abort",abort);
            part.onstart=part.onend=part.onerror=null;
            if(cancel)speech.cancel();
            if(error)reject(error);else resolve();
        };
        const abort=()=>finish(null,true);
        const timer=setTimeout(()=>finish(new Error("系统语音未启动"),true),2500);
        part.onstart=()=>{clearTimeout(timer);onStart()};
        part.onend=()=>finish();part.onerror=()=>finish(new Error("系统语音不可用"));
        signal.addEventListener("abort",abort,{once:true});
        try{speech.speak(part)}catch(error){finish(error)}
    });
}
async function toggleReplyReading(button,text){
    const wasActive=reading?.button===button;
    stopReading();
    if(wasActive)return;
    const chunks=readingChunks(text);
    if(!chunks.length)return;
    const controller=new AbortController(),signal=controller.signal;
    reading={button,controller};
    button.lastChild.textContent="准备中 · 停止";
    // A prefetched request can finish after Stop, so settle errors immediately.
    const prepare=chunk=>api().read_chat_reply(chunk).then(url=>({url}),error=>({error}));
    try{
        const voice=systemReplyVoice(text);
        let first=0;
        if(voice){
            for(;first<chunks.length;first++){
                try{await speakLocalPart(chunks[first],voice,signal,()=>{button.lastChild.textContent="停止朗读"})}
                catch{break}
                if(signal.aborted)return;
            }
        }
        if(signal.aborted||first===chunks.length)return;
        let next=prepare(chunks[first]);
        for(let i=first;i<chunks.length;i++){
            const segment=await next;
            if(signal.aborted)return;
            if(segment.error)throw segment.error;
            replyAudio.src=segment.url;
            await new Promise((resolve,reject)=>{
                function finish(error){
                    replyAudio.removeEventListener("ended",end);
                    replyAudio.removeEventListener("error",fail);
                    signal.removeEventListener("abort",end);
                    if(error)reject(error);else resolve();
                }
                const end=()=>finish(),fail=()=>finish(new Error("播放失败"));
                replyAudio.addEventListener("ended",end);replyAudio.addEventListener("error",fail);
                signal.addEventListener("abort",end);
                replyAudio.play().then(()=>{
                    if(signal.aborted)return;
                    button.lastChild.textContent="停止朗读";
                    if(i+1<chunks.length)next=prepare(chunks[i+1]);
                },finish);
            });
            if(signal.aborted)return;
        }
    }catch{
        if(!signal.aborted)$("chatStatus").textContent="朗读失败，请重试。";
    }finally{if(reading?.controller===controller)stopReading()}
}
function resizeChatInput(){
    chatInput.style.height="auto";
    chatInput.style.height=Math.min(144,Math.max(44,chatInput.scrollHeight))+"px";
}
function chatContext(){
    const lines=subtitles.map((s,i)=>(i+1)+". "+s.text);
    const script=lines.join("\n").slice(0,6000);
    let count=0,offset=0;
    for(const line of lines){
        if(offset>=script.length)break;
        count++;offset+=line.length+1;
    }
    return {script,count};
}
function refreshChatContext(){
    if(!chatPanel.open)return;
    const pill=$("chatScript"),attached=pill.getAttribute("aria-pressed")==="true";
    pill.querySelector("span").textContent=attached?"已附当前字幕 · "+chatContext().script.length+"/6000字":"附上当前字幕";
}
let liveChat=null;
window.chatDelta=(token,text)=>{
    const job=liveChat;
    if(!job || job.token!==token || !text)return;
    const scroll=$("chatScroll"),follow=scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<72;
    if(!job.row){
        job.thinking.remove();
        job.row=document.createElement("article");
        job.row.className="assistant";
        job.p=document.createElement("p");
        job.row.append($("chatAvatarTemplate").content.cloneNode(true),job.p);
        $("chatLog").append(job.row);
    }
    job.p.append(document.createTextNode(text));
    if(follow)scroll.scrollTop=scroll.scrollHeight;
};
function stopChat(){
    const job=liveChat;
    if(!job)return;
    liveChat=null;chatVersion++;chatBusy=false;
    api().cancel_job(job.token).catch(()=>{});
    job.thinking.remove();
    if(job.row){
        const partial=job.p.textContent;
        job.row.remove();addMessage("assistant",partial);chatInput.value="";
    }else job.userRow.remove();
    $("chatStatus").textContent="已停止生成";
    syncCompose();chatInput.focus();
}
function syncCompose(){
    if(exitDialog.open)queueMicrotask(refreshExitDialog);
    chatInput.disabled=chatBusy;
    $("chatSend").hidden=chatBusy;
    $("chatStop").hidden=!chatBusy;
    $("chatSend").disabled=chatBusy||!chatInput.value.trim();
    $("chatWelcome").hidden=$("chatLog").childElementCount>0;
    resizeChatInput();refreshChatContext();
}
function clearChatSession(){
    if(liveChat)api().cancel_job(liveChat.token).catch(()=>{});
    liveChat=null;chatVersion++;chatHistory=[];chatBusy=false;stopReading();
    $("chatLog").replaceChildren();chatInput.value="";$("chatScript").setAttribute("aria-pressed","false");
    $("chatStatus").textContent="";chatPanel.querySelector(".inline-feedback").replaceChildren();
    syncCompose();
}
function syncChatModel(){
    const ai=settings().ai,current=JSON.stringify(ai);
    if(current!==chatModel){clearChatSession();chatModel=current}
    updateServiceStatus();
    $("chatModelLink").querySelector("span").textContent=[ai.provider,ai.model||config.vision[ai.provider]?.model].filter(Boolean).join(" · ");
}
function chatAction(bar,icon,label,handler){
    const button=document.createElement("button");
    const glyph=document.createElement("i");glyph.dataset.lucide=icon;
    button.append(glyph,document.createTextNode(label));button.onclick=handler;bar.append(button);
    return button;
}
async function copyReply(text){
    try{
        await navigator.clipboard.writeText(text);
    }catch{
        const field=document.createElement("textarea");field.value=text;
        field.style.cssText="position:fixed;opacity:0";chatPanel.append(field);
        const previous=document.activeElement;
        try{
            field.select();
            if(!document.execCommand("copy"))throw Error();
        }catch{showToast("复制失败，可选中回复文字手动复制。","warn");return}
        finally{field.remove();previous?.focus()}
    }
    showToast("回复已复制","success");
}
function subtitleCandidates(reply){
    const choices=[];
    for(const line of reply.split(/\r?\n/)){
        const value=line.trim().replace(/^>\s*/, "").replace(/^[-*]\s+|^\d+[.)、]\s*/, "").replace(/\*\*([^*]+)\*\*/g,"$1").trim();
        const marked=value.match(/^字幕正文\s*[:：]\s*(.+)$/);
        const body=(marked?marked[1]:value).trim();
        const quoted=body.match(/^“([^”]+)”$|^「([^」]+)」$|^"([^"]+)"$/);
        const candidate=quoted?quoted.slice(1).find(Boolean):marked?body:"";
        if(candidate && !choices.includes(candidate))choices.push(candidate);
    }
    return choices;
}
function selectedChatCue(){
    const ids=multiSelection.size?multiSelection:new Set([activeSubId]);
    const rows=subtitles.filter(s=>ids.has(s.id));
    if(rows.length===1)return rows[0];
    showToast(rows.length?"请只选择一条要替换的字幕。":"请先选中一条字幕。","warn");
}
function chooseReplySubtitle(paragraph){
    const row=selectedChatCue();
    if(!row)return;
    const selection=window.getSelection();
    const selectedText=selection?.rangeCount && paragraph.contains(selection.anchorNode) && paragraph.contains(selection.focusNode)
        ?selection.toString().trim():"";
    const candidates=subtitleCandidates(paragraph.textContent);
    const article=paragraph.parentElement;
    chatPanel.querySelector(".chat-subtitle-picker")?.remove();
    const form=document.createElement("form"), label=document.createElement("label"), field=document.createElement("textarea");
    form.className="chat-subtitle-picker";
    label.textContent="替换第 "+(subtitles.indexOf(row)+1)+" 条字幕";
    field.rows=2;field.placeholder="从回复中复制要使用的台词，或直接输入";
    field.value=selectedText||(candidates.length===1?candidates[0]:"");
    label.append(field);form.append(label);
    const apply=document.createElement("button");apply.type="submit";apply.textContent="应用这句";apply.disabled=!field.value.trim();
    field.oninput=()=>{apply.disabled=!field.value.trim()};
    if(candidates.length>1){
        const options=document.createElement("div");options.className="chat-subtitle-choices";
        for(const candidate of candidates){
            const option=document.createElement("button");option.type="button";option.textContent=candidate;
            option.onclick=()=>{field.value=candidate;apply.disabled=false;field.focus()};
            options.append(option);
        }
        form.prepend(options);
    }
    const cancel=document.createElement("button");cancel.type="button";cancel.textContent="取消";cancel.onclick=()=>form.remove();
    form.append(cancel,apply);
    form.onsubmit=event=>{
        event.preventDefault();
        if(!field.value.trim())return;
        const current=selectedChatCue();
        if(current!==row){
            if(current)showToast("选中的字幕已变更，请重新选择要应用的台词。","warn");
            form.remove();return;
        }
        saveHistory();updateSubText(row.id,field.value.trim());refreshCues();form.remove();
        showToast("已应用到所选字幕，可撤销","success");
    };
    article.append(form);field.focus();form.scrollIntoView({block:"nearest"});
}
function formatReplyBubble(bubble,text){
    // Keep the original paragraph text available to the existing subtitle picker.
    for(const part of text.split(/((?:\r?\n[ \t]*)+)/)){
        if(!part)continue;
        if(part.startsWith("\n")||part.startsWith("\r")){
            const separator=document.createElement("span");
            separator.className="reply-break";
            separator.textContent=part;bubble.append(separator);
            continue;
        }
        const line=document.createElement("span");
        line.className="reply-line";
        if(/^\s*(?:\*\*.+\*\*|字幕正文[：:].+)\s*$/u.test(part))line.classList.add("reply-emphasis");
        for(const segment of part.split(/(\*\*[^*]+\*\*)/g)){
            if(!segment.startsWith("**")||!segment.endsWith("**")||segment.length<5){
                line.append(document.createTextNode(segment));continue;
            }
            const bold=document.createElement("strong");
            const marker=document.createElement("span");marker.hidden=true;marker.textContent="**";
            bold.append(marker,document.createTextNode(segment.slice(2,-2)),marker.cloneNode(true));line.append(bold);
        }
        bubble.append(line);
    }
}
function addMessage(role,text,count=0){
    const row=document.createElement("article"),p=document.createElement("p");
    row.className=role;
    if(count){const badge=document.createElement("small");badge.textContent="已附带 "+count+" 条字幕上下文";row.append(badge)}
    if(role==="assistant"){
        row.append($("chatAvatarTemplate").content.cloneNode(true));
        formatReplyBubble(p,text);
    }else p.textContent=text;
    row.append(p);
    if(role==="assistant"){
        const bar=document.createElement("div");bar.className="chat-actions";
        chatAction(bar,"copy","复制",()=>copyReply(text));
        chatAction(bar,"list-checks","应用到当前选中字幕",()=>chooseReplySubtitle(p)).classList.add("chat-apply");
        if(text.length<=4000){
            const btn=chatAction(bar,"volume-2","朗读回复",()=>toggleReplyReading(btn,text));
            btn.title="优先使用系统本地语音；再次点击停止";
        }
        row.append(bar);
    }
    $("chatLog").append(row);$("chatWelcome").hidden=true;
    if(role==="assistant")lucide.createIcons();
    $("chatScroll").scrollTop=$("chatScroll").scrollHeight;
    return row;
}
async function sendChat(){
    syncChatModel();
    const question=chatInput.value.trim();
    if(chatBusy||!question)return;
    if(visionSelect.value==="本地离线"){$("chatStatus").textContent="请先在「AI 引擎」中配置推理模型。";return}
    const issue=modelIssue(false);
    if(issue){$("chatStatus").textContent=issue;return}
    const version=chatVersion, serviceAtStart=serviceRevision, ai=settings().ai;
    const {script,count}=$("chatScript").getAttribute("aria-pressed")==="true"?chatContext():{script:"",count:0};
    chatBusy=true;
    const userRow=addMessage("user",question,count);
    const thinking=document.createElement("div");thinking.className="chat-thinking";
    thinking.setAttribute("role","status");thinking.setAttribute("aria-label","正在生成回复");
    thinking.innerHTML="<i></i><i></i><i></i>";$("chatLog").append(thinking);
    const job=liveChat={token:crypto.randomUUID(),thinking,userRow};
    $("chatStatus").textContent="";syncCompose();thinking.scrollIntoView({block:"nearest"});
    try{
        await waitForKey(ai.provider);
        if(version!==chatVersion)return;
        const reply=await api().stream_chat(job.token,ai,chatHistory.slice(-12),question,script);
        if(version!==chatVersion)return;
        if(serviceAtStart===serviceRevision){chatConnected=true;updateServiceStatus()}
        chatHistory.push({role:"user",content:question},{role:"assistant",content:reply});
        job.row?.remove();thinking.remove();addMessage("assistant",reply);chatInput.value="";
    }catch(error){
        if(version!==chatVersion)return;
        if(serviceAtStart===serviceRevision){chatConnected=false;if(visionResult==="视觉已验证")visionResult="";updateServiceStatus()}
        if(!job.row)userRow.remove();
        $("chatStatus").textContent=error.message||String(error);
    }finally{
        if(version===chatVersion){
            liveChat=null;thinking.remove();chatBusy=false;syncCompose();
            if(chatPanel.contains(document.activeElement))chatInput.focus();
        }
    }
}
function setChatLayout(wide){
    chatPanel.classList.toggle("wide",wide);$("chatShade").hidden=!wide;
    const label=wide?"切换为右侧抽屉":"切换为居中宽屏";
    const btn=$("chatLayout");btn.title=label;btn.setAttribute("aria-label",label);
    btn.innerHTML=wide?'<i data-lucide="panel-right"></i>':'<i data-lucide="maximize-2"></i>';
    lucide.createIcons();
    // Keep native title-bar actions available in both layouts.
    document.querySelector("main").parentElement.inert=wide;
}
$("chatOpen").onclick=()=>{
    if(!config)return;
    if(!chatPanel.open){setChatLayout(false);chatPanel.show()}
    if(!systemReplyVoice("中文") && !voicePrepared){
        voicePrepared=true;
        api().prepare_chat_voice().catch(()=>{voicePrepared=false});
    }
    syncChatModel();syncCompose();chatInput.focus();
};
$("chatLayout").onclick=()=>setChatLayout(!chatPanel.classList.contains("wide"));
$("chatClose").onclick=$("chatShade").onclick=()=>chatPanel.close();
chatPanel.addEventListener("close",()=>{setChatLayout(false);stopReading()});
$("chatClear").onclick=()=>{clearChatSession();chatInput.focus()};
$("chatModelLink").onclick=$("chatSettings").onclick=()=>{
    setChatLayout(false);chatPanel.close();switchInspectorTab("engine");visionSelect.focus();
};
for(const field of [visionSelect,modelField,endpoint])field.addEventListener("change",()=>{
    if(chatPanel.open)syncChatModel();
});
$("chatScript").onclick=()=>{
    const btn=$("chatScript");btn.setAttribute("aria-pressed",btn.getAttribute("aria-pressed")!=="true");refreshChatContext();
};
for(const button of chatPanel.querySelectorAll("[data-prompt]"))button.onclick=()=>{
    if(chatBusy)return;
    chatInput.value=button.dataset.prompt;syncCompose();sendChat();
};
$("chatStop").onclick=stopChat;
$("chatSend").onclick=sendChat;chatInput.addEventListener("input",syncCompose);
document.addEventListener("keydown",e=>{
    if(chatPanel.open && e.key==="Escape" && !e.isComposing && !document.querySelector(".studio-dialog:modal")){
        e.preventDefault();e.stopImmediatePropagation();chatPanel.close();
    }
},true);
chatPanel.addEventListener("keydown",e=>{
    e.stopPropagation();
    if(e.target===chatInput && e.key==="Enter" && !e.shiftKey && !e.isComposing && e.keyCode!==229){
        e.preventDefault();sendChat();
    }
});
