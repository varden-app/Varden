<template>
  <div v-if="c" class="col" style="gap: 16px; max-width: 980px">
    <section class="card">
      <div class="card-head"><Tag class="hi" /><h3>{{ $t('Nazwa i adres') }}</h3></div>
      <div class="card-body col" style="gap: 16px">
        <div class="grid grid-2">
          <div class="field"><label>{{ $t('Nazwa') }}</label><input v-model="c.name" class="input" maxlength="64" /></div>
          <div class="field">
            <label>{{ $t('Subdomena') }}</label>
            <div class="input-group"><input v-model="c.subdomain" class="input mono" /><DomainAddon v-model="c.domain" :settings="settings" /></div>
            <span v-if="otherAddresses.length" class="hint">{{ $t('Działa też pod:') }} <span class="mono">{{ otherAddresses.join(', ') }}</span></span>
          </div>
        </div>
        <div class="field">
          <label>{{ $t('Dodatkowe nazwy hosta (aliasy)') }}</label>
          <input v-model="aliases" class="input mono" :placeholder="$t('play.mojserwer.pl, mc.przyklad.pl')" />
          <span class="hint">{{ $t('Pełne domeny kierowane do tego serwera (rozdzielone przecinkami). Ustaw dla nich rekord DNS na IP panelu.') }}</span>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="card-head"><RefreshCcw class="hi" /><h3>{{ $t('Cykl życia') }}</h3></div>
      <div class="card-body grid grid-2" style="gap: 20px">
        <Toggle v-model="c.auto_start" :label="$t('Autostart')" :hint="$t('Uruchamiaj serwer razem z panelem')" />
        <Toggle v-model="c.auto_restart" :label="$t('Restart po awarii')" :hint="$t('Do 3 prób w ciągu 10 minut')" />
        <Toggle v-model="c.start_on_join" :label="$t('Start przy dołączeniu')" :hint="$t('Proxy uruchomi wyłączony serwer, gdy gracz spróbuje wejść')" />
        <div class="field">
          <label>{{ $t('Auto-wyłączanie bez graczy') }}</label>
          <select v-model.number="c.idle_shutdown_minutes" class="select" style="max-width: 260px">
            <option :value="0">{{ $t('Nigdy') }}</option>
            <option v-for="m in [5, 10, 15, 30, 60, 120, 240]" :key="m" :value="m">{{ $t('po {t} bez graczy', { t: m < 60 ? m + ' min' : m / 60 + ' h' }) }}</option>
          </select>
          <span class="hint">{{ $t('Oszczędza RAM i CPU. W połączeniu ze „Startem przy dołączeniu” serwer działa tylko, gdy ktoś gra.') }}</span>
        </div>
        <div class="field">
          <label>{{ $t('Codzienny restart') }}</label>
          <div class="row"><input v-model="c.restart_daily_at" type="time" class="input" style="width: 140px" />
            <button v-if="c.restart_daily_at" class="btn sm ghost" @click="c.restart_daily_at = null">{{ $t('Wyłącz') }}</button></div>
          <span class="hint">{{ $t('Gracze dostaną ostrzeżenie 30 s wcześniej. Strefa czasowa kontenera (TZ).') }}</span>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="card-head"><Network class="hi" /><h3>{{ $t('Proxy') }}</h3></div>
      <div class="card-body col" style="gap: 12px">
        <Toggle v-model="c.proxy_protocol" :label="$t('PROXY protocol v2')" :hint="$t('Przekazuj prawdziwe IP graczy do serwera (wymaga obsługi po stronie serwera)')" />
        <div v-if="c.proxy_protocol" class="callout warn small"><AlertTriangle /><div>{{ $t('Włącz obsługę w serwerze, inaczej połączenia będą odrzucane: Paper/Purpur –') }} <span class="mono">{{ $t('config/paper-global.yml → proxies.proxy-protocol: true') }}</span>{{ $t('; Fabric/Forge – mod typu „HAProxy Detector”/„proxy-protocol-support”. Vanilla tego nie obsługuje.') }}</div></div>
      </div>
    </section>

    <div class="row" style="justify-content: flex-end"><button class="btn primary" :disabled="saving" @click="save"><Save /> {{ $t('Zapisz ustawienia') }}</button></div>

    <div class="callout info small"><Blocks /><div>{{ $t('Autoryzacja graczy, Voice Chat, Bedrock (Geyser), mapa z publiczną stroną i Chunky są teraz w zakładce') }} <router-link :to="`/servers/${id}/addons/services`">{{ $t('Dodatki → Usługi') }}</router-link>.</div></div>

    <section class="card">
      <div class="card-head"><Wrench class="hi" /><h3>{{ $t('Silnik i wersja') }}</h3></div>
      <div class="card-body col" style="gap: 14px">
        <p class="small text-2">{{ $t('Zmień wersję Minecrafta lub silnik. Pliki świata zostaną zachowane, a pliki serwera i Java – pobrane ponownie.') }} <b>{{ $t('Przed aktualizacją zrób kopię zapasową') }}</b> {{ $t('– obniżenie wersji może uszkodzić świat.') }}</p>
        <div class="row wrap" style="gap: 6px">
          <button v-for="(m, k) in ENGINE_META" :key="k" class="chip" :class="{ active: re.type === k }" @click="re.type = k">{{ m.name }}</button>
        </div>
        <VersionPicker :engine="re.type" v-model:mc="re.mc_version" v-model:loader="re.loader_version" />
        <div class="row"><span class="spacer" />
          <button class="btn" :disabled="!re.mc_version || live.summary.state !== 'offline' && live.summary.state !== 'crashed' && live.summary.state !== 'install_failed'" @click="reinstall"><Download /> {{ $t('Zainstaluj {what}', { what: `${ENGINE_META[re.type].name} ${re.mc_version}` }) }}</button>
        </div>
        <div v-if="!['offline', 'crashed', 'install_failed'].includes(live.summary.state)" class="tiny muted" style="text-align: right">{{ $t('Zatrzymaj serwer, aby zmienić wersję.') }}</div>
      </div>
    </section>

    <section class="card danger-zone">
      <div class="card-head"><AlertOctagon class="hi" /><h3>{{ $t('Strefa niebezpieczna') }}</h3></div>
      <div class="card-body row wrap">
        <div class="grow"><b>{{ $t('Usuń serwer') }}</b><div class="small muted">{{ $t('Usuwa pliki serwera i jego kopie na dysku panelu. Nieodwracalne.') }}</div></div>
        <button class="btn" :disabled="exporting || !['offline', 'crashed'].includes(live.summary.state)" @click="exportServer"><Download /> {{ exporting ? $t('Eksportowanie…') : $t('Eksportuj .vardenpack') }}</button>
        <button class="btn danger" @click="remove"><Trash2 /> {{ $t('Usuń serwer') }}</button>
      </div>
    </section>

    <Modal :open="!!exp" :title="$t('Eksport paczki serwera')" width="480px" :closable="expCanClose" @close="closeExport">
      <div v-if="exp" class="col" style="gap: 14px">
        <div class="exp-steps">
          <div class="exp-step" :class="{ active: exp.state === 'packing', done: ['ready', 'sending', 'done'].includes(exp.state) }">
            <CheckCircle2 v-if="['ready', 'sending', 'done'].includes(exp.state)" class="si" />
            <Loader2 v-else-if="exp.state === 'packing'" class="si spin" />
            <Package v-else class="si" />
            <span>{{ $t('1. Pakowanie') }}</span>
          </div>
          <div class="exp-sep" />
          <div class="exp-step" :class="{ active: ['ready', 'sending'].includes(exp.state), done: exp.state === 'done' }">
            <CheckCircle2 v-if="exp.state === 'done'" class="si" />
            <Loader2 v-else-if="['ready', 'sending'].includes(exp.state)" class="si spin" />
            <Download v-else class="si" />
            <span>{{ $t('2. Wysyłanie') }}</span>
          </div>
        </div>

        <div class="row" style="gap: 10px">
          <CheckCircle2 v-if="exp.state === 'done'" class="exp-ico ok" />
          <AlertTriangle v-else-if="exp.state === 'error' || exp.state === 'cancelled'" class="exp-ico warn" />
          <Loader2 v-else class="exp-ico spin accent" />
          <div class="grow" style="font-weight: 550">{{ expStatusText }}</div>
          <div class="exp-pct num">{{ expPercent }}%</div>
        </div>

        <div class="progress exp-bar" :class="{ indeterminate: expIndeterminate, done: exp.state === 'done', warn: exp.state === 'error' || exp.state === 'cancelled' }">
          <div :style="{ width: expPercent + '%' }" />
        </div>

        <div class="row tiny muted num">
          <span v-if="exp.state === 'packing'">
            {{ exp.pack_total ? `${formatBytes(exp.pack_done)} / ${formatBytes(exp.pack_total)}` : $t('Skanowanie plików…') }}
          </span>
          <span v-else-if="exp.state === 'ready' || exp.state === 'sending'">
            {{ `${formatBytes(exp.sent_bytes)} / ${formatBytes(exp.archive_size)}` }}
          </span>
          <span v-else-if="exp.state === 'done'" class="ellipsis">
            {{ `${exp.filename} · ${formatBytes(exp.archive_size)}` }}
          </span>
          <span class="spacer" />
          <span v-if="exp.state === 'packing' && exp.files_total">
            {{ $t('{done} / {total} plików', { done: exp.files_done, total: exp.files_total }) }}
          </span>
          <span v-else-if="['ready', 'sending'].includes(exp.state)" class="mono ellipsis">
            {{ exp.filename }}
          </span>
        </div>

        <div v-if="exp.state === 'error' && exp.error" class="callout warn small">
          <AlertTriangle /><div>{{ $tm(exp.error) }}</div>
        </div>
        <div v-else-if="!expCanClose" class="tiny muted">
          {{ $t('Nie zamykaj tej karty do czasu zakończenia eksportu.') }}
        </div>
      </div>
      <template #footer>
        <button v-if="!expCanClose" class="btn" :disabled="cancellingExport" @click="cancelExport">{{ $t('Anuluj') }}</button>
        <button v-else class="btn primary" @click="closeExport">{{ $t('Zamknij') }}</button>
      </template>
    </Modal>
  </div>
