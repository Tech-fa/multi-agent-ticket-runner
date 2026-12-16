// The optional "Why" a member gives with a proposal.

export function WhyField({ id, value, onChange }: { id: string; value: string; onChange: (value: string) => void }) {
  return (
    <label htmlFor={id} className="why-field">Why <span className="hint">optional, shown to the owners</span>
      <textarea id={id} rows={2} maxLength={2000} value={value} onChange={(e) => onChange(e.target.value)} />
    </label>
  )
}
