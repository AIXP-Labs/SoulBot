import { ref, watchEffect } from 'vue'
import { getLocalStorage, setLocalStorage } from '@/utils/storage'

type Theme = 'dark' | 'light'

const theme = ref<Theme>((getLocalStorage('soulbot-theme') as Theme) || 'dark')

watchEffect(() => {
  document.documentElement.setAttribute('data-theme', theme.value)
  setLocalStorage('soulbot-theme', theme.value)
})

export function useTheme() {
  function toggle() {
    theme.value = theme.value === 'dark' ? 'light' : 'dark'
  }

  return { theme, toggle }
}
