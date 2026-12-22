import { lazy, Suspense } from 'react'
import { useRoute } from '../../lib/router'
import { FlowList } from './list'
import './flows.css'

// The canvas library is only needed once a flow is open.
const Builder = lazy(() => import('./builder'))

export default function FlowsPage() {
  const { path } = useRoute()
  return path[1] ? <Suspense fallback={<div className="builder" aria-busy />}><Builder key={path[1]} id={path[1]} /></Suspense> : <FlowList />
}
