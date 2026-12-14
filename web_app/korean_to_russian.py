import asyncio
import base64
from collections import Counter, deque
from dataclasses import dataclass, asdict
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import quote
import uuid
import wave

import httpx
from websockets.exceptions import ConnectionClosed
from web_app import server
from web_app.prompts import KO_RU_PROMPT as EDITOR_PROMPT
from web_app.live_translate import translate_setup as original_translate_setup, TRANSLATE_MODEL

EDITOR_MODEL='gemini-3.8-flash'

def translate_setup():
    setup=original_translate_setup()
    setup['setup']['generationConfig']['translationConfig']['targetLanguageCode']='ru'
    return setup


def sentence_boundary(text):
    # Russian abbreviations/initials and decimal chunks are not reliable ends.
    for match in re.finditer(r'[.!?。！？][”’"»)]*(?:\s+|$)',text):
        prefix=text[:match.start()]
        if text[match.start()]=='.':
            token=re.search(r'([\w.]+)$',prefix)
            value=token.group(1) if token else ''
            if (value.isdigit() or re.fullmatch(r'[А-ЯЁA-Z]',value)
                or value.lower() in {'г','гг','ул','д','др','т.д','т.п','т.е','им','рис','стр','руб','проф','тов'}):continue
        return match.end()
    return None


@dataclass
class Segment:
    id:int
    raw:str
    first_ms:float
    input_ms:float
    source_context:str=''
    sealed_ms:float|None=None
    edited:str|None=None
    status:str='draft'
    editor_start_ms:float|None=None
    editor_end_ms:float|None=None
    error:str=''
    previous_russian:str=''
    following_russian:str=''
    final_fragment:bool=False

def safe_edit(raw,text):
    if not isinstance(text,str) or not text.strip():return False
    if len(text)>max(80,len(raw)*2+32):return False
    # A conservative initial policy: changes to numeric tokens retain the draft.
    numbers=lambda s:Counter(re.findall(r'\d+(?:[.,]\d+)*',s))
    return numbers(raw)==numbers(text)

