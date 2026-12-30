/** One headline number with its label. */
export function Tile({ label, value, note, title }: { label: string; value: string; note?: string; title?: string }) {
  return (
    <div className="stat-tile">
      <p className="stat-label">{label}</p>
      <p className="stat-value" title={title}>{value}</p>
      {note && <p className="stat-note">{note}</p>}
    </div>
  )
}
