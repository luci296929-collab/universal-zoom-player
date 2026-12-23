// Set this to your deployed FastAPI backend. You can also edit it in the setup screen.
const DEFAULT_API_BASE = "https://YOUR-BACKEND.example";
const $ = id => document.getElementById(id);
const setup=$("setup"), player=$("player"), video=$("video"), iframe=$("iframe");
const stage=$("stage"), gesture=$("gesture"), toast=$("toast");
let apiBase=localStorage.getItem("uzp-api") || DEFAULT_API_BASE;
$("api").value=apiBase;

let zoom=1, panX=0, panY=0, pointers=new Map();
let pinchDistance=0, pinchZoom=1, dragX=0, dragY=0, originX=0, originY=0;
let lastTap=0, lastTapX=0, toastTimer=null, hls=null, localObjectUrl=null;
let currentSourceUrl="", currentMode="direct", seeking=false;

function message(text){
  toast.textContent=text; toast.classList.add("show");
  clearTimeout(toastTimer); toastTimer=setTimeout(()=>toast.classList.remove("show"),950);
}
function updateTransform(){
  zoom=Math.max(1,Math.min(5,zoom));
  if(zoom===1){panX=0;panY=0;}
  stage.style.transform=`translate3d(${panX}px,${panY}px,0) scale(${zoom})`;
  $("zoomReset").textContent=zoom.toFixed(1).replace(".0","")+"×";
}
function changeZoom(delta){zoom=Math.max(1,Math.min(5,zoom+delta));updateTransform();}
function resetZoom(){zoom=1;panX=panY=0;updateTransform();}
function pointDistance(a,b){return Math.hypot(a.x-b.x,a.y-b.y);}
function updatePointer(e){pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});}

gesture.addEventListener("pointerdown",e=>{
  e.preventDefault(); gesture.setPointerCapture(e.pointerId); updatePointer(e);
  if(pointers.size===2){
    const p=[...pointers.values()];pinchDistance=pointDistance(p[0],p[1]);pinchZoom=zoom;
  }else if(pointers.size===1){
    dragX=e.clientX;dragY=e.clientY;originX=panX;originY=panY;
  }
});
gesture.addEventListener("pointermove",e=>{
  if(!pointers.has(e.pointerId))return;
  e.preventDefault();updatePointer(e);
  if(pointers.size===2){
    const p=[...pointers.values()];
    if(pinchDistance>0){zoom=Math.max(1,Math.min(5,pinchZoom*pointDistance(p[0],p[1])/pinchDistance));updateTransform();}
  }else if(pointers.size===1&&zoom>1){
    panX=originX+e.clientX-dragX;panY=originY+e.clientY-dragY;updateTransform();
  }
});
function endPointer(e){
  pointers.delete(e.pointerId);
  if(pointers.size===1){
    const p=[...pointers.values()][0];dragX=p.x;dragY=p.y;originX=panX;originY=panY;
  }
}
gesture.addEventListener("pointerup",e=>{
  const now=Date.now(),x=e.clientX,dt=now-lastTap;
  endPointer(e);
  if(dt<300&&Math.abs(x-lastTapX)<90){
    if(currentMode==="direct")seekBy(x>innerWidth/2?10:-10);
    else message("Use the embedded site's own seek controls");
    lastTap=0;
  }else{lastTap=now;lastTapX=x;}
});
gesture.addEventListener("pointercancel",endPointer);

function seekBy(seconds){
  if(!Number.isFinite(video.duration)){message("Seeking unavailable");return;}
  video.currentTime=Math.max(0,Math.min(video.duration,video.currentTime+seconds));
  message(seconds>0?"▶▶ +10 seconds":"◀◀ −10 seconds");
}
$("zoomIn").onclick=()=>changeZoom(.5);
$("zoomOut").onclick=()=>changeZoom(-.5);
$("zoomReset").onclick=resetZoom;
$("back10").onclick=()=>seekBy(-10);
$("ahead10").onclick=()=>seekBy(10);
$("playPause").onclick=()=>video.paused?video.play().catch(()=>message("Playback blocked")):video.pause();
video.addEventListener("play",()=> $("playPause").textContent="Ⅱ");
video.addEventListener("pause",()=> $("playPause").textContent="▶");
function fmt(t){if(!Number.isFinite(t))return "0:00";return Math.floor(t/60)+":"+String(Math.floor(t%60)).padStart(2,"0");}
video.addEventListener("timeupdate",()=>{
  if(!seeking&&Number.isFinite(video.duration))$("seek").value=video.currentTime/video.duration*1000;
  $("clock").textContent=fmt(video.currentTime)+" / "+fmt(video.duration);
});
$("seek").addEventListener("input",e=>{
  if(Number.isFinite(video.duration)){seeking=true;video.currentTime=video.duration*Number(e.target.value)/1000;}
});
$("seek").addEventListener("change",()=>seeking=false);
$("fullScreen").onclick=()=>document.fullscreenElement?document.exitFullscreen?.():player.requestFullscreen?.();
$("changeUrl").onclick=()=>{stopPlayback();player.classList.add("hidden");setup.classList.remove("hidden");};

