<template>
  <Modal :open="open" :title="$t('Statystyki gracza')" width="760px" @close="$emit('close')">
    <div v-if="loading" class="empty small"><Loader2 class="spin" /><div>{{ $t('Wczytywanie statystyk…') }}</div></div>

    <div v-else-if="error" class="callout warn small"><TriangleAlert /><div>{{ error }}</div></div>

    <template v-else-if="data">
      <div class="who">
        <img :src="headUrl" alt="" referrerpolicy="no-referrer" />
        <div class="grow" style="min-width: 0">
          <div class="name ellipsis">{{ data.name || playerName }}</div>
          <div class="tiny muted mono ellipsis">{{ data.uuid }}</div>
        </div>
        <div v-if="data.last_seen" class="tiny muted">{{ $t('ostatnio {t}', { t: timeAgo(data.last_seen) }) }}</div>
      </div>

      <div v-if="metrics.length" class="summary">
        <div v-for="m in metrics" :key="m.key" class="stat">
          <div class="lbl"><component :is="m.icon" /> {{ $t(m.label) }}</div>
          <div class="val num">{{ m.value }}</div>
        </div>
      </div>

      <div v-if="lists.length" class="lists">
        <section v-for="c in lists" :key="c.key" class="listcard">
          <div class="list-head">
            <h4>{{ $t(c.label) }}</h4>
            <span v-if="c.total > SHOWN" class="tiny muted num">{{ c.total }}</span>
          </div>
          <div v-if="c.total > SHOWN" class="search">
            <Search />
            <input v-model="queries[c.key]" class="input" type="search" :placeholder="$t('Szukaj, np. diamond_ore')" :aria-label="$t('Szukaj w: {l}', { l: $t(c.label) })" />
          </div>
          <div v-if="queries[c.key] && !c.items.length" class="tiny muted none">{{ $t('Brak wyników dla „{q}”.', { q: queries[c.key] }) }}</div>
          <div class="items" :class="{ scroll: c.items.length > SHOWN }">
          <div v-for="item in c.items" :key="item.id" class="item">
            <span class="iname">
              <img v-if="!failedIcons.has(item.id)" :src="iconUrl(item.id)" @error="failIcon(item.id)" loading="lazy" alt="" />
              <span class="ellipsis" :title="DEATH_CAUSE_LABELS[item.id] ? itemLabel(item.id) : item.id">{{ itemLabel(item.id) }}</span>
            </span>
            <span class="count num">{{ number(item.count) }}</span>
          </div>
          </div>
          <div v-if="!queries[c.key] && c.total > SHOWN" class="tiny muted more">{{ $t('i {n} więcej – użyj wyszukiwarki', { n: c.total - SHOWN }) }}</div>
        </section>
      </div>
      <div v-else class="callout info small" style="margin-top: 16px">
        <Info /><div>{{ $t('Ten gracz nie ma jeszcze szczegółowych statystyk.') }}</div>
      </div>
    </template>
  </Modal>
</template>
<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { Footprints, Info, Loader2, Pickaxe, Search, Skull, Swords, Timer, TriangleAlert } from 'lucide-vue-next'
import Modal from './Modal.vue'
import { api } from '../api'
import { t, tm } from '../i18n'
import { formatDuration, timeAgo } from '../utils'

const props = defineProps({
  open: Boolean,
  serverKey: { type: String, default: '' },
  playerUuid: { type: String, default: '' },
  playerName: { type: String, default: '' },
})
defineEmits(['close'])

const data = ref(null)
const loading = ref(false)
const error = ref('')
const failedIcons = reactive(new Set())
const queries = reactive({})
const SHOWN = 8  // items of a list shown without searching
let request = 0

const DEATH_CAUSE_LABELS = {
  'cause:fall': 'Upadek z wysokości',
  'cause:fly_into_wall': 'Energia kinetyczna (Elytra)',
  'cause:lava': 'Lawa',
  'cause:hot_floor': 'Blok magmy',
  'cause:fire': 'Ogień',
  'cause:drown': 'Utonięcie',
  'cause:in_wall': 'Uduszenie w ścianie',
  'cause:cramming': 'Zgniecenie w tłoku',
  'cause:anvil': 'Spadające kowadło',
  'cause:falling_block': 'Spadający blok',
  'cause:stalactite': 'Spadający stalaktyt',
  'cause:stalagmite': 'Stalagmit',
  'cause:cactus': 'Kaktus',
  'cause:sweet_berry_bush': 'Krzak słodkich jagód',
  'cause:freeze': 'Zamarznięcie',
  'cause:starve': 'Głód',
  'cause:out_of_world': 'Pustka (Void)',
  'cause:outside_border': 'Granica świata',
  'cause:lightning': 'Piorun',
  'cause:explosion': 'Eksplozja',
  'cause:bad_respawn_point': 'Łóżko / kotwica odrodzenia',
  'cause:fireworks': 'Fajerwerki',
  'cause:wither': 'Efekt Withera',
  'cause:magic': 'Magia',
  'cause:dragon_breath': 'Oddech smoka',
  'cause:dryout': 'Odwodnienie',
  'cause:generic': 'Komenda /kill lub inna',
  'minecraft:player': 'Gracz (PvP)',
}

const headUrl = computed(() => `/api/public/servers/${encodeURIComponent(props.serverKey)}/head/${encodeURIComponent(data.value?.name || props.playerName)}?size=64`)
const number = (value) => Number(value || 0).toLocaleString()
const iconUrl = (id) => `/api/public/servers/${encodeURIComponent(props.serverKey)}/texture?id=${encodeURIComponent(id)}`
const failIcon = (id) => failedIcons.add(id)
const itemLabel = (id) => {
  if (!id) return ''
  if (DEATH_CAUSE_LABELS[id]) return t(DEATH_CAUSE_LABELS[id])
  const split = String(id).indexOf(':')
  const namespace = split >= 0 ? id.slice(0, split) : 'minecraft'
  const name = split >= 0 ? id.slice(split + 1) : id
  const pretty = name.replaceAll('_', ' ')
  return namespace === 'minecraft' ? pretty : `${namespace}: ${pretty}`
}

