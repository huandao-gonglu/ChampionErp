import { apiClient } from './client'
import type {
  BackendImagePresetsConfigurationPayload,
  BackendImagePresetsViewPayload,
  BackendImageStylePresetPayload,
} from '@/types/workflow.generated'

export type ImageStylePreset = BackendImageStylePresetPayload
export type ImagePresetsView = BackendImagePresetsViewPayload
export type ImagePresetsConfig = BackendImagePresetsConfigurationPayload

export async function fetchImagePresets(): Promise<ImagePresetsView> {
  const { data } = await apiClient.get<{ ok: boolean } & ImagePresetsView>('/api/image-presets')
  return {
    default_preset_by_platform: data.default_preset_by_platform || {},
    presets: Array.isArray(data.presets) ? data.presets : [],
    builtin_presets: Array.isArray(data.builtin_presets) ? data.builtin_presets : [],
    builtin_system_prompt: data.builtin_system_prompt || '',
  }
}

export async function saveImagePresets(payload: ImagePresetsConfig): Promise<ImagePresetsView> {
  const { data } = await apiClient.post<{ ok: boolean } & ImagePresetsView>('/api/image-presets/save', payload)
  return {
    default_preset_by_platform: data.default_preset_by_platform || {},
    presets: Array.isArray(data.presets) ? data.presets : [],
    builtin_presets: Array.isArray(data.builtin_presets) ? data.builtin_presets : [],
    builtin_system_prompt: data.builtin_system_prompt || '',
  }
}
