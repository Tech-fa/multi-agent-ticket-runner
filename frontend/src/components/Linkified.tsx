const PR_HOST = /(https:\/\/(?:github\.com|bitbucket\.org)\/[^\s<]+)/

/** Text with its GitHub and Bitbucket links made clickable (help notes, job notes). */
export function Linkified({ text }: { text: string }) {
  const parts = text.split(PR_HOST)
  return (
    <>
      {parts.map((part, i) => (i % 2 === 1 ? <a key={i} href={part}>{part}</a> : <span key={i}>{part}</span>))}
    </>
  )
}
