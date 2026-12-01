<template>
  <section class="card">
    <div class="card-head">
      <BarChart3 class="hi" /><h3>{{ $t('Publiczna strona serwera') }}</h3>
      <span v-if="v && !v.enabled" class="badge amber">{{ $t('wyłączona') }}</span>
      <a v-if="v?.enabled" :href="pageUrl" target="_blank" rel="noopener" class="btn sm ghost"><ExternalLink /> {{ $t('Otwórz') }}</a>
    </div>
    <div class="card-body col" style="gap: 16px">
      <div v-if="!v" class="row small muted"><Loader2 class="spin" style="width: 15px" /> {{ $t('Ładowanie ustawień…') }}</div>
      <template v-else>
        <div class="col" style="gap: 8px">
          <div class="small text-2">{{ $t('Strona ze statystykami jest dostępna bez logowania. Wyślij link graczom: zobaczą tylko to, co włączysz poniżej.') }}</div>
          <div class="input-group">
            <input class="input mono" :value="fullUrl" readonly @focus="$event.target.select()" />
            <button class="btn addon-btn" :title="$t('Kopiuj link')" @click="copyLink"><Copy /></button>
          </div>
        </div>

        <div class="divider" />

        <Toggle :model-value="v.enabled" :disabled="busy" :label="$t('Pokazuj publiczną stronę serwera')"
                :hint="$t('Wyłącz, aby nikt nie mógł otworzyć strony ani odczytać jej danych – łącznie z listą graczy i czatem.')"
                @update:model-value="(on) => save({ enabled: on })" />

        <template v-if="v.enabled">
          <div class="divider" />
          <div class="col" style="gap: 2px">
            <b class="small">{{ $t('Co pokazać na stronie') }}</b>
            <span class="tiny muted">{{ $t('Wyłączone sekcje znikają ze strony i nie są wysyłane w danych publicznych.') }}</span>
          </div>
          <Toggle v-for="o in OPTIONS" :key="o.key" :model-value="v[o.key]" :disabled="busy"
                  :label="$t(o.label)" :hint="$t(o.hint)" @update:model-value="(on) => save({ [o.key]: on })" />

          <div v-if="v.chat" class="field">
            <label class="small"><b>{{ $t('Historia czatu na stronie') }}</b></label>
            <select class="select" :value="v.chat_history" :disabled="busy" @change="save({ chat_history: +$event.target.value })">
              <option v-for="c in CHAT_CHOICES" :key="c" :value="c">{{ c ? $t('ostatnie {n} wiadomości', { n: c }) : $t('cała historia z logów') }}</option>
            </select>
            <span class="tiny muted">{{ $t('Strona pokazuje najnowsze wiadomości, a starsze wczytuje porcjami po 50, gdy ktoś przewinie czat w górę.') }}</span>
          </div>

          <template v-if="v.player_stats">
            <div class="divider" />
            <div class="col" style="gap: 2px">
              <b class="small">{{ $t('Statystyki gracza') }}</b>
              <span class="tiny muted">{{ $t('Co widać po kliknięciu gracza. Wyłączone wartości i listy nie są wysyłane do przeglądarki.') }}</span>
            </div>
            <div class="col" style="gap: 6px">
              <span class="tiny text-2">{{ $t('Liczby na górze') }}</span>
              <div class="chips">
                <button v-for="o in TILES" :key="o.key" type="button" class="chip" :class="{ active: v.stats_tiles?.[o.key] }"
                        :disabled="busy" @click="save({ stats_tiles: { [o.key]: !v.stats_tiles?.[o.key] } })">
                  <Check v-if="v.stats_tiles?.[o.key]" class="ck" />{{ $t(o.label) }}
                </button>
              </div>
            </div>
            <div class="col" style="gap: 6px">
              <span class="tiny text-2">{{ $t('Listy (np. najczęściej wydobywane)') }}</span>
              <div class="chips">
                <button v-for="o in SECTIONS" :key="o.key" type="button" class="chip" :class="{ active: v.stats_sections?.[o.key] }"
                        :disabled="busy" @click="save({ stats_sections: { [o.key]: !v.stats_sections?.[o.key] } })">
                  <Check v-if="v.stats_sections?.[o.key]" class="ck" />{{ $t(o.label) }}
                </button>
              </div>
              <span class="tiny muted">{{ $t('Listy z więcej niż 8 pozycjami mają wyszukiwarkę (nazwy po angielsku, np. diamond_ore).') }}</span>
            </div>
          </template>

          <div class="divider" />
          <div class="col" style="gap: 2px">
            <b class="small">{{ $t('Uruchamianie serwera') }}</b>
            <span class="tiny muted">{{ $t('Gracze mogą sami włączyć serwer, gdy jest wyłączony.') }}</span>
          </div>
          <Toggle :model-value="v.start_button" :disabled="busy"
                  :label="$t('Pozwól uruchomić serwer ze strony')"
                  :hint="$t('Na publicznej stronie pojawi się przycisk „Uruchom serwer”, gdy serwer jest wyłączony.')"
                  @update:model-value="(on) => save({ start_button: on })" />
        </template>

        <div v-else class="callout info small"><Info /><div>{{ $t('Publiczna strona jest wyłączona. Link powyżej nadal możesz skopiować – po włączeniu strony zacznie znów działać.') }}</div></div>
      </template>
    </div>
  </section>