const metrics = computed(() => {
  const d = data.value
  if (!d) return []
  const all = [
    { key: 'play_time', icon: Timer, label: 'Czas gry', value: () => formatDuration(d.play_time_seconds) },
    { key: 'deaths', icon: Skull, label: 'Śmierci', value: () => number(d.deaths) },
    { key: 'mob_kills', icon: Swords, label: 'Zabójstwa mobów', value: () => number(d.mob_kills) },
    { key: 'player_kills', icon: Swords, label: 'Zabójstwa graczy', value: () => number(d.player_kills) },
    { key: 'distance', icon: Footprints, label: 'Przebyty dystans', value: () => `${number(d.distance_km)} km` },
    { key: 'blocks_mined', icon: Pickaxe, label: 'Wydobyte bloki', value: () => number(d.blocks_mined) },
    { key: 'time_since_death', icon: Timer, label: 'Czas od śmierci', value: () => formatDuration(d.time_since_death_seconds) },
    { key: 'jumps', icon: Footprints, label: 'Skoki', value: () => number(d.jumps) },
  ]
  // the owner can hide each number; hidden ones are not even sent by the server
  return all.filter((m) => !d.tiles || d.tiles.includes(m.key)).map((m) => ({ ...m, value: m.value() }))
})

const CATEGORIES = [
  ['mined', 'Najczęściej wydobywane'],
  ['crafted', 'Najczęściej wytwarzane'],
  ['killed', 'Pokonane moby'],
  ['killed_by', 'Śmierci od'],
  ['used', 'Używane przedmioty'],
  ['broken', 'Zniszczone narzędzia'],
  ['picked_up', 'Podniesione przedmioty'],
  ['dropped', 'Upuszczone przedmioty'],
]
// Every list can show an icon: blocks/items use their texture, mobs use their spawn egg
// (the backend resolves both). Missing icons are hidden by the <img> error handler.
const matches = (item, q) => {
  const pl = DEATH_CAUSE_LABELS[item.id]
  return item.id.toLowerCase().includes(q)
    || itemLabel(item.id).toLowerCase().includes(q)
    || (pl && pl.toLowerCase().includes(q))
}
const lists = computed(() => CATEGORIES
  .map(([key, label]) => {
    const all = data.value?.top?.[key] || []
    const q = (queries[key] || '').trim().toLowerCase().replaceAll(' ', '_')
    const qSpaced = q.replaceAll('_', ' ')
    const items = q ? all.filter((i) => matches(i, q) || matches(i, qSpaced)) : all.slice(0, SHOWN)
    return { key, label, items, total: all.length }
  })
  .filter((category) => category.total))

async function load() {
  if (!props.open || !props.playerUuid) return
  const current = ++request
  loading.value = true
  error.value = ''
  data.value = null
  for (const k of Object.keys(queries)) delete queries[k]
  try {
    const result = await api.get(`/public/servers/${encodeURIComponent(props.serverKey)}/players/${encodeURIComponent(props.playerUuid)}/stats`)
    if (current === request) data.value = result
  } catch (err) {
    if (current === request) error.value = tm(err?.message || '') || t('Nie udało się wczytać statystyk.')
  } finally {
    if (current === request) loading.value = false
  }
}

watch(() => [props.open, props.playerUuid, props.serverKey], load, { immediate: true })
</script>
<style scoped>
.who { display: flex; align-items: center; gap: 14px; margin-bottom: 16px; }
.who img { width: 52px; height: 52px; border-radius: 10px; flex: none; image-rendering: pixelated; background: var(--surface-2); }
.name { font-size: 18px; font-weight: 650; letter-spacing: -0.01em; }
.summary { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
.stat { padding: 11px 12px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-2); min-width: 0; }
.lbl { display: flex; align-items: center; gap: 6px; font-size: 11.5px; color: var(--muted); white-space: nowrap; }
.lbl svg { width: 13px; height: 13px; flex: none; }
.val { font-size: 19px; font-weight: 650; margin-top: 4px; letter-spacing: -0.01em; overflow-wrap: anywhere; }
.lists { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 16px; }
.listcard { border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 11px 13px; background: var(--surface); }
.listcard h4 { font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }
.list-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
.search { position: relative; margin-bottom: 6px; }
.search svg { position: absolute; left: 9px; top: 50%; transform: translateY(-50%); width: 14px; height: 14px; color: var(--muted); pointer-events: none; }
.search .input { height: 30px; padding-left: 29px; font-size: 12.5px; }
.items.scroll { max-height: 300px; overflow-y: auto; margin-right: -6px; padding-right: 6px; }
.none { padding: 6px 0; }
.more { padding-top: 6px; border-top: 1px solid var(--border); }
.item { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 4px 0; border-top: 1px solid var(--border); font-size: 13px; }
.item:first-of-type { border-top: 0; }
.iname { display: flex; align-items: center; gap: 8px; min-width: 0; }
.iname img { width: 20px; height: 20px; flex: none; image-rendering: pixelated; background: var(--surface-2); border-radius: 3px; }
.count { color: var(--text-2); flex: none; }
@media (max-width: 720px) {
  .summary { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .lists { grid-template-columns: 1fr; }
  .who { flex-wrap: wrap; }
}
</style>
