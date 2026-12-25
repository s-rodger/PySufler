import sys, time, json, tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase
import config_manager as config
from pysufler.profiles import ProfileStore
from pysufler.history import HistoryStore
from pysufler.web_backend import WebBackend
from pysufler.web_window import WebWindow
from pysufler.streaming import GenerationEvent

start=time.perf_counter()
from pysufler.app_info import APP_ID
from pysufler.windows_brand import set_app_id, get_app_id
set_app_id(APP_ID)
app=QApplication([])
for font in ('segoeui.ttf','segoeuib.ttf','seguisb.ttf'):
    QFontDatabase.addApplicationFont('C:/Windows/Fonts/'+font)
tmp=tempfile.TemporaryDirectory()
root=Path(tmp.name)
config.APP_DIR=root
config.DATA_DIR=root/'data'
settings=config.normalize_settings({'save_history':True,'system_audio_enabled':False,'live_transcription':False})
settings['mic_enabled']=True
store=ProfileStore(root/'profiles.json').load(settings)
store.update(store.active_id,{'llm_url':'http://127.0.0.1:3000','llm_model':'demo-model'},name='Локальный AI')
store.record(store.active_id)['model_ids']=['demo-model','synthetic-long-model-name-for-layout-testing:latest']
store.record(store.active_id)['checks']={k:'PASS' for k in ('server','authorization','models','generation','streaming','tools')}
other=store.create('Эксперименты','ollama')
store.update(other,{'llm_model':'local-model'})
hist=HistoryStore(root/'history')
hist.append({'save_history':True,'active_profile_id':store.active_id},'transcript.txt','Синтетический пример: как подготовить встречу команды?')
hist.append({'save_history':True,'active_profile_id':store.active_id,'llm_model':'demo-model','_history_question':'Как подготовить встречу команды?','_generation_seconds':2.4},'suggestions.txt','Определите цель, подготовьте повестку и зафиксируйте решения.')
class Answers:
    def reset(self):pass
    def generate(self,*args,token,**kwargs):
        for word in ('Сначала ', 'определите цель встречи. ', 'Затем подготовьте повестку и ожидаемый результат.'):
            time.sleep(.25);token.check();yield GenerationEvent('text',word)
        yield GenerationEvent('completed')
window=WebWindow(backend_factory=lambda parent:WebBackend(parent,settings=settings,profiles=store,history=hist,answers=Answers()))
synthetic_mcp=window.backend.agent.store.create(store.active_id,'personal','Синтетический MCP',url='http://127.0.0.1:8765/mcp')
window.backend.agent.store.set_tools(store.active_id,'personal',synthetic_mcp,[{
 'name':'demo.search','description':'Поиск только по синтетическим демонстрационным данным.',
 'inputSchema':{'type':'object','properties':{'query':{'type':'string'}},'required':['query']},
 'annotations':{'readOnlyHint':True}}])
session_identity=id(window.backend.session)
window.resize(1240,880)
window.show()
out=Path('docs/screenshots/stage3');out.mkdir(parents=True,exist_ok=True)
steps=[]
checks={'app_id':get_app_id()==APP_ID}
def js(code):window.page.runJavaScript(code)

def nav(label):
    js("[...document.querySelectorAll('nav button')].find(b=>b.textContent.trim()==="+json.dumps(label)+").click()")
def capture(name):
    window.grab().save(str(out/(name+'.png')))
    window.page.runJavaScript("document.documentElement.scrollWidth <= innerWidth",lambda value:checks.update({name+'-width':value}))
def cancel_live():
    window.backend.dispatch('answer:request','{}')
    checks['cancel_was_active']=window.backend.session.is_generating
    QTimer.singleShot(200,lambda:window.backend.dispatch('answer:cancel','{}'))
def switch_live():
    window.backend.dispatch('answer:request','{}')
    checks['switch_was_active']=window.backend.session.is_generating
    QTimer.singleShot(200,lambda:window.backend.dispatch('profile:activate',json.dumps({'id':other})))
def audio_pipeline():
    # Deterministic STT pipeline check; real device checks are reported separately.
    import numpy as np
    audio=window.backend.session.audio
    from pysufler.audio import _AudioBuffer
    audio._mic_buffer=_AudioBuffer(10)
    audio._mic_buffer.append(np.ones((1600,1),dtype=np.int16)*500)
    window.backend.session._stt_stopping=False
    window.backend.session.transcription.transcribe=lambda settings, samples:'Полная синтетическая расшифровка без сокращения.'
    window.backend.session.stop_recording()
def long_content():
    window.backend.state.update(question='Полный синтетический вопрос. '*1000,answer='Полный синтетический ответ. '*1000,
                                error={'message':'Синтетическое длинное уведомление. '*100,'retry':True})
    window.backend.profiles.record(window.backend.profiles.active_id)['settings']['llm_model']='long-synthetic-model-'*30
    window.backend._emit()
def check_long_content():
    script="""JSON.stringify({fullQuestion:document.querySelector('textarea').value.length>20000,fullAnswer:document.querySelector('.answer-content').textContent.length>20000,scrollQuestion:document.querySelector('textarea').scrollHeight>document.querySelector('textarea').clientHeight,scrollAnswer:document.querySelector('.answer-content').scrollHeight>document.querySelector('.answer-content').clientHeight,noHorizontal:document.documentElement.scrollWidth<=innerWidth,errorBounded:document.querySelector('.error-banner').getBoundingClientRect().height<140})"""
    window.page.runJavaScript(script,lambda value:checks.update(json.loads(value)))
