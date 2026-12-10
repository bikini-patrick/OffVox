// Exercise the actual slider, mode switch and request payload without a desktop.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const html = fs.readFileSync("shenghua_studio_redesign.html", "utf8");
const studio = fs.readFileSync("web/studio.js", "utf8");
const controls = {};
function field(id) {
    return controls[id] ??= {value:"0",defaultValue:"0",addEventListener(event,fn){this[event]=fn}};
}
const buttons = [{},{}];
const ctx = {
    $:field, document:{getElementById:field,querySelectorAll:s=>s===".align-btn"?buttons:[]},
    natural:false,activeMedia:{},audition:{pause(){}},showToast(){},
    changed(){ctx.dirty=true},providerChanged(){},voiceOptions(){},rememberVision(){},
    duck:false,position:[],musicVolume:0,narrationPrefs:{},pronunciations:{},snapEnabled:false,zoomLevel:100
};
for(const id of ["ttsSelect","ttsKey","visionSelect","visionKey","endpoint","modelField","generate",
                 "muteSource","burn","fontSize","noteSize","resolution","container","backdrop"])ctx[id]=field(id);
function between(source,first,last) {
    const a=source.indexOf(first),b=source.indexOf(last,a+1);
    assert(a>=0&&b>a);
    return source.slice(a,b);
}
vm.runInNewContext([
    between(html,"function updateSliderLabel(","function updateSubtitleFontSize("),
    between(studio,"function settings(","function restoreVoice("),
    between(studio,"function bindControlSettings(","async function initializeWorkspace("),
    "bindControlSettings();"
].join("\n"),ctx);
const rate=field("rateSlider");
rate.defaultValue="10";
for(const value of ["-30","0","30"]){
    ctx.setAlignMode(buttons[0]);
    ctx.dirty=false;
    rate.value=value;
    rate.input();
    assert.equal(ctx.settings().studio.natural,true);
    assert.equal(ctx.settings().tts.rate,(+value>=0?"+":"")+value+"%");
    assert(ctx.dirty);
    assert(buttons[1].className.includes("bg-blue-600"));
}
ctx.setAlignMode(buttons[0]);
assert.equal(ctx.settings().studio.natural,false);
ctx.resetAudioSliders();
assert.equal(ctx.settings().tts.rate,"+10%");
assert.equal(ctx.settings().studio.natural,true);
console.log("Manual rate, reset, request payload and explicit timing override passed");
