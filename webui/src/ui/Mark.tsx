/** Placeholder product mark: a comment that turns into a direct message. */
export function Mark({ size = 32 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" fill="none" aria-hidden>
      <path d="M4 9.5A5.5 5.5 0 0 1 9.5 4h8A5.5 5.5 0 0 1 23 9.5v2A5.5 5.5 0 0 1 17.5 17H10l-4.4 3.3A1 1 0 0 1 4 19.5v-10Z" fill="var(--trigger)" />
      <path d="M28 17.5a5.5 5.5 0 0 0-5.5-5.5h-7a5.5 5.5 0 0 0-5.5 5.5v1a5.5 5.5 0 0 0 5.5 5.5H22l4.4 3.3a1 1 0 0 0 1.6-.8v-9Z" fill="var(--message)" stroke="var(--canvas)" strokeWidth="2" />
    </svg>
  )
}
