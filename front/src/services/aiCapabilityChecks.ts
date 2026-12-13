import type { UnknownRecord } from '@/types/workflow'

function record(value: unknown): UnknownRecord {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as UnknownRecord : {}
}

function values(value: unknown): string[] {
  return Array.isArray(value) ? value.map(String) : []
}

export function verifiedReceipt(receipt: UnknownRecord): boolean {
  return receipt.ok === true && (!receipt.status || receipt.status === 'supported')
    && record(receipt.capability_profile).tested === true
}

export function applyCapabilityReceipts(
  model: UnknownRecord, results: UnknownRecord, manual = false,
): UnknownRecord {
  const enabled = new Set(values(model.capabilities))
  const disabled = new Set(values(model.disabled_capabilities))
  const profiles = { ...record(model.capability_profiles) }
  for (const [key, item] of Object.entries(results)) {
    const receipt = record(item)
    if (verifiedReceipt(receipt)) {
      profiles[key] = receipt.capability_profile
      if (manual) disabled.delete(key)
      if (!disabled.has(key)) enabled.add(key)
    } else if (receipt.status === 'unsupported') {
      enabled.delete(key)
      delete profiles[key]
    }
  }
  return {
    capabilities: [...enabled], capability_profiles: profiles,
    ...(model.disabled_capabilities || disabled.size ? { disabled_capabilities: [...disabled] } : {}),
  }
}

export function affectedBindings(config: UnknownRecord, model: UnknownRecord): string[] {
  const bindings = record(config.ai_use_case_bindings)
  const enabled = values(model.capabilities)
  const cases = Array.isArray(config.ai_use_cases) ? config.ai_use_cases.map(record) : []
  return cases.filter(item => record(bindings[String(item.id)]).model_id === model.id
    && (model.enabled === false || values(item.required_capabilities).some(key => !enabled.includes(key))))
    .map(item => String(item.label || item.id))
}