</template>
<script setup>
import { computed, inject, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Tag, RefreshCcw, Network, Blocks, Save, Wrench, Download, AlertOctagon, AlertTriangle, Trash2, Loader2, CheckCircle2, Package } from 'lucide-vue-next'
import DomainAddon from '../../components/DomainAddon.vue'
import Toggle from '../../components/Toggle.vue'
import VersionPicker from '../../components/VersionPicker.vue'
import Modal from '../../components/Modal.vue'
import { api, download } from '../../api'
import { confirmDialog, toast, toastError } from '../../store'
import { refreshFleet } from '../../servers'
import { ENGINE_META, formatBytes } from '../../utils'
import { t } from '../../i18n'

const live = inject('live')
const reload = inject('reload')
const router = useRouter()
const id = live.summary.id
const c = ref(null)
const aliases = ref('')
const settings = ref(null)
// Other main domains the server also answers on (the shown one is picked next to the subdomain).
const otherAddresses = computed(() => {
  const domains = settings.value?.domains || []
  const shown = c.value?.domain && domains.includes(c.value.domain) ? c.value.domain : domains[0]
  return domains.filter((d) => d !== shown).map((d) => `${c.value.subdomain}.${d}`)
})
const saving = ref(false)
const startingExport = ref(false)
const cancellingExport = ref(false)
const exp = ref(null)
const re = reactive({ type: live.summary.type, mc_version: live.summary.mc_version, loader_version: null })

