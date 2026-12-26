<template>
  <div class="col" style="gap: 16px">
    <div class="grid grid-2">
      <div class="field">
        <label>{{ $t('Nazwa serwera') }}</label>
        <input :value="modelValue.name" class="input" maxlength="64" @input="set('name', $event.target.value)" />
      </div>
      <div class="field">
        <label>{{ $t('Subdomena') }}</label>
        <div class="input-group">
          <input :value="modelValue.subdomain" class="input mono" :placeholder="slugify(modelValue.name) || 'modpack'" @input="set('subdomain', $event.target.value)" />
          <DomainAddon :model-value="modelValue.domain" :settings="settings" @update:model-value="set('domain', $event)" />
        </div>
      </div>
    </div>
    <div class="field">
      <label>{{ $t('Pamięć RAM') }} <span class="muted" style="font-weight: 400">{{ $t('– paczki modów zwykle potrzebują 6–10 GB') }}</span></label>
      <RamPicker :fixed-min="(modelValue.flags_preset || 'aikar') === 'aikar'" :min="modelValue.min_ram_mb" :max="modelValue.max_ram_mb" :total-bytes="sys?.mem_total"
                 @update:min="set('min_ram_mb', $event)" @update:max="set('max_ram_mb', $event)" />
    </div>
    <div class="field">
      <label>{{ $t('Limit CPU') }}</label>
      <CpuPicker :model-value="modelValue.cpu_limit_percent ?? null" :cpu-count="sys?.cpu_count" :backend="sys?.cpu_limit_backend"
                 @update:model-value="set('cpu_limit_percent', $event)" />
    </div>
    <div class="field">
      <label>{{ $t('Limit miejsca na dysku') }}</label>
      <DiskPicker :model-value="modelValue.disk_limit_mb ?? null" :free-bytes="sys?.disk_free" @update:model-value="set('disk_limit_mb', $event)" />
    </div>
    <label class="eula">
      <input type="checkbox" :checked="modelValue.eula" @change="set('eula', $event.target.checked)" />
      <span>{{ $t('Akceptuję') }} <a href="https://aka.ms/MinecraftEULA" target="_blank" rel="noopener">Minecraft EULA</a>.</span>
    </label>
  </div>
</template>
<script setup>
import { watch } from 'vue'
import RamPicker from './RamPicker.vue'
import CpuPicker from './CpuPicker.vue'
import DiskPicker from './DiskPicker.vue'
import DomainAddon from './DomainAddon.vue'
import { slugify } from '../utils'
const props = defineProps({ modelValue: Object, settings: Object, sys: Object })
const emit = defineEmits(['update:modelValue'])
// One click may set two fields (RamPicker: the maximum and, when it is now too high, the minimum). The
// props change only on the next render, so the second call has to build on the first, not on the props.
let latest = props.modelValue
watch(() => props.modelValue, (v) => (latest = v), { flush: 'sync' })
function set(k, v) {
  latest = { ...latest, [k]: v }
  emit('update:modelValue', latest)
}
</script>
<style scoped>
.eula { display: flex; gap: 10px; align-items: center; padding: 11px 14px; border-radius: var(--radius); background: var(--surface-2); border: 1px solid var(--border); cursor: pointer; font-size: 13px; }
</style>