class RevisionPipeline:
    def __init__(self,edit,publish,event,clock,*,max_chars=2000,max_pending=24):
        self.edit=edit;self.publish=publish;self.event=event;self.clock=clock
        self.max_chars=max_chars;self.max_pending=max_pending
        self.segments=[];self.active=None;self.pending=deque();self.changed=asyncio.Event()
        self.busy=False;self.closed=False;self.last_text=0.;self.first_active=0.;self.calls=0
        self.request_log=[]

    def new_segment(self,text,source,input_ms):
        now=time.monotonic()
        s=Segment(len(self.segments)+1,text,self.clock(),input_ms,source[-1800:])
        self.segments.append(s);self.active=s;self.first_active=now;self.last_text=now
        return s

    def seal(self,eligible=True,reason='incomplete_sentence'):
        s=self.active
        if s is None or not s.raw:return
        s.sealed_ms=self.clock();self.active=None
        if not eligible:
            s.status='draft_kept';s.error=reason
            self.event('correction_skipped',id=s.id,reason=reason)
            return
        s.status='queued';self.pending.append(s)
        while len(self.pending)>self.max_pending:
            old=self.pending.popleft();old.status='draft_kept';old.error='correction_backlog_limit'
            self.event('correction_skipped',id=old.id,reason=old.error)
        self.changed.set()

    def feed(self,text,source,input_ms):
        if not text:return
        if self.closed:raise RuntimeError('Translation arrived after pipeline close')
        if self.active is None:self.new_segment('',source,input_ms)
        self.active.raw+=text;self.active.source_context=source[-1800:]
        self.active.input_ms=input_ms;self.last_text=time.monotonic()
        while self.active:
            raw=self.active.raw
            cut=sentence_boundary(raw)
            if cut is None:
                # Long unfinished text stays displayed and is never rewritten.
                if len(raw)>=self.max_chars:self.seal(False,'sentence_length_limit')
                break
            rest=raw[cut:];self.active.raw=raw[:cut]
            incomplete=bool(re.search(r'(?i)\b(?:и|но|если|когда|чтобы|хотя|поскольку|потому что|так как|который|которая|которые)[.!?。！？]+[”’"»)]*\s*$',raw[:cut]))
            self.seal(not incomplete)
            if rest:self.new_segment(rest,source,input_ms)
        self.event('draft_text',text=text,input_ms=input_ms)

    def tick(self):
        # Silence/age is not evidence that a sentence is complete.
        pass

    def view(self,include_context=False):
        result=[]
        for s in self.segments:
            row=dict(asdict(s),text=s.edited if s.edited is not None else s.raw)
            if not include_context:row.pop('source_context',None)
            result.append(row)
        return result

    def texts(self):
        raw=''.join(s.raw for s in self.segments)
        shown=''.join(s.edited if s.edited is not None else s.raw for s in self.segments)
        return raw,shown

    async def worker(self):
        while not self.closed:
            if not self.pending:
                self.changed.clear()
                if self.closed:return
                await self.changed.wait();continue
            batch=[];size=0
            while self.pending and len(batch)<8 and (not batch or size+len(self.pending[0].raw)<=650):
                s=self.pending.popleft();batch.append(s);size+=len(s.raw)
            self.busy=True;self.calls+=1;number=self.calls
            for s in batch:s.status='editing';s.editor_start_ms=self.clock()
            self.event('edit_requested',request=number,ids=[s.id for s in batch])
            await self.publish()
            try:
                payload=[]
                for s in batch:
                    index=s.id-1
                    s.previous_russian=''.join(x.raw for x in self.segments[:index])[-1200:]
                    s.following_russian=''.join(x.raw for x in self.segments[index+1:])[:600]
                    payload.append({'id':s.id,'draft':s.raw,'korean_context':s.source_context,
                                    'previous_russian':s.previous_russian,'following_russian':s.following_russian,'final_fragment':s.final_fragment})
                response=await self.edit(payload)
                edits=response.get('edits')
                if not isinstance(edits,list):raise ValueError('Invalid editor response')
                ids=[e.get('id') for e in edits if isinstance(e,dict)]
                if len(ids)!=len(batch) or any(type(i) is not int for i in ids) or set(ids)!={s.id for s in batch}:
                    raise ValueError('Editor IDs do not match submitted spans')
                by_id={e['id']:e.get('text') for e in edits}
                for s in batch:
                    result=by_id[s.id]
                    if safe_edit(s.raw,result):
                        leading=s.raw[:len(s.raw)-len(s.raw.lstrip())]
                        trailing=s.raw[len(s.raw.rstrip()):]
                        s.edited=leading+result.strip()+trailing
                        s.status='unchanged' if s.edited==s.raw else 'corrected'
                    else:s.status='draft_kept';s.error='edit_validation_rejected'
                    s.editor_end_ms=self.clock()
                    self.event('edit_applied',id=s.id,status=s.status,text=s.edited,
                               draft_to_edit_ms=s.editor_end_ms-s.first_ms)
                self.request_log.append({'request':number,'ids':ids,'modelVersion':response.get('modelVersion'),
                    'usageMetadata':response.get('usageMetadata',{}),'status':'ok'})
            except asyncio.CancelledError:
                for s in batch:s.status='draft_kept';s.error='correction_cancelled'
                self.event('edit_cancelled',request=number,ids=[s.id for s in batch])
                self.request_log.append({'request':number,'ids':[s.id for s in batch],'status':'cancelled'})
                raise
            except Exception as error:
                for s in batch:s.status='draft_kept';s.error=type(error).__name__;s.editor_end_ms=self.clock()
                self.event('edit_failed',request=number,error_type=type(error).__name__)
                self.request_log.append({'request':number,'ids':[s.id for s in batch],
                                         'status':'failed','error_type':type(error).__name__})
            finally:self.busy=False
            await self.publish()

    async def drain(self,timeout=8):
        if self.active:self.active.final_fragment=True
        self.seal(True);deadline=time.monotonic()+timeout
        while (self.pending or self.busy) and time.monotonic()<deadline:await asyncio.sleep(.05)
        for s in self.pending:s.status='draft_kept';s.error='correction_drain_limit'
        self.pending.clear();self.closed=True;self.changed.set()

