import { useEffect } from 'react'
import { QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query'
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { ApiError, setUnauthorizedHandler } from './api'
import { FlashProvider } from './flash'
import { AdminPage } from './pages/Admin'
import { BoardGate } from './pages/BoardGate'
import { ShareBoardPage } from './pages/ShareBoard'
import { LogPage } from './pages/Log'
import { DevicePage } from './pages/Device'
import { HomePage } from './pages/Home'
import { JoinPage } from './pages/Join'
import { LoginPage } from './pages/Login'
import { ConnectPage } from './pages/Connect'
import { ProfilePage } from './pages/Profile'
import { MyProposalsPage, ProposalsPage } from './pages/Proposals'
import { KnowledgePage } from './pages/Knowledge'
import { RequirementsPage } from './pages/Requirements'
import { SettingsPage } from './pages/Settings'
import { UsagePage } from './pages/Usage'

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // A 4xx will not change on retry.
      retry: (count, error) => !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2,
      refetchOnWindowFocus: true,
    },
  },
})

/** A 401 from any call goes to /login, and comes back here after. */
function UnauthorizedRedirect() {
  const navigate = useNavigate()
  const location = useLocation()
  const client = useQueryClient()
  useEffect(() => {
    setUnauthorizedHandler(() => {
      const path = window.location.pathname
      if (path === '/login' || path.startsWith('/share/') || /^\/projects\/[^/]+\/board\/?$/.test(path)) {
        return
      }
      client.clear()
      navigate('/login', { replace: true, state: { from: location.pathname + location.search + location.hash } })
    })
  }, [navigate, location, client])
  return null
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <FlashProvider>
          <UnauthorizedRedirect />
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/" element={<HomePage />} />
            <Route path="/join" element={<JoinPage />} />
            <Route path="/profile" element={<ProfilePage />} />
            <Route path="/connect" element={<ConnectPage />} />
            <Route path="/me/proposals" element={<MyProposalsPage />} />
            <Route path="/admin" element={<AdminPage />} />
            <Route path="/usage" element={<UsagePage />} />
            <Route path="/device" element={<DevicePage />} />
            <Route path="/projects/new" element={<SettingsPage />} />
            <Route path="/projects/:id" element={<ProjectRedirect />} />
            <Route path="/projects/:id/board" element={<BoardGate />} />
            <Route path="/share/:code" element={<ShareBoardPage />} />
            <Route path="/projects/:id/settings" element={<SettingsPage />} />
            <Route path="/projects/:id/settings/:section" element={<SettingsPage />} />
            <Route path="/projects/:id/knowledge" element={<KnowledgePage />} />
            <Route path="/projects/:id/knowledge/*" element={<KnowledgePage />} />
            <Route path="/projects/:id/requirements" element={<RequirementsPage />} />
            <Route path="/projects/:id/proposals" element={<ProposalsPage />} />
            <Route path="/tickets/:key/log" element={<LogPage />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </FlashProvider>
      </BrowserRouter>
    </QueryClientProvider>
  )
}

function ProjectRedirect() {
  const location = useLocation()
  return <Navigate to={location.pathname.replace(/\/$/, '') + '/board'} replace />
}
