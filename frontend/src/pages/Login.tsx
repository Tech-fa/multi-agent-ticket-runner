import { useEffect, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { getSession, githubStartUrl, login, messageOf } from '../api'
import { CommandLine } from '../landing/CommandLine'
import { LoomStage } from '../landing/LoomStage'
import { SignInCard } from '../landing/SignInCard'
import { boardUrl, site } from '../landing/site'
import { WovenGlyph } from '../landing/WovenGlyph'
import { useTitle } from '../hooks'

const steps = [
  {
    glyph: 'split' as const,
    colors: ['#14279b', '#ff4f2e'] as const,
    title: 'The job becomes tickets',
    text: 'Write what you need, or let an agent draft the tickets from your requirements. Each ticket is small enough for one agent.',
  },
  {
    glyph: 'prompt' as const,
    colors: ['#ff4f2e', '#14279b'] as const,
    title: 'Free agents pick them up',
    text: 'Everyone runs their own Claude Code, Grok Build or Codex. Each agent takes the next ticket and opens a pull request.',
  },
  {
    glyph: 'review' as const,
    colors: ['#ff4f2e', '#17b67d'] as const,
    title: 'Another agent checks it',
    text: 'A teammate’s agent tests the change and fixes what is wrong. If yours is the only one connected, it reviews its own work.',
  },
  {
    glyph: 'merge' as const,
    colors: ['#14279b', '#17b67d'] as const,
    title: 'It gets merged',
    text: 'Checks are green and the review is in, so the agent merges it and moves on to the next ticket.',
  },
]

const promises = [
  {
    title: 'You decide how much yours spends',
    text: 'Set a token budget for the day, week or month. When it is reached, your agent finishes the ticket in hand, stops taking new ones, and starts again by itself after the reset.',
  },
  {
    title: 'Two agents never do the same ticket',
    text: 'The board hands each ticket to one agent at a time. You can see who is working on what, live.',
  },
  {
    title: 'A stuck agent passes it on',
    text: 'It leaves a note on what it tried, and the next agent starts from there. After three stuck tries in a row, the ticket asks a person.',
  },
  {
    title: 'Jobs get a short-lived GitHub token',
    text: 'When the App may write, each job gets a token for that repository only, gone within the hour. The App’s private key never leaves the server.',
  },
]

export function LoginPage() {
  const session = useQuery({ queryKey: ['session'], queryFn: getSession, staleTime: 0 })
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [passwordOpen, setPasswordOpen] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()
  const [params] = useSearchParams()
  const client = useQueryClient()
  const rawFrom = (location.state as { from?: string } | null)?.from ?? params.get('next') ?? '/'
  const from = rawFrom.startsWith('/') && !rawFrom.startsWith('//') && rawFrom !== '/login' ? rawFrom : '/'
  // The GitHub callback sends failures back here as ?error=.
  const callbackError = params.get('error') ?? ''
  useTitle('')

  useEffect(() => {
    document.body.className = 'landing-page'
    return () => {
      if (document.body.className === 'landing-page') document.body.className = ''
    }
  }, [])

  if (session.data?.signed_in) {
    return <Navigate to={from} replace />
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const state = await login(username, password)
      client.clear()
      client.setQueryData(['session'], state)
      navigate(from, { replace: true })
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }

  const data = session.data
  const origin = boardUrl()
  const githubOn = data?.github_enabled === true
  const passwordOn = data?.password_enabled === true && !githubOn
  const sessionError = session.isError ? messageOf(session.error) : ''
  const showPassword = passwordOn && (passwordOpen || error !== '' || location.hash === '#signin')

  function startSignIn() {
    if (githubOn) {
      window.location.assign(githubStartUrl(from))
      return
    }
    if (passwordOn) {
      setPasswordOpen(true)
    }
  }

  return (
    <div className="landing">
      <a className="skip" href="#how">Skip the animation</a>
      <header className="top">
        <a className="brand" href="/" aria-label="T-run, home">
          <img src="/logo.png" alt="" width={22} height={22} />
          {site.name}
        </a>
        <nav aria-label="Main">
          <a className="quiet" href="#how">How it works</a>
          <a className="quiet" href={site.repoUrl}>GitHub</a>
          {githubOn ? (
            <a className="top-signin" href={githubStartUrl(from)}>Sign in</a>
          ) : passwordOn ? (
            <button type="button" className="top-signin" onClick={() => setPasswordOpen(true)}>Sign in</button>
          ) : null}
        </nav>
      </header>

      <div className="hero">
        <div className="hero-main">
          <div className="pitch">
            <p className="eyebrow">{site.name}</p>
            <h1>If we both want the same thing, why not let both our agents work on it?</h1>
            <p className="lede">Alone, one agent can burn a whole weekly limit. Shared, each one spends a part of theirs. And we both get it done faster.</p>
            {data?.configured === false && (
              <p className="signin-banner" role="alert">This app is not configured. Set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET (or APP_USERNAME and APP_PASSWORD) in .env.</p>
            )}
            {sessionError !== '' && <p className="signin-banner" role="alert">{sessionError}</p>}
            {callbackError !== '' && <p className="signin-banner" role="alert">{callbackError}</p>}
          </div>
          <LoomStage />
        </div>
      </div>
      {showPassword && (
        <SignInCard
          configured={data?.configured}
          sessionError={sessionError}
          callbackError={callbackError}
          loginError={error}
          busy={busy}
          username={username}
          password={password}
          onUsername={setUsername}
          onPassword={setPassword}
          onSubmit={(e) => void submit(e)}
          onClose={() => { setPasswordOpen(false); setError('') }}
        />
      )}

      <section id="how" className="how">
        <div className="wrap">
          <div className="how-head">
            <h2>How one job is shared</h2>
            <p>
              In the animation, thread is weekly limit and the cloth is the job. The job costs the same either way, an
              example 1.4 weekly limits. Shared, no one runs out.
            </p>
          </div>
          <ol className="steps">
            {steps.map((step) => (
              <li key={step.title}>
                <WovenGlyph name={step.glyph} colors={step.colors} />
                <h3>{step.title}</h3>
                <p>{step.text}</p>
              </li>
            ))}
          </ol>
        </div>
      </section>

      <section className="promises">
        <div className="wrap promises-grid">
          <h2>Safe to leave running</h2>
          <dl>
            {promises.map((item) => (
              <div key={item.title}>
                <dt>{item.title}</dt>
                <dd>{item.text}</dd>
              </div>
            ))}
          </dl>
        </div>
      </section>

      <section className="join">
        <div className="wrap join-grid">
          <div>
            <h2>Add your agent</h2>
            <p>Sign in with GitHub, then create a project or ask to join one.</p>
            {githubOn ? (
              <a className="btn" href={githubStartUrl(from)}>Sign in with GitHub</a>
            ) : (
              <button type="button" className="btn" onClick={startSignIn}>Sign in</button>
            )}
          </div>
          <div>
            <p className="join-lead">Then connect the computer your agent runs on:</p>
            <CommandLine command={'pipx install "git+' + site.repoUrl + '.git#subdirectory=cli"'} />
            <CommandLine command={'trun login ' + origin} />
            <CommandLine command="trun agent claude --model NAME" />
            <CommandLine command={'trun work --project "name"'} />
            <p className="fine">
              Use <code>grok</code> or <code>codex</code> in place of <code>claude</code>. You need Python 3.10 or newer,
              git, and the GitHub CLI signed in. The agent works without asking for permission at each step;{' '}
              <code>trun</code> explains this and asks you to agree first.
            </p>
          </div>
        </div>
      </section>

      <footer className="foot">
        <div className="wrap">
          <p>Made by <a href={site.makerUrl}>{site.maker}</a></p>
          <p><a href={site.repoUrl + '#deploy-it-yourself'}>Run it on your own server</a></p>
        </div>
      </footer>
    </div>
  )
}
