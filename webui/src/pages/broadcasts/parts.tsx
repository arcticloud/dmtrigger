import { ArrowLeft } from 'lucide-react'
import { messages, useMessages } from '../../i18n'
import { href } from '../../lib/router'

const M = messages({ en: { all: 'All broadcasts' }, ru: { all: 'Все рассылки' } })
export const BackLink = () => <a className="back" href={href('broadcasts')}><ArrowLeft size={16} aria-hidden />{useMessages(M).all}</a>
export const Meter = ({ share }: { share: number }) => <span className="meter" aria-hidden><span style={{ width: `${Math.min(100, share * 100)}%` }} /></span>
