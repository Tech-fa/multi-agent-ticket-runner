import { useEffect } from 'react'
import { QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query'
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { ApiError, setUnauthorizedHandler } from './api'
import { FlashProvider } from './flash'
import { AdminPage } from './pages/Admin'
import { BoardPage } from './pages/Board'
import { ChatPage } from './pages/Chat'
import { DevicePage } from './pages/Device'
import { HomePage } from './pages/Home'
import { JoinPage } from './pages/Join'
import { LoginPage } from './pages/Login'
import { ProfilePage } from './pages/Profile'
import { MyProposalsPage, ProposalsPage } from './pages/Proposals'
import { MapPage } from './pages/Map'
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
      if (window.location.pathname === '/login') {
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
            <Route path="/me/proposals" element={<MyProposalsPage />} />
            <Route path="/admin" element={<AdminPage />} />
            <Route path="/usage" element={<UsagePage />} />
            <Route path="/device" element={<DevicePage />} />
            <Route path="/projects/new" element={<SettingsPage />} />
            <Route path="/projects/:id" element={<ProjectRedirect />} />
            <Route path="/projects/:id/board" element={<BoardPage />} />
            <Route path="/projects/:id/settings" element={<SettingsPage />} />
            <Route path="/projects/:id/requirements" element={<RequirementsPage />} />
            <Route path="/projects/:id/map" element={<MapPage />} />
            <Route path="/projects/:id/proposals" element={<ProposalsPage />} />
            <Route path="/tickets/:key/chat" element={<ChatPage />} />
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