class FlashEditor:
    def __init__(self,key,model=EDITOR_MODEL,prompt=EDITOR_PROMPT):
        self.key=key;self.model=model;self.prompt=prompt
        self.client=httpx.AsyncClient(timeout=httpx.Timeout(6),follow_redirects=False)
    async def __call__(self,items):
        body={'systemInstruction':{'parts':[{'text':self.prompt}]},
            'contents':[{'role':'user','parts':[{'text':json.dumps({'items':items},ensure_ascii=False)}]}],
            'generationConfig':{'thinkingConfig':{'thinkingLevel':'LOW'},'maxOutputTokens':2048,
                'responseMimeType':'application/json','responseSchema':{'type':'OBJECT','properties':{
                    'edits':{'type':'ARRAY','items':{'type':'OBJECT','properties':{
                        'id':{'type':'INTEGER'},'text':{'type':'STRING'}},'required':['id','text']}}
                },'required':['edits']}}}
        async with asyncio.timeout(7):
            r=await self.client.post(f'https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent',
                headers={'x-goog-api-key':self.key},json=body)
            if r.status_code!=200:raise RuntimeError('Editor HTTP '+str(r.status_code))
            value=r.json()
        candidate=value.get('candidates',[{}])[0]
        if candidate.get('finishReason')!='STOP':raise ValueError('Editor output not complete')
        text=''.join(p.get('text','') for p in candidate.get('content',{}).get('parts',[]) if not p.get('thought'))
        result=json.loads(text)
        if not isinstance(result,dict):raise ValueError('Invalid editor JSON')
        return dict(result,modelVersion=value.get('modelVersion'),usageMetadata=value.get('usageMetadata',{}))
    async def close(self):await self.client.aclose()

EDITOR_FACTORY=FlashEditor

