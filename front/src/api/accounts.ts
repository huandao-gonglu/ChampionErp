import { apiClient } from './client'
import type { BackendUserOneBoundQuotaSummary } from '@/types/workflow.generated'

export type UserOneBoundQuotaSummary = BackendUserOneBoundQuotaSummary

export interface AccountUser {
  id: string
  email: string
  display_name: string
  role: 'admin' | 'user'
  status: 'enabled' | 'disabled'
  created_at: number
  updated_at: number
  last_login_at?: number | null
  onebound_quota?: UserOneBoundQuotaSummary
}
export interface AdjustOneBoundQuotaResponse {
  ok: boolean
  user_id: string
  member_id: string
  account_name: string
  shared_user_count: number
  changed: boolean
  previous_balance: number
  delta: number
  balance: number
}
export interface AccountSessionResponse {
  ok: boolean
  user: AccountUser | null
  csrf_token: string
  initialized?: boolean
}
export interface CreateAccount { email: string; display_name: string; password: string }
export const fetchAccountSession = async () => (await apiClient.get<AccountSessionResponse>('/api/account/session')).data
export const loginAccount = async (body: { email: string; password: string }) => (await apiClient.post<AccountSessionResponse>('/api/account/login', body)).data
export const registrationConfig = async () => (await apiClient.get<{ site_key: string }>('/api/account/registration-config')).data
export const sendRegistrationCode = (email: string, token: string) =>
  apiClient.post('/api/account/registration-code', { email, human_token: token })
export const registerAccount = async (body: CreateAccount & { email_code: string }) => (await apiClient.post('/api/account/register', body)).data
export const logoutAccount = () => apiClient.post('/api/account/logout', {})
export const changeAccountPassword = (body: { current_password: string; password: string }) => apiClient.post('/api/account/password', body)
export interface AccountDevice { device: string; created_at: number; is_current: boolean }
export interface AdminEvent {
  id: number
  action: string
  created_at: number
  actor_name: string
  actor_email: string
  target_name: string | null
  target_email: string | null
  detail: string
}
interface Page<T> { items: T[]; total: number; page: number; limit: number }
interface LogoutResult { count: number; newapi_sync_pending: boolean }
export const accountDevices = async () => (await apiClient.get<{ items: AccountDevice[] }>('/api/account/devices')).data.items
export const logoutOtherDevices = async () => (await apiClient.post<LogoutResult>('/api/account/logout-others', {})).data
export const changeDisplayName = async (display_name: string) =>
  (await apiClient.post<{ user: AccountUser }>('/api/account/display-name', { display_name })).data.user
export const renameAccountUser = (user_id: string, display_name: string) =>
  apiClient.post('/api/admin/users/display-name', { user_id, display_name })
export const signOutAccountUser = async (user_id: string) =>
  (await apiClient.post<LogoutResult>('/api/admin/users/sign-out', { user_id })).data
export const listAdminEvents = async (params: { page: number; actor: string; target: string; action: string; start?: number; end?: number }) =>
  (await apiClient.get<Page<AdminEvent>>('/api/admin/events', { params })).data
export const listAccountUsers = async (params: { page: number; q: string; status?: AccountUser['status'] }) =>
  (await apiClient.get<Page<AccountUser> & { counts: Record<AccountUser['status'], number> }>('/api/admin/users', { params })).data
export const createAccountUser = (body: CreateAccount) => apiClient.post('/api/admin/users', body)
export const setAccountUserStatus = (user_id: string, status: AccountUser['status']) => apiClient.post('/api/admin/users/status', { user_id, status })
export const resetAccountUserPassword = (user_id: string, password: string) => apiClient.post('/api/admin/users/password', { user_id, password })
export const setAccountUserOneBoundQuota = async (body: {
  user_id: string
  target_balance: number
  expected_balance?: number
  expected_member_id?: string
  note?: string
}) => (await apiClient.post<AdjustOneBoundQuotaResponse>('/api/admin/users/onebound-quota', body)).data

export const fetchNewAPIInfo = async () => (await apiClient.get<{ configured: boolean; url: string; sync_pending: boolean }>('/api/account/newapi')).data
export const previewNewAPI = async (code: string) => (await apiClient.post<{ code: string; target: 'keys' | 'wallet' | 'usage' | 'proof'; expires_at: number }>('/api/account/newapi/preview', { code })).data
export const authorizeNewAPI = (body: { code: string; password?: string }) => apiClient.post('/api/account/newapi/authorize', body)

export interface NewAPILaunch { ok: boolean; url: string; ticket: string; expires_at: number }
export const launchNewAPI = async (target: 'keys' | 'wallet' | 'usage') => (await apiClient.post<NewAPILaunch>('/api/account/newapi/launch', { target })).data
