<template>
  <div class="disk">
    <div class="row" style="align-items: baseline; gap: 12px">
      <div class="big num" :class="{ warn: tooSmall }">{{ isLimited ? gbLabel(modelValue) : $t('Bez limitu') }}</div>
      <div class="muted small">
        <template v-if="usedBytes != null">{{ $t('zajęte {u}', { u: formatBytes(usedBytes) }) }}</template>
        <template v-if="usedBytes != null && freeBytes != null"> · </template>
        <template v-if="freeBytes != null">{{ $t('wolne na dysku {f}', { f: formatBytes(freeBytes) }) }}</template>
      </div>
      <div class="spacer" />
      <div class="input-group gb-input">
        <input
          type="number"
          class="input num"
          :value="isLimited ? +(modelValue / 1024).toFixed(2) : ''"
          min="0.25"
          step="1"
          placeholder="∞"
          :aria-label="$t('Limit miejsca (GB)')"
          @change="onCommit($event)"
        />
        <span class="addon">GB</span>
      </div>
    </div>

    <div v-if="isLimited && usedBytes != null" class="meter" :class="{ warn: pct >= 90 }"><div :style="{ width: Math.min(100, pct) + '%' }" /></div>

    <div class="row wrap" style="gap: 6px">
      <button type="button" class="chip" :class="{ active: !isLimited }" @click="set(null)">{{ $t('Bez limitu') }}</button>
      <button v-for="g in presets" :key="g" type="button" class="chip" :class="{ active: modelValue === g * 1024 }" @click="set(g * 1024)">
        {{ g }} GB
      </button>
    </div>

    <div v-if="tooSmall" class="callout warn small">
      <AlertTriangle />
      <div>{{ $t('Serwer zajmuje już więcej niż ten limit – nie uruchomi się, dopóki nie zwolnisz miejsca albo nie zwiększysz limitu.') }}</div>
    </div>

    <div class="hint tiny muted">
      {{ $t('Liczą się wszystkie pliki serwera (świat, pluginy, mody, logi); kopie zapasowe nie. Po przekroczeniu limitu panel nie wgra ani nie zainstaluje nowych plików, a działający serwer zostanie po minucie zatrzymany z zapisem świata.') }}
    </div>
  </div>
</template>
<script setup>
import { computed } from 'vue'
import { AlertTriangle } from 'lucide-vue-next'
import { formatBytes } from '../utils'

const props = defineProps({
  modelValue: { type: Number, default: null }, // MB, null = no limit
  usedBytes: { type: Number, default: null },
  freeBytes: { type: Number, default: null },
})
const emit = defineEmits(['update:modelValue'])

const presets = [5, 10, 20, 50, 100]
const isLimited = computed(() => props.modelValue != null && props.modelValue > 0)
const pct = computed(() => (isLimited.value && props.usedBytes != null ? (props.usedBytes / (props.modelValue * 1048576)) * 100 : 0))
const tooSmall = computed(() => isLimited.value && props.usedBytes != null && props.usedBytes > props.modelValue * 1048576)

const gbLabel = (mb) => `${+(mb / 1024).toFixed(2)} GB`

function set(mb) {
  emit('update:modelValue', mb == null || mb <= 0 ? null : Math.max(256, Math.round(mb)))
}

function onCommit(event) {
  const raw = event.target.value
  const gb = Number(raw)
  if (raw === '' || !Number.isFinite(gb) || gb <= 0) {
    set(null)
    event.target.value = ''
    return
  }
  set(gb * 1024)
  event.target.value = String(+(Math.max(256, Math.round(gb * 1024)) / 1024).toFixed(2))
}
</script>
<style scoped>
.disk { display: flex; flex-direction: column; gap: 12px; }
.big { font-size: 26px; font-weight: 650; letter-spacing: -0.02em; }
.big.warn { color: var(--warn); }
.gb-input { width: 112px; flex: none; }
.gb-input .input { height: 32px; text-align: right; }
.meter { height: 6px; border-radius: 6px; background: var(--surface-3); overflow: hidden; }
.meter > div { height: 100%; background: var(--accent); border-radius: 6px; transition: width 0.4s ease; }
.meter.warn > div { background: var(--warn); }
</style>