async def session(browser,args):
    key='';folder=None;wavefile=None;started=None;received=0;expected=None;source='';korean_source=''
    status='connecting';message='';reason='disconnected';input_ended=False;input_end_at=None
    translate_done=False;last_translate=None;endpoint_heuristic=False;pipeline=None;editor=None;tasks=[]
    flush_silence_seconds=0.;input_flushed=False;last_activity=None
    first_draft=None;first_edit=None;send_lock=asyncio.Lock()
    def clock():return (time.perf_counter()-started)*1000 if started is not None else 0.
    def event(kind,**fields):
        if folder:
            with (folder/'events.jsonl').open('a',encoding='utf-8') as f:
                f.write(json.dumps(dict(event=kind,elapsed_ms=clock() if started is not None else None,
                    input_audio_ms=received/32,**fields),ensure_ascii=False)+'\n')
    async def publish(kind='state'):
        nonlocal first_edit
        raw,shown=pipeline.texts() if pipeline else ('','')
        revised=[s for s in pipeline.segments if s.edited is not None] if pipeline else []
        if revised and first_edit is None:first_edit=min(s.editor_end_ms for s in revised)
        value={'type':kind,'status':status,'message':message,'input_seconds':received/32000,
            'korean_source':korean_source,'russian':shown,'raw_russian':raw,'segments':pipeline.view() if pipeline else [],
            'turns':pipeline.calls if pipeline else 0,'policy':'live','input_ended':input_ended,
            'first_draft_ms':first_draft,'first_edit_ms':first_edit,
            'edit_pending':len(pipeline.pending) if pipeline else 0,'editor_busy':pipeline.busy if pipeline else False,
            'session_id':folder.name if folder else ''}
        try:
            async with send_lock:await browser.send(json.dumps(value,ensure_ascii=False))
        except ConnectionClosed:pass
    try:
        start=json.loads(await asyncio.wait_for(browser.recv(),30))
        source=start.get('source')
        if start.get('type')!='start' or source not in ('file','microphone'):raise ValueError('Invalid input source')
        key=str(start.get('api_key','')).strip() or args.api_key
        if not key:raise ValueError('Gemini API 키를 입력하세요.')
        if source=='file':
            expected=float(start.get('duration_seconds',0))
            if not math.isfinite(expected) or not 0<expected<=args.max_minutes*60:raise ValueError('Invalid audio duration')
        flush_silence_seconds=1.5 if expected is not None else 0.
        folder=args.output_dir/('postedit_'+datetime.now().strftime('%Y%m%d_%H%M%S_')+uuid.uuid4().hex[:8]);folder.mkdir(parents=True)
        wavefile=wave.open(str(folder/'input.wav'),'wb');wavefile.setnchannels(1);wavefile.setsampwidth(2);wavefile.setframerate(16000)
        editor=EDITOR_FACTORY(key,args.model,args.editor_prompt)
        pipeline=RevisionPipeline(editor,publish,event,clock)
        server.save(folder/'protocol.json',{'mode':'ko_ru_all_flush_final_review_v2','translate_model':TRANSLATE_MODEL,
            'editor_model':args.model,'editor_prompt':args.editor_prompt,'editor_input':'draft Russian + actual Korean ASR context, no audio or gold',
            'source_context':'ASR available at seal; final fragment uses latest ASR at endpoint; not exact alignment',
            'draft_display':'immediate; never waits for editor',
            'segmentation':'terminal punctuation while streaming; final fragment reviewed after input flush and endpoint',
            'context':'actual raw Russian before/after available at editor dispatch; no future text',
            'max_sentence_chars':pipeline.max_chars,'max_pending':pipeline.max_pending,
            'max_batch_segments':8,'editor_total_deadline_seconds':7,'post_input_edit_drain_seconds':8,
            'automatic_retries':False,'source':source,'expected_input_seconds':expected,
            'file_flush_silence_seconds':flush_silence_seconds,
            'file_name':str(start.get('file_name',''))[:180],
            'clock':'server text arrival from first received PCM; not physical screen paint or audio playback',
            'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
        async with server.REMOTE_CONNECT(server.ENDPOINT+'?key='+quote(key,safe=''),max_size=8*1024*1024,open_timeout=20) as remote:
            await remote.send(json.dumps(translate_setup()))
            if 'setupComplete' not in json.loads(await asyncio.wait_for(remote.recv(),20)):raise RuntimeError('Translate setup failed')
            args.api_key=key;status='listening';message='';await publish('ready')
            async def finish():
                nonlocal input_ended,input_end_at,status,input_flushed
                if input_ended:return
                input_ended=True;input_end_at=time.monotonic();status='input_finished'
                wavefile.close()
                if flush_silence_seconds:
                    event('flush_silence_start',seconds=flush_silence_seconds)
                    await publish()
                    begin=time.monotonic()
                    for i in range(round(flush_silence_seconds/.02)):
                        await asyncio.sleep(max(0,begin+i*.02-time.monotonic()))
                        await asyncio.wait_for(remote.send(json.dumps({'realtimeInput':{'audio':{
                            'mimeType':'audio/pcm;rate=16000','data':base64.b64encode(bytes(640)).decode()}}})),10)
                    await asyncio.sleep(max(0,begin+flush_silence_seconds-time.monotonic()))
                    event('flush_silence_end')
                await remote.send(json.dumps({'realtimeInput':{'audioStreamEnd':True}}))
                input_flushed=True;event('input_end');await publish()
            async def send_input():
                nonlocal received,started,reason,message
                last_progress=0
                async for packet in browser:
                    if isinstance(packet,bytes):
                        if input_ended or not packet or len(packet)%2 or len(packet)>64000:raise ValueError('Invalid PCM frame')
                        if received+len(packet)>args.max_minutes*60*32000:raise ValueError('Input duration limit')
                        if started is None:started=time.perf_counter()
                        wavefile.writeframesraw(packet);received+=len(packet)
                        await asyncio.wait_for(remote.send(json.dumps({'realtimeInput':{'audio':{
                                'mimeType':'audio/pcm;rate=16000','data':base64.b64encode(packet).decode()}}})),10)
                        if time.monotonic()-last_progress>=.3:
                            last_progress=time.monotonic();await publish()
                    else:
                        value=json.loads(packet)
                        if value.get('type')=='finish':await finish()
                        elif value.get('type')=='end':
                            await finish();reason='user_closed';return
                        elif value.get('type')=='client_error':event('client_error',message=str(value.get('message',''))[:200])
                        else:raise ValueError('Unknown browser message')
                reason='browser_disconnected'
            async def receive():
                nonlocal korean_source,last_translate,translate_done,first_draft,message,status,last_activity
                async for packet in remote:
                    value=json.loads(packet)
                    if 'error' in value:raise RuntimeError('Translate: '+str(value['error']))
                    content=value.get('serverContent',{})
                    src=content.get('inputTranscription',{}).get('text','')
                    dst=content.get('outputTranscription',{}).get('text','')
                    if src or dst:last_activity=time.monotonic()
                    if src:korean_source+=src;event('source_text',text=src)
                    if dst:
                        if pipeline.closed:
                            s=pipeline.new_segment(dst,korean_source,received/32)
                            s.status='draft_kept';s.error='late_after_endpoint';s.sealed_ms=clock();pipeline.active=None
                            event('late_draft_preserved',id=s.id,text=dst)
                        elif translate_done:
                            translate_done=False;status='input_finished';event('translate_resumed')
                            pipeline.feed(dst,korean_source,received/32)
                        else:pipeline.feed(dst,korean_source,received/32)
                        last_translate=time.monotonic()
                        if first_draft is None:first_draft=clock()
                        await publish()  # No editor await on this path.
                    elif src:await publish()
                    if content.get('turnComplete') and input_ended:
                        translate_done=True;event('translate_turn_complete')
                    if content.get('interrupted'):event('translate_interrupted')
                    if value.get('goAway'):raise RuntimeError('Translate requested reconnect')
                raise RuntimeError('Translate connection closed')
            async def monitor():
                nonlocal translate_done,endpoint_heuristic,status,message
                while True:
                    await asyncio.sleep(.1)
                    pipeline.tick()
                    if input_flushed and not translate_done:
                        now=time.monotonic()
                        if last_translate is not None and now-max(input_end_at,last_activity or last_translate)>=1.5:
                            translate_done=True;endpoint_heuristic=True;event('translate_idle_endpoint')
                        elif now-input_end_at>20:raise RuntimeError('Translate endpoint timeout; drafts preserved')
                    if translate_done and input_flushed:
                        if pipeline.active:pipeline.active.source_context=korean_source[-1800:]
                        await pipeline.drain()
                        tasks[3].cancel()
                        await asyncio.gather(tasks[3],return_exceptions=True)
                        status='responded';await publish();await asyncio.Future()
            async def keep_editor_alive():
                await pipeline.worker()
                # Finishing corrections must not close the Translate socket;
                # the user closes the session after inspecting the result.
                await asyncio.Future()
            tasks=[asyncio.create_task(send_input()),asyncio.create_task(receive()),
                   asyncio.create_task(monitor()),asyncio.create_task(keep_editor_alive())]
            # The editor is cancelled after its bounded drain. That cancellation
            # must not terminate the still-open Translate/browser session.
            done,_=await asyncio.wait(tasks[:3],return_when=asyncio.FIRST_COMPLETED)
            for task in done:task.result()
            status='closed'
    except ConnectionClosed:status='closed';reason='browser_disconnected'
    except Exception as error:
        status='error';reason='error';message=server.safe_error(error,key);event('error',message=message)
        await publish('error')
    finally:
        for task in tasks:
            if not task.done():task.cancel()
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)
        if wavefile:wavefile.close()
        if editor:await editor.close()
        if folder:
            if pipeline:
                for s in pipeline.segments:
                    if s.status in ('draft','queued','editing'):s.status='draft_kept';s.error=s.error or 'session_closed'
            raw,shown=pipeline.texts() if pipeline else ('','')
            (folder/'translate_raw.txt').write_text(raw,encoding='utf-8')
            (folder/'russian_revised.txt').write_text(shown,encoding='utf-8')
            (folder/'korean_recognized.txt').write_text(korean_source,encoding='utf-8')
            server.save(folder/'result.json',{'status':status,'reason':reason,'message':message,
                'input_seconds':received/32000,'expected_input_seconds':expected,
                'input_fully_sent':abs(received/32000-expected)<.08 if expected is not None else None,
                'file_flush_silence_seconds':flush_silence_seconds,
                'translate_model':TRANSLATE_MODEL,'editor_model':args.model,'korean_source':korean_source,
                'raw_russian':raw,'russian':shown,'segments':pipeline.view(True) if pipeline else [],
                'first_draft_ms':first_draft,'first_edit_ms':first_edit,
                'translate_endpoint_heuristic':endpoint_heuristic,
                'editor_requests':pipeline.request_log if pipeline else [],'automatic_retries':False})
            print('Saved:',folder,flush=True)
        if status=='closed':await publish()
