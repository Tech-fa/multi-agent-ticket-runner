import { useState, type FormEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { ApiError, api } from '../api'
import { nameFromRepo, parseGitHubRepo, prefixFromName } from '../githubRepo'
import type { Project } from '../types'

type Field = 'github_repo' | 'name' | 'key_prefix' | 'base_branch' | 'review_threshold' | 'testing_branch'

const MORE_FIELDS: Field[] = ['key_prefix', 'base_branch', 'review_threshold', 'testing_branch']

function fieldForError(message: string): Field | '' {
  const text = message.toLowerCase()
  if (text.includes('github') || text.includes('repository') || text.includes('write access') || text.includes('push to') || text.includes('collaborator')) {
    return 'github_repo'
  }
  if (text.includes('testing branch') || text.includes('human interview')) {
    return 'testing_branch'
  }
  if (text.includes('review threshold')) {
    return 'review_threshold'
  }
  if (text.includes('base branch')) {
    return 'base_branch'
  }
  if (text.includes('ticket prefix') || text.includes('prefix')) {
    return 'key_prefix'
  }
  if (text.includes('name')) {
    return 'name'
  }
  return ''
}

function withFix(field: Field | '', message: string): string {
  if (field === 'github_repo' && /not installed|not configured|write access|collaborator|try again/i.test(message)) {
    if (/not configured/i.test(message)) {
      return 'The GitHub App is not configured on this server, so this repository cannot be linked yet. Ask the admin to set up the GitHub App.'
    }
    return message
  }
  if (field === 'github_repo' && !/paste|owner\/name/i.test(message)) {
    return message + ' Paste the GitHub address, or type owner/name.'
  }
  if (field === 'name' && !/1 to 80/.test(message)) {
    return 'Enter a name of 1 to 80 characters.'
  }
  if (field === 'key_prefix' && !/letter/.test(message)) {
    return 'Use a ticket prefix that starts with a letter, then letters and digits, for example SH.'
  }
  if (field === 'base_branch' && !/branch name/.test(message)) {
    return 'Enter a branch name, for example main.'
  }
  if (field === 'review_threshold' && !/1 to 50/.test(message)) {
    return 'Enter a whole number from 1 to 50.'
  }
  if (field === 'testing_branch' && !/branch/.test(message)) {
    return 'Enter a testing branch name, for example testing, or leave it empty.'
  }
  return message
}

export function NewProjectForm() {
  const [githubRepo, setGithubRepo] = useState('')
  const [name, setName] = useState('')
  const [nameTouched, setNameTouched] = useState(false)
  const [needsDesign, setNeedsDesign] = useState(true)
  const [writeKnowledge, setWriteKnowledge] = useState(true)
  const [keyPrefix, setKeyPrefix] = useState('')
  const [prefixTouched, setPrefixTouched] = useState(false)
  const [baseBranch, setBaseBranch] = useState('main')
  const [reviewThreshold, setReviewThreshold] = useState('3')
  const [testingBranch, setTestingBranch] = useState('')
  const [moreOpen, setMoreOpen] = useState(false)
  const [errors, setErrors] = useState<Partial<Record<Field, string>>>({})
  const [formError, setFormError] = useState('')
  const [installUrl, setInstallUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const navigate = useNavigate()
  const client = useQueryClient()

  function fillFromRepo(value: string) {
    const parsed = parseGitHubRepo(value)
    if (parsed === null) {
      return
    }
    if (!nameTouched) {
      const nextName = nameFromRepo(parsed)
      setName(nextName)
      if (!prefixTouched) {
        setKeyPrefix(prefixFromName(nextName))
      }
    }
  }

  function showField(field: Field, message: string, url = '') {
    setErrors({ [field]: message })
    setFormError('')
    setInstallUrl(url)
    if (MORE_FIELDS.includes(field)) {
      setMoreOpen(true)
    }
  }

  function clearErrors() {
    setErrors({})
    setFormError('')
    setInstallUrl('')
  }

  function validate(): { repo: string; prefix: string } | null {
    const repo = parseGitHubRepo(githubRepo)
    if (githubRepo.trim() === '') {
      showField('github_repo', 'Enter a GitHub repository as owner/name, or paste its GitHub address.')
      return null
    }
    if (repo === null) {
      showField('github_repo', 'That is not a GitHub repository. Paste the GitHub address, or type owner/name, for example acme/shop.')
      return null
    }
    const nextName = name.trim()
    if (nextName === '' || nextName.length > 80) {
      showField('name', 'Enter a name of 1 to 80 characters.')
      return null
    }
    const prefix = (keyPrefix.trim() === '' ? prefixFromName(nextName) : keyPrefix.trim())
    if (!/^[A-Za-z][A-Za-z0-9]{0,9}$/.test(prefix)) {
      showField('key_prefix', 'Use a ticket prefix that starts with a letter, then letters and digits, for example SH.')
      return null
    }
    if (baseBranch.trim() !== '' && !/^[A-Za-z0-9._/-]{1,100}$/.test(baseBranch.trim())) {
      showField('base_branch', 'Enter a branch name, for example main.')
      return null
    }
    if (!/^[0-9]{1,3}$/.test(reviewThreshold.trim()) || Number(reviewThreshold) < 1 || Number(reviewThreshold) > 50) {
      showField('review_threshold', 'Enter a whole number from 1 to 50.')
      return null
    }
    if (testingBranch.trim() !== '' && !/^[A-Za-z0-9._/-]{1,100}$/.test(testingBranch.trim())) {
      showField('testing_branch', 'Enter a testing branch name, for example testing, or leave it empty.')
      return null
    }
    return { repo, prefix }
  }

  async function createProject() {
    const checked = validate()
    if (checked === null) {
      return
    }
    setBusy(true)
    clearErrors()
    try {
      const testing = testingBranch.trim()
      const result = await api.post<{ project: Project; notice: string }>('/api/projects', {
        name: name.trim(),
        github_repo: checked.repo,
        key_prefix: checked.prefix,
        base_branch: baseBranch.trim() === '' ? 'main' : baseBranch.trim(),
        review_threshold: Number(reviewThreshold),
        needs_design: needsDesign,
        write_knowledge: writeKnowledge,
        human_interview: testing !== '',
        testing_branch: testing,
      })
      await client.invalidateQueries()
      navigate(`/projects/${result.project.id}/board`)
    } catch (e) {
      const message = e instanceof Error ? e.message : 'That did not work.'
      const body = e instanceof ApiError ? e.body : {}
      const url = typeof body.install_url === 'string' ? body.install_url : ''
      const field = url !== '' || message.toLowerCase().includes('not installed') ? 'github_repo' : fieldForError(message)
      if (field === '') {
        setFormError(message)
        setErrors({})
        setInstallUrl('')
      } else {
        showField(field, withFix(field, message), url)
      }
    } finally {
      setBusy(false)
    }
  }

  async function checkAgain() {
    const repo = parseGitHubRepo(githubRepo)
    if (repo === null) {
      showField('github_repo', 'That is not a GitHub repository. Paste the GitHub address, or type owner/name, for example acme/shop.')
      return
    }
    setBusy(true)
    try {
      await api.get<{ github_repo: string; installed: boolean }>('/api/github/install', { github_repo: githubRepo })
      clearErrors()
    } catch (e) {
      const message = e instanceof Error ? e.message : 'That did not work.'
      const body = e instanceof ApiError ? e.body : {}
      const url = typeof body.install_url === 'string' ? body.install_url : ''
      showField('github_repo', withFix('github_repo', message), url)
    } finally {
      setBusy(false)
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    void createProject()
  }

  const repoError = errors.github_repo ?? ''
  const notInstalled = repoError.toLowerCase().includes('not installed')

  return (
    <section className="editor" id="settings">
      <form className="edit" onSubmit={submit} noValidate>
        <div className="new-project-fields">
          <label htmlFor="github-repo">GitHub repository
            <input
              id="github-repo"
              autoComplete="off"
              placeholder="owner/name or https://github.com/owner/name"
              value={githubRepo}
              aria-invalid={repoError !== ''}
              aria-describedby={repoError !== '' ? 'github-repo-error' : 'github-repo-hint'}
              onChange={(e) => {
                setGithubRepo(e.target.value)
                fillFromRepo(e.target.value)
                if (errors.github_repo) {
                  setErrors((prev) => ({ ...prev, github_repo: undefined }))
                  setInstallUrl('')
                }
              }}
              onBlur={() => fillFromRepo(githubRepo)}
            />
          </label>
          <p className="hint" id="github-repo-hint">Paste the GitHub address, or type owner/name.</p>
          {repoError !== '' && (
            <div className="field-error" id="github-repo-error" role="alert">
              <p>{repoError}</p>
              {notInstalled && (
                <p className="field-actions">
                  {installUrl !== '' && (
                    <a className="button-link" href={installUrl} target="_blank" rel="noopener noreferrer">Install on GitHub</a>
                  )}
                  <button type="button" className="secondary" disabled={busy} onClick={() => void checkAgain()}>Check again</button>
                </p>
              )}
            </div>
          )}
          <label htmlFor="name">Name
            <input
              id="name"
              maxLength={80}
              value={name}
              aria-invalid={errors.name !== undefined}
              aria-describedby={errors.name ? 'name-error' : 'name-hint'}
              onChange={(e) => {
                setNameTouched(true)
                setName(e.target.value)
                if (!prefixTouched) {
                  setKeyPrefix(prefixFromName(e.target.value))
                }
                if (errors.name) {
                  setErrors((prev) => ({ ...prev, name: undefined }))
                }
              }}
            />
          </label>
          <p className="hint" id="name-hint">Filled in from the repository. You can change it.</p>
          {errors.name && <p className="field-error" id="name-error" role="alert">{errors.name}</p>}
          <label className="check" htmlFor="needs-design">
            <input id="needs-design" type="checkbox" checked={needsDesign} onChange={(e) => setNeedsDesign(e.target.checked)} />
            This project has screens people use
          </label>
          <p className="hint">When this is on, the project starts with a design theme and other tickets wait until that design is merged. Turn it off for an API or a library.</p>
          <label className="check" htmlFor="write-knowledge">
            <input id="write-knowledge" type="checkbox" checked={writeKnowledge} onChange={(e) => setWriteKnowledge(e.target.checked)} />
            Have an agent write down how this project works
          </label>
          <p className="hint">Adds a first ticket that writes AGENTS.md and docs/knowledge from the repository, if they are missing.</p>
        </div>
        <details
          className="editor-more"
          open={moreOpen}
          onToggle={(e) => setMoreOpen((e.currentTarget as HTMLDetailsElement).open)}
        >
          <summary>More options</summary>
          <div className="editor-grid">
            <div>
              <label htmlFor="prefix">Ticket prefix
                <input
                  id="prefix"
                  maxLength={10}
                  value={keyPrefix}
                  aria-invalid={Boolean(errors.key_prefix)}
                  aria-describedby={errors.key_prefix ? 'prefix-error' : 'prefix-hint'}
                  onChange={(e) => {
                    setPrefixTouched(true)
                    setKeyPrefix(e.target.value)
                  }}
                />
              </label>
              <p className="hint" id="prefix-hint">Filled in from the name, for example Shop gives SH. You can change it.</p>
              {errors.key_prefix && <p className="field-error" id="prefix-error" role="alert">{errors.key_prefix}</p>}
            </div>
            <div>
              <label htmlFor="base">Base branch
                <input
                  id="base"
                  value={baseBranch}
                  aria-invalid={Boolean(errors.base_branch)}
                  onChange={(e) => setBaseBranch(e.target.value)}
                />
              </label>
              {errors.base_branch && <p className="field-error" id="base-error" role="alert">{errors.base_branch}</p>}
            </div>
            <div>
              <label htmlFor="review-threshold">Start reviewing when this many pull requests wait
                <input
                  id="review-threshold"
                  type="number"
                  min={1}
                  max={50}
                  value={reviewThreshold}
                  aria-invalid={Boolean(errors.review_threshold)}
                  onChange={(e) => setReviewThreshold(e.target.value)}
                />
              </label>
              {errors.review_threshold && <p className="field-error" id="review-error" role="alert">{errors.review_threshold}</p>}
            </div>
            <div className="span-2">
              <label htmlFor="testing-branch">Testing branch
                <input
                  id="testing-branch"
                  value={testingBranch}
                  placeholder="testing"
                  aria-invalid={Boolean(errors.testing_branch)}
                  aria-describedby={errors.testing_branch ? 'testing-error' : 'testing-hint'}
                  onChange={(e) => setTestingBranch(e.target.value)}
                />
              </label>
              <p className="hint" id="testing-hint">Leave empty unless agents should open pull requests against a testing branch before merging to the base branch.</p>
              {errors.testing_branch && <p className="field-error" id="testing-error" role="alert">{errors.testing_branch}</p>}
            </div>
          </div>
        </details>
        {formError !== '' && <p className="error" role="alert">{formError}</p>}
        <button type="submit" disabled={busy}>Create project</button>
      </form>
    </section>
  )
}
