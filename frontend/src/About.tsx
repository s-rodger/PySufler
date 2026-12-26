import { Button, Dialog } from './components'
import brand from '../../assets/brand/pysufler-mark.svg'

export interface BuildInfo {version:string;commit:string;built_at:string}
export function AboutDetails({info}:{info?:BuildInfo}) {
  const date=info?.built_at?new Date(info.built_at):null
  return <dl className="about-details"><div><dt>Версия</dt><dd>{info?.version||'2.0 preview'}</dd></div><div><dt>Commit</dt><dd className="build-commit">{info?.commit||'из исходников'}</dd></div><div><dt>Дата сборки</dt><dd>{date&&!Number.isNaN(date.valueOf())?date.toLocaleString('ru-RU',{dateStyle:'medium',timeStyle:'short'}):'—'}</dd></div></dl>
}
export function AboutDialog({info,onClose}:{info?:BuildInfo;onClose:()=>void}) {
  return <Dialog title="О программе" label="О программе PySufler" className="about-dialog"
    closeLabel="Закрыть сведения о программе" onClose={onClose}>
    <div className="about-brand">
      <img src={brand} alt=""/>
      <div><strong>Py<span>Sufler</span></strong><p>Персональный AI-помощник</p></div>
    </div>
    <AboutDetails info={info}/>
    <p className="hint">Whisper и LLM подключаются отдельно.</p>
    <footer><Button onClick={onClose}>Готово</Button></footer>
  </Dialog>
}