const exporting = computed(() => startingExport.value || (!!exp.value && ['packing', 'ready', 'sending'].includes(exp.value.state)))
const expCanClose = computed(() => !exp.value || !['packing', 'ready', 'sending'].includes(exp.value.state))
const expPercent = computed(() => {
  if (!exp.value) return 0
  if (exp.value.state === 'done') return 100
  if (exp.value.state === 'sending') return Math.round(exp.value.send_percent || 0)
  if (exp.value.state === 'ready') return 0
  return Math.round(exp.value.pack_percent || 0)
})
const expIndeterminate = computed(() => exp.value?.state === 'packing' && !exp.value.pack_total && !exp.value.files_total)
const expStatusText = computed(() => {
  switch (exp.value?.state) {
    case 'packing': return t('Trwa pakowanie plików serwera…')
    case 'ready': return t('Paczka gotowa – rozpoczynanie pobierania…')
    case 'sending': return t('Trwa wysyłanie paczki…')
    case 'done': return t('Eksport zakończony')
    case 'cancelled': return t('Eksport anulowany')
    case 'error': return t('Nie udało się wyeksportować paczki')
    default: return ''
  }
})

let pollTimer = null
let pollToken = 0
function stopPoll() {
  pollToken += 1
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null }
}

onMounted(async () => {
  try {
    const [d, s] = await Promise.all([api.get(`/servers/${id}`), api.get('/settings')])
    c.value = d.config
    aliases.value = d.config.aliases.join(', ')
    settings.value = s
  } catch (e) { toastError(e) }
})
onUnmounted(stopPoll)

