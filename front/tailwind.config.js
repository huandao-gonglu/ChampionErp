const shadeSteps = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950]
const colorScale = (name, steps = shadeSteps) => Object.fromEntries(
  steps.map((step) => [step, `rgb(var(--color-${name}-${step}) / <alpha-value>)`]),
)

/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{vue,ts,tsx}'],
  theme: {
    extend: {
      colors: {
        primary: colorScale('primary'),
        brand: colorScale('primary'),
        accent: colorScale('accent'),
        dark: colorScale('dark', [500, 600, 700, 800, 900, 950]),
        success: colorScale('success'),
        info: colorScale('info'),
        warning: colorScale('warning'),
        danger: colorScale('danger'),
      },
      fontSize: {
        caption: '0.6875rem',
        compact: '0.8125rem',
      },
      // 辅助文字随表面切换，边框和装饰仍使用原色阶。
      textColor: {
        primary: { 600: 'rgb(var(--action-ink) / <alpha-value>)' },
        red: { 600: 'rgb(var(--danger-ink) / <alpha-value>)' },
        rose: { 600: 'rgb(var(--danger-ink) / <alpha-value>)' },
        amber: { 600: 'rgb(var(--warning-ink) / <alpha-value>)' },
        accent: { 400: 'rgb(var(--muted-ink) / <alpha-value>)', 500: 'rgb(var(--muted-ink) / <alpha-value>)' },
        slate: { 400: 'rgb(var(--muted-ink) / <alpha-value>)', 500: 'rgb(var(--muted-ink) / <alpha-value>)' },
      },
      fontFamily: {
        sans: [
          'system-ui',
          '-apple-system',
          'BlinkMacSystemFont',
          'Segoe UI',
          'Roboto',
          'Helvetica Neue',
          'Arial',
          'PingFang SC',
          'Hiragino Sans GB',
          'Microsoft YaHei',
          'sans-serif',
        ],
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'Monaco', 'Consolas', 'monospace'],
      },
      boxShadow: {
        soft: '0 18px 45px rgb(var(--shadow-color) / 0.08)',
        card: '0 1px 2px rgb(var(--shadow-color) / 0.05), 0 14px 35px rgb(var(--shadow-color) / 0.08)',
        glass: '0 20px 60px rgb(var(--shadow-color) / 0.18)',
        glow: '0 0 24px rgb(var(--color-primary-500) / 0.24)',
      },
      borderRadius: {
        sm: 'var(--radius-badge)',
        DEFAULT: 'var(--radius-xs)',
        md: 'var(--radius-input)',
        lg: 'var(--radius-control)',
        xl: 'var(--radius-panel)',
        '2xl': 'var(--radius-card)',
        '3xl': 'var(--radius-dialog)',
        '4xl': '12px',
      },
    },
  },
  plugins: [],
}
