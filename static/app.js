"use strict";
const $=id=>document.getElementById(id);
const clone=x=>JSON.parse(JSON.stringify(x));
let cfg, draft, status, dirty=false, previewT=0, playing=false, lastTick=0, lastFetch=0, inFlight=false, pendingFrame=false, latestFrame=null, serverSkew=0, toastTimer, statusBusy=false, actionBusy=false;
let confirmResolve, scanDevices=[], logBusy=false, diagBusy=false;
$("confirm").addEventListener("close",()=>{if(confirmResolve){confirmResolve($("confirm").returnValue==="go");confirmResolve=null}});
function ask(title,text,go){$("confirmTitle").textContent=title;$("confirmText").textContent=text;$("confirmGo").textContent=go;$("confirm").returnValue="cancel";$("confirm").showModal();return new Promise(resolve=>{confirmResolve=resolve})}
function toast(message,error=false){clearTimeout(toastTimer);$("toast").textContent=message;$("toast").classList.toggle("error",error);$("toast").hidden=false;toastTimer=setTimeout(()=>$("toast").hidden=true,6000)}
async function api(path,body){const r=await fetch(path,body===undefined?{cache:"no-store"}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});const j=await r.json();if(!r.ok)throw Error(j.error||"Request failed");return j}
function el(tag,props={},children=[]){const node=document.createElement(tag);for(const [k,v] of Object.entries(props)){if(k==="class")node.className=v;else if(k==="text")node.textContent=v;else if(k.startsWith("on"))node.addEventListener(k.slice(2),v);else if(k==="disabled"||k==="checked")node[k]=v;else node.setAttribute(k,v)}for(const child of children)node.append(child);return node}
function label(title,input){return el("label",{},[el("span",{text:title}),input])}
const numericFields=["brightness","white_bursts","duration","fps","white_interval_ms","white_hold_ms","white_tail_ms","camera_rate","camera_intro_ms","camera_spread","camera_tail_ms","drop_bpm","motion_speed","color_energy"];
function setDirty(){dirty=true;$("checkResults").replaceChildren();$("dirty").hidden=false;$("saveStatus").textContent=$("tuningStatus").textContent="Save to update the preview and live output.";buttons()}
function setPill(id,text,kind=""){const n=$(id);n.className="pill "+kind;n.replaceChildren(el("i"),document.createTextNode(text))}
function fmtTime(seconds){const n=Math.max(0,Math.floor(seconds));return Math.floor(n/60)+":"+String(n%60).padStart(2,"0")}
function renderForm(){for(const key of [...numericFields,"white_scope","white_style","cue_enabled","target","timezone"])$(key).value=draft[key];updateValues();renderControllers();suggestNetwork();buttons()}
function updateValues(){$("brightnessVal").textContent=draft.brightness+"%";$("whiteBurstsVal").textContent=draft.white_bursts+"%";$("durationVal").textContent=draft.duration+"s";$("fpsVal").textContent=draft.fps+" FPS";$("whiteIntervalVal").textContent=draft.white_interval_ms/1000+"s";$("whiteHoldVal").textContent=draft.white_hold_ms+"ms";$("whiteTailVal").textContent=draft.white_tail_ms+"ms";$("cameraRateVal").textContent=draft.camera_rate/10+" / sec";$("cameraIntroVal").textContent=draft.camera_intro_ms/1000+"s";$("cameraSpreadVal").textContent=draft.camera_spread+" pixels";$("cameraTailVal").textContent=draft.camera_tail_ms+"ms";$("dropBpmVal").textContent=draft.drop_bpm+" BPM";$("motionSpeedVal").textContent=draft.motion_speed+"%";$("colorEnergyVal").textContent=draft.color_energy+"%";
 const camera=draft.white_style==="camera_drop",later=!camera||draft.white_scope!=="opening";
 $("cameraSettings").hidden=!camera;$("accentHeading").hidden=!camera;
 $("intervalSetting").hidden=!later;$("holdSetting").hidden=!later;
 $("tailSetting").hidden=!later||draft.white_style==="regular";
 const labels=camera?["Intro only · no later white accents","Intro + golden finale","Intro + chases, comets and finale"]:["Midnight fireworks only","Midnight fireworks + finale","Throughout the celebration"];
 Array.from($("white_scope").options).forEach((option,i)=>option.textContent=labels[i]);
 if(camera){
  const count=Math.ceil(draft.camera_rate/10*draft.camera_intro_ms/1000-1e-9);
  $("flashCount").textContent=draft.white_bursts?("Up to "+count+" local pops per controller, then the club drop. Small strips use fewer."):"White bursts disabled; colour drop remains.";
  return;
 }
 const d=draft.duration,interval=draft.white_interval_ms/1000,hold=draft.white_hold_ms/1000,release=Math.min(.42,Math.max(.05,interval-hold-.14-.08));
 const windows=draft.white_scope==="throughout"?[[0,d*.96]]:draft.white_scope==="opening_finale"?[[0,d*.23],[d*.74,d*.96]]:[[0,d*.23]];
 let count=0;
 if(draft.white_style==="flashbulb"){
  for(const [a,b] of windows){let peak=a+(a>0 ? .035 : 0),n=0;while(peak+hold<=b){const gap=interval*[1,1,1.25,2][n%4],tail=Math.min(draft.white_tail_ms/1000*(n%4===3?1.65:.72),gap-hold-.035-.10);if(peak+hold+tail<=b+1e-9)count++;peak+=gap;n++}}
 }else{for(let n=0;n<=Math.floor(d*.96/interval);n++){const peak=n*interval;if(windows.some(([a,b])=>Math.max(0,peak-.14)>=a-1e-9&&peak+hold+release<=b+1e-9))count++}}
 $("flashCount").textContent=draft.white_bursts?count+" synchronized flashes per show.":"White flashes disabled.";
}
function updateField(obj,key,val){obj[key]=val;setDirty();if(key==="ip"||key==="name")renderDiscovery()}
for(const k of numericFields){$(k).addEventListener("input",()=>{updateField(draft,k,Number($(k).value));updateValues()})}
for(const key of ["white_scope","white_style"]){$(key).addEventListener("change",()=>{updateField(draft,key,$(key).value);updateValues()})}
$("cue_enabled").addEventListener("change",()=>updateField(draft,"cue_enabled",$("cue_enabled").value==="true"));
for(const k of ["target","timezone"]){$(k).addEventListener("input",()=>updateField(draft,k,$(k).value))}
function localSubnet(ip){
 const parts=String(ip).split(".");
 if(parts.length!==4||parts.some(p=>!/^\d{1,3}$/.test(p)||Number(p)>255))return "";
 const [a,b,c]=parts.map(Number);
 return a===10||(a===172&&b>=16&&b<=31)||(a===192&&b===168)?[a,b,c,0].join(".")+"/24":"";
}
function suggestNetwork(){
 if($("scanNetwork").value)return;
 const existing=draft.controllers.map(d=>localSubnet(d.ip)).find(Boolean);
 $("scanNetwork").value=existing||localSubnet(location.hostname)||"";
}
function canEdit(){return !!draft&&!busy()&&!cfg.armed&&!actionBusy}
function renderDiscovery(){
 const list=$("scanResults");list.replaceChildren();list.hidden=!scanDevices.length;
 for(const device of scanDevices){
  const found=draft.controllers.find(d=>d.ip===device.ip);
  const compatible=device.count<=3000;
  const details=el("div",{class:"scan-info"},[el("strong",{text:device.name}),el("span",{class:"small",text:device.ip+" · "+device.count+" pixels · WLED "+device.version+(device.live?" · receiving live data":"")})]);
  const actions=el("div",{class:"scan-actions"});
  if(found){
   const expected=found.runs.reduce((n,r)=>n+r.count,0);
   actions.append(el("span",{class:"small",text:"Configured: "+found.name+(expected!==device.count?" · check pixel count":"")}));
  }else{
   const assign=el("select",{"aria-label":"Existing controller for "+device.name,class:"scan-assign"},[el("option",{value:"",text:"Assign to existing…"}),...draft.controllers.map((d,i)=>el("option",{value:String(i),text:d.name}))]);
   const use=el("button",{type:"button",text:"Use IP",class:"scan-use",disabled:true,onclick:()=>{
    if(!canEdit()||assign.value==="")return;
    const target=draft.controllers[Number(assign.value)];if(!target||draft.controllers.some(d=>d.ip===device.ip))return;
    target.ip=device.ip;setDirty();renderControllers();toast("IP assigned. Existing run layout preserved.");
   }});
   assign.onchange=()=>{use.disabled=!canEdit()||assign.value===""};
   const add=el("button",{type:"button",class:"scan-add",text:compatible?"+ Add disabled":"Over pixel limit",disabled:!compatible||draft.controllers.length>=8||!canEdit(),onclick:()=>{
    if(!canEdit()||draft.controllers.length>=8||!compatible||draft.controllers.some(d=>d.ip===device.ip))return;
    const runs=[];for(let count=device.count,i=1;count>0;i++){const n=Math.min(2000,count);runs.push({name:"Run "+i,count:n,reverse:false});count-=n}
    draft.controllers.push({name:device.name,ip:device.ip,enabled:false,hidden:[],relay_pixels:[],runs});
    setDirty();renderControllers();toast("Controller added disabled. Verify its runs before enabling.");
   }});
   actions.append(assign,use,add);
  }
  list.append(el("div",{class:"scan-row"},[details,actions]));
 }
}
$("findWled").onclick=async()=>{
 if(!canEdit())return;
 const network=$("scanNetwork").value.trim();if(!network){$("scanStatus").textContent="Enter your WLED subnet, e.g. 10.0.0.0/24.";return}
 actionBusy=true;scanDevices=[];renderDiscovery();buttons();
 $("findWled").textContent="Scanning…";$("scanStatus").textContent="Checking "+network+" for WLED controllers. This may take 15–30 seconds.";
 try{
  const r=await api("/api/discover",{network});
  scanDevices=r.devices;
  $("scanNetwork").value=r.network;
  $("scanStatus").textContent="Found "+r.devices.length+" WLED controller"+(r.devices.length===1?"":"s")+" · "+r.scanned+" addresses checked."+(r.devices.length?" Assign an IP or add a disabled controller.":" Check the subnet, power and Wi-Fi, then try again.");
 }catch(e){$("scanStatus").textContent=e.message;toast(e.message,true)}
 finally{actionBusy=false;$("findWled").textContent="Find WLED";renderDiscovery();buttons()}
};
$("scanNetwork").oninput=()=>{scanDevices=[];renderDiscovery();$("scanStatus").textContent="Find controllers on this subnet without changing their lights."};
function renderControllers(){const list=$("controllerList");list.replaceChildren();
 draft.controllers.forEach((d,di)=>{
  const name=el("input",{type:"text",value:d.name,maxlength:50,"aria-label":"Controller name",oninput:e=>updateField(d,"name",e.target.value)});
  const ip=el("input",{type:"text",value:d.ip,placeholder:"10.0.0.52",inputmode:"url","aria-label":"Controller IP address",oninput:e=>updateField(d,"ip",e.target.value)});
  const enabled=el("label",{class:"check"},[el("input",{type:"checkbox",checked:d.enabled,onchange:e=>updateField(d,"enabled",e.target.checked)}),document.createTextNode("Enabled")]);
  const remove=el("button",{class:"remove",title:"Remove controller","aria-label":"Remove controller",disabled:draft.controllers.length===1,onclick:()=>{draft.controllers.splice(di,1);setDirty();renderControllers()},text:"✕"});
  const head=el("div",{class:"device-head"},[label("Controller",name),label("IP address",ip),enabled,remove]);
  const runs=el("div",{class:"runs"});
  d.runs.forEach((r,ri)=>{
   const rn=el("input",{type:"text",value:r.name,maxlength:50,oninput:e=>updateField(r,"name",e.target.value),"aria-label":"Run name"});
   const count=el("input",{type:"number",value:r.count,min:1,max:2000,oninput:e=>updateField(r,"count",Number(e.target.value)),"aria-label":"Pixel count"});
   const rev=el("label",{class:"check"},[el("input",{type:"checkbox",checked:r.reverse,onchange:e=>updateField(r,"reverse",e.target.checked)}),document.createTextNode("Reverse")]);
   const rem=el("button",{class:"remove",title:"Remove run","aria-label":"Remove run",disabled:d.runs.length===1,onclick:()=>{d.runs.splice(ri,1);setDirty();renderControllers()},text:"✕"});
   runs.append(el("div",{class:"run"},[label("Run",rn),label("Pixels",count),rev,rem]));
  });
  const hidden=el("input",{type:"text",value:d.hidden.join(", "),placeholder:"Optional: 67, 258","aria-label":"Hidden logical pixel indexes",oninput:e=>{d.hidden=e.target.value.trim()?e.target.value.split(",").map(v=>v.trim()===""?null:Number(v.trim())):[];setDirty()}});
  const relay=el("input",{type:"text",value:(d.relay_pixels||[]).join(", "),placeholder:"Optional: 86","aria-label":"Confirmed power relay pixel indexes",oninput:e=>{d.relay_pixels=e.target.value.trim()?e.target.value.split(",").map(v=>v.trim()===""?null:Number(v.trim())):[];setDirty()}});
  const add=el("button",{text:"+ Add run",disabled:d.runs.length>=12,onclick:()=>{d.runs.push({name:"New run",count:50,reverse:false});setDirty();renderControllers()}});
  list.append(el("div",{class:"device"},[head,runs,el("div",{class:"device-bottom"},[label("Hidden pixels (zero-based, comma-separated)",hidden),label("Power relay pixels (confirmed on/off outputs only)",relay),add])]));
 });
 renderDiscovery();buttons();
}
$("addController").onclick=()=>{draft.controllers.push({name:"New controller",ip:"",enabled:false,hidden:[],relay_pixels:[],runs:[{name:"New run",count:50,reverse:false}]});setDirty();renderControllers()};
function busy(){return status&&["preparing","running","waiting","stopping"].includes(status.job.state)}
function buttons(){if(!cfg)return;const locked=busy()||cfg.armed||actionBusy;
 $("save").disabled=$("saveTuning").disabled=!dirty||locked;$("check").disabled=dirty||busy()||actionBusy;$("run").disabled=dirty||busy()||actionBusy;
 $("stop").disabled=!busy()||status.job.state==="stopping"||actionBusy;
 $("arm").disabled=actionBusy||(!cfg.armed&&(dirty||busy()));$("arm").textContent=cfg.armed?"Disarm scheduled show":"Arm midnight show";$("arm").className=(cfg.armed?"danger":"primary")+" full";
 $("addController").disabled=locked||draft.controllers.length>=8;
 $("findWled").disabled=locked;$("scanNetwork").disabled=locked;
 for(const n of document.querySelectorAll(".scan-assign"))n.disabled=locked;
 for(const n of document.querySelectorAll(".scan-use"))n.disabled=locked||n.parentElement.querySelector(".scan-assign").value==="";
 for(const n of document.querySelectorAll(".scan-add"))n.disabled=locked||draft.controllers.length>=8||n.textContent==="Over pixel limit";
 for(const n of document.querySelectorAll(".settings-grid input,.settings-grid select,.device input,#target,#timezone"))n.disabled=locked;
 for(const n of document.querySelectorAll(".device button")){if(locked){if(!n.disabled)n.dataset.locked="1";n.disabled=true}else if(n.dataset.locked){n.disabled=false;delete n.dataset.locked}}
}
function applyState(s,replace=false){
 serverSkew=s.server_time*1000-Date.now();status=s;cfg=s.config;
 if(!draft||replace){draft=clone(cfg);dirty=false;$("dirty").hidden=true;$("saveStatus").textContent=$("tuningStatus").textContent="";renderForm();updateTimeline();previewT=Math.min(previewT,total());requestFrame(true)}
 setPill("connection","Server online","good");
 const job=s.job;const kind=job.state==="error"?"bad":busy()?"warn":job.state==="complete"?"good":"";
 setPill("jobBadge",job.state[0].toUpperCase()+job.state.slice(1),kind);
 $("jobMessage").textContent=job.message;setPill("armedBadge",cfg.armed?"Armed":"Disarmed",cfg.armed?"good":"");
 $("liveProgress").hidden=job.state!=="running";buttons();updateClock();
}
async function refresh(){if(statusBusy)return;statusBusy=true;try{const s=await api("/api/status");if(!actionBusy)applyState(s)}catch(e){setPill("connection","Server offline","bad")}finally{statusBusy=false}}
async function action(path,body,replace=false){if(actionBusy)return;actionBusy=true;buttons();try{const s=await api(path,body);applyState(s,replace);return s}catch(e){toast(e.message,true);throw e}finally{actionBusy=false;buttons()}}
$("save").onclick=$("saveTuning").onclick=async()=>{try{await action("/api/config",draft,true);toast("Settings saved.")}catch{}};
function renderSetupChecks(devices){
 const names={pass:"Passed",review:"Review",error:"Needs attention",skipped:"Skipped"};
 const levels={pass:"✓",warning:"!",error:"×",unknown:"?",info:"·"};
 const rows=devices.map(c=>{
  const badge=el("span",{class:"setup-badge "+c.status,text:names[c.status]||"Review"});
  const details=el("details",{class:"setup-result "+c.status},[
   el("summary",{},[el("span",{class:"setup-name",text:c.name+(c.enabled?"":" (disabled)")}),badge]),
   el("p",{class:"small",text:(c.ip||"No IP")+" · "+c.expected_pixels+" configured"+(c.actual_pixels===null?"":" / "+c.actual_pixels+" reported")}),
   el("div",{class:"setup-findings"},c.checks.map(f=>el("div",{class:"setup-finding "+f.level},[
    el("strong",{text:levels[f.level]+" "+f.label}),el("p",{text:f.message})
   ])))
  ]);
  if(c.outputs.length){
   details.append(el("div",{class:"setup-outputs"},[el("strong",{text:"WLED outputs"}),...c.outputs.map(o=>el("p",{class:"small",text:o.start+"–"+o.end+" · "+o.count+" pixels · "+(o.binary?"Binary on/off · verify purpose"+(o.gpio!==undefined?" · GPIO "+o.gpio:""):o.network?"Network"+(o.target?" → "+o.target:""):"Local output")}))]));
  }
  details.open=c.status==="error"||c.status==="review";
  return details;
 });
 const active=devices.filter(c=>c.enabled),issues=active.filter(c=>c.status!=="pass").length;
 $("checkResults").replaceChildren(el("p",{class:"small",text:active.length?issues?issues+" enabled controller"+(issues===1?" needs":"s need")+" review.":"No issues detected on enabled controllers. Still test the physical lights.":"No controllers enabled for the show."}),...rows);
}
$("check").onclick=async()=>{
 if(actionBusy)return;
 actionBusy=true;buttons();$("checkResults").textContent="Reading WLED controller settings…";
 try{const r=await api("/api/setup-check",{});renderSetupChecks(r.controllers)}
 catch(e){$("checkResults").textContent=e.message;toast(e.message,true)}
 finally{actionBusy=false;buttons()}
};
$("run").onclick=async()=>{if(await ask("Test the show on your house?","This sends "+(cfg.cue_enabled?"the one-minute warning, ready glow, final countdown":"the 10-second countdown")+" and "+cfg.duration+"-second celebration to every enabled WLED controller, with white bursts "+(cfg.white_bursts?"enabled":"off")+". Rapid flashes can affect photosensitive viewers. Keep brightness conservative and stop at any time.","Start live test")){try{await action("/api/run",{})}catch{}}};
$("stop").onclick=()=>action("/api/stop",{}).catch(()=>{});
$("arm").onclick=async()=>{if(cfg.armed){try{await action("/api/disarm",{});toast("Schedule disarmed.")}catch{};return}
 if(await ask("Arm the scheduled show?","Real lights will start automatically "+lead()+" seconds before "+cfg.target.replace("T"," ")+" ("+cfg.timezone+"). Confirm that all enabled controllers and LED power supplies are already on normally and realtime settings are configured. Rapid flashes can affect photosensitive viewers.","Arm schedule")){try{await action("/api/arm",{});toast("Schedule armed. You can close this page.")}catch{}}
};
function updateClock(){if(!status)return;const now=Date.now()+serverSkew;
 try{$("clock").textContent=new Date(now+status.local_offset*1000).toISOString().slice(11,19);$("clockLabel").textContent=cfg.timezone.replaceAll("_"," ").split("/").pop().toUpperCase()+" TIME"}catch{}
 const delta=status.target_epoch-now/1000-lead();
 if(delta<0)$("until").textContent="First cue time has passed";else{const n=Math.floor(delta),d=Math.floor(n/86400),h=Math.floor(n%86400/3600),m=Math.floor(n%3600/60),s=n%60;$("until").textContent=(d?d+"d ":"")+String(h).padStart(2,"0")+"h "+String(m).padStart(2,"0")+"m "+String(s).padStart(2,"0")+"s until first cue";}
 if(status.job.state==="running"){$("liveProgressBar").style.width=Math.max(0,Math.min(100,(now/1000-status.job.started)/(status.job.total_seconds||total())*100))+"%"}
}
async function refreshLogs(force=false){
 if(logBusy||(!force&&!$("diagnostics").open))return;
 logBusy=true;
 try{
  const r=await api("/api/logs"),area=$("liveLogs"),value=r.logs.join("\n");
  if(area.value!==value&&(force||document.activeElement!==area)){area.value=value;area.scrollTop=area.scrollHeight}
 }catch(e){$("diagStatus").textContent="Logs unavailable: "+e.message}
 finally{logBusy=false}
}
$("diagnostics").addEventListener("toggle",()=>refreshLogs());
$("readWledStatus").onclick=async()=>{
 if(diagBusy)return;
 diagBusy=true;$("readWledStatus").disabled=true;$("diagStatus").textContent="Reading enabled WLED controllers…";
 try{
  const r=await api("/api/diagnostics",{});
  const reachable=r.controllers.filter(d=>d.reachable).length;
  $("diagStatus").textContent="Read "+reachable+" of "+r.controllers.length+" controllers. See wled_status entries below.";
  await refreshLogs(true);
 }catch(e){$("diagStatus").textContent=e.message}
 finally{diagBusy=false;$("readWledStatus").disabled=false}
};
$("copyLogs").onclick=async()=>{
 await refreshLogs(true);
 const area=$("liveLogs");
 if(!area.value){$("diagStatus").textContent="No logs yet.";return}
 try{await navigator.clipboard.writeText(area.value);$("diagStatus").textContent="Logs copied."}
 catch{area.focus();area.select();try{if(document.execCommand("copy")){$("diagStatus").textContent="Logs copied.";return}}catch{}$("diagStatus").textContent="Logs selected. Use your device’s Copy command."}
};
setInterval(refreshLogs,1500);
function lead(){return cfg?.cue_enabled?60:10}
function total(){return lead()+(cfg?.duration??60)}
function updateTimeline(){const timeline=$("timeline"),camera=cfg.white_style==="camera_drop",intro=camera?cfg.camera_intro_ms/1000:0;timeline.replaceChildren(...[(cfg.cue_enabled?[6,"#29c5da"]:null),(cfg.cue_enabled?[44,"#a38545"]:null),[10,"#f5b74e"],(camera?[intro,"#f5efe0"]:null),[cfg.duration*.23-intro,"#bd69fb"],[cfg.duration*.25,"#46dbe1"],[cfg.duration*.26,"#4e7cf4"],[cfg.duration*.26,"#f5d9a2"]].filter(Boolean).map(([n,c])=>{const a=el("div");a.style.flex=n;a.style.background=c;return a}));$("scrub").max=total();$("previewDrop").hidden=!camera;$("cameraLegend").hidden=!camera;$("openingLegend").textContent=camera?"Club drop":"White bursts + fireworks";$("cueLegend").hidden=!cfg.cue_enabled;$("previewCue").hidden=!cfg.cue_enabled;$("scheduleLead").textContent=cfg.cue_enabled?"One-minute warning starts 60 seconds earlier":"Countdown starts 10 seconds earlier";const dev=cfg.controllers.filter(d=>d.enabled),count=dev.reduce((s,d)=>s+d.runs.reduce((a,r)=>a+r.count,0),0);const relayCount=dev.reduce((s,d)=>s+(d.relay_pixels||[]).length,0);$("previewSummary").textContent=(count-relayCount)+" LED pixels"+(relayCount?" + "+relayCount+" relay":"")+" · "+dev.length+" controller"+(dev.length!==1?"s":"")+" · no commands sent"}
$("play").onclick=()=>{if(previewT>=total())previewT=0;playing=!playing;$("play").textContent=playing?"❚❚ Pause":"▶ Play";lastTick=performance.now();requestFrame(true)};
function jump(t,play=false){previewT=t;if(play){playing=true;$("play").textContent="❚❚ Pause"}lastTick=performance.now();requestFrame(true)}
$("restart").onclick=()=>jump(0);
$("previewCue").onclick=()=>jump(0,true);
$("previewCountdown").onclick=()=>jump(lead()-10,true);
$("previewMidnight").onclick=()=>jump(lead(),true);
$("previewDrop").onclick=()=>jump(lead()+cfg.camera_intro_ms/1000,true);
$("scrub").oninput=()=>{previewT=Number($("scrub").value);lastTick=performance.now();requestFrame(true)};
function previewLabels(){$("scrub").value=previewT;$("elapsed").textContent=fmtTime(previewT)+" / "+fmtTime(total());$("previewTime").textContent=previewT<lead()?"T−"+String(Math.ceil(lead()-previewT)).padStart(2,"0")+"s":"T+"+fmtTime(previewT-lead())}
async function requestFrame(force=false){if(!cfg)return;previewLabels();if(inFlight){if(force)pendingFrame=true;return;}inFlight=true;lastFetch=performance.now();try{latestFrame=await api("/api/preview?full=1&t="+previewT.toFixed(3));$("phase").textContent=latestFrame.phase;draw(latestFrame)}catch(e){$("phase").textContent="Preview unavailable"}finally{inFlight=false;if(pendingFrame){pendingFrame=false;requestFrame(true)}}}
function animate(now){if(playing){previewT=Math.min(total(),previewT+Math.max(0,(now-lastTick)/1000));previewLabels();const camera=cfg?.white_style==="camera_drop"&&previewT>=lead()&&previewT<lead()+cfg.camera_intro_ms/1000;if(now-lastFetch>(camera?Math.max(33,1000/cfg.fps):65))requestFrame();if(previewT>=total()){playing=false;$("play").textContent="▶ Play";requestFrame(true)}}lastTick=now;requestAnimationFrame(animate)}
const canvas=$("canvas"),ctx=canvas.getContext("2d");
function draw(frame){
 const w=canvas.clientWidth,h=canvas.clientHeight;if(!w||!h)return;const dpr=Math.min(devicePixelRatio||1,2);if(canvas.width!==Math.round(w*dpr)||canvas.height!==Math.round(h*dpr)){canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr)}ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,w,h);
 const X=x=>x*w,Y=y=>y*h;
 // Original fixed night-sky illustration behind the functional pixel preview.
 ctx.save();
 const sky=ctx.createLinearGradient(0,0,0,h);
 sky.addColorStop(0,"#171c2c");sky.addColorStop(.68,"#293044");sky.addColorStop(1,"#1d202b");
 ctx.fillStyle=sky;ctx.fillRect(0,0,w,h);
 const halo=ctx.createRadialGradient(X(.79),Y(.20),0,X(.79),Y(.20),w*.21);
 halo.addColorStop(0,"#ba96552e");halo.addColorStop(1,"#ba965500");ctx.fillStyle=halo;ctx.fillRect(0,0,w,h);
 for(let i=0;i<44;i++){
   const x=((i*73+29)%197)/197,y=((i*37+13)%89)/160+.025;
   const radius=i%9===0?1.1:.55;
   ctx.fillStyle=i%4===0?"#d7ba7eaa":"#d4d7d65c";
   ctx.beginPath();ctx.arc(X(x),Y(y),radius,0,Math.PI*2);ctx.fill();
 }
 const moonR=Math.min(w,h)*.068,mx=X(.80),my=Y(.19);
 ctx.fillStyle="#dfc89a";ctx.beginPath();ctx.arc(mx,my,moonR,0,Math.PI*2);ctx.fill();
 ctx.fillStyle="#1d2334";ctx.beginPath();ctx.arc(mx+moonR*.38,my-moonR*.22,moonR*.91,0,Math.PI*2);ctx.fill();
 ctx.strokeStyle="#a68a5e33";ctx.lineWidth=.7;
 for(let i=0;i<5;i++){ctx.beginPath();ctx.moveTo(X(.06),Y(.84+i*.024));ctx.lineTo(X(.94),Y(.84+i*.024));ctx.stroke()}
 ctx.restore();
 // Stylized house, not a claim to match the actual roof geometry.
 function poly(points,fill,stroke){ctx.beginPath();points.forEach(([x,y],i)=>i?ctx.lineTo(X(x),Y(y)):ctx.moveTo(X(x),Y(y)));ctx.closePath();ctx.fillStyle=fill;ctx.fill();if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=1;ctx.stroke()}}
 poly([[.13,.82],[.13,.53],[.22,.43],[.36,.43],[.36,.28],[.5,.14],[.64,.28],[.64,.43],[.78,.43],[.87,.53],[.87,.82]],"#262732","#615849");
 poly([[.09,.57],[.25,.40],[.43,.40],[.5,.48],[.57,.40],[.75,.40],[.91,.57],[.87,.59],[.13,.59]],"#302c35","#8e7955");
 poly([[.3,.36],[.5,.135],[.7,.36],[.66,.39],[.34,.39]],"#302c35","#8e7955");
 ctx.fillStyle="#161720";ctx.fillRect(X(.24),Y(.65),X(.11),Y(.17));ctx.fillRect(X(.65),Y(.65),X(.11),Y(.17));ctx.fillRect(X(.46),Y(.64),X(.08),Y(.18));ctx.fillRect(X(.462),Y(.33),X(.075),Y(.09));
 const paths=[[[.095,.56],[.25,.40],[.43,.40],[.5,.48],[.57,.40],[.75,.40],[.905,.56]],[[.3,.36],[.5,.135],[.7,.36]]];
 const rows=frame.rows;
 for(let i=2;i<rows.length;i++){const y=.83+(i-2)*(.12/Math.max(1,rows.length-2));paths.push([[.12,y],[.88,y]])}
 rows.forEach((row,i)=>{
   const points=paths[i];const lengths=[];let len=0;for(let j=1;j<points.length;j++){len+=Math.hypot(X(points[j][0]-points[j-1][0]),Y(points[j][1]-points[j-1][1]));lengths.push(len)}
   const count=row.count, radius=Math.max(.72,Math.min(2.2,len/count*.58));
   for(let p=0;p<count;p++){
    const at=p/Math.max(1,count-1)*len;let seg=lengths.findIndex(v=>at<=v);if(seg<0)seg=lengths.length-1;const a=points[seg],b=points[seg+1],prev=seg===0?0:lengths[seg-1],frac=(at-prev)/(lengths[seg]-prev||1);const x=X(a[0]+(b[0]-a[0])*frac),y=Y(a[1]+(b[1]-a[1])*frac);
    const rgb=row.rgb.slice(p*6,p*6+6);if(rgb==="000000"){ctx.fillStyle="#303747";ctx.fillRect(x-0.5,y-0.5,1,1);continue}
    const r=parseInt(rgb.slice(0,2),16),g=parseInt(rgb.slice(2,4),16),b2=parseInt(rgb.slice(4,6),16);
    ctx.fillStyle="rgba("+r+","+g+","+b2+",.22)";ctx.beginPath();ctx.arc(x,y,radius*3,0,Math.PI*2);ctx.fill();
    ctx.fillStyle="#"+rgb;ctx.beginPath();ctx.arc(x,y,radius,0,Math.PI*2);ctx.fill();
   }
 });
 if(!rows.length){ctx.fillStyle="#a1b1c6";ctx.font="14px system-ui";ctx.textAlign="center";ctx.fillText("Enable a controller to preview pixels",w/2,h*.91)}
}
new ResizeObserver(()=>{if(latestFrame)draw(latestFrame)}).observe(canvas);
requestAnimationFrame(animate);
refresh();setInterval(refresh,1500);setInterval(updateClock,250);
