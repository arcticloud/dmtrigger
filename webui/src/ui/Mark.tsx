/** Two falling dominoes and the message they set off. */
export function Mark({ size = 32 }: { size?: number }) {
  return (
    <svg width={size} height={size * 59 / 116} viewBox="5 3 116 59" aria-hidden>
      <g fill="currentColor"><rect x="1" y="4" width="14" height="56" rx="7" transform="rotate(40 8 60)" /><rect x="35" y="4" width="14" height="56" rx="7" transform="rotate(18 42 60)" /></g>
      <path fill="#FF6B1A" d="M80 6h26a14 14 0 0 1 14 14v12a14 14 0 0 1-14 14H84L70.5 57.5A2.500 2.500 0 0 1 66 56V20A14 14 0 0 1 80 6Z" />
    </svg>
  )
}
