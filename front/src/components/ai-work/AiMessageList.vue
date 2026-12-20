<script setup lang="ts">
import { computed } from 'vue'
import type { UIMessage } from 'ai'
import AiMessagePart from './AiMessagePart.vue'
import AiAssistantTurn from './AiAssistantTurn.vue'
import AiManualActionReceipt from './AiManualActionReceipt.vue'
import type { CodeProgressSnapshot, LiveImageBatchHint, PendingToolCall } from '@/types/aiWork'
import { groupAiMessages } from '@/utils/aiMessagePresentation'

const props = defineProps<{
  messages: UIMessage[]
  pendingToolCalls?: PendingToolCall[]
  codeProgress?: Record<string, CodeProgressSnapshot>
  liveImageBatches?: Record<string, LiveImageBatchHint[]>
  active?: boolean
  allowBranch?: boolean
}>()
const emit = defineEmits<{ branch: [messageId: string] }>()
const groups = computed(() => groupAiMessages(props.messages))
const strategyBadgeLabels: Record<string, string> = {
  value_first: '性价比优先',
  profit_first: '利润优先',
  custom: '自定义策略',
}
</script>

<template>
  <div class="space-y-4" data-testid="ai-message-list">
    <template v-for="(message, groupIndex) in groups" :key="message.id">
      <article
        class="flex"
        :class="message.role === 'user' ? 'justify-end' : 'justify-start'"
        :data-testid="`ai-message-${message.role}`"
      >
        <div
          class="min-w-0 text-sm leading-6"
          :class="message.role === 'user'
            ? 'max-w-[82%] rounded-2xl rounded-br-md bg-primary-600 px-4 py-3 text-white shadow-sm'
            : 'w-full py-2 text-slate-800 dark:text-accent-100'"
          :data-sku-strategy-mode="message.role === 'user' && message.skuStrategy ? message.skuStrategy.mode : undefined"
          :data-sku-strategy-version="message.role === 'user' && message.skuStrategy ? message.skuStrategy.template_version : undefined"
        >
          <AiAssistantTurn
            v-if="message.role === 'assistant'"
            :parts="message.parts"
            :write-receipts="message.writeReceipts"
            :code-progress="groupIndex === groups.length - 1 ? codeProgress : undefined"
            :live-image-batches="groupIndex === groups.length - 1 ? liveImageBatches : undefined"
            :pending-tool-calls="pendingToolCalls"
            :active="active && groupIndex === groups.length - 1"
            :timing="message.timing"
            :allow-branch="allowBranch && message.timing?.status === 'completed'"
            @branch="emit('branch', message.messageId)"
          />
          <div v-else class="space-y-2">
            <div
              v-if="message.skuStrategy && strategyBadgeLabels[message.skuStrategy.mode]"
              class="inline-flex items-center gap-1 rounded bg-white/15 px-1.5 py-0.5 text-[11px] font-medium text-white/95"
              :title="message.skuStrategy.custom_note || undefined"
              data-testid="ai-message-sku-strategy-badge"
            >
              <span>{{ strategyBadgeLabels[message.skuStrategy.mode] }}</span>
              <span v-if="message.skuStrategy.template_version" class="opacity-80">· {{ message.skuStrategy.template_version }}</span>
            </div>
            <AiMessagePart
              v-for="(part, index) in message.parts"
              :key="`${message.id}-${index}`"
              :part="part"
              :pending-kind="'toolCallId' in part ? pendingToolCalls?.find(call => call.tool_call_id === part.toolCallId)?.kind : undefined"
            />
          </div>
        </div>
      </article>
      <AiManualActionReceipt v-if="message.manualAction" :action="message.manualAction" />
    </template>
    <AiAssistantTurn
      v-if="active && groups.at(-1)?.role !== 'assistant' && !groups.at(-1)?.manualAction"
      :parts="[]"
      :active="true"
      :timing="groups.at(-1)?.timing"
    />
  </div>
</template>
