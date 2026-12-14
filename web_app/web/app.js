const $=s=>document.querySelector(s);
let config,ws,ctx,worklet,source,gain,muted,flushResolve,cleanupPromise,stopPromise;
let phase='idle',ready=false,acceptPCM=false,finishSent=false,cancelled=false,lastState=null;
const active=()=>['preparing','listening','finishing','responded','closing'].includes(phase);
const names={connecting:'Google Live 연결 중',listening:'원음을 들으며 통역 중',input_finished:'입력 완료, 남은 통역 수신 중',responded:'번역 응답 수신됨',closed:'세션 종료, 결과 저장됨',error:'연결 또는 통역 중단'};
function controls(){
  $('#audio-file').disabled=active();$('#start').disabled=!config||active();
  $('#policy').disabled=active();
  $('#stop').disabled=phase!=='listening';$('#end').disabled=!active();$('#change-key').disabled=active();
  $('#download').disabled=!lastState?.korean;$('#download-russian').disabled=!lastState?.russian;
}
function message(text){$('#message').textContent=text;}
function render(s){
  const previous=lastState?.korean;lastState=s;
  $('#status').textContent=names[s.status]||s.status;
  $('#progress').textContent=`원음 ${(s.input_seconds||0).toFixed(1)}초`;
  $('#turns').textContent=`수신 응답 ${s.turns||0}개`;
  $('#policy-state').textContent=s.policy==='wait-write'?`모델 판단: ${s.last_decision||'대기 중'} · 판단 ${s.decision_count||0}회 · 전송 대기 ${(s.queued_audio_seconds||0).toFixed(1)}초`:'';
  if(s.message)message(s.message);
  if(s.session_id)$('#save-location').textContent=`저장 위치: browser_sessions/${s.session_id}`;
  const box=$('#captions');const nearBottom=window.scrollY+window.innerHeight>=document.body.scrollHeight-160;
  if(s.korean){let p=box.querySelector('p');if(!p){p=document.createElement('p');box.append(p);}p.className='';p.textContent=s.korean;}
  else if(s.status==='closed')box.querySelector('p').textContent='수신한 한국어 전사가 없습니다.';
  if(s.russian)$('#russian').textContent=s.russian;
  if(s.status==='responded'&&finishSent)phase='responded';
  if(s.status==='closed'){phase='closed';acceptPCM=false;cleanupAudio(false);}
  if(s.status==='error'){phase='error';acceptPCM=false;cleanupAudio(false);if(ws?.readyState===WebSocket.OPEN)ws.close();}
  controls();if(s.korean!==previous&&nearBottom)window.scrollTo({top:document.body.scrollHeight,behavior:'smooth'});
}
async function cleanupAudio(flush){
  if(cleanupPromise)return cleanupPromise;
  cleanupPromise=(async()=>{
    if(source){source.onended=null;try{source.stop();}catch{}source.disconnect();source=null;}
    if(worklet){
      if(flush){
        const acknowledged=await new Promise(resolve=>{const timer=setTimeout(()=>{flushResolve=null;resolve(false);},800);flushResolve=()=>{clearTimeout(timer);resolve(true);};worklet.port.postMessage('flush');});
        if(!acknowledged){message('마지막 음성 프레임의 전송 확인이 지연됐습니다. 저장된 원음 길이를 확인해 주세요.');if(ws?.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:'client_error',message:'AudioWorklet flush acknowledgement timeout'}));}
      }
      acceptPCM=false;worklet.disconnect();worklet=null;
    }
    if(gain){gain.disconnect();gain=null;}if(muted){muted.disconnect();muted=null;}
    if(ctx){const audioContext=ctx;ctx=null;await audioContext.close();}$('#level').style.width='0%';
  })();
  try{await cleanupPromise;}finally{cleanupPromise=null;}
}
function connect(file,duration){
  ws=new WebSocket(config.websocket_url);ws.binaryType='arraybuffer';ready=false;
  return new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>{reject(Error('Google 연결 준비가 지연됐습니다. API 키와 연결 상태를 확인하세요.'));ws.close();},40000);
    ws.onopen=()=>ws.send(JSON.stringify({type:'start',source:'file',policy:$('#policy').value,file_name:file.name,duration_seconds:duration,api_key:$('#api-key').value.trim()}));
    ws.onmessage=e=>{
      const data=JSON.parse(e.data);
      if(data.type==='ready'){
        ready=true;clearTimeout(timer);config.key_available=true;$('#api-key').value='';$('#key-panel').hidden=true;render(data);resolve(data);
      }else if(data.type==='state'||data.type==='status'||data.type==='error'){
        if(data.type==='error'){clearTimeout(timer);if(!ready)reject(Error(data.message||'Google 연결 실패'));}
        render(data);
      }
    };
    ws.onerror=()=>{clearTimeout(timer);if(!ready)reject(Error('로컬 통역 서버에 연결할 수 없습니다.'));};
    ws.onclose=()=>{
      clearTimeout(timer);if(!ready)reject(Error('연결이 종료됐습니다.'));
      if(active()&&!cancelled){message('연결이 종료되어 입력을 멈췄습니다. 이미 받은 전사는 저장됩니다.');phase='error';}
      acceptPCM=false;cleanupAudio(false).finally(controls);
    };
  });
}
async function start(){
  if(active())return;
  const file=$('#audio-file').files[0];if(!file){message('통역할 MP3 또는 WAV 파일을 선택하세요.');return;}
  if(!config.key_available&&!$('#api-key').value.trim()){message('Gemini API 키를 입력해 주세요.');$('#key-panel').hidden=false;$('#api-key').focus();return;}
  phase='preparing';cancelled=false;lastState=null;ready=false;finishSent=false;acceptPCM=false;message('');controls();
  $('#captions').replaceChildren(Object.assign(document.createElement('p'),{className:'placeholder',textContent:'한국어 통역을 기다리고 있습니다…'}));
  $('#russian').textContent='수신한 인식문이 여기에 표시됩니다.';$('#save-location').textContent='';$('#status').textContent='음성 파일 준비 중';
  try{
    try{ctx=new AudioContext({sampleRate:16000});}catch{ctx=new AudioContext();}
    await ctx.resume();const decoded=await ctx.decodeAudioData(await file.arrayBuffer());
    if(cancelled)throw Error('사용자 취소');
    if(!decoded.duration)throw Error('내용이 없는 음성 파일입니다.');
    await ctx.audioWorklet.addModule('/audio-worklet.js');
    worklet=new AudioWorkletNode(ctx,'pcm16',{channelCount:1,channelCountMode:'explicit'});
    muted=ctx.createGain();muted.gain.value=0;worklet.connect(muted).connect(ctx.destination);
    worklet.port.onmessage=e=>{
      if(e.data.type==='flushed'){if(flushResolve){const resolve=flushResolve;flushResolve=null;resolve();}return;}
      if(e.data.type!=='pcm'||!acceptPCM)return;
      $('#level').style.width=Math.min(100,e.data.level*350)+'%';
      if(ws?.readyState===WebSocket.OPEN){
        if(ws.bufferedAmount>64000){message('네트워크 전송이 밀려 입력을 멈춥니다. 저장된 원음 길이를 확인해 주세요.');ws.send(JSON.stringify({type:'client_error',message:'Browser WebSocket input backlog exceeded2seconds'}));acceptPCM=false;stopInput();return;}
        ws.send(e.data.buffer);
      }
    };
    await connect(file,decoded.duration);if(cancelled)throw Error('사용자 취소');
    phase='listening';acceptPCM=true;$('#status').textContent=names.listening;controls();
    source=ctx.createBufferSource();source.buffer=decoded;gain=ctx.createGain();gain.gain.value=Number($('#volume').value)/100;
    source.connect(gain).connect(ctx.destination);source.connect(worklet);
    source.onended=()=>{if(phase==='listening')stopInput();};source.start();
  }catch(error){
    if(!cancelled){message(error.message||String(error));phase='error';}else phase='closed';
    acceptPCM=false;await cleanupAudio(false);if(ws?.readyState===WebSocket.OPEN||ws?.readyState===WebSocket.CONNECTING)ws.close();controls();
  }
}
async function stopInput(){
  if(stopPromise)return stopPromise;
  if(finishSent||phase==='responded'||phase==='closing')return;
  stopPromise=(async()=>{
    phase='finishing';$('#status').textContent=names.input_finished;controls();
    await cleanupAudio(true);
    if(ws?.readyState===WebSocket.OPEN&&ready){finishSent=true;ws.send(JSON.stringify({type:'finish'}));}
    else{phase='closed';controls();}
  })();
  try{await stopPromise;}finally{stopPromise=null;}
}
async function endSession(){
  if(phase==='preparing'){cancelled=true;phase='closed';acceptPCM=false;if(ws)ws.close();await cleanupAudio(false);controls();return;}
  if(!active())return;
  if(!finishSent)await stopInput();
  if(ws?.readyState===WebSocket.OPEN){phase='closing';$('#status').textContent='연결을 닫고 결과를 저장하는 중';controls();ws.send(JSON.stringify({type:'end'}));}
  else{phase='closed';controls();}
}
function download(text,name){const url=URL.createObjectURL(new Blob([text],{type:'text/plain;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
$('#start').onclick=start;$('#stop').onclick=stopInput;$('#end').onclick=endSession;
$('#download').onclick=()=>download(lastState?.korean||'','한국어_통역.txt');
$('#download-russian').onclick=()=>download(lastState?.russian||'','러시아어_인식.txt');
$('#change-key').onclick=()=>{$('#key-panel').hidden=false;$('#api-key').focus();};
$('#audio-file').onchange=()=>{$('#file-name').textContent=$('#audio-file').files[0]?.name||'MP3 또는 WAV 파일을 선택하세요.';};
$('#volume').oninput=()=>{$('#volume-value').textContent=$('#volume').value+'%';if(gain)gain.gain.value=Number($('#volume').value)/100;};
fetch('/config.json').then(r=>r.json()).then(value=>{config=value;$('#model').textContent=value.model;$('#key-panel').hidden=value.key_available;controls();}).catch(()=>message('로컬 서버 연결을 확인해 주세요.'));
