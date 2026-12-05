import { inject, provide, type InjectionKey } from 'vue'

export type DraftSystemUpdateKind = 'draft' | 'pricing'
export type DraftSystemUpdateRunner = (kind: DraftSystemUpdateKind, mutate: () => void) => void

const DRAFT_SYSTEM_UPDATE_KEY: InjectionKey<DraftSystemUpdateRunner> = Symbol('draft-system-update')

/** 标记系统挂载回填/格式迁移，避免把未修改的干净草稿误判为 dirty。 */
export function provideDraftSystemUpdate(runner: DraftSystemUpdateRunner): void {
  provide(DRAFT_SYSTEM_UPDATE_KEY, runner)
}

export function useDraftSystemUpdate(): DraftSystemUpdateRunner {
  return inject(DRAFT_SYSTEM_UPDATE_KEY, (_kind, mutate) => {
    mutate()
  })
}
