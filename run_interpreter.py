import asyncio
import copy
import json
from urllib.parse import urlsplit

import browser_ui as ui
from web_app.prompts import RU_KO_PROMPT
from web_app import russian_to_korean as ru_ko, korean_to_russian as ko_ru, server

ROUTES={'ru-ko':(ru_ko,RU_KO_PROMPT),'ko-ru':(ko_ru,ko_ru.EDITOR_PROMPT)}


class DirectionProxy:
    def __init__(self,browser,first,direction):
        self.browser=browser;self.first=first;self.direction=direction
    def __getattr__(self,name):return getattr(self.browser,name)
    async def recv(self):
        if self.first is not None:
            value=self.first;self.first=None;return value
        return await self.browser.recv()
    def __aiter__(self):return self.browser.__aiter__()
    async def send(self,text):
        state=json.loads(text)
        if self.direction=='ko-ru':
            # Normalize only the browser contract. Saved records retain their
            # explicit source/target language fields in the original backend.
            if 'raw_russian' in state:state['raw_korean']=state['raw_russian']
            if 'russian' in state:state['korean']=state['russian']
            if 'korean_source' in state:state['russian']=state['korean_source']
        state['direction']=self.direction
        if state.get('session_id'):state['save_location']='browser_sessions_bidirectional/'+self.direction+'/'+state['session_id']
        await self.browser.send(json.dumps(state,ensure_ascii=False))


async def session(browser,args):
    try:
        first=await asyncio.wait_for(browser.recv(),30)
        start=json.loads(first)
        direction=start.get('direction','ko-ru')
        if direction not in ROUTES:raise ValueError('지원하지 않는 통역 방향입니다.')
    except Exception:
        await browser.send(json.dumps({'type':'error','status':'error','message':'통역 방향 또는 시작 요청을 확인해 주세요.'},ensure_ascii=False))
        return
    backend,prompt=ROUTES[direction]
    runtime=copy.copy(args);runtime.editor_prompt=prompt
    runtime.output_dir=args.output_dir/direction
    try:await backend.session(DirectionProxy(browser,first,direction),runtime)
    finally:
        if runtime.api_key:args.api_key=runtime.api_key


def page_html():
    page=(server.WEB/'index.html').read_text(encoding='utf-8')
    page=page.replace('러시아어 한국어 실시간 통역','한국어 ↔ 러시아어 실시간 통역')
    page=page.replace('<label for="input-mode">',
        '<label for="direction">통역 방향</label><select id="direction">'
        '<option value="ko-ru">한국어 → 러시아어</option>'
        '<option value="ru-ko">러시아어 → 한국어</option></select>\n<label for="input-mode">',1)
    page=page.replace('<label class="file-label" for="audio-file">러시아어 음성 파일</label>',
                      '<label id="source-file-label" class="file-label" for="audio-file">한국어 음성 파일</label>')
    page=page.replace('<h2>Translate 초안</h2>','<h2 id="draft-title">Translate 러시아어 초안</h2>')
    page=page.replace('<h2>Flash 후보정</h2>','<h2 id="revision-title">Flash 러시아어 후보정</h2>')
    page=page.replace('<summary>러시아어 인식문 보기</summary>','<summary id="source-title">한국어 인식문 보기</summary>')
    page=page.replace('>러시아어 저장</button>','>한국어 인식문 저장</button>')
    return page


EXTRA_JS='''
function directionLabels(){
  const reverse=$('#direction').value==='ko-ru';
  const sourceName=reverse?'한국어':'러시아어',targetName=reverse?'러시아어':'한국어';
  $('#source-file-label').textContent=sourceName+' 음성 파일';
  $('#draft-title').textContent='Translate '+targetName+' 초안';
  $('#revision-title').textContent='Flash '+targetName+' 후보정';
  $('#source-title').textContent=sourceName+' 인식문 보기';
  $('#download-russian').textContent=sourceName+' 인식문 저장';
}
$('#direction').onchange=()=>{
  if(active())return;
  lastState=null;directionLabels();
  $('#raw-text').textContent='원음을 기다리고 있습니다.';
  $('#captions').replaceChildren();$('#russian').textContent='수신한 인식문이 여기에 표시됩니다.';
  $('#edit-timing').textContent='';$('#save-location').textContent='';controls();
};
$('#download').onclick=()=>download(lastState?.korean||'',$('#direction').value==='ko-ru'?'러시아어_통역.txt':'한국어_통역.txt');
$('#download-raw').onclick=()=>download(lastState?.raw_korean||'',$('#direction').value==='ko-ru'?'러시아어_초안.txt':'한국어_초안.txt');
$('#download-russian').onclick=()=>download(lastState?.russian||'',$('#direction').value==='ko-ru'?'한국어_인식.txt':'러시아어_인식.txt');
directionLabels();
'''


def app_script():
    script=ui.app_script()
    script=script.replace('function controls(){',"function controls(){\n  $('#direction').disabled=active();",1)
    script=script.replace("type:'start',source:","type:'start',direction:$('#direction').value,source:",1)
    script=script.replace("`저장 위치: browser_sessions/${s.session_id}`","`저장 위치: ${s.save_location||s.session_id}`",1)
    return script+EXTRA_JS


class Page(ui.PosteditPage):
    def do_GET(self):
        path=urlsplit(self.path).path
        if path=='/':body=page_html().encode('utf-8');mime='text/html'
        elif path=='/app.js':body=app_script().encode('utf-8');mime='text/javascript'
        else:return super().do_GET()
        self.send_response(200);self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(body)


def main():
    server.main(session, Page, model=ru_ko.EDITOR_MODEL)


if __name__ == '__main__':
    main()