function stopPlayback(){
  video.pause();video.removeAttribute("src");video.load();
  iframe.src="about:blank";
  if(hls){hls.destroy();hls=null;}
  if(localObjectUrl){URL.revokeObjectURL(localObjectUrl);localObjectUrl=null;}
}
function showDirect(url,type){
  currentMode="direct";currentSourceUrl=url;
  $("modeLabel").textContent="Direct "+(type||"video").toUpperCase();
  iframe.style.display="none";video.style.display="block";
  if(type==="hls"||/\.m3u8(?:$|\?)/i.test(url)){
    if(window.Hls&&Hls.isSupported()){
      hls=new Hls({enableWorker:true});hls.loadSource(url);hls.attachMedia(video);
      hls.on(Hls.Events.MANIFEST_PARSED,()=>video.play().catch(()=>message("Tap play to start")));
      hls.on(Hls.Events.ERROR,(_,data)=>{if(data.fatal)message("Stream error — try source page");});
    }else if(video.canPlayType("application/vnd.apple.mpegurl")){
      video.src=url;video.play().catch(()=>message("Tap play to start"));
    }else throw new Error("This browser cannot play HLS.");
  }else{
    video.src=url;video.play().catch(()=>message("Tap play to start"));
  }
}
function showIframe(url){
  currentMode="iframe";currentSourceUrl=url;
  $("modeLabel").textContent="Website embed";
  video.style.display="none";iframe.style.display="block";iframe.src=url;
  message("Opened source page in embed mode");
}
function directUrl(url){
  try {
    const host = new URL(url).hostname.toLowerCase();
    if (host.includes("streamtape.")) return false;
    return /\.(mp4|webm|ogg|m3u8)(?:$|\?)/i.test(url);
  } catch {
    return false;
  }
}
async function extract(url){
  apiBase=$("api").value.trim().replace(/\/+$/,"");
  localStorage.setItem("uzp-api",apiBase);
  if(!apiBase||apiBase.includes("YOUR-BACKEND"))throw new Error("Configure your Extractor API URL first.");
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),45000);
  try{
    const response=await fetch(apiBase+"/api/extract",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({url}),signal:controller.signal
    });
    const data=await response.json();
    if(!response.ok)throw new Error(data.detail||"Extraction failed");
    return data;
  }finally{clearTimeout(timer);}
}
async function startUrl(raw){
  let parsed;
  try{parsed=new URL(raw.trim());}catch{message("Enter a valid URL");return;}
  if(!["http:","https:"].includes(parsed.protocol)){message("Only HTTP and HTTPS links supported");return;}
  const url=parsed.href;
  stopPlayback();resetZoom();setup.classList.add("hidden");player.classList.remove("hidden");
  currentSourceUrl=url;

// Streamtape embed fallback
const streamtapeMatch = url.match(
  /^https?:\/\/(?:www\.)?streamtape\.[^/]+\/v\/([A-Za-z0-9_-]+)/i
);

if (streamtapeMatch) {
  const embedUrl = "https://streamtape.com/e/" + streamtapeMatch[1];
  showIframe(embedUrl);
  $("status").textContent = "Streamtape embed mode";
  return;
}

if(directUrl(url)){
  showDirect(url,/m3u8/i.test(url)?"hls":"video");
  return;
}
  $("modeLabel").textContent="Extracting…";
  $("status").textContent="Trying to extract a playable video URL…";
  try{
    const result=await extract(url);
    if(result.ok&&result.media_url){
      try{showDirect(result.media_url,result.media_type);message("Extracted: "+(result.title||"video"));}
      catch(err){showIframe(url);message("Direct playback unavailable; using embed fallback");}
    }else{
      showIframe(url);
      message("No direct media URL; using website fallback");
    }
  }catch(err){
    showIframe(url);
    message("Extraction unavailable; using website fallback");
    $("status").textContent=err.message+" — opened source page instead.";
  }
}
$("playUrl").onclick=()=>startUrl($("url").value);
$("url").addEventListener("keydown",e=>{if(e.key==="Enter")startUrl($("url").value);});
$("openSource").onclick=()=>{if(currentSourceUrl)window.open(currentSourceUrl,"_blank","noopener");};
$("localFile").onchange=e=>{
  const file=e.target.files?.[0];if(!file)return;
  stopPlayback();resetZoom();setup.classList.add("hidden");player.classList.remove("hidden");
  localObjectUrl=URL.createObjectURL(file);showDirect(localObjectUrl,"local video");
};
video.addEventListener("error",()=>{
  if(currentMode==="direct"&&currentSourceUrl&&!currentSourceUrl.startsWith("blob:")){
    message("Direct playback failed — source page may work");
  }
});
if("serviceWorker" in navigator)window.addEventListener("load",()=>navigator.serviceWorker.register("./sw.js").catch(()=>{}));
