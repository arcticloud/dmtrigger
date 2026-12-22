/** Who gets the message: a saved segment, narrowed down by tags and details. All conditions must hold. */
import { Plus, X } from 'lucide-react'
import { messages, useMessages } from '../../i18n'
import type { Field as FieldType } from '../../types'
import { Button, Field, IconButton, Input, Menu, Select } from '../../ui'
import type { Audience, Registries } from './model'

const M = messages({
  en: {
    from: 'Choose from', everyone: 'Everyone who agreed to messages', gone: 'Deleted segment', only: 'and only those who match', tag: 'Has the tag', is: 'is',
    add: 'Add a condition', remove: 'Remove this condition', yes: 'Yes', no: 'No', value: 'Value', deleted: 'deleted tag', search: 'Name or username contains',
    none: 'To send to a part of your people, give them tags in Contacts or in a flow.',
  },
  ru: {
    from: 'Из кого выбрать', everyone: 'Все, кто согласился на сообщения', gone: 'Удалённый сегмент', only: 'и только те, кто подходит', tag: 'Есть метка', is: '–',
    add: 'Добавить условие', remove: 'Убрать это условие', yes: 'Да', no: 'Нет', value: 'Значение', deleted: 'удалённая метка', search: 'В имени или нике есть',
    none: 'Чтобы отправлять только части людей, ставьте им метки в контактах или в сценарии.',
  },
})

const firstValue = (field: FieldType): unknown => field.type === 'bool' ? true : field.type === 'enum' ? field.options?.[0] ?? '' : ''

export function AudiencePicker({ value, known, onChange }: { value: Audience; known: Registries; onChange: (next: Audience) => void }) {
  const t = useMessages(M)
  const { segments, tags, fields } = known
  const freeTags = tags.filter((tag) => !value.tags.includes(tag.key))
  const freeFields = fields.filter((field) => !Object.hasOwn(value.fields, field.key))
  const setField = (key: string, next: unknown) => onChange({ ...value, fields: { ...value.fields, [key]: next } })
  const dropField = (key: string) => onChange({ ...value, fields: Object.fromEntries(Object.entries(value.fields).filter(([name]) => name !== key)) })
  const conditions = value.tags.length + Object.keys(value.fields).length + (value.q ? 1 : 0)
  return (
    <div className="audience">
      <Field label={t.from}>
        {(props) => (
          <Select {...props} value={value.segment ?? ''} onChange={(event) => onChange({ ...value, segment: event.target.value || null })}>
            <option value="">{t.everyone}</option>
            {segments.map((segment) => <option key={segment.key} value={segment.key}>{segment.name}</option>)}
            {value.segment && !segments.some((segment) => segment.key === value.segment) && <option value={value.segment}>{t.gone}</option>}
          </Select>
        )}
      </Field>
      {conditions > 0 && <p className="field__label">{t.only}</p>}
      {value.tags.map((key, index) => (
        <div className="audience__row" key={key}>
          <span>{t.tag}</span>
          <Select aria-label={t.tag} value={key} onChange={(event) => onChange({ ...value, tags: value.tags.map((tag, at) => at === index ? event.target.value : tag) })}>
            <option value={key}>{tags.find((tag) => tag.key === key)?.name ?? t.deleted}</option>
            {freeTags.map((tag) => <option key={tag.key} value={tag.key}>{tag.name}</option>)}
          </Select>
          <IconButton label={t.remove} icon={X} size="s" onClick={() => onChange({ ...value, tags: value.tags.filter((tag) => tag !== key) })} />
        </div>
      ))}
      {Object.entries(value.fields).map(([key, current]) => {
        const field = fields.find((item) => item.key === key)
        return (
          <div className="audience__row" key={key}>
            <span className="truncate">{field?.name ?? key} {t.is}</span>
            {field?.type === 'bool' ? (
              <Select aria-label={field.name} value={String(current)} onChange={(event) => setField(key, event.target.value === 'true')}><option value="true">{t.yes}</option><option value="false">{t.no}</option></Select>
            ) : field?.type === 'enum' ? (
              <Select aria-label={field.name} value={String(current)} onChange={(event) => setField(key, event.target.value)}>{field.options?.map((option) => <option key={option}>{option}</option>)}</Select>
            ) : (
              <Input aria-label={field?.name ?? t.value} type={field?.type === 'number' ? 'number' : field?.type === 'date' ? 'date' : 'text'} value={String(current)} placeholder={t.value}
                onChange={(event) => setField(key, field?.type === 'number' && event.target.value !== '' ? Number(event.target.value) : event.target.value)} />
            )}
            <IconButton label={t.remove} icon={X} size="s" onClick={() => dropField(key)} />
          </div>
        )
      })}
      {value.q && <div className="audience__row"><span>{t.search}</span><Input aria-label={t.search} value={value.q} onChange={(event) => onChange({ ...value, q: event.target.value })} />
        <IconButton label={t.remove} icon={X} size="s" onClick={() => onChange({ ...value, q: undefined })} /></div>}
      {freeTags.length + freeFields.length > 0 ? (
        <Menu trigger={(props) => <Button {...props} size="s" variant="ghost" icon={Plus} className="audience__add">{t.add}</Button>}
          items={[
            ...(freeTags.length ? [{ label: t.tag, onSelect: () => onChange({ ...value, tags: [...value.tags, freeTags[0].key] }) }] : []),
            ...freeFields.map((field) => ({ label: field.name, onSelect: () => setField(field.key, firstValue(field)) })),
          ]} />
      ) : !tags.length && !fields.length && <p className="field__hint">{t.none}</p>}
    </div>
  )
}
