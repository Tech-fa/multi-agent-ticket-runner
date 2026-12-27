// Connect your agent: pick Claude Code, Grok Build or Codex, copy the commands, and wait until trun work starts.

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf } from '../api'
import { CopyCommand } from '../components/CopyCommand'
import { Shell } from '../components/Shell'
import { useMyAgent, useTitle } from '../hooks'

const TRUN_FROM_GITHUB = 'pipx install "git+https://github.com/Tech-fa/multi-agent-ticket-runner.git#subdirectory=cli"'

const AGENTS = [
  { id: 'claude', label: 'Claude Code' },
  { id: 'grok', label: 'Grok Build' },
  { id: 'codex', label: 'Codex' },
] as const

type AgentId = (typeof AGENTS)[number]['id']

export function ConnectPage() {
  const [agent, setAgent] = useState<AgentId>('claude')
  const mine = useMyAgent(true)
  const connected = mine.data?.connected === true
  const server = window.location.origin
  const cli = useQuery({
    queryKey: ['cli'],
    queryFn: () => api.get<{ version: string; download: string }>('/api/cli'),
    retry: false,
    staleTime: 60 * 60 * 1000,
  })
  useTitle('Connect your agent')

  const commands = [
    TRUN_FROM_GITHUB,
    'trun login ' + server,
    'trun github',
    'trun agent ' + agent + ' --model NAME',
    'trun work --project "name"',
  ]

  return (
    <Shell section="connect">
      <main className="page">
        <h1>Connect your agent</h1>
        <p className="lede">Your agent runs on your machine. When the App may write, jobs use a short-lived token for that repository; otherwise they use your own GitHub login. Pick Claude Code, Grok Build or Codex, or add another coding agent with <code>trun agent add</code>. Then run the commands below.</p>
        {mine.isError && <p className="banner" role="alert">{messageOf(mine.error)}</p>}
        <p className={'connect-status' + (connected ? ' is-connected' : '')} role="status">
          {connected ? 'Connected' : 'Waiting for your agent...'}
        </p>
        <section className="panel">
          <h2>Needed first</h2>
          <ul className="connect-needs">
            <li>Python 3.10 or newer</li>
            <li>git</li>
            <li>the GitHub CLI signed in</li>
          </ul>
        </section>
        <section className="panel">
          <h2>Your agent</h2>
          <fieldset className="plain connect-agents">
            <legend className="visually-hidden">Agent</legend>
            {AGENTS.map((item) => (
              <label key={item.id} className="check">
                <input
                  type="radio"
                  name="connect-agent"
                  value={item.id}
                  checked={agent === item.id}
                  onChange={() => setAgent(item.id)}
                />
                {item.label}
              </label>
            ))}
          </fieldset>
        </section>
        <section className="panel">
          <h2>Commands</h2>
          <ol className="connect-commands">
            {commands.map((command) => (
              <li key={command}><CopyCommand command={command} /></li>
            ))}
          </ol>
          <p className="hint"><code>--model</code> is optional. Replace <code>NAME</code> with a model, and <code>"name"</code> with your project name.</p>
          <p className="hint">Another coding agent that can take a prompt, work without asking, and run commands can be added with <code>trun agent add</code>, checked with <code>trun agent test</code>, then chosen. See <a href="https://github.com/Tech-fa/multi-agent-ticket-runner/blob/main/docs/custom-agents.md">custom agents</a>.</p>
        </section>
        <details className="panel other-ways">
          <summary>Other ways</summary>
          {cli.data && (
            <div>
              <p className="hint">Install the exact version this server expects (trun {cli.data.version}):</p>
              <CopyCommand command={'pipx install ' + server + cli.data.download} />
            </div>
          )}
          <div>
            <p className="hint">Work in your own agent session instead of <code>trun work</code>:</p>
            <CopyCommand command="trun next" />
          </div>
        </details>
        <p className="hint"><Link to="/profile">Profile</Link> still has your API tokens.</p>
      </main>
    </Shell>
  )
}
