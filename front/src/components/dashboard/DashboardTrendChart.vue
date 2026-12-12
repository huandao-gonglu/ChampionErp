<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  Chart as ChartJS,
  CategoryScale,
  LinearScale,
  PointElement,
  LineElement,
  Filler,
  Tooltip,
  Legend,
  type ChartData,
  type ChartOptions,
} from 'chart.js'
import WorkspaceTable from '@/components/shared/WorkspaceTable.vue'
import { Line } from 'vue-chartjs'
import type { DashboardTrendPoint } from '@/api/dashboard'

ChartJS.register(CategoryScale, LinearScale, PointElement, LineElement, Filler, Tooltip, Legend)

const props = defineProps<{
  trends: DashboardTrendPoint[]
  mode: 'orders' | 'catalog'
  dark: boolean
}>()

const showTable = ref(false)
const chartData = computed<ChartData<'line'>>(() => {
  const labels = props.trends.map((item) => item.label)
  if (props.mode === 'catalog') {
    return {
      labels,
      datasets: [
        {
          label: '新增采集',
          data: props.trends.map((item) => item.collected),
          borderColor: props.dark ? '#4ade80' : '#11763e',
          backgroundColor: props.dark ? 'rgba(34, 197, 94, 0.18)' : 'rgba(34, 197, 94, 0.14)',
          borderWidth: 2.5,
          pointRadius: 3,
          pointHoverRadius: 5,
          pointBackgroundColor: props.dark ? '#4ade80' : '#11763e',
          tension: 0.36,
          fill: true,
        },
        {
          label: '生成草稿',
          data: props.trends.map((item) => item.drafts),
          borderDash: [7, 3],
          borderColor: props.dark ? '#22d3ee' : '#0e7490',
          backgroundColor: props.dark ? 'rgba(6, 182, 212, 0.10)' : 'rgba(6, 182, 212, 0.08)',
          borderWidth: 2,
          pointRadius: 2.5,
          pointHoverRadius: 5,
          pointBackgroundColor: props.dark ? '#22d3ee' : '#0e7490',
          tension: 0.36,
          fill: true,
        },
        {
          label: '已发布草稿',
          data: props.trends.map((item) => item.published),
          borderColor: props.dark ? '#c084fc' : '#7e22ce',
          backgroundColor: 'transparent',
          borderWidth: 2,
          borderDash: [2, 3],
          pointRadius: 2.5,
          pointHoverRadius: 5,
          pointBackgroundColor: props.dark ? '#c084fc' : '#7e22ce',
          tension: 0.36,
          fill: false,
        },
      ],
    }
  }

  return {
    labels,
    datasets: [
      {
        label: '总订单',
        data: props.trends.map((item) => item.orders),
        borderColor: props.dark ? '#4ade80' : '#11763e',
        backgroundColor: props.dark ? 'rgba(34, 197, 94, 0.18)' : 'rgba(34, 197, 94, 0.14)',
        borderWidth: 2.5,
        pointRadius: 3,
        pointHoverRadius: 6,
        pointBackgroundColor: props.dark ? '#4ade80' : '#11763e',
        pointBorderColor: props.dark ? '#05080d' : '#ffffff',
        pointBorderWidth: 1.5,
        tension: 0.36,
        fill: true,
      },
      {
        label: 'Yandex',
        data: props.trends.map((item) => item.by_platform?.yandex ?? 0),
        borderDash: [7, 3],
        borderColor: props.dark ? '#22d3ee' : '#0e7490',
        backgroundColor: 'transparent',
        borderWidth: 1.8,
        pointRadius: 2,
        pointHoverRadius: 4,
        tension: 0.36,
        fill: false,
      },
      {
        label: 'Ozon',
        data: props.trends.map((item) => item.by_platform?.ozon ?? 0),
        borderDash: [2, 3],
        borderColor: props.dark ? '#60a5fa' : '#1d4ed8',
        backgroundColor: 'transparent',
        borderWidth: 1.8,
        pointRadius: 2,
        pointHoverRadius: 4,
        tension: 0.36,
        fill: false,
      },
      {
        label: 'Mercado Libre',
        data: props.trends.map((item) => item.by_platform?.mercadolibre ?? 0),
        borderDash: [9, 3, 2, 3],
        borderColor: props.dark ? '#fbbf24' : '#b45309',
        backgroundColor: 'transparent',
        borderWidth: 1.8,
        pointRadius: 2,
        pointHoverRadius: 4,
        tension: 0.36,
        fill: false,
      },
    ],
  }
})

