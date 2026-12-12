<script setup lang="ts">
import type { Product } from '@/types/workflow'

const props = defineProps<{
  product: Product
}>()
</script>

<template>
  <section class="card h-full">
    <div class="flex items-start justify-between gap-4">
      <div>
        <p class="text-xs font-semibold uppercase tracking-wide text-primary-600">采集商品</p>
        <h2 class="mt-1 break-words text-xl font-semibold">{{ props.product.source.title || props.product.name || props.product.productId }}</h2>
      </div>
      <span class="badge-info">{{ props.product.source.sourcePlatform }}</span>
    </div>

    <dl class="mt-5 grid grid-cols-2 gap-3 text-sm">
      <div class="rounded-xl min-w-0 break-words bg-accent-50 p-3 tabular-nums dark:bg-dark-800">
        <dt class="text-slate-500">采购价</dt>
        <dd class="mt-1 font-semibold">{{ props.product.source.price }} {{ props.product.source.currency }}</dd>
      </div>
      <div class="rounded-xl min-w-0 break-words bg-accent-50 p-3 tabular-nums dark:bg-dark-800">
        <dt class="text-slate-500">重量</dt>
        <dd class="mt-1 font-semibold">{{ props.product.source.weightKg }} kg</dd>
      </div>
      <div class="rounded-xl min-w-0 break-words bg-accent-50 p-3 tabular-nums dark:bg-dark-800">
        <dt class="text-slate-500">尺寸</dt>
        <dd class="mt-1 font-semibold">{{ props.product.source.dimensions.lengthCm }} × {{ props.product.source.dimensions.widthCm }} × {{ props.product.source.dimensions.heightCm }} cm</dd>
      </div>
      <div class="rounded-xl min-w-0 break-words bg-accent-50 p-3 tabular-nums dark:bg-dark-800">
        <dt class="text-slate-500">图片池</dt>
        <dd class="mt-1 font-semibold">{{ props.product.source.imagePool.length }} 张</dd>
      </div>
    </dl>
  </section>
</template>