def ready():
    print('WEB_READY_MS',round((time.perf_counter()-start)*1000),flush=True)
    window.backend.state.update(question='Как сделать рабочую встречу полезнее для всех участников?',answer='1. Сформулируйте цель и ожидаемый результат.\n\n2. Подготовьте короткую повестку. Заранее назначьте ответственного за каждый вопрос.\n\n3. В конце зафиксируйте решения и следующие действия.',status='Ответ готов')
    window.backend.state['answer']='## План совещания\n\n1. Определите **цель** встречи.\n2. Зафиксируйте решения и ответственных.\n\n| Этап | Результат |\n| --- | --- |\n| Обсуждение | Решение |\n| Завершение | Следующие действия |\n\n```text\nЦель → решение → действие\n```'
    window.backend._emit()
    QTimer.singleShot(1000,run)
steps=[
 (lambda:capture('assistant-dark')),
 (lambda:checks.update(native_dark_caption=window._dwm_result.get('caption',False),icon_sizes=len(window.windowIcon().availableSizes())==7)),
 (lambda:window.page.runJavaScript("document.querySelectorAll('[aria-label=\"Свернуть окно\"],[aria-label=\"Развернуть или восстановить окно\"]').length===0",lambda value:checks.update(no_duplicate_controls=value))),
 (lambda:js("document.querySelector('[aria-label=\"О программе\"]').click()")),
 (lambda:capture('about-dark')),
 (lambda:js("document.querySelector('[aria-label=\"Закрыть сведения о программе\"]').click()")),
 (lambda:js("document.querySelector('[role=separator]').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true}))")),
 (lambda:checks.update(split_saved=window.backend.ui['split']==38)),
 (lambda:nav('AI-профили и модели')),
 (lambda:js("document.querySelector('.profile-card').click()")),
 (lambda:capture('profiles-dark')),
 (lambda:nav('STT и аудио')),
 (lambda:capture('audio-dark')),
 (lambda:js("[...document.querySelectorAll('button')].find(b=>b.textContent.includes('Основной STT · Активный')).click()")),
 (lambda:js("document.querySelector('.stage3-editor').scrollIntoView({block:'start'})")),
 (lambda:capture('stt-profiles-dark')),
 (lambda:nav('MCP и Agent Hub')),
 (lambda:js("[...document.querySelectorAll('button')].find(b=>b.textContent.includes('Настроить Синтетический MCP')).click()")),
 (lambda:capture('mcp-dark')),
 (lambda:js("document.querySelector('.stage3-tools:last-child').scrollIntoView({block:'end'})")),
 (lambda:capture('tools-dark')),
 (lambda:nav('История')),
 (lambda:js("document.querySelector('.history-entry details').open=true")),
 (lambda:capture('history-dark')),
 (lambda:nav('Настройки')),
 (lambda:capture('settings-dark')),
 (lambda:nav('Диагностика')),
 (lambda:capture('diagnostics-dark')),
 (lambda:window.backend.dispatch('ui:update','{"theme":"light"}')),
 (lambda:js("[...document.querySelectorAll('nav button')][0].click()")),
 (lambda:capture('assistant-light')),
 (lambda:checks.update(native_light_caption=window._dwm_result.get('caption',False))),
 (lambda:window.backend.dispatch('window:mode','{}')),
 (lambda:capture('compact-light')),
 (lambda:window.backend.dispatch('ui:update','{"theme":"dark"}')),
 (lambda:capture('compact-dark')),
 (lambda:window.backend.dispatch('ui:update','{"compactQuestionCollapsed":true}')),
 (lambda:capture('compact-answer')),
 (lambda:window.backend.dispatch('ui:update','{"compactQuestionCollapsed":false,"answerFont":20,"questionFont":18}')),
 (lambda:window.backend.dispatch('question:set','{"text":"Synthetic native streaming test"}')),
 (lambda:window.backend.dispatch('answer:request','{}')),
 (lambda:checks.update(stream_completed=window.backend.state['answer'].startswith('Сначала'))),
 cancel_live,
 (lambda:checks.update(cancelled=not window.backend.session.is_generating)),
 switch_live,
 (lambda:checks.update(profile_isolation=not window.backend.state['answer'] and not window.backend.state['question'])),
 audio_pipeline,
 (lambda:checks.update(final_transcript=window.backend.state['question']=='Полная синтетическая расшифровка без сокращения.',single_session=id(window.backend.session)==session_identity)),
 long_content,
 check_long_content,
 (lambda:window._window_action('minimize','')),
 (lambda:checks.update(minimized=window.isMinimized())),
 (lambda:window.showNormal()),
 (lambda:window._window_action('maximize','')),
 (lambda:checks.update(maximized=window.isMaximized())),
 (lambda:window._window_action('maximize','')),
 (lambda:window.backend.dispatch('ui:update','{"topmost":true}')),
 (lambda:checks.update(topmost=bool(window.windowFlags()&__import__('PySide6.QtCore',fromlist=['Qt']).Qt.WindowStaysOnTopHint))),
]
def run():
    if steps:
        try:
            steps.pop(0)();QTimer.singleShot(650,run)
        except Exception:
            window.close();app.exit(1)
            raise
    else:
        print('NATIVE_CHECKS',json.dumps(checks),flush=True)
        window.close();QTimer.singleShot(500,lambda:app.exit(0 if all(checks.values()) else 1))
window.backend.ready.connect(ready)
QTimer.singleShot(60000,lambda:app.exit(2))
sys.exit(app.exec())