</template>
<script setup>
import { computed, onMounted, ref } from 'vue'
import { BarChart3, Check, Copy, ExternalLink, Info, Loader2 } from 'lucide-vue-next'
import Toggle from './Toggle.vue'
import { api } from '../api'
import { t } from '../i18n'
import { toast, toastError } from '../store'
import { copyText } from '../utils'

const props = defineProps({ serverId: String })
const v = ref(null)
const busy = ref(false)

const OPTIONS = [
  { key: 'online_players', label: 'Podgląd graczy online', hint: 'Lista graczy, którzy są teraz na serwerze.' },
  { key: 'join_guide', label: 'Poradnik, jak dołączyć', hint: 'Kroki dodania serwera w Minecraft i przycisk kopiowania adresu.' },
  { key: 'chat', label: 'Czat graczy', hint: 'Ostatnie wiadomości z czatu widoczne publicznie.' },
  { key: 'recent_players', label: 'Gracze ostatnio na serwerze', hint: 'Lista osób, które grały wcześniej, wraz z czasem ostatniej wizyty.' },
  { key: 'deaths', label: 'Licznik śmierci graczy', hint: 'Liczba śmierci (z logów serwera) przy graczach online i ostatnio grających.' },
  { key: 'online_count', label: 'Aktualna liczba graczy online', hint: 'Kafelek z liczbą graczy online i limitem miejsc.' },
  { key: 'history_players', label: 'Gracze w historii', hint: 'Kafelek z łączną liczbą znanych graczy.' },
  { key: 'player_stats', label: 'Statystyki graczy', hint: 'Kliknięcie gracza pokazuje jego statystyki z plików świata (Minecraft 1.13+).' },
]

const CHAT_CHOICES = [50, 100, 250, 500, 1000, 0]
const TILES = [
  { key: 'play_time', label: 'Czas gry' }, { key: 'deaths', label: 'Śmierci' },
  { key: 'mob_kills', label: 'Zabójstwa mobów' }, { key: 'player_kills', label: 'Zabójstwa graczy' },
  { key: 'distance', label: 'Przebyty dystans' }, { key: 'blocks_mined', label: 'Wydobyte bloki' },
  { key: 'time_since_death', label: 'Czas od śmierci' }, { key: 'jumps', label: 'Skoki' },
]
const SECTIONS = [
  { key: 'mined', label: 'Najczęściej wydobywane' }, { key: 'crafted', label: 'Najczęściej wytwarzane' },
  { key: 'killed', label: 'Pokonane moby' }, { key: 'killed_by', label: 'Śmierci od' },
  { key: 'used', label: 'Używane przedmioty' }, { key: 'broken', label: 'Zniszczone narzędzia' },
  { key: 'picked_up', label: 'Podniesione przedmioty' }, { key: 'dropped', label: 'Upuszczone przedmioty' },
]

const pageUrl = computed(() => v.value?.public_url || '')
const fullUrl = computed(() => pageUrl.value ? `${window.location.origin}${pageUrl.value}` : '')

async function load() {
  try { v.value = await api.get(`/servers/${props.serverId}/public-page`) } catch (e) { toastError(e) }
}
onMounted(load)

async function copyLink() {
  if (fullUrl.value && await copyText(fullUrl.value)) toast(t('Skopiowano link'), 'success', 1800)
}

async function save(patch) {
  busy.value = true
  try {
    v.value = await api.post(`/servers/${props.serverId}/public-page`, patch)
    const key = Object.keys(patch)[0]
    if (key === 'enabled') toast(patch.enabled ? t('Publiczna strona włączona') : t('Publiczna strona wyłączona'), 'success')
    else toast(t('Ustawienia strony zapisane'), 'success', 1500)
  } catch (e) { toastError(e) } finally { busy.value = false }
}
</script>
<style scoped>
.hi { width: 16px; height: 16px; color: var(--muted); flex: none; }
.addon-btn { border-radius: 0 var(--radius-sm) var(--radius-sm) 0; margin-left: -1px; height: auto; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chips .chip { display: inline-flex; align-items: center; gap: 5px; }
.ck { width: 13px; height: 13px; }
.field { display: flex; flex-direction: column; gap: 6px; }
</style>