async function save() {
  saving.value = true
  try {
    const body = {
      name: c.value.name, subdomain: c.value.subdomain, domain: c.value.domain || '', aliases: aliases.value.split(',').map((a) => a.trim()).filter(Boolean),
      auto_start: c.value.auto_start, auto_restart: c.value.auto_restart, start_on_join: c.value.start_on_join,
      proxy_protocol: c.value.proxy_protocol, restart_daily_at: c.value.restart_daily_at || null,
      idle_shutdown_minutes: c.value.idle_shutdown_minutes || 0,
    }
    const r = await api.patch(`/servers/${id}/config`, body)
    c.value = r.config
    toast('Zapisano', 'success')
    reload()
    refreshFleet()
  } catch (e) { toastError(e) } finally { saving.value = false }
}
async function reinstall() {
  const ok = await confirmDialog({
    title: `Zainstalować ${ENGINE_META[re.type].name} ${re.mc_version}?`,
    message: 'Pliki silnika zostaną podmienione. Świat i konfiguracja zostaną zachowane. Upewnij się, że masz kopię zapasową.',
    confirmText: 'Zainstaluj',
  })
  if (!ok) return
  try { await api.post(`/servers/${id}/reinstall`, { ...re }); router.push(`/servers/${id}/console`) } catch (e) { toastError(e) }
}
async function pollExport(jobId, token, failures = 0) {
  if (token !== pollToken || !exp.value) return
  try {
    const r = await api.get(`/servers/${id}/export/${jobId}`)
    if (token !== pollToken || !exp.value) return
    let downloadTriggered = exp.value.downloadTriggered
    if (r.state === 'ready' && !downloadTriggered) {
      downloadTriggered = true
      download(`/servers/${id}/export/${r.id}/download`)
    }
    exp.value = { ...r, downloadTriggered }
    if (r.state === 'done') {
      stopPoll()
      toast(t('Paczka serwera została pobrana'), 'success')
      return
    }
    if (r.state === 'error' || r.state === 'cancelled') {
      stopPoll()
      return
    }
    pollTimer = setTimeout(() => pollExport(jobId, token, 0), 300)
  } catch (e) {
    if (token !== pollToken || !exp.value) return
    if (e.status === 404 || failures >= 5) {
      stopPoll()
      exp.value = { ...exp.value, state: 'error', error: e.message }
      return
    }
    pollTimer = setTimeout(() => pollExport(jobId, token, failures + 1), 600)
  }
}

async function exportServer() {
  if (exporting.value) return
  stopPoll()
  startingExport.value = true
  try {
    const job = await api.post(`/servers/${id}/export/start`)
    exp.value = { ...job, downloadTriggered: false }
    const token = ++pollToken
    pollTimer = setTimeout(() => pollExport(job.id, token, 0), 250)
  } catch (e) { toastError(e) } finally { startingExport.value = false }
}

async function cancelExport() {
  const jid = exp.value?.id
  cancellingExport.value = true
  stopPoll()
  try {
    if (jid) await api.del(`/servers/${id}/export/${jid}`)
  } catch {} finally {
    cancellingExport.value = false
    exp.value = null
    toast(t('Eksport anulowany'), 'info', 2000)
  }
}

function closeExport() {
  if (!expCanClose.value) return
  stopPoll()
  exp.value = null
}
async function remove() {
  const ok = await confirmDialog({ title: 'Usunąć serwer?', message: 'Pliki serwera i kopie na dysku panelu zostaną trwale usunięte. Kopie w zewnętrznych miejscach (NAS, S3, WebDAV) zostaną zachowane.', confirmText: 'Usuń na zawsze', danger: true, typeToConfirm: live.summary.name })
  if (!ok) return
  try { await api.del(`/servers/${id}`); toast('Usunięto serwer', 'success'); refreshFleet(); router.push('/') } catch (e) { toastError(e) }
}
</script>
<style scoped>
.hi { width: 16px; height: 16px; color: var(--muted); }
.danger-zone { border-color: color-mix(in srgb, var(--danger) 35%, var(--border)); }
.danger-zone .hi { color: var(--danger); }
.exp-steps { display: flex; align-items: center; gap: 10px; }
.exp-step { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; font-weight: 550; color: var(--muted); }
.exp-step .si { width: 14px; height: 14px; }
.exp-step.active { color: var(--text); }
.exp-step.active .si { color: var(--accent); }
.exp-step.done { color: var(--success); }
.exp-sep { flex: 1; height: 1px; background: var(--border); }
.exp-ico { width: 18px; height: 18px; flex: none; }
.exp-ico.accent { color: var(--accent); }
.exp-ico.ok { color: var(--success); }
.exp-ico.warn { color: var(--warn); }
.exp-pct { font-size: 20px; font-weight: 650; letter-spacing: -0.02em; }
.exp-bar { height: 10px; border-radius: 999px; }
.exp-bar > div { border-radius: 999px; transition: width 0.25s ease; }
.exp-bar.done > div { background: var(--success); }
.exp-bar.warn > div { background: var(--warn); }
</style>
