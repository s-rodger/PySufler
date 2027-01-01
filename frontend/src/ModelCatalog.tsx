import { Check, Layers3, Network, ShieldCheck } from 'lucide-react'
import type { Availability, ModelKind, Profile } from './types'

export const availabilityLabels: Record<Availability, string> = {
  unconfigured: 'Не настроено',
  online: 'Подключено', offline: 'Недоступно', busy: 'Проверяется…',
  auth: 'Доступ отклонён', reachable: 'Обнаружено', unknown: 'Не проверено',
}

const groupNames: Record<ModelKind, string> = {
  chat: 'Разговорные', unknown: 'Тип не указан', embedding: 'Эмбеддинги',
  rerank: 'Ранжирование', speech: 'Речь', image: 'Изображения', other: 'Специальные',
}

export function throughHub(profile: Profile) {
  return profile.route === 'hub' || profile.settings.llm_api_type === 'hub'
}

export function chatOptions(profile?: Profile) {
  if (!profile) return []
  const names = new Set(profile.models)
  const current = profile.settings.llm_model
  if (current && !profile.catalogKnown) names.add(current)
  return Array.from(names, id => ({id, label: id}))
}

export function blockedModel(profile: Profile | undefined, model: string) {
  const match = profile?.catalog?.find(row => row.id === model.trim())
  return match && match.kind !== 'chat' && match.kind !== 'unknown'
}

export function ProfileCard({profile, provider, selected, active, onClick}: {
  profile: Profile; provider: string; selected: boolean; active: boolean; onClick: () => void
}) {
  const viaHub = throughHub(profile)
  const checked = profile.availability || 'unknown'
  const status = !profile.settings.llm_url ? 'unconfigured' :
    checked==='online'&&!profile.settings.llm_model.trim() ? 'reachable' : checked
  return <button className={`profile-card ${selected ? 'selected' : ''}`} aria-pressed={selected} onClick={onClick}>
    <span className="profile-card-top">
      <span className="provider-symbol">{viaHub ? <Network size={18}/> : <Layers3 size={18}/>}</span>
      {active && <span className="badge active-badge">Активный</span>}
    </span>
    <strong>{profile.name}</strong>
    <span>{viaHub ? 'Через Hub · API v1' : `Напрямую · ${provider}`}</span>
    <small title={profile.settings.llm_model}>{profile.settings.llm_model || 'Модель не выбрана'}</small>
    <span className="profile-foot">
      <i className={`dot ${status}`}/>{availabilityLabels[status]}
      <span className="spacer"/>{profile.hasKey && <ShieldCheck size={14} aria-label="Ключ защищён"/>}
    </span>
    <span className="profile-details">{profile.scope === 'work' ? 'Рабочий' : 'Личный'}
      {profile.catalogKnown && ` · Для чата ${profile.models.length} из ${profile.catalog?.length || 0}`}
    </span>
    {profile.modelError && <span className="model-warning">{modelFailure(profile)}</span>}
  </button>
}

function modelFailure(profile: Profile) {
  return typeof profile.modelError === 'number' ? `Ошибка модели · HTTP ${profile.modelError}` : 'Ошибка генерации'
}

export function ModelCatalog({profile, selected, select}: {
  profile?: Profile; selected: string; select: (id: string) => void
}) {
  if (!profile?.catalogKnown) {
    return <p className="hint">{!profile ? 'Сохраните подключение, затем укажите ключ и загрузите модели.'
      : profile.availability === 'auth' ? 'Проверьте ключ и разрешения профиля.' : 'Обновите каталог или введите ID вручную.'}</p>
  }
  const entries = profile.catalog ?? []
  if (!entries.length) return <p className="hint">{throughHub(profile)
    ? 'Hub не назначил модель для PySufler.' : 'Провайдер вернул пустой каталог.'}</p>
  const blocked = blockedModel(profile, selected)
  return <>
    {profile.legacyCatalog && <p className="hint">Сохранён старый список. Нажмите «Обновить», чтобы уточнить назначение моделей.</p>}
    {profile.modelError && selected === profile.settings.llm_model && <p className="model-warning" role="status">
      {modelFailure(profile)}. Можно выбрать другую модель с тем же ключом.
    </p>}
    {blocked && <p className="model-warning" role="alert">Эта модель не поддерживает чат. Выберите разговорную модель.</p>}
    <details className="model-catalog">
      <summary>Модели профиля <span>{entries.length}</span><small>{profile.availability !== 'online' ? 'Сохранённый список' : `Для чата · ${profile.models.length}`}</small></summary>
      <p className="hint">Каталог показывает назначения провайдера. Если тип не указан, поддержку чата можно проверить запросом.</p>
      {(Object.keys(groupNames) as ModelKind[]).map(kind => {
        const rows = entries.filter(row => row.kind === kind)
        if (!rows.length) return null
        const chat = kind === 'chat' || kind === 'unknown'
        return <div key={kind} className="catalog-group">
          <h3>{groupNames[kind]} <span>{rows.length}</span></h3>
          {rows.map(row => chat
            ? <button type="button" key={row.id} aria-pressed={selected === row.id} onClick={() => select(row.id)}>
              <span>{row.id}</span>{selected === row.id && <Check size={15}/>}
            </button>
            : <span className="model-id" key={row.id}>{row.id}</span>)}
        </div>
      })}
    </details>
  </>
}