const chartOptions = computed<ChartOptions<'line'>>(() => {
  const tickColor = props.dark ? '#94a3b8' : '#64748b'
  const gridColor = props.dark ? 'rgba(148, 163, 184, 0.10)' : 'rgba(15, 23, 42, 0.07)'
  return {
    responsive: true,
    animation: false,
    maintainAspectRatio: false,
    interaction: {
      mode: 'index',
      intersect: false,
    },
    plugins: {
      legend: {
        display: true,
        position: 'top',
        align: 'end',
        labels: {
          color: props.dark ? '#cbd5e1' : '#334155',
          usePointStyle: true,
          pointStyle: 'circle',
          boxWidth: 7,
          boxHeight: 7,
          padding: 16,
          font: { size: 12, weight: 600 },
        },
      },
      tooltip: {
        backgroundColor: props.dark ? 'rgba(9, 14, 22, 0.94)' : 'rgba(15, 23, 42, 0.92)',
        titleColor: '#f8fafc',
        bodyColor: '#e2e8f0',
        borderColor: props.dark ? 'rgba(34, 197, 94, 0.35)' : 'rgba(148, 163, 184, 0.3)',
        borderWidth: 1,
        padding: 10,
        cornerRadius: 10,
        displayColors: true,
      },
    },
    scales: {
      x: {
        grid: { display: false },
        border: { display: false },
        ticks: {
          color: tickColor,
          font: { size: 11 },
          maxRotation: 0,
          autoSkipPadding: 14,
        },
      },
      y: {
        beginAtZero: true,
        border: { display: false },
        grid: { color: gridColor },
        ticks: {
          color: tickColor,
          precision: 0,
          font: { size: 11 },
        },
      },
    },
  }
})
</script>

<template>
  <div class="trend-view">
    <div class="trend-body">
      <WorkspaceTable
        v-if="showTable && trends.length"
        class="absolute inset-0"
        :fixed="false"
        max-height="100%"
        sticky-header
        caption="每日趋势数据"
      >
        <template #head>
          <tr>
            <th scope="col">日期</th>
            <th v-for="series in chartData.datasets" :key="series.label" scope="col" class="text-right">{{ series.label }}</th>
          </tr>
        </template>
        <tr v-for="(day, index) in trends" :key="day.date">
          <th scope="row" class="whitespace-nowrap px-2.5 font-medium">{{ day.label }}</th>
          <td v-for="series in chartData.datasets" :key="series.label" class="text-right">{{ series.data[index] }}</td>
        </tr>
      </WorkspaceTable>
      <div v-else-if="trends.length" class="absolute inset-0">
        <Line aria-hidden="true" :data="chartData" :options="chartOptions" />
      </div>
      <p v-else class="absolute inset-0 grid place-items-center text-xs text-accent-500">当前周期暂无趋势数据</p>
    </div>
    <button
      v-if="trends.length"
      type="button"
      class="btn btn-xs btn-ghost self-start text-primary-700 dark:text-primary-300"
      @click="showTable = !showTable"
    >
      {{ showTable ? '返回趋势图' : '查看每日数据' }}
    </button>
  </div>
</template>

<style scoped>
.trend-view {
  display: flex;
  flex: 1 0 auto;
  flex-direction: column;
  gap: var(--metric-gap);
}
/* 图表与明细共用同一块区域，避免画布自身尺寸反向撑高面板。 */
.trend-body {
  position: relative;
  flex: 1 0 auto;
  min-height: clamp(9rem, 26dvh, 20rem);
}
</style>
