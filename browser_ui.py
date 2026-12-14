"""Browser UI for live drafts and Flash subtitle corrections."""
from urllib.parse import urlsplit
from web_app import server


RENDER='''function render(s){
  lastState=s;
  $('#status').textContent=names[s.status]||s.status;
  $('#progress').textContent=`원음 ${(s.input_seconds||0).toFixed(1)}초`;
  $('#turns').textContent=`보정 요청 ${s.turns||0}회 · 대기 ${s.edit_pending||0}구간`;
  if('message' in s)message(s.message);
  if(s.session_id)$('#save-location').textContent=`저장 위치: browser_sessions/${s.session_id}`;
  renderPosteditCaptions(s.raw_korean||'',s.korean||'',s.segments);
  $('#download-raw').disabled=!s.raw_korean;
  $('#edit-timing').textContent=(s.first_draft_ms!=null?`첫 초안 ${(s.first_draft_ms/1000).toFixed(2)}초`:'')+
    (s.first_edit_ms!=null?` · 첫 보정 응답 ${(s.first_edit_ms/1000).toFixed(2)}초`:'');
  if(s.russian)$('#russian').textContent=s.russian;
  if(s.status==='responded'&&finishSent)phase='responded';
  if(s.status==='closed'){phase='closed';acceptPCM=false;cleanupAudio(false);}
  if(s.status==='error'){phase='error';acceptPCM=false;cleanupAudio(false);if(ws?.readyState===WebSocket.OPEN)ws.close();}
  controls();
}
'''

MICROPHONE='''
let micStream=null;
async function startMicrophone(){
  if(!config.key_available&&!$('#api-key').value.trim()){message('Gemini API 키를 입력해 주세요.');$('#key-panel').hidden=false;return;}
  phase='preparing';cancelled=false;lastState=null;ready=false;finishSent=false;acceptPCM=false;message('');controls();
  $('#captions').replaceChildren();$('#raw-text').textContent='마이크를 준비하고 있습니다.';
  $('#edit-timing').textContent='';$('#russian').textContent='';
  try{
    micStream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true}});
    if(cancelled)throw Error('사용자 취소');
    try{ctx=new AudioContext({sampleRate:16000});}catch{ctx=new AudioContext();}
    await ctx.resume();await ctx.audioWorklet.addModule('/audio-worklet.js');
    worklet=new AudioWorkletNode(ctx,'pcm16',{channelCount:1,channelCountMode:'explicit'});
    muted=ctx.createGain();muted.gain.value=0;worklet.connect(muted).connect(ctx.destination);
    worklet.port.onmessage=e=>{
      if(e.data.type==='flushed'){if(flushResolve){const resolve=flushResolve;flushResolve=null;resolve();}return;}
      if(e.data.type!=='pcm'||!acceptPCM)return;
      $('#level').style.width=Math.min(100,e.data.level*350)+'%';
      if(ws?.readyState===WebSocket.OPEN){
        if(ws.bufferedAmount>64000){message('음성 전송이 밀려 입력을 멈춥니다.');acceptPCM=false;stopInput();return;}
        ws.send(e.data.buffer);
      }
    };
    await connect({name:'마이크 입력'},0);if(cancelled)throw Error('사용자 취소');
    source=ctx.createMediaStreamSource(micStream);source.connect(worklet);
    phase='listening';acceptPCM=true;controls();
  }catch(error){
    phase='error';message(error.message);acceptPCM=false;await cleanupAudio(false);
    if(ws?.readyState===WebSocket.OPEN||ws?.readyState===WebSocket.CONNECTING)ws.close();controls();
  }
}
$('#input-mode').onchange=()=>{$('#file-controls').hidden=$('#input-mode').value==='microphone';};
$('#download-raw').onclick=()=>download(lastState?.raw_korean||'','Translate_초안.txt');
'''

def app_script():
    script=(server.WEB/'app.js').read_text(encoding='utf-8')
    begin=script.index('function render(s){');end=script.index('async function cleanupAudio',begin)
    script=script[:begin]+RENDER+script[end:]
    script=script.replace('function controls(){',"function controls(){\n  $('#input-mode').disabled=active();",1)
    script=script.replace('async function cleanupAudio(flush){',
        'async function cleanupAudio(flush){\n  if(micStream){micStream.getTracks().forEach(t=>t.stop());micStream=null;}',1)
    script=script.replace("source:'file',policy:","source:$('#input-mode').value,policy:",1)
    script=script.replace("async function start(){\n  if(active())return;",
        "async function start(){\n  if(active())return;\n  if($('#input-mode').value==='microphone')return startMicrophone();",1)
    script=script.replace("phase='preparing';cancelled=false;lastState=null;",
        "$('#raw-text').textContent='원음을 기다리고 있습니다.';$('#edit-timing').textContent='';phase='preparing';cancelled=false;lastState=null;",1)
    script=script.replace('},40000);','},70000);',1)
    marks=(server.WEB/'caption_edit_marks.js').read_text(encoding='utf-8')
    return marks+'\n'+script+MICROPHONE

class PosteditPage(server.Page):
    def do_GET(self):
        path=urlsplit(self.path).path
        if path=='/':body=(server.WEB/'index.html').read_bytes();mime='text/html'
        elif path=='/app.js':body=app_script().encode('utf-8');mime='text/javascript'
        elif path=='/style.css':
            body=(server.WEB/'style.css').read_bytes()+b'\n'+(server.WEB/'captions.css').read_bytes()+b'''
.engine-header h2{font-size:21px}#input-mode{max-width:260px}''';mime='text/css'
        else:return super().do_GET()
        self.send_response(200);self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(body)
